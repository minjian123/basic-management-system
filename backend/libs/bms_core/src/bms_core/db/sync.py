"""达梦同步门面：无异步方言的库（`dm` / `dmxa`）以阻塞驱动 + 线程池接入异步应用。

- **方言判定**：`SYNC_ONLY_DIALECTS` 与 `is_sync_only_url` 是「哪些方言只能走同步路径」的
  唯一来源（`app/db/engine.py` 复用该常量，避免两处漂移）。达梦 `dm`（原生）与 `dmxa`
  （自定义 XA 方言，见 `dialects/dm_xa.py`）均属同步方言。
- **`SyncSession`**：阻塞 `sqlalchemy.orm.Session` 的异步门面——除纯内存调用（`add` /
  `delete` / `get_bind` 不产生 IO）外，全部经 `asyncio.to_thread` 执行，协程语义与
  `AsyncSession` 对齐，使达梦在异步应用内可跑（会话入口 `session_scope` 按方言分流）。
- **`sync_session_scope`**：由同步引擎开会话 → 让出 `SyncSession` → 关闭。
- **`create_sync_engine`**：按连接串建同步引擎的唯一出口（换同步驱动 + 达梦客户端自检），
  运行期 `EngineFactory.create_sync` 与测试初始化通道共用。
- **退役条件**：达梦官方若提供异步方言驱动，本模块整体退役（改走 `AsyncSession` 路径）。
- **模式名大小写**：达梦连接串以 `database` 段承载模式名（大写存储），运行期 `EngineFactory`
  另将达梦 URL 模式段统一大写（见 `db/engine.py::_normalize_dialect_url`）。
- 会话类型口径与登记见《后端基类清单》「数据访问与多租户基座」节。
"""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any

from sqlalchemy import Connection, Engine, Result, create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, SessionTransaction
from sqlalchemy.sql.base import Executable

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableSet
from bms_core.core.objects import BaseFrameworkObject

SYNC_ONLY_DIALECTS: ConcurrentStableSet[str] = ConcurrentStableSet({"dm", "dmxa"})
"""无异步方言、仅同步驱动的方言（达梦 `dm` / `dmxa`）。"""

DM_CLIENT_CODE_KEY = "local_code"
"""达梦客户端编码的连接参数名（`dmPython.connect(local_code=…)`）。"""

DM_CLIENT_UTF8 = 1
"""达梦客户端 UTF-8 编码取值（`local_code=1`；缺省按系统本地编码，Windows 为 GBK）。"""

ASYNC_TO_SYNC_DRIVERS: ConcurrentStableDict[str, str] = ConcurrentStableDict(
    {
        "aiomysql": "pymysql",
        "aiosqlite": "pysqlite",
        "asyncpg": "psycopg",
    }
)
"""异步驱动名 → 同后端同步驱动名（`create_sync` 建同步引擎时按此换驱动）。

**为什么必须换**：`create_engine("mysql+aiomysql://…")` 能建出引擎对象，但其方言仍是异步方言，
一建连就 `await_only()` → `MissingGreenlet`（07C `11_02` 种子冲突预检在部署镜像上暴露）。
不能靠「建引擎不建连」蒙混——同步路径必须拿到真同步驱动。
"""


def is_sync_only_url(url: str) -> bool:
    """按连接串判定是否仅同步方言。

    Args:
        url: 数据库连接串。

    Returns:
        bool: 仅同步方言 True（`dm` / `dmxa`）。
    """
    return make_url(url).get_backend_name() in SYNC_ONLY_DIALECTS


def to_sync_driver_url(url: str) -> str:
    """把异步驱动连接串换成同后端的同步驱动连接串（同步引擎专用）。

    Args:
        url: 数据库连接串（可能带异步驱动，如 `mysql+aiomysql`）。

    Returns:
        str: 换好同步驱动的连接串；非异步驱动 / 无驱动名时原样返回。
    """
    parsed = make_url(url)
    backend, separator, driver = parsed.drivername.partition("+")
    sync_driver = ASYNC_TO_SYNC_DRIVERS.get(driver) if separator else None
    if sync_driver is None:
        return url
    return parsed.set(drivername=f"{backend}+{sync_driver}").render_as_string(hide_password=False)


def twophase_url(url: str) -> str:
    """把连接串归一为**支持两阶段**的方言串（达梦 → `dmxa+dmPython`；其余原样返回）。

    达梦原生方言不接 `DBMS_XA`，两阶段必须走自定义 XA 方言；运行期取键（`db/engine.py`）与
    真库两阶段用例（`tests/integration`）共用本函数，避免两处各写一份归一规则。

    Args:
        url: 数据库连接串。

    Returns:
        str: 归一后的连接串（非达梦原样返回）。
    """
    parsed = make_url(url)
    if parsed.get_backend_name() == "dm":
        return parsed.set(drivername="dmxa+dmPython").render_as_string(hide_password=False)
    return url


