"""JIT 自动建号编排：开关 / 白名单 / 锁 / 建号 / 映射与首登事件。

安全默认是「关」：行配置与全局开关都缺省 false，白名单空即不限制、非空即强校验；任何一步被拒
统一 `20054`（未匹配），抢锁 / 映射冲突 `20055`，platform 建号不可达 `20053`——三档错误语义不能混。
"""

from __future__ import annotations

import json
from dataclasses import FrozenInstanceError
from typing import Any

import pytest
from sqlalchemy.exc import IntegrityError

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import SsoSettings
from bms_core.core.exceptions import (
    ConfigError,
    SsoIdentityConflictError,
    SsoIdentityUnmatchedError,
    SsoProviderUnavailableError,
)
from bms_core.servicecall.base import BaseServiceClient, ServiceRequest, ServiceResponse
from bms_identity.domains.identity_federation.repositories.user_identity import UserIdentityRepository
from bms_identity.domains.identity_federation.services.jit import (
    JIT_EVENT_TYPE,
    USERNAME_MAX_ATTEMPTS,
    USERNAME_MAX_LENGTH,
    ExternalIdentity,
    JitService,
    allowed_email_domains,
    clean_username,
    derive_username,
    jit_enabled_for,
)
from bms_identity.services.platform_client import PlatformCredentialClient
from tests_support.identity import BlockingLock, RecordingOutbox
from tests_support.service_cases import IdentityPlatformDbCase

# 外部身份由关键字字典构造（`ExternalIdentity(**values)`），静态无法逐项核对。
# pyright: reportArgumentType=false

pytestmark = pytest.mark.kiwi_id(3482)

_TENANT = "1001"
_ENABLED = '{"jit_enabled": true}'


class _QueuedClient(BaseServiceClient):
    """按队列返回预置响应的服务客户端替身（撞名重试需要「连续多次不同结果」）。"""

    auto_register = False

    def __init__(self, outcomes: Any) -> None:
        """初始化。

        Args:
            outcomes: 依次消费的 `(状态码, 响应体)`；用尽后复用最后一条。
        """
        self._outcomes = ConcurrentStableList(outcomes)
        self.requests: ConcurrentStableList[ServiceRequest] = ConcurrentStableList()

    async def call(self, request: ServiceRequest) -> ServiceResponse:
        """消费一个预置响应并记录请求。

        Args:
            request: 调用请求。

        Returns:
            ServiceResponse: 预置响应。
        """
        self.requests.add(request)
        index = min(len(self.requests) - 1, len(self._outcomes) - 1)
        status, body = self._outcomes[index]
        payload = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False, default=str)
        return ServiceResponse(status_code=status, content=payload.encode())

    def usernames(self) -> Any:
        """取已请求的候选用户名（按到达序）。

        Returns:
            list[str]: 用户名清单。
        """
        return [str((request.json_body or {}).get("username", "")) for request in self.requests]


class _BrokenOutbox(RecordingOutbox):
    """入队即抛 `IntegrityError` 的发件箱替身（驱动唯一约束兜底分支）。"""

    plugin_name = "test-broken"
    """替身标识（与父替身区分，避免插件注册表重名）。"""

    async def enqueue(self, session: Any, event: Any) -> str:
        """直接抛冲突（模拟库侧唯一约束）。

        Args:
            session: 会话（未使用）。
            event: 事件（未使用）。

        Returns:
            str: 不会返回。

        Raises:
            IntegrityError: 恒抛。
        """
        del session, event
        raise IntegrityError("insert outbox", {}, Exception("duplicate key"))


def _user_payload(user_id: int, *, created: bool = True, username: str = "jit-user") -> Any:
    """构造建号响应体（统一响应 `data` 段）。

    Args:
        user_id: 新用户主键。
        created: 是否建号成功。
        username: 用户名。

    Returns:
        dict[str, object]: 响应体。
    """
    return {
        "code": 0,
        "data": {
            "created": created,
            "user": {"id": user_id, "username": username, "name": username, "status": "enabled"} if created else None,
            "reason": None if created else "username_conflict",
        },
    }


