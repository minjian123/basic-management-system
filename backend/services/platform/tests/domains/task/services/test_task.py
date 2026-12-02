"""任务调度服务（Kiwi 3309）：校验链、乐观锁、启停、手动触发与冷却、分页。

为什么手动触发要**真跑**：`trigger` 的语义是「落一条执行记录 + 把作业提交进 `sys_job`」，
提交走真实 `JobRunner`（幂等键 `task:{id}:{log_id}`、同事务发件箱）。用替身只能验参数拼装，
验不到「重复触发被冷却挡住」与「提交后作业行可查」。作业 worker 是独立进程，测试内不会执行它。

冷却用**本用例独占的 fakeredis 实例**注入（不与并行用例共享键）；「Redis 不可用则放行」分支
用一个 `set()` 直接抛 `RedisError` 的客户端注入。
"""

# pyright: reportPrivateUsage=false
# 理由：`_db_key` / `_next_run_at` 是服务内部取数与计算入口，本批按开批确认「直接调用覆盖」
# （`_db_key` 当前无外部调用者），不做源码改动。

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast

import fakeredis.aioredis
import pytest
from redis.asyncio import Redis as AsyncRedis
from redis.exceptions import RedisError

from bms_core.core.config import TaskSchedulerSettings
from bms_core.core.exceptions import (
    ConcurrentConflictError,
    ParamError,
    TaskArgsInvalidError,
    TaskCronInvalidError,
    TaskDefinitionDuplicateError,
    TaskHandlerNotRegisteredError,
    TaskNotFoundError,
    TaskTriggerTooFrequentError,
)
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.models.platform.task import (
    TASK_RUN_RUNNING,
    TASK_STATUS_DISABLED,
    TASK_TRIGGER_MANUAL,
)
from bms_core.tasks.signal import TaskChangeSignal
from bms_platform.domains.task.repositories.task import TaskLogRepository, TaskRepository
from bms_platform.domains.task.schemas.task import TaskCreateRequest, TaskUpdateRequest
from bms_platform.domains.task.services.task import TaskService
from bms_platform.jobs import build_runner
from tests_support.cases import PlatformTenantDbCase
from tests_support.task import seed_task

pytestmark = pytest.mark.kiwi_id(3309)

_VALID_HANDLER = "bms_core.tasks.builtin:run_cleanup_export_artifacts"
_ABSENT_ID = 9_000_000_000_000_000_001


class _FailingRedis:
    """冷却客户端替身：`set` 直接抛 `RedisError`（覆盖「缓存不可用则放行」分支）。"""

    async def set(self, *args: object, **kwargs: object) -> None:
        """恒抛 RedisError。"""
        del args, kwargs
        raise RedisError("冷却不可用（用例注入）")


class _ServiceCase(PlatformTenantDbCase):
    """本域服务用例的公共构造。"""

    redis_client: Any

    async def setup_layer(self) -> None:
        """在会话之外备一个独占的 fakeredis 异步客户端（冷却键隔离）。"""
        await super().setup_layer()
        self.redis_client = fakeredis.aioredis.FakeRedis(decode_responses=True)

    async def cleanup_layer(self) -> None:
        """关闭独占客户端后再交还基类栈。"""
        await self.redis_client.aclose()
        await super().cleanup_layer()

    def service(
        self,
        *,
        settings: TaskSchedulerSettings | None = None,
        redis: object | None = None,
    ) -> TaskService:
        """构造任务服务。

        Args:
            settings: 调度参数（None = 全局配置）。
            redis: 冷却客户端（None = 本用例独占的 fakeredis）。

        Returns:
            TaskService: 服务实例。
        """
        return TaskService(
            TaskRepository(self.session),
            TaskLogRepository(self.session),
            DbUnitOfWork(self.session),
            runner=build_runner(),
            signal=TaskChangeSignal(),
            settings=settings,
            redis=cast("AsyncRedis", redis if redis is not None else self.redis_client),
        )

    def create_request(
        self,
        *,
        suffix: str = "t",
        cron: str | None = None,
        args: str | None = None,
        handler: str = _VALID_HANDLER,
        status: str = "enabled",
        name: str | None = None,
    ) -> TaskCreateRequest:
        """新建请求（字段与端点同形）。"""
        return TaskCreateRequest.model_validate(
            {
                "code": self.slug(suffix),
                "name": name if name is not None else f"{self.slug('name')}-{suffix}",
                "handler": handler,
                "cron": cron,
                "args": args,
                "remark": None,
                "status": status,
            }
        )

    async def own_task(self, *, suffix: str = "seed", cron: str | None = None):
        """造一个本用例的任务定义。"""
        return await seed_task(
            self.session,
            code=self.slug(suffix),
            name=f"{self.slug('name')}-{suffix}",
            cron=cron,
        )


