"""网络回调订阅管理服务测试（阶段十 04_01；共享 Kiwi 用例 3632）。

覆盖：密钥加密落库 / 一次性明文、事件去重保序与可订阅校验、URL 放行开关、更新四项与重新启用清零
失败计数、软删与子资源不存在、重置密钥与并发冲突映射 `82105`、推送记录筛选与手动重试状态机 /
并发冲突映射 `82107`、事件解析与精确匹配纯函数（含异常列容错）。
"""

from __future__ import annotations

import base64
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import (
    ConcurrentConflictError,
    ConfigError,
    WebhookEventNotSubscribableError,
    WebhookLogNotFoundError,
    WebhookLogNotRetryableError,
    WebhookSecretResetConflictError,
    WebhookSubscriptionDisabledError,
    WebhookSubscriptionNotFoundError,
    WebhookUrlInvalidError,
)
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.events.platform_events import register_platform_event_contracts
from bms_core.schemas.pagination import BasePageQuery
from bms_core.security.aesgcm import AesGcmSecretCipher
from bms_open.domains.open.models.webhook import SysWebhook, SysWebhookLog
from bms_open.domains.open.repositories.webhook import (
    SysWebhookLogRepository,
    SysWebhookRepository,
    event_in_events,
    parse_events,
    serialize_events,
)
from bms_open.domains.open.services.webhook_service import (
    WebhookService,
    normalize_subscription_events,
    validate_callback_url,
)
from tests_support.service_cases import OpenDbCase

pytestmark = pytest.mark.kiwi_id(3632)

_KEY = base64.urlsafe_b64encode(bytes(range(1, 33))).decode("ascii").rstrip("=")


def _utc_now() -> datetime:
    """当前 UTC naive 时间。"""
    return datetime.now(UTC).replace(tzinfo=None)


def _cipher(*, empty: bool = False) -> AesGcmSecretCipher:
    """构造测试加密实现（默认单密钥 k1；empty 时空密钥集 fail-closed）。"""
    keys: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    if not empty:
        keys.set("k1", _KEY)
    return AesGcmSecretCipher(keys=keys)


def _events(*names: str) -> ConcurrentStableList[str]:
    """构造事件集合。"""
    return ConcurrentStableList(names)


class _Case(OpenDbCase):
    """本文件共用：服务构造与造数助手。"""

    async def setup_layer(self) -> None:
        """登记平台事件契约（可订阅校验与匹配依赖默认注册表）。"""
        await super().setup_layer()
        register_platform_event_contracts()

    def assert_webhook_error(self, error: BaseException, *, code: int, status: int) -> None:
        """断言网络回调异常业务码与 HTTP 状态（`BizError.http_status`）。"""
        self.assert_error(error, code=code)
        assert getattr(error, "http_status", None) == status

    def service(self, *, allow_private_hosts: bool = False, cipher: AesGcmSecretCipher | None = None) -> WebhookService:
        """构造被测服务。"""
        return WebhookService(
            session=self.session,
            uow=DbUnitOfWork(self.session),
            secret_cipher=cipher or _cipher(),
            allow_private_hosts=allow_private_hosts,
        )

    async def _create(self, *, suffix: str = "hook", url: str | None = None) -> Any:
        """用默认公开地址创建一条订阅。"""
        return await self.service().create(
            name=self.slug(suffix),
            url=url or f"https://{self.slug(suffix)}.example.test/hook",
            events=_events("wf.task.completed"),
        )

    async def _set_row(self, webhook_id: int, **values: object) -> None:
        """直接改库内订阅行字段并提交（测试驱动状态组合）。"""
        row = await self.session.get(SysWebhook, webhook_id)
        assert row is not None
        for key, value in values.items():
            setattr(row, key, value)
        await self.session.commit()

    async def _add_log(self, webhook_id: int, **overrides: object) -> SysWebhookLog:
        """直接落一条推送记录并提交。"""
        now = _utc_now()
        values: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {
                "webhook_id": webhook_id,
                "event_id": self.slug("ev"),
                "event": "wf.task.completed",
                "payload": '{"id":"evt-1"}',
                "url": "https://cb.example.test/hook",
                "status": "failed",
                "retry_count": 2,
                "next_retry_at": now - timedelta(seconds=5),
                "error_msg": "timeout",
                "occurred_at": now,
            }
        )
        for key, value in overrides.items():
            values.set(key, value)
        row = SysWebhookLog(**values)
        self.session.add(row)
        await self.session.commit()
        return row