class _Case(IdentityPlatformDbCase):
    """本文件共用：服务构造、身份与映射键派生。"""

    def service(
        self,
        *,
        outcomes: Any = None,
        lock: Any = None,
        outbox: Any = None,
        settings: SsoSettings | None = None,
    ) -> tuple[JitService, _QueuedClient]:
        """构造 JIT 服务。

        Args:
            outcomes: 建号接口响应队列（缺省一次成功）。
            lock: 分布式锁（缺省占位恒成功）。
            outbox: 发件箱（缺省记录型）。
            settings: SSO 配置（缺省全关）。

        Returns:
            tuple[JitService, _QueuedClient]: 服务与脚本化客户端。
        """
        from bms_core.lock.null import NullDistributedLock

        client = _QueuedClient(outcomes if outcomes is not None else [(200, _user_payload(self.user_id()))])
        service = JitService(
            lock=lock or NullDistributedLock(),
            platform_client=PlatformCredentialClient(client),
            outbox_store=outbox or RecordingOutbox(),
            sso_settings=settings or SsoSettings(),
        )
        return service, client

    def external_identity(self, **overrides: Any) -> ExternalIdentity:
        """构造外部身份声明。

        Args:
            **overrides: 字段覆盖。

        Returns:
            ExternalIdentity: 外部身份。
        """
        values = {
            "subject": self.ns.code("sub"),
            "username": "jit.candidate",
            "name": "JIT 候选人",
            "email": None,
        }
        values.update(overrides)
        return ExternalIdentity(**values)

    def mapping_key(self) -> str:
        """派生映射键（`{租户主键}:{IdP 标识}`）。

        Returns:
            str: 映射键。
        """
        return f"{_TENANT}:{self.key('idp')}"

    async def provision(self, service: JitService, *, config: str = _ENABLED, **identity: Any) -> Any:
        """按固定参数走一次 `provision`。

        Args:
            service: JIT 服务。
            config: 行配置原文。
            **identity: 外部身份字段覆盖。

        Returns:
            Any: `JitResult`。
        """
        return await service.provision(
            tenant_id=_TENANT,
            tenant_code="demo",
            idp_key=self.key("idp"),
            config=config,
            identity=self.external_identity(**identity),
            platform_session=self.session,
        )