def dm_connect_args(url: str) -> ConcurrentStableDict[str, int]:
    """达梦客户端连接参数（**强制 UTF-8**）：仅达梦方言返回参数，其余空表。

    为什么必须显式给：`dmPython` 缺省按**系统本地编码**编解码字符串参数——Windows 是 GBK，
    写入非 GBK 字符（如 `↔`、emoji）时直接 `UnicodeEncodeError: 'gbk' codec`；连接参数
    `local_code=1` 把客户端编码固定为 UTF-8（Linux 默认即 UTF-8，显式传无副作用）。
    缺省的 GBK 不是「本机特有」：Windows 上的部署同样会坏在非 GBK 字符上，故统一在平台侧给。

    Args:
        url: 数据库连接串。

    Returns:
        ConcurrentStableDict[str, int]: `connect_args` 片段（非达梦为空表）。
    """
    if make_url(url).get_backend_name() not in SYNC_ONLY_DIALECTS:
        return ConcurrentStableDict[str, int]()
    return ConcurrentStableDict[str, int]({DM_CLIENT_CODE_KEY: DM_CLIENT_UTF8})


def create_sync_engine(url: str, **kwargs: Any) -> Engine:
    """按连接串建同步引擎（**按连接串建同步引擎的唯一出口**：先换同后端同步驱动）。

    用途：测试初始化通道与测试专用模型建表（`bms_core.testing.shared_db` /
    `tests_support.widget_model` / 真库两阶段用例），让「连接串 → 同步引擎」只在一处定义。
    运行期取引擎仍走 `EngineFactory.create_sync`（它还带副本路由与客户端自检）。

    达梦的连接参数（客户端 UTF-8）在这里与调用方传入的 `connect_args` 合并，避免调用方各自记得。

    Args:
        url: 数据库连接串（可为异步驱动串，如 `mysql+aiomysql`）。
        **kwargs: 传给 `sqlalchemy.create_engine` 的关键字参数。

    Returns:
        Engine: 同步引擎（**不建连**；调用方负责 `dispose`）。
    """
    connect_args = ConcurrentStableDict[str, Any](kwargs.pop("connect_args", None) or {})
    connect_args.update(dm_connect_args(url))
    if connect_args:
        kwargs["connect_args"] = connect_args
    return create_engine(to_sync_driver_url(url), **kwargs)


class _SyncTransaction(BaseFrameworkObject):
    """同步会话的事务边界（`DbUnitOfWork.begin()` 的异步上下文管理器形态）。"""

    def __init__(self, session: Session) -> None:
        """初始化。

        Args:
            session: 阻塞会话。
        """
        self._session = session

    async def __aenter__(self) -> object:
        """开启事务。

        Returns:
            object: 事务边界对象自身。
        """
        await asyncio.to_thread(self._session.begin)
        return self

    async def __aexit__(self, exc_type: object, exc: object, traceback: object) -> None:
        """提交（正常退出）或回滚（异常退出）并结束事务。"""
        if exc_type is None:
            await asyncio.to_thread(self._session.commit)
        else:
            await asyncio.to_thread(self._session.rollback)


class _SyncSavepoint(BaseFrameworkObject):
    """同步会话的 SAVEPOINT 上下文（`SyncSession.begin_nested()` 的异步门面）。"""

    def __init__(self, nested: SessionTransaction) -> None:
        """初始化。

        Args:
            nested: 阻塞会话的保存点事务对象。
        """
        self._nested = nested

    async def __aenter__(self) -> object:
        """开启保存点。

        Returns:
            object: 保存点上下文自身。
        """
        await asyncio.to_thread(self._nested.__enter__)
        return self

    async def __aexit__(self, exc_type: object, exc: object, traceback: object) -> bool | None:
        """退出保存点（正常释放、异常回滚到保存点）。"""
        return await asyncio.to_thread(self._nested.__exit__, exc_type, exc, traceback)