class TestCreate(_Case):
    """创建订阅：密钥加密存储、事件规范化、URL 校验与错误分支。"""

    async def test_create_encrypts_secret_and_dedups_events(self) -> None:
        """创建成功：密文入库、明文一次性返回、事件去重保序、默认启用且失败计数 0。"""
        service = self.service()
        row, secret = await service.create(
            name=self.slug("创建"),
            url="  https://callback.example.test/hook  ",
            events=_events("wf.task.completed", "sys.user.updated", "wf.task.completed"),
        )

        assert secret.startswith("whsec_")
        assert row.url == "https://callback.example.test/hook"
        assert row.status == "enabled"
        assert row.fail_count == 0
        assert row.secret != secret
        assert row.secret.startswith("enc:v1:k1:")
        assert _cipher().decrypt(row.secret) == secret
        assert parse_events(row.events) == _events("wf.task.completed", "sys.user.updated")

    async def test_create_rejects_unsubscribable_and_unknown_events(self) -> None:
        """不可订阅 / 未登记事件统一 82104，data 为违规事件清单（保序去重）。"""
        service = self.service()

        with pytest.raises(WebhookEventNotSubscribableError) as exc:
            await service.create(
                name=self.slug("bad-events"),
                url="https://callback.example.test/hook",
                events=_events("wf.task.completed", "open.call.logged", "unknown.event", "open.call.logged"),
            )

        self.assert_webhook_error(exc.value, code=82104, status=400)
        assert exc.value.data == {"events": ["事件不可订阅：open.call.logged", "未登记事件类型：unknown.event"]}

    async def test_create_url_policy_and_private_switch(self) -> None:
        """默认拒绝内网 / 回环回调地址；放行开关打开时允许。"""
        with pytest.raises(WebhookUrlInvalidError) as exc:
            await self.service().create(
                name=self.slug("private"),
                url="http://127.0.0.1:8080/hook",
                events=_events("wf.task.completed"),
            )
        self.assert_webhook_error(exc.value, code=82103, status=400)

        row, _secret = await self.service(allow_private_hosts=True).create(
            name=self.slug("private-ok"),
            url="http://127.0.0.1:8080/hook",
            events=_events("wf.task.completed"),
        )

        assert row.url == "http://127.0.0.1:8080/hook"

    def test_validate_url_and_event_normalization_helpers(self) -> None:
        """URL 非法分支与事件去重保序辅助函数。"""
        with pytest.raises(WebhookUrlInvalidError) as exc:
            validate_callback_url("ftp://example.com/hook", allow_private_hosts=False)
        self.assert_webhook_error(exc.value, code=82103, status=400)
        assert validate_callback_url("https://example.com/x", allow_private_hosts=False) == "https://example.com/x"

        normalized = normalize_subscription_events(_events("sys.user.updated", "sys.user.updated", "wf.task.created"))

        assert list(normalized) == ["sys.user.updated", "wf.task.created"]

    async def test_create_propagates_cipher_config_error(self) -> None:
        """加密实现未配置 / 空密钥集 → ConfigError（40001）。"""
        with pytest.raises(ConfigError) as exc:
            await self.service(cipher=_cipher(empty=True)).create(
                name=self.slug("no-key"),
                url="https://callback.example.test/hook",
                events=_events("wf.task.completed"),
            )
        self.assert_error(exc.value, code=40001)