class TestCreate(_ServiceCase):
    """新建的校验链与缺省形态。"""

    async def test_create_enabled_with_cron_schedules_next_run(self) -> None:
        """启用且有 cron：算出下次到期时间、`enabled` 与状态同步。"""
        item = await self.service().create(self.create_request(suffix="ok", cron="0 3 * * *"))

        assert item.status == "enabled"
        assert item.next_run_at is not None
        assert item.version == 1

    async def test_create_manual_only_has_no_next_run(self) -> None:
        """仅手动触发（无 cron）：下次到期为空。"""
        item = await self.service().create(self.create_request(suffix="manual"))

        assert item.next_run_at is None

    async def test_create_disabled_stays_unscheduled(self) -> None:
        """初始停用：即使给了 cron 也不排期。"""
        item = await self.service().create(self.create_request(suffix="off", cron="0 3 * * *", status="disabled"))

        assert item.status == TASK_STATUS_DISABLED
        assert item.next_run_at is None

    async def test_create_rejects_invalid_status(self) -> None:
        """状态取值域外即拒。"""
        with pytest.raises(ParamError):
            await self.service().create(self.create_request(suffix="bad", status="paused"))

    async def test_create_rejects_handler_outside_whitelist(self) -> None:
        """执行体不在白名单前缀内即拒（70003）。"""
        with pytest.raises(TaskHandlerNotRegisteredError):
            await self.service().create(self.create_request(suffix="wl", handler="tests_support.task:seed_task"))

    async def test_create_rejects_invalid_args(self) -> None:
        """参数不是合法 JSON 对象 / 数组即拒（70004）。"""
        with pytest.raises(TaskArgsInvalidError):
            await self.service().create(self.create_request(suffix="args", args="{bad"))

    async def test_create_rejects_invalid_cron(self) -> None:
        """cron 非法（段数不足）即拒（70002）。"""
        with pytest.raises(TaskCronInvalidError):
            await self.service().create(self.create_request(suffix="cron", cron="every minute"))

    async def test_create_rejects_duplicate_code_and_name(self) -> None:
        """任务代码与任务名各自唯一。"""
        await self.own_task(suffix="dup")
        service = self.service()

        with pytest.raises(TaskDefinitionDuplicateError):
            await service.create(
                TaskCreateRequest.model_validate(
                    {
                        "code": self.slug("dup"),
                        "name": f"{self.slug('name')}-other",
                        "handler": _VALID_HANDLER,
                        "cron": None,
                        "args": None,
                        "remark": None,
                        "status": "enabled",
                    }
                )
            )
        with pytest.raises(TaskDefinitionDuplicateError):
            await service.create(
                TaskCreateRequest.model_validate(
                    {
                        "code": self.slug("other"),
                        "name": f"{self.slug('name')}-dup",
                        "handler": _VALID_HANDLER,
                        "cron": None,
                        "args": None,
                        "remark": None,
                        "status": "enabled",
                    }
                )
            )