class TestSwitchAndWhitelist(_Case):
    """开关与白名单（纯判定）。"""

    async def test_row_switch_wins_over_global(self) -> None:
        """行配置 bool 优先于全局开关。"""
        assert jit_enabled_for('{"jit_enabled": true}', SsoSettings(jit_enabled=False)) is True
        assert jit_enabled_for('{"jit_enabled": false}', SsoSettings(jit_enabled=True)) is False

    async def test_missing_or_non_bool_falls_back(self) -> None:
        """缺配 / 非布尔回落全局开关。"""
        assert jit_enabled_for("{}", SsoSettings(jit_enabled=True)) is True
        assert jit_enabled_for('{"jit_enabled": "yes"}', SsoSettings(jit_enabled=False)) is False

    async def test_invalid_config_raises(self) -> None:
        """行配置非法 JSON → 40001（不静默当关闭）。"""
        with pytest.raises(ConfigError) as exc:
            jit_enabled_for("{bad", SsoSettings())

        self.assert_error(exc.value, code=40001)

    async def test_allowed_domains_normalized(self) -> None:
        """域名白名单小写去重去空白；未配置为空集。"""
        assert list(allowed_email_domains("{}", "k")) == []
        assert list(allowed_email_domains('{"allowed_email_domains": ["A.test", " a.test ", ""]}', "k")) == ["a.test"]

    async def test_allowed_domains_wrong_type(self) -> None:
        """域名白名单非数组 → 40001。"""
        with pytest.raises(ConfigError):
            allowed_email_domains('{"allowed_email_domains": "a.test"}', "k")

    async def test_disabled_raises_unmatched(self) -> None:
        """未启用 JIT → 20054，且不外呼建号接口。"""
        service, client = self.service()

        with pytest.raises(SsoIdentityUnmatchedError) as exc:
            await self.provision(service, config="{}")

        self.assert_error(exc.value, code=20054)
        assert client.requests == []  # premise: own-data 未启用分支不发任何建号请求

    async def test_tenant_not_whitelisted(self) -> None:
        """租户不在全局白名单 → 20054。"""
        service, _ = self.service(
            settings=SsoSettings(jit_enabled=True, jit_allowed_tenants=ConcurrentStableList(["other"]))
        )

        with pytest.raises(SsoIdentityUnmatchedError):
            await self.provision(service)

    async def test_domain_not_whitelisted(self) -> None:
        """邮箱域名不在行白名单 → 20054。"""
        service, _ = self.service()

        with pytest.raises(SsoIdentityUnmatchedError):
            await self.provision(
                service, config='{"jit_enabled": true, "allowed_email_domains": ["corp.test"]}', email="a@other.test"
            )

    async def test_missing_email_rejected_when_domains_required(self) -> None:
        """配了白名单但身份无邮箱 → 20054（不放过无邮箱主体）。"""
        service, _ = self.service()

        with pytest.raises(SsoIdentityUnmatchedError):
            await self.provision(service, config='{"jit_enabled": true, "allowed_email_domains": ["corp.test"]}')

    async def test_domain_match_case_insensitive(self) -> None:
        """域名比对大小写不敏感。"""
        user_id = self.user_id()
        service, _ = self.service(outcomes=[(200, _user_payload(user_id))])

        result = await self.provision(
            service,
            config='{"jit_enabled": true, "allowed_email_domains": ["corp.test"]}',
            email="Someone@CORP.TEST",
        )

        assert result.created is True


class TestProvision(_Case):
    """建号编排（锁 / 映射 / 撞名 / 事件）。"""

    async def test_lock_unavailable_conflicts(self) -> None:
        """抢锁失败 → 20055。"""
        service, _ = self.service(lock=BlockingLock())

        with pytest.raises(SsoIdentityConflictError) as exc:
            await self.provision(service)

        self.assert_error(exc.value, code=20055)

    async def test_existing_mapping_reused(self) -> None:
        """锁内二次查命中 → 复用（不建号、不发事件）。"""
        existing = await self.create_user_identity(suffix="idp", tenant_id=int(_TENANT))
        outbox = RecordingOutbox()
        service, client = self.service(outbox=outbox)

        result = await self.provision(service, subject=existing.external_id)

        assert result.created is False
        assert result.user_id == existing.user_id
        assert client.requests == []
        assert outbox.events == []

    async def test_creates_user_mapping_and_event(self) -> None:
        """首登建号：写映射 + 同事务入队首登事件。"""
        user_id = self.user_id() + 5
        outbox = RecordingOutbox()
        service, client = self.service(outcomes=[(200, _user_payload(user_id))], outbox=outbox)

        result = await self.provision(service)

        assert result.created is True
        assert result.user_id == user_id
        mapping = await UserIdentityRepository(self.session).get_by_key_external(
            self.mapping_key(), self.external_identity().subject
        )
        assert mapping is not None
        assert mapping.user_id == user_id
        assert mapping.tenant_id == int(_TENANT)
        assert [event.event_type for event in outbox.events] == [JIT_EVENT_TYPE]
        assert outbox.events[0].aggregate_key == self.mapping_key()
        assert outbox.events[0].payload["user_id"] == str(user_id)
        assert client.usernames() == ["jit.candidate"]

    async def test_username_conflict_retries_with_suffix(self) -> None:
        """撞名换后缀重试（`base_2` … `base_5`）。"""
        user_id = self.user_id() + 6
        outcomes = [
            (200, _user_payload(user_id, created=False)),
            (200, _user_payload(user_id)),
        ]
        service, client = self.service(outcomes=outcomes, outbox=RecordingOutbox())

        result = await self.provision(service)

        assert result.created is True
        assert client.usernames() == ["jit.candidate", "jit.candidate_2"]

    async def test_username_exhausted(self) -> None:
        """连续撞名用尽后缀 → 20054。"""
        outcomes = [(200, _user_payload(self.user_id(), created=False))] * USERNAME_MAX_ATTEMPTS
        service, client = self.service(outcomes=outcomes, outbox=RecordingOutbox())

        with pytest.raises(SsoIdentityUnmatchedError) as exc:
            await self.provision(service)

        self.assert_error(exc.value, code=20054)
        assert len(client.requests) == USERNAME_MAX_ATTEMPTS

    async def test_platform_unavailable(self) -> None:
        """建号接口 5xx → 20053。"""
        service, _ = self.service(outcomes=[(503, {"code": 10007, "message": "down"})], outbox=RecordingOutbox())

        with pytest.raises(SsoProviderUnavailableError) as exc:
            await self.provision(service)

        self.assert_error(exc.value, code=20053)

    async def test_platform_business_error_maps_to_unavailable(self) -> None:
        """业务码非 0（下游契约异常）同样 20053（fail-closed）。"""
        service, _ = self.service(outcomes=[(200, {"code": 50001, "message": "boom"})], outbox=RecordingOutbox())

        with pytest.raises(SsoProviderUnavailableError):
            await self.provision(service)

    async def test_integrity_error_maps_to_conflict(self) -> None:
        """映射写入撞库（唯一约束兜底）→ 回滚后重查仍无 → 20055。"""
        service, _ = self.service(outbox=_BrokenOutbox())

        with pytest.raises(SsoIdentityConflictError) as exc:
            await self.provision(service)

        self.assert_error(exc.value, code=20055)