class TestUpdateDeleteAndReset(_Case):
    """更新 / 软删 / 重置密钥状态与错误分支。"""

    async def test_update_requires_four_fields_effects_and_reenable_resets_fail_count(self) -> None:
        """更新全量替换四项；停用 → 启用清零 fail_count；其余路径不改 fail_count。"""
        service = self.service()
        row, _secret = await self._create()
        webhook_id = row.id
        new_url = f"https://{self.slug('updated')}.example.test/hook"

        disabled = await service.update(
            webhook_id,
            name=self.slug("renamed"),
            url=new_url,
            events=_events("sys.user.updated"),
            status="disabled",
        )
        assert (disabled.status, disabled.fail_count, disabled.url) == ("disabled", 0, new_url)
        assert parse_events(disabled.events) == _events("sys.user.updated")

        await self._set_row(webhook_id, fail_count=4)
        still_disabled = await service.update(
            webhook_id,
            name=self.slug("still-disabled"),
            url=new_url,
            events=_events("sys.user.updated"),
            status="disabled",
        )
        assert (still_disabled.status, still_disabled.fail_count) == ("disabled", 4)

        enabled = await service.update(
            webhook_id,
            name=self.slug("reenabled"),
            url=new_url,
            events=_events("sys.user.updated"),
            status="enabled",
        )
        assert (enabled.status, enabled.fail_count) == ("enabled", 0)

        await self._set_row(webhook_id, fail_count=2)
        disabled_again = await service.update(
            webhook_id,
            name=self.slug("off-again"),
            url=new_url,
            events=_events("sys.user.updated"),
            status="disabled",
        )
        assert disabled_again.fail_count == 2

    async def test_update_errors(self) -> None:
        """更新不存在 / 非法 URL / 不可订阅事件分别映射 82101 / 82103 / 82104。"""
        service = self.service()
        with pytest.raises(WebhookSubscriptionNotFoundError) as missing:
            await service.update(
                999_999_999,
                name=self.slug("ghost"),
                url="https://callback.example.test/hook",
                events=_events("wf.task.completed"),
                status="enabled",
            )
        self.assert_webhook_error(missing.value, code=82101, status=404)

        row, _secret = await self._create()
        webhook_id = row.id
        with pytest.raises(WebhookUrlInvalidError) as bad_url:
            await service.update(
                webhook_id,
                name=self.slug("n"),
                url="file:///etc/passwd",
                events=_events("wf.task.completed"),
                status="enabled",
            )
        self.assert_webhook_error(bad_url.value, code=82103, status=400)
        with pytest.raises(WebhookEventNotSubscribableError) as bad_events:
            await service.update(
                webhook_id,
                name=self.slug("n"),
                url="https://callback.example.test/hook",
                events=_events("sys.dept.changed"),
                status="enabled",
            )
        self.assert_webhook_error(bad_events.value, code=82104, status=400)

    async def test_delete_soft_and_children_not_found(self) -> None:
        """软删后更新 / 删除 / 重置 / 日志 / 重试统一 82101；日志行本身仍留库。"""
        service = self.service()
        row, _secret = await self._create()
        webhook_id = row.id
        log = await self._add_log(webhook_id)
        log_id = log.id

        deleted_id = await service.delete(webhook_id)

        assert deleted_id == webhook_id
        with pytest.raises(WebhookSubscriptionNotFoundError):
            await service.delete(webhook_id)
        with pytest.raises(WebhookSubscriptionNotFoundError):
            await service.update(
                webhook_id,
                name=self.slug("n"),
                url="https://callback.example.test/hook",
                events=_events("wf.task.completed"),
                status="enabled",
            )
        with pytest.raises(WebhookSubscriptionNotFoundError):
            await service.reset_secret(webhook_id)
        with pytest.raises(WebhookSubscriptionNotFoundError):
            await service.list_logs(webhook_id, BasePageQuery())
        await self.session.rollback()
        with pytest.raises(WebhookSubscriptionNotFoundError):
            await service.retry_log(webhook_id, log_id)

    async def test_reset_secret_replaces_ciphertext_and_maps_conflict(self) -> None:
        """重置生成新明文与新密文；旧密文被覆盖；乐观锁冲突映射 82105。"""
        service = self.service()
        row, first_secret = await self._create()
        webhook_id = row.id

        reset_id, second_secret = await service.reset_secret(webhook_id)

        assert reset_id == webhook_id
        assert second_secret.startswith("whsec_")
        assert second_secret != first_secret
        self.session.expire_all()
        updated = await self.session.get(SysWebhook, webhook_id)
        assert updated is not None
        assert _cipher().decrypt(updated.secret) == second_secret
        assert _cipher().decrypt(updated.secret) != first_secret
        await self.session.rollback()

        with pytest.raises(WebhookSubscriptionNotFoundError):
            await service.reset_secret(999_999_999)

        async def _conflict(self: SysWebhookRepository, item_id: int, **values: object) -> SysWebhook | None:
            del self, item_id, values
            raise ConcurrentConflictError("版本冲突")

        self.monkeypatch.setattr(SysWebhookRepository, "update", _conflict)
        with pytest.raises(WebhookSecretResetConflictError) as exc:
            await service.reset_secret(webhook_id)
        self.assert_webhook_error(exc.value, code=82105, status=409)