class TestUpdateAndDelete(_ServiceCase):
    """修改与删除。"""

    async def test_update_keeps_unspecified_fields(self) -> None:
        """只改备注：handler / cron / args 保持原值，版本 +1。"""
        task = await self.own_task(suffix="upd", cron="0 3 * * *")
        task_id = int(task.id)

        item = await self.service().update(task_id, TaskUpdateRequest(version=1, remark="改过"))

        assert int(item.id) == task_id
        assert item.remark == "改过"
        assert item.cron == "0 3 * * *"
        assert item.version == 2

    async def test_update_renames_task(self) -> None:
        """带名称更新：任务名被替换（与「只改备注」互补的两条写路径）。"""
        task = await self.own_task(suffix="rename")
        task_id = int(task.id)
        new_name = f"{self.slug('name')}-renamed"

        item = await self.service().update(task_id, TaskUpdateRequest(version=1, name=new_name))

        assert item.name == new_name
        assert item.version == 2

    async def test_update_rejects_missing_and_stale_version(self) -> None:
        """不存在即拒；版本不匹配按并发冲突（10004）。"""
        task = await self.own_task(suffix="stale")
        task_id = int(task.id)
        service = self.service()

        with pytest.raises(TaskNotFoundError):
            await service.update(_ABSENT_ID, TaskUpdateRequest(version=1))
        with pytest.raises(ConcurrentConflictError):
            await service.update(task_id, TaskUpdateRequest(version=99))

    async def test_update_rejects_duplicate_name(self) -> None:
        """把 A 改成 B 的名字即拒（自己改自己的名字不算冲突）。"""
        mine = await self.own_task(suffix="nm1")
        other = await self.own_task(suffix="nm2")
        mine_id = int(mine.id)
        other_name = str(other.name)

        with pytest.raises(TaskDefinitionDuplicateError):
            await self.service().update(mine_id, TaskUpdateRequest(version=1, name=other_name))

    async def test_update_validates_handler_and_cron(self) -> None:
        """改 handler / cron 时同样走白名单与 cron 校验。"""
        task = await self.own_task(suffix="uval")
        task_id = int(task.id)
        service = self.service()

        with pytest.raises(TaskHandlerNotRegisteredError):
            await service.update(task_id, TaskUpdateRequest(version=1, handler="tests_support.task:seed_task"))
        with pytest.raises(TaskCronInvalidError):
            await service.update(task_id, TaskUpdateRequest(version=1, cron="bad cron"))

    async def test_delete_soft_deletes_and_rejects_missing(self) -> None:
        """删除：不存在即拒；成功即软删（执行记录不动）。"""
        task = await self.own_task(suffix="del")
        task_id = int(task.id)
        service = self.service()

        with pytest.raises(TaskNotFoundError):
            await service.delete(_ABSENT_ID + 1)

        await service.delete(task_id)

        assert await TaskRepository(self.session).get(task_id) is None


class TestToggle(_ServiceCase):
    """启停。"""

    async def test_enable_recomputes_next_run(self) -> None:
        """启用：按 cron 重算下次到期、状态与布尔列同步。"""
        task = await self.own_task(suffix="on", cron="0 4 * * *")

        item = await self.service().set_enabled(int(task.id), enabled=True)

        assert item.status == "enabled"
        assert item.next_run_at is not None

    async def test_disable_clears_next_run(self) -> None:
        """停用：清空下次到期，不再产生执行记录。"""
        task = await self.own_task(suffix="off", cron="0 4 * * *")

        item = await self.service().set_enabled(int(task.id), enabled=False)

        assert item.status == TASK_STATUS_DISABLED
        assert item.next_run_at is None

    async def test_enable_without_cron_keeps_empty(self) -> None:
        """仅手动任务启用后仍无下次到期。"""
        task = await self.own_task(suffix="no-cron")

        item = await self.service().set_enabled(int(task.id), enabled=True)

        assert item.next_run_at is None

    async def test_toggle_rejects_missing(self) -> None:
        """启停不存在的任务即拒。"""
        with pytest.raises(TaskNotFoundError):
            await self.service().set_enabled(_ABSENT_ID + 2, enabled=True)


