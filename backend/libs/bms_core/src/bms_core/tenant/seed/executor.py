"""种子执行器基类（07B `02_07`）：**默认继承即具备**，产品在自身范围内覆写扩展。

口径（架构 38 §7.1「执行器契约」）：

- **默认实现**＝按本服务声明注册种子入口，执行走参与端点（`/api/v1/txn/branches`），
  产品不写代码即具备「种子可被平台远程驱动」的能力；
- **可扩展**——产品可覆写 `prepare()` / `records()` / `before_entry()` / `after_entry()`：
  前置校验、额外初始化、埋点等都在产品自己的进程与库里做，平台不感知差异；
- **执行范围**＝声明的执行服务与声明的目标库（`db_key` 归属单元必须等于执行服务，装载期已拒错配，
  见 `bms_core/services/module_registry.py::validate_seed_record`）——执行器不解析、不改写库键。

与 `register_service_seed_handlers()`（`tenant/seed/handlers.py`）的关系：那个函数保留为薄封装，
内部委托本基类的实例，既有调用与测试不破；新代码与产品扩展走基类。
"""

from collections.abc import Awaitable, Callable
from importlib import import_module
from typing import cast

from sqlalchemy.ext.asyncio import AsyncSession

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import ParamError
from bms_core.core.objects import BaseFrameworkObject
from bms_core.seed.datafile import data_seed_path, load_data_file
from bms_core.seed.executor import SeedRowStats
from bms_core.seed.fingerprint import seed_fingerprint
from bms_core.seed.ledger import read_ledger, write_ledger
from bms_core.seed.state import Decision, decide
from bms_core.services.module_registry import SeedRecord
from bms_core.transaction.base import BranchHandler, BranchHandlerRegistry

__all__ = ["SeedExecutor"]

_Entry = Callable[[AsyncSession, ConcurrentStableDict[str, object]], Awaitable[object | None]]
"""种子入口的**具体**签名（异步会话，可返回行级计数）；对外登记时按 `BranchHandler` 交出。"""


class SeedExecutor(BaseFrameworkObject):
    """本服务种子执行器（默认实现 + 模板方法扩展位）。"""

    def __init__(self, *, service_key: str) -> None:
        """初始化。

        Args:
            service_key: 本服务标识（只登记 `service` 等于它的种子声明）。
        """
        self._service_key = service_key

    @property
    def service_key(self) -> str:
        """本服务标识。

        Returns:
            str: 服务键（种子声明的 `service` 与之相等才归本执行器）。
        """
        return self._service_key

    def register(self, registry: BranchHandlerRegistry) -> BranchHandlerRegistry:
        """把本服务声明的种子入口登记进分支处理器注册表（幂等：已登记即跳过）。

        流程：`prepare()` 整体前置 → 逐条 `records()` 登记。任一步抛错即中断登记
        （装配期抛错 = 服务拒启，不带着半套处理器起服务）。

        Args:
            registry: 分支处理器注册表（由服务 `build_branch_handlers` 传入并复用）。

        Returns:
            BranchHandlerRegistry: 同一个注册表（便于链式调用）。

        Raises:
            ImportError: 声明模块不可导入（清单装载期已校验可导入，此处属运行时环境错误）。
            TypeError: 声明入口在模块内不存在或不可调用。
        """
        self.prepare()
        for record in self.records():
            op = record.op or record.name
            if registry.resolve(op) is not None:
                continue
            handler = self._handler_for(record)
            registry.register(op, cast("BranchHandler", self._wrap(record, handler)))
        return registry

    def records(self) -> ConcurrentStableList[SeedRecord]:
        """本服务声明的种子记录（默认为「装载本仓清单后按 `service` 过滤」）。

        覆写点：产品需要自定义排序 / 只登记子集时覆写本方法。

        Returns:
            ConcurrentStableList[SeedRecord]: 本服务种子声明（插入序）。
        """
        from bms_core.tenant.seed.handlers import service_seed_records

        return service_seed_records(self._service_key)

    def prepare(self) -> None:
        """登记前的整体前置钩子（默认空实现；覆写点）。"""

    def before_entry(self, record: SeedRecord) -> None:
        """单个种子执行**前**的钩子（默认空实现；覆写点）。

        Args:
            record: 即将执行的种子声明。
        """

    def after_entry(self, record: SeedRecord) -> None:
        """单个种子执行**后**的钩子（默认空实现；覆写点）。

        执行成功才调用；抛错时不会调用（失败语义由分支执行器统一处理）。

        Args:
            record: 刚执行完的种子声明。
        """

    def _handler_for(self, record: SeedRecord) -> _Entry:
        """按声明解析入口（`module:entry`）。

        Args:
            record: 种子声明。

        Returns:
            _Entry: 分支处理器（签名 `async def entry(session, args) -> None`）。

        Raises:
            ImportError: 模块不可导入。
            TypeError: 入口不可调用。
        """
        module = import_module(record.module)
        entry = getattr(module, record.entry, None)
        if not callable(entry):
            raise TypeError(f"种子 {record.name}：入口不可调用（{record.module}:{record.entry}）")
        return cast("_Entry", entry)

    def _wrap(self, record: SeedRecord, handler: _Entry) -> _Entry:
        """把扩展钩子包进处理器（每次分支执行都生效）。

        Args:
            record: 种子声明（钩子入参）。
            handler: 声明解析出的入口。

        Returns:
            _Entry: 带钩子的处理器。
        """

        async def _entry(session: AsyncSession, args: ConcurrentStableDict[str, object]) -> None:
            """分支入口：台账复核 → 前置钩子 → 声明入口 → 写台账 → 后置钩子。

            台账与种子数据同一分支事务：冲突时抛错让分支 rejected（数据与台账一起回滚），
            写入失败同样整体回滚，不出现「数据已写、台账未记」。
            """
            db_key = str(args.get("db_key") or record.db_key)
            package = load_data_file(data_seed_path(record.data_file)) if record.kind == "data" else None
            fingerprint = seed_fingerprint(record, package)
            applied = await read_ledger(session, record.name)
            verdict = decide(applied=applied, content_hash=fingerprint, declared_version=record.declared_version)
            if verdict.decision is Decision.CONFLICT:
                raise ParamError(f"种子 {record.name}：{verdict.reason}（分支内复核拒绝，整体回滚）")
            if verdict.decision is Decision.SKIP:
                return
            self.before_entry(record)
            outcome = await handler(session, args)
            counts = outcome if isinstance(outcome, SeedRowStats) else SeedRowStats()
            await write_ledger(
                session,
                name=record.name,
                db_key=db_key,
                declared_version=record.declared_version,
                content_hash=fingerprint,
                inserted=counts.inserted,
                updated=counts.updated,
                skipped=counts.skipped,
                retired=counts.retired,
            )
            self.after_entry(record)

        return _entry
