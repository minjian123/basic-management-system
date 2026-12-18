"""服务端点覆盖（Kiwi 2601）：归一校验、多实例去重、登记与基址解析。

为什么把失败语义写成断言：覆盖表配错时必须**拒启**而不是静默回落模板——静默回落会把
「配错了」伪装成「名字解析不通」，排障成本极高；这条口径只能靠用例钉住。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableList,
)
from bms_core.core.exceptions import ConfigError
from bms_core.core.service_endpoints import (
    normalize_service_endpoints,
    normalize_service_instances,
    register_service_endpoints,
    register_service_instances,
    reset_service_endpoints,
    service_base_url,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2601)


class TestNormalizeEndpoints(UnitCase):
    """端点覆盖归一：空白与尾斜杠规整，非法即拒。"""

    async def test_empty_input_yields_empty_table(self) -> None:
        """None 与空表都表示「不覆盖」。"""
        assert dict(normalize_service_endpoints(None)) == {}
        assert dict(normalize_service_endpoints(ConcurrentStableDict[str, str]())) == {}

    async def test_strips_keys_and_trailing_slash(self) -> None:
        """服务键去首尾空白、基址去尾斜杠；未带斜杠原样保留。"""
        normalized = normalize_service_endpoints(
            ConcurrentStableDict[str, str]({" platform ": " http://127.0.0.1:8000/ ", "tenant": "https://t"})
        )

        assert dict(normalized) == {"platform": "http://127.0.0.1:8000", "tenant": "https://t"}
        assert isinstance(normalized, ConcurrentStableFrozenDict)

    async def test_rejects_blank_service_key(self) -> None:
        """服务键为空：拒（配了但没说是谁，无法寻址）。"""
        with pytest.raises(ConfigError, match="服务键不得为空"):
            normalize_service_endpoints(ConcurrentStableDict[str, str]({"  ": "http://x"}))

    async def test_rejects_non_http_base(self) -> None:
        """基址必须是 http(s) 绝对地址（服务间调用只走 HTTP）。"""
        for base in ("ftp://x", "127.0.0.1:8000", "/relative"):
            with pytest.raises(ConfigError, match="http"):
                normalize_service_endpoints(ConcurrentStableDict[str, str]({"platform": base}))


class TestNormalizeInstances(UnitCase):
    """多实例地址归一：去重保序、显式空列表即拒。"""

    async def test_empty_input_yields_empty_table(self) -> None:
        """None 与空表都表示「不配置」。"""
        assert dict(normalize_service_instances(None)) == {}

    async def test_dedups_in_order_and_strips(self) -> None:
        """地址去尾斜杠 + 按插入序去重（重复地址只留第一次）。"""
        normalized = normalize_service_instances(
            ConcurrentStableDict[str, ConcurrentStableList[str]](
                {"platform": ConcurrentStableList(["http://a:1/", " http://a:1 ", "http://b:2"])}
            )
        )

        assert list(normalized["platform"]) == ["http://a:1", "http://b:2"]

    async def test_rejects_blank_service_key(self) -> None:
        """服务键为空：拒。"""
        with pytest.raises(ConfigError, match="服务键不得为空"):
            normalize_service_instances(
                ConcurrentStableDict[str, ConcurrentStableList[str]]({"": ConcurrentStableList(["http://a"])})
            )

    async def test_rejects_empty_address_list(self) -> None:
        """显式空列表是配置错误（应删掉该项，而不是让调用方猜是否回落）。"""
        with pytest.raises(ConfigError, match="地址列表不得为空"):
            normalize_service_instances(
                ConcurrentStableDict[str, ConcurrentStableList[str]]({"platform": ConcurrentStableList[str]()})
            )

    async def test_rejects_non_http_address(self) -> None:
        """任一地址非 http(s) 即拒（不部分接受）。"""
        with pytest.raises(ConfigError, match="http"):
            normalize_service_instances(
                ConcurrentStableDict[str, ConcurrentStableList[str]](
                    {"platform": ConcurrentStableList(["http://a", "ftp://b"])}
                )
            )


class TestRegistration(UnitCase):
    """登记 / 复位 / 基址解析：覆盖优先，未覆盖回落模板。"""

    async def test_override_takes_precedence(self) -> None:
        """登记后按服务取覆盖基址（不管模板长什么样）。"""
        try:
            register_service_endpoints(ConcurrentStableDict[str, str]({"platform": "http://127.0.0.5:8000/"}))
            assert service_base_url("platform", "http://{service}:8000") == "http://127.0.0.5:8000"
        finally:
            reset_service_endpoints()

    async def test_unknown_service_falls_back_to_template(self) -> None:
        """未覆盖：按模板派生并去尾斜杠（与引入覆盖前行为一致）。"""
        reset_service_endpoints()

        assert service_base_url("tenant", "http://{service}:8000") == "http://tenant:8000"
        assert service_base_url("tenant", "http://{service}:8000/") == "http://tenant:8000"

    async def test_reset_clears_override(self) -> None:
        """复位后回到「全部按模板派生」。"""
        try:
            register_service_endpoints(ConcurrentStableDict[str, str]({"platform": "http://127.0.0.5:8000"}))
        finally:
            reset_service_endpoints()

        assert service_base_url("platform", "http://{service}:8000") == "http://platform:8000"

    async def test_invalid_registration_keeps_previous_table(self) -> None:
        """非法覆盖表拒收，且不破坏已登记的有效表（赋值在归一之后）。"""
        try:
            register_service_endpoints(ConcurrentStableDict[str, str]({"platform": "http://127.0.0.5:8000"}))
            with pytest.raises(ConfigError):
                register_service_endpoints(ConcurrentStableDict[str, str]({"platform": "ftp://x"}))
            assert service_base_url("platform", "http://{service}:8000") == "http://127.0.0.5:8000"
        finally:
            reset_service_endpoints()

    async def test_instances_take_precedence_and_reset_clears(self) -> None:
        """多实例首址优先于端点覆盖与模板；复位一并清空；非法多实例登记不破坏既有表。"""
        try:
            register_service_endpoints(ConcurrentStableDict[str, str]({"platform": "http://127.0.0.5:8000"}))
            register_service_instances(
                ConcurrentStableDict[str, ConcurrentStableList[str]](
                    {"platform": ConcurrentStableList(["http://127.0.0.6:9000/"])}
                )
            )
            assert service_base_url("platform", "http://{service}:8000") == "http://127.0.0.6:9000"
            with pytest.raises(ConfigError):
                register_service_instances(
                    ConcurrentStableDict[str, ConcurrentStableList[str]](
                        {"platform": ConcurrentStableList(["ftp://x"])}
                    )
                )
            assert service_base_url("platform", "http://{service}:8000") == "http://127.0.0.6:9000"
        finally:
            reset_service_endpoints()
        assert service_base_url("platform", "http://{service}:8000") == "http://platform:8000"