class TestTrigger(_ServiceCase):
    """手动触发（真写执行记录 + 真提交作业 + 冷却）。"""

    async def test_trigger_writes_running_log_and_submits_job(self) -> None:
        """触发成功：执行记录为 manual / running，返回执行标识与记录主键。"""
        task = await self.own_task(suffix="trig")

        result = await self.service().trigger(int(task.id))
        rows, total = await TaskLogRepository(self.session).page_by_task(task_id=int(task.id), page=1, size=10)

        assert len(result.run_id) == 32
        assert int(result.log_id) > 0
        assert total == 1
        assert rows[0].status == TASK_RUN_RUNNING
        assert rows[0].trigger_source == TASK_TRIGGER_MANUAL

    async def test_trigger_rejects_missing_task(self) -> None:
        """触发不存在的任务即拒（冷却不拦不存在的任务）。"""
        with pytest.raises(TaskNotFoundError):
            await self.service().trigger(_ABSENT_ID + 3)

    async def test_trigger_cooldown_blocks_second_call(self) -> None:
        """冷却窗口内重复触发即拒（70006）。"""
        task = await self.own_task(suffix="cool")
        task_id = int(task.id)
        settings = TaskSchedulerSettings(trigger_cooldown_seconds=60)
        service = self.service(settings=settings)

        await service.trigger(task_id)
        with pytest.raises(TaskTriggerTooFrequentError):
            await service.trigger(task_id)

    async def test_trigger_skips_cooldown_when_disabled(self) -> None:
        """冷却秒数为 0 时连续触发都放行。"""
        task = await self.own_task(suffix="nocool")
        task_id = int(task.id)
        service = self.service(settings=TaskSchedulerSettings(trigger_cooldown_seconds=0))

        first = await service.trigger(task_id)
        second = await service.trigger(task_id)

        assert int(first.log_id) != int(second.log_id)

    async def test_trigger_passes_when_redis_unavailable(self) -> None:
        """缓存不可用时跳过冷却（应急执行不被缓存故障拒掉）。"""
        task = await self.own_task(suffix="redisfail")
        task_id = int(task.id)
        service = self.service(
            settings=TaskSchedulerSettings(trigger_cooldown_seconds=60),
            redis=_FailingRedis(),
        )

        first = await service.trigger(task_id)
        second = await service.trigger(task_id)

        assert int(first.log_id) != int(second.log_id)


class TestReadSide(_ServiceCase):
    """分页读面与私有助手。"""

    async def test_page_filters_by_name_and_status(self) -> None:
        """任务分页：名称关键字 + 状态筛选，总数与行数一致。"""
        await self.own_task(suffix="list")
        await seed_task(
            self.session,
            code=self.slug("list-off"),
            name=f"{self.slug('name')}-list-off",
            status=TASK_STATUS_DISABLED,
        )

        page = await self.service().page(page=1, size=50, name=f"{self.slug('name')}-list", status=None)
        disabled = await self.service().page(
            page=1, size=50, name=f"{self.slug('name')}-list", status=TASK_STATUS_DISABLED
        )

        assert page.total == 2
        assert disabled.total == 1
        assert disabled.list[0].status == TASK_STATUS_DISABLED

    async def test_logs_page_rejects_missing_task(self) -> None:
        """执行记录分页：任务不存在即拒。"""
        with pytest.raises(TaskNotFoundError):
            await self.service().logs_page(_ABSENT_ID + 4, page=1, size=10)

    async def test_logs_page_returns_own_rows(self) -> None:
        """执行记录分页：只回本任务的记录。"""
        task = await self.own_task(suffix="logpage")
        await self.service().trigger(int(task.id))

        page = await self.service().logs_page(int(task.id), page=1, size=10)

        assert page.total == 1
        assert page.list[0].trigger_source == TASK_TRIGGER_MANUAL

    async def test_db_key_reads_current_tenant_context(self) -> None:
        """当前租户库键（作业负载用）：无请求上下文时回落演示租户。"""
        assert self.service()._db_key() == "tenant_demo"

    async def test_next_run_at_returns_none_without_cron(self) -> None:
        """无 cron 时不算下次到期。"""
        assert self.service()._next_run_at(None, datetime.now(UTC).replace(tzinfo=None)) is None