class TestHelpers(_Case):
    """纯函数：用户名派生与清洗、值对象语义。"""

    async def test_derive_prefers_username(self) -> None:
        """`preferred_username` 优先于邮箱与 subject。"""
        identity = ExternalIdentity(subject="s1", username="Preferred.User", email="local@corp.test")

        assert derive_username(identity) == "preferred.user"

    async def test_derive_falls_back_to_email_local(self) -> None:
        """无用户名时取邮箱本地部分。"""
        identity = ExternalIdentity(subject="s1", email="Local.Part@corp.test")

        assert derive_username(identity) == "local.part"

    async def test_derive_falls_back_to_subject(self) -> None:
        """再无邮箱时取 subject（清洗后）。"""
        assert derive_username(ExternalIdentity(subject="Sub_1")) == "sub_1"

    async def test_derive_falls_back_to_placeholder(self) -> None:
        """全不可用时回落占位用户名。"""
        assert derive_username(ExternalIdentity(subject="!!!")) == "user"

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("", ""),
            ("  Weird!!Name  ", "weirdname"),
            ("__edge__", "edge"),
            ("a" * 80, "a" * USERNAME_MAX_LENGTH),
        ],
    )
    async def test_clean_username(self, raw: str, expected: str) -> None:
        """清洗：小写、白名单字符、去首尾分隔符、截断 64。"""
        assert clean_username(raw) == expected

    async def test_external_identity_is_frozen(self) -> None:
        """外部身份是不可变值对象（就地改字段即报错）。"""
        identity = ExternalIdentity(subject="s")

        with pytest.raises(FrozenInstanceError):
            identity.subject = "other"  # type: ignore[misc]  # 负向：冻结对象赋值

    async def test_service_uses_injected_settings(self) -> None:
        """服务按注入的配置判定（不读进程级单例）。"""
        service, _ = self.service(settings=SsoSettings(jit_enabled=True))

        assert service.enabled("{}") is True


class TestCoverageExtra(_Case):
    """行配置为 JSON 数组（非对象）→ 40001。"""

    async def test_config_json_array(self) -> None:
        """`_row_config` 非对象 → ConfigError（不静默按关闭）。"""
        with pytest.raises(ConfigError) as exc:
            jit_enabled_for("[1]", SsoSettings())

        self.assert_error(exc.value, code=40001)
