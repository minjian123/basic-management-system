"""能力取用结果构造服务间调用请求（Kiwi 3040）。

为什么钉住：消费方不得自拼服务键 / 路径 / 出站 scope——全部由取用结果派生。这里钉住三件事：
路径模板必填参数即拒、同进程直调标记随部署模式、未显式给策略时 scope 由当前服务有效授权自动填。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false

from __future__ import annotations

import pytest

from bms_core.collaboration import request as request_module
from bms_core.collaboration.base import CapabilityEndpoint, CapabilityMode, CapabilityTarget
from bms_core.collaboration.request import build_capability_request
from bms_core.core.concurrent import ConcurrentStableFrozenDict, ConcurrentStableFrozenList
from bms_core.core.exceptions import ParamError
from bms_core.servicecall.base import ServiceCallPolicy
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3040)


def _fixed_scopes(service: str) -> ConcurrentStableFrozenList[str]:
    """固定出站 scope（证明策略缺省时按当前服务有效授权填充）。

    Args:
        service: 当前服务标识（替身不区分）。

    Returns:
        ConcurrentStableFrozenList[str]: 固定 scope。
    """
    del service
    return ConcurrentStableFrozenList(("svc:identity:read",))


def _endpoint(
    *, mode: str = CapabilityMode.REMOTE, path: str | None = "/api/v1/identity/users/{user_id}"
) -> CapabilityEndpoint:
    """构造能力取用结果。

    Args:
        mode: 部署模式。
        path: 访问面路径模板。

    Returns:
        CapabilityEndpoint: 取用结果。
    """
    return CapabilityEndpoint(
        name="biz.identity.user.read",
        domain="identity",
        kind="read",
        contract_version="1.0.0",
        target=CapabilityTarget(
            mode=mode,
            unit_key="core",
            service_key="identity",
            base_url="http://identity.local:8000",
        ),
        path=path,
    )


class TestBuildCapabilityRequest(UnitCase):
    """请求构造：目标服务 / 路径渲染 / 策略派生 / 失败语义。"""

    def test_request_targets_resolved_service_and_rendered_path(self) -> None:
        """目标服务与基址取第二段解析结果，路径按模板填充。"""
        request = build_capability_request(
            _endpoint(),
            method="GET",
            params=ConcurrentStableFrozenDict({"user_id": 7}),
        )

        assert request.service == "identity"
        assert request.base_url == "http://identity.local:8000"
        assert request.path == "/api/v1/identity/users/7"
        assert request.method == "GET"
        assert request.local is False

    def test_local_mode_marks_in_process_call(self) -> None:
        """部署模式为同进程时标记直调（不走网络）。"""
        request = build_capability_request(
            _endpoint(mode=CapabilityMode.LOCAL),
            method="POST",
            params=ConcurrentStableFrozenDict({"user_id": 9}),
        )

        assert request.local is True

    def test_optional_payload_fields_are_passed_through(self) -> None:
        """查询参数 / 请求头 / 请求体 / 租户位原样透传。"""
        request = build_capability_request(
            _endpoint(),
            method="PATCH",
            params=ConcurrentStableFrozenDict({"user_id": 1}),
            query=ConcurrentStableFrozenDict({"locale": "zh-CN"}),
            headers=ConcurrentStableFrozenDict({"X-Request-Id": "abc"}),
            json_body=ConcurrentStableFrozenDict({"name": "张三"}),
            tenant_id="demo",
        )

        assert request.query is not None
        assert dict(request.query) == {"locale": "zh-CN"}
        assert request.headers is not None
        assert dict(request.headers) == {"X-Request-Id": "abc"}
        assert request.json_body is not None
        assert dict(request.json_body) == {"name": "张三"}
        assert request.tenant_id == "demo"

    def test_default_policy_derives_scopes_from_current_service(self) -> None:
        """未显式给策略时按当前服务有效授权自动填 scope（消费方零感知）。"""
        self.monkeypatch.setattr(request_module, "granted_scopes", _fixed_scopes)

        request = build_capability_request(
            _endpoint(),
            method="GET",
            params=ConcurrentStableFrozenDict({"user_id": 1}),
        )

        assert list(request.policy.scopes) == ["svc:identity:read"]

    def test_explicit_policy_is_respected(self) -> None:
        """显式传入的策略原样保留（不覆盖、不合并）。"""
        policy = ServiceCallPolicy(scopes=ConcurrentStableFrozenList(("svc:user:write",)), max_retries=0)

        request = build_capability_request(
            _endpoint(),
            method="GET",
            params=ConcurrentStableFrozenDict({"user_id": 1}),
            policy=policy,
        )

        assert request.policy is policy
        assert list(request.policy.scopes) == ["svc:user:write"]

    def test_codes_capability_without_path_is_rejected(self) -> None:
        """码表类能力无访问面：构造请求即拒（不得据此发起调用）。"""
        with pytest.raises(ParamError) as exc:
            build_capability_request(_endpoint(path=None), method="GET")

        self.assert_error(exc.value, code=10001)
        assert "无访问面" in str(exc.value)

    def test_missing_path_parameter_is_rejected(self) -> None:
        """路径模板有占位但未给参数：即拒（不产出半成品路径）。"""
        with pytest.raises(ParamError) as exc:
            build_capability_request(_endpoint(), method="GET")

        self.assert_error(exc.value, code=10001)
        assert "user_id" in str(exc.value)

    def test_extra_path_parameter_is_rejected(self) -> None:
        """给了模板里没有的参数：即拒（防止调用方误解模板）。"""
        with pytest.raises(ParamError) as exc:
            build_capability_request(
                _endpoint(),
                method="GET",
                params=ConcurrentStableFrozenDict({"user_id": 1, "extra": 2}),
            )

        self.assert_error(exc.value, code=10001)
        assert "extra" in str(exc.value)