class SyncSession(BaseFrameworkObject):
    """阻塞会话的异步门面（达梦等无异步方言）：阻塞调用统一在线程池执行。"""

    def __init__(self, engine: Engine, *, bind: Connection | None = None) -> None:
        """初始化（建阻塞会话，不建连）。

        Args:
            engine: 同步引擎。
            bind: 指定连接（同连接承载外层两阶段事务，如 XA 分支执行；None = 会话自取引擎连接）。
        """
        if bind is None:
            self._session = Session(engine, expire_on_commit=False)
            return
        # 绑定既有连接（XA 分支执行）：外层已持有两阶段事务，服务层自开事务须收敛为 SAVEPOINT，
        # 否则 `Session.begin()` 抛「A transaction is already begun on this Session」，
        # 且提交会连带结束外层分支使其无法 `prepare`。
        self._session = Session(bind=bind, expire_on_commit=False, join_transaction_mode="create_savepoint")

    @property
    def raw(self) -> Session:
        """底层阻塞会话（门面未覆盖的能力经此逃生；调用方自行保证线程安全）。

        Returns:
            Session: 阻塞会话。
        """
        return self._session

    async def execute(self, statement: Executable, *args: Any, **kwargs: Any) -> Result[Any]:
        """执行语句（线程池）。

        Args:
            statement: SQLAlchemy 语句。
            *args: 位置参数。
            **kwargs: 关键字参数。

        Returns:
            Result[Any]: 执行结果。
        """
        return await asyncio.to_thread(self._session.execute, statement, *args, **kwargs)

    def add(self, instance: object) -> None:
        """加入待写对象（纯内存操作，不产生 IO）。"""
        self._session.add(instance)

    def expire_all(self) -> None:
        """让会话内已加载对象过期（纯内存操作，不产生 IO）。

        用途：Core 原子语句（`INSERT ... WHERE NOT EXISTS` / `UPDATE ...`）绕过 ORM 身份映射，
        已加载的行会停在旧值；调用本方法后，后续访问属性会按库内真值重新装载，
        与 `AsyncSession.expire_all` 同义（会话公共契约 `DbSession` 的两处实现须同步）。
        """
        self._session.expire_all()

    async def delete(self, instance: object) -> None:
        """标记删除（线程池）。"""
        await asyncio.to_thread(self._session.delete, instance)

    async def refresh(self, instance: object, **kwargs: Any) -> None:
        """刷新对象（线程池）。"""
        await asyncio.to_thread(self._session.refresh, instance, **kwargs)

    async def get(self, entity: Any, ident: Any, **kwargs: Any) -> Any:
        """按主键取对象（线程池）。"""
        return await asyncio.to_thread(self._session.get, entity, ident, **kwargs)

    async def flush(self) -> None:
        """刷写待写变更（线程池）。"""
        await asyncio.to_thread(self._session.flush)

    async def commit(self) -> None:
        """提交事务（线程池）。"""
        await asyncio.to_thread(self._session.commit)

    async def rollback(self) -> None:
        """回滚事务（线程池）。"""
        await asyncio.to_thread(self._session.rollback)

    async def close(self) -> None:
        """关闭会话（线程池）。"""
        await asyncio.to_thread(self._session.close)

    def get_bind(self) -> Any:
        """取会话绑定（引擎 / 连接）。"""
        return self._session.get_bind()

    def begin(self) -> AbstractAsyncContextManager[object]:
        """开启事务边界（返回异步上下文管理器，与 `AsyncSession.begin()` 同形）。

        Returns:
            AbstractAsyncContextManager[object]: 事务边界。
        """
        return _SyncTransaction(self._session)

    def begin_nested(self) -> AbstractAsyncContextManager[object]:
        """开启保存点边界（返回异步上下文管理器，与 `AsyncSession.begin_nested()` 同形）。

        Returns:
            AbstractAsyncContextManager[object]: 保存点边界。
        """
        return _SyncSavepoint(self._session.begin_nested())

    async def __aenter__(self) -> SyncSession:
        """进入会话上下文。

        Returns:
            SyncSession: 会话门面自身。
        """
        return self

    async def __aexit__(self, exc_type: object, exc: object, traceback: object) -> None:
        """退出会话上下文（关闭会话）。"""
        await self.close()


type DbSession = AsyncSession | SyncSession
# 会话公共契约：异步会话（各异步方言）或同步门面（达梦等同步方言）；两项须共同覆盖服务 /
# 仓储 / 租户源实际使用的方法集（execute / add / expire_all / delete / refresh / get / flush /
# commit / rollback / close / get_bind / begin / begin_nested）；新增会话方法须在契约与两处
# 实现同步（登记见《后端基类清单》）。


@asynccontextmanager
async def sync_session_scope(engine: Engine) -> AsyncGenerator[SyncSession]:
    """同步会话作用域：开会话 → 让出门面 → 关闭（异常原样上抛）。

    Args:
        engine: 同步引擎。

    Yields:
        SyncSession: 阻塞会话的异步门面。
    """
    session = SyncSession(engine)
    try:
        yield session
    finally:
        await session.close()