class TestListAndLogs(_Case):
    """列表事件筛选与推送记录查询。"""

    async def test_list_filters_default_and_explicit_sort(self) -> None:
        """列表状态 / 事件筛选、默认排序与显式白名单排序（共享库叠加数据，逐页收齐本用例行）。"""
        service = self.service()
        first, _s1 = await self._create(suffix="one")
        second, _s2 = await self._create(suffix="two")
        third, _s3 = await self._create(suffix="three")
        first_id, second_id, third_id = first.id, second.id, third.id
        our_ids = {first_id, second_id, third_id}

        def _ours(row_id: int) -> bool:
            """是否本用例创建的订阅主键。"""
            return row_id in our_ids

        first_name, second_name, third_name = first.name, second.name, third.name
        await self._set_row(second_id, status="disabled")
        await self._set_row(third_id, events='["sys.user.updated"]')

        async def _scan(predicate: Any, **kwargs: Any) -> tuple[ConcurrentStableList[str], int]:
            """逐页扫描并返回命中 predicate 的订阅名列表与总条数（共享库数据量大时不漏本用例行）。"""
            order_by = kwargs.pop("order_by", None)
            order = kwargs.pop("order", None)
            names: ConcurrentStableList[str] = ConcurrentStableList()
            page = 1
            total = 0
            while True:
                rows, total = await service.list(
                    BasePageQuery(page=page, size=200, order_by=order_by, order=order), **kwargs
                )
                matched = [row.name for row in rows if predicate(row.id)]
                names.extend(matched)
                if page * 200 >= total or not rows:
                    return names, total
                page += 1

        default_names, _default_total = await _scan(_ours)
        assert len(default_names) == 3

        enabled_names, enabled_total = await _scan(_ours, status="enabled")
        assert enabled_total >= 2
        assert set(enabled_names) == {first_name, third_name}
        assert second_name not in enabled_names

        event_names, event_total = await _scan(_ours, event="sys.user.updated")
        assert event_total >= 1
        assert event_names == [third_name]
        none_names, _none_total = await _scan(_ours, event="wf.process.deployed")
        assert third_name not in none_names

        ordered_names, _ = await _scan(
            _ours,
            order_by="name",
            order=ConcurrentStableList(["asc"]),
        )
        assert ordered_names == sorted([first_name, second_name, third_name])

        fallback_names, _ = await _scan(_ours, order_by="not_a_column")
        assert set(fallback_names) == {first_name, second_name, third_name}

    async def test_parse_events_tolerates_dirty_values(self) -> None:
        """事件解析容错：空 / 非法 JSON / 非数组 / 非字符串元素；精确匹配与序列化。"""
        assert list(parse_events(None)) == []
        assert list(parse_events("")) == []
        assert list(parse_events("{not-json")) == []
        assert list(parse_events('{"a":1}')) == []
        assert list(parse_events('["wf.task.completed", 123, "sys.user.updated"]')) == [
            "wf.task.completed",
            "sys.user.updated",
        ]
        assert event_in_events('["wf.task.completed"]', "wf.task.completed") is True
        assert event_in_events('["wf.task.completed"]', "wf.task.complete") is False
        assert serialize_events(_events("公告.published")) == '["公告.published"]'

    async def test_list_enabled_repository_filters_status_and_soft_delete(self) -> None:
        """仓储 `list_enabled` 只返回未软删启用订阅。"""
        repo = SysWebhookRepository(self.session)
        enabled, _s1 = await self._create(suffix="enabled")
        disabled, _s2 = await self._create(suffix="disabled")
        removed, _s3 = await self._create(suffix="removed")
        enabled_id, disabled_id, removed_id = enabled.id, disabled.id, removed.id
        await self._set_row(disabled_id, status="disabled")
        await self.service().delete(removed_id)

        rows = await repo.list_enabled()
        ids = {row.id for row in rows}

        assert enabled_id in ids
        assert disabled_id not in ids
        assert removed_id not in ids

    async def test_list_logs_and_filters(self) -> None:
        """推送记录按订阅 / 状态 / 事件筛选并分页；父订阅不存在 82101。"""
        service = self.service()
        row, _secret = await self._create()
        webhook_id = row.id
        now = _utc_now()
        old = await self._add_log(
            webhook_id,
            event_id=self.slug("old"),
            event="sys.user.updated",
            status="success",
            retry_count=0,
            next_retry_at=None,
            error_msg=None,
            occurred_at=now - timedelta(minutes=5),
        )
        old_id = old.id
        fresh = await self._add_log(
            webhook_id,
            event_id=self.slug("fresh"),
            status="failed",
            occurred_at=now,
        )
        fresh_id = fresh.id

        rows, total = await service.list_logs(webhook_id, BasePageQuery())
        assert total == 2
        assert [item.id for item in rows] == [fresh_id, old_id]

        failed_rows, failed_total = await service.list_logs(webhook_id, BasePageQuery(), status="failed")
        assert (failed_total, [item.id for item in failed_rows]) == (1, [fresh_id])

        event_rows, event_total = await service.list_logs(webhook_id, BasePageQuery(), event="sys.user.updated")
        assert (event_total, [item.id for item in event_rows]) == (1, [old_id])

        empty_rows, empty_total = await service.list_logs(webhook_id, BasePageQuery(), event="wf.task.created")
        assert (empty_total, list(empty_rows)) == (0, [])

        ordered, ordered_total = await service.list_logs(
            webhook_id, BasePageQuery(order_by="occurred_at", order=ConcurrentStableList(["asc"]))
        )
        assert (ordered_total, [item.id for item in ordered]) == (2, [old_id, fresh_id])
        fallback, fallback_total = await service.list_logs(webhook_id, BasePageQuery(order_by="not_a_column"))
        assert fallback_total == 2
        assert {item.id for item in fallback} == {old_id, fresh_id}

        with pytest.raises(WebhookSubscriptionNotFoundError) as exc:
            await service.list_logs(999_999_999, BasePageQuery())
        self.assert_webhook_error(exc.value, code=82101, status=404)

    async def test_retry_log_state_machine_and_conflict(self) -> None:
        """重试仅 failed 且订阅启用；状态重置四字段；重复 / 错误状态 / 跨订阅 / 冲突分支。"""
        service = self.service()
        row, _secret = await self._create()
        webhook_id = row.id
        failed = await self._add_log(webhook_id, event_id=self.slug("failed"), status="failed")
        pending = await self._add_log(webhook_id, event_id=self.slug("pending"), status="pending")
        success = await self._add_log(webhook_id, event_id=self.slug("success"), status="success")
        other, _s2 = await self._create(suffix="other")
        failed_id, pending_id, success_id, other_id = failed.id, pending.id, success.id, other.id

        before = _utc_now()
        retried = await service.retry_log(webhook_id, failed_id)
        after = _utc_now()

        assert retried.status == "pending"
        assert retried.retry_count == 0
        assert retried.error_msg is None
        assert retried.next_retry_at is not None
        assert before <= retried.next_retry_at <= after

        with pytest.raises(WebhookLogNotRetryableError) as again:
            await service.retry_log(webhook_id, failed_id)
        self.assert_webhook_error(again.value, code=82107, status=409)
        with pytest.raises(WebhookLogNotRetryableError):
            await service.retry_log(webhook_id, pending_id)
        with pytest.raises(WebhookLogNotRetryableError):
            await service.retry_log(webhook_id, success_id)
        with pytest.raises(WebhookLogNotFoundError) as not_found:
            await service.retry_log(webhook_id, 999_999_999)
        self.assert_webhook_error(not_found.value, code=82106, status=404)
        with pytest.raises(WebhookLogNotFoundError):
            await service.retry_log(other_id, failed_id)

        await self._set_row(webhook_id, status="disabled")
        disabled_failed = await self._add_log(webhook_id, event_id=self.slug("disabled-failed"), status="failed")
        disabled_failed_id = disabled_failed.id
        with pytest.raises(WebhookSubscriptionDisabledError) as disabled:
            await service.retry_log(webhook_id, disabled_failed_id)
        self.assert_webhook_error(disabled.value, code=82102, status=409)

        await self._set_row(webhook_id, status="enabled")

        async def _conflict(self: SysWebhookLogRepository, item_id: int, **values: object) -> SysWebhookLog | None:
            del self, item_id, values
            raise ConcurrentConflictError("状态已变化")

        self.monkeypatch.setattr(SysWebhookLogRepository, "update", _conflict)
        with pytest.raises(WebhookLogNotRetryableError) as conflict:
            await service.retry_log(webhook_id, disabled_failed_id)
        self.assert_webhook_error(conflict.value, code=82107, status=409)

    async def test_repository_log_queries_with_event_and_status_conditions(self) -> None:
        """日志仓储状态 / 事件条件与计数一致（间接覆盖条件分支）。"""
        row, _secret = await self._create()
        webhook_id = row.id
        log = await self._add_log(webhook_id, event=self.ns.code("evt"), status="failed")
        log_id, log_event = log.id, log.event
        repo = SysWebhookLogRepository(self.session)

        listed = await repo.list_filtered(
            BasePageQuery(),
            webhook_id=webhook_id,
            status="failed",
            event=log_event,
        )
        total = await repo.count_filtered(webhook_id=webhook_id, status="failed", event=log_event)

        assert [item.id for item in listed] == [log_id]
        assert total == 1
        assert list(await repo.list_filtered(BasePageQuery(), webhook_id=webhook_id, status="pending")) == []
        assert await repo.count_filtered(webhook_id=webhook_id, status="pending") == 0
