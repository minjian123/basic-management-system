"""菜单表单域帮助端点（Kiwi 3293）：页面内帮助与覆盖率台账。

两个端点的权限口径不同：

- `GET /help/context` **仅要求登录**（前台读接口，属《后端开发规范》§7.2 的显式例外）；
- `GET /help/coverage` 挂 `help:manage`（台账是维护动作，与只读解析分离）。

装配态 `[help_content].provider` 为空 → 内容侧空实现恒定未命中，所以这里只验「未命中态 +
`anchor_found` 判据」；命中路径由服务用例注入记录型解析替身覆盖。
"""

from __future__ import annotations

import pytest

from tests_support.cases import PlatformCase

pytestmark = pytest.mark.kiwi_id(3293)

_CONTEXT = "/api/v1/help/context"
_COVERAGE = "/api/v1/help/coverage"


class TestHelpContextEndpoint(PlatformCase):
    """页面内帮助解析端点。"""

    async def test_requires_login(self) -> None:
        """未带令牌 401。"""
        response = await self.http.get(_CONTEXT, headers={"Authorization": ""})

        assert response.status_code == 401

    async def test_empty_context_has_no_anchor_and_consistent_state(self) -> None:
        """不带任何定位参数：元数据侧无锚点，结论落在「全局级命中」或「未命中」两态之一。

        共享租户库里有他人留下的全局帮助内容（合法业务数据），故不得断言「必然未命中」——
        这里只钉住不变式：无锚点、层级 ∈ {null, global}、`matched` / `button_visible` /
        `article` 三者一致、分类与相关为清单。
        """
        response = await self.http.get(_CONTEXT)
        data = response.json()["data"]

        assert response.json()["code"] == 0
        assert data["anchor_found"] is False
        assert data["level"] in (None, "global")
        assert data["matched"] is (data["level"] == "global")
        assert data["button_visible"] is data["matched"]
        assert (data["article"] is None) is (data["matched"] is False)
        assert isinstance(data["categories"], list)
        assert isinstance(data["related"], list)

    async def test_unknown_module_reports_missed(self) -> None:
        """模块键无锚点：同样未命中（不是错误）。"""
        response = await self.http.get(_CONTEXT, params={"module_key": "no-such-module"})
        data = response.json()["data"]

        assert response.json()["code"] == 0
        assert data["anchor_found"] is False

    async def test_accepts_language_header(self) -> None:
        """请求语言参与解析（`Accept-Language` 由 locale 依赖解析，不报错）。"""
        response = await self.http.get(_CONTEXT, headers={"Accept-Language": "en-US"})

        assert response.json()["code"] == 0

    async def test_partial_context_still_resolves(self) -> None:
        """只给表单键也能解析（其余定位参数可空）。"""
        response = await self.http.get(_CONTEXT, params={"form_key": self.slug("partial")})

        assert response.json()["code"] == 0
        assert response.json()["data"]["anchor_found"] is False


class TestHelpCoverageEndpoint(PlatformCase):
    """覆盖率台账端点。"""

    async def test_requires_login(self) -> None:
        """未带令牌 401。"""
        response = await self.http.get(_COVERAGE, headers={"Authorization": ""})

        assert response.status_code == 401

    async def test_returns_ledger(self) -> None:
        """返回台账：类型 / 结构版本 / 摘要 / 分组 / 对账 / 阻断判定齐全。"""
        response = await self.http.get(_COVERAGE)
        data = response.json()["data"]

        assert response.json()["code"] == 0
        assert data["kind"] == "help-coverage"
        assert data["schema_version"] >= 1
        assert "action" in data["summary"]
        assert "reconciliation" in data
        assert "verdict" in data
        assert data["baseline_diff"] is None

    async def test_include_reference_false_zeroes_numbers(self) -> None:
        """`include_reference=false`：参考统计置零、结构保留。"""
        response = await self.http.get(_COVERAGE, params={"include_reference": "false"})
        data = response.json()["data"]

        assert data["summary"]["reference"]["form"]["total"] == 0  # premise: own-data 置零口径，不读库
        assert data["summary"]["reference"]["field"]["coverage"] == 1.0

    async def test_kind_filter_and_include_covered(self) -> None:
        """类别过滤与「含已覆盖行」两个参数都生效。"""
        response = await self.http.get(
            _COVERAGE, params={"kind": "menu", "include_covered": "true", "include_reference": "false"}
        )
        data = response.json()["data"]

        assert all(unit["kind"] == "menu" for unit in data["units"])
        assert data["scope"]["include_covered"] is True
        assert data["scope"]["kinds"] == ["menu"]

    async def test_kind_filter_echoed_in_scope(self) -> None:
        """类别过滤原样回显在范围里（前端据此标注当前视图）。"""
        response = await self.http.get(_COVERAGE, params={"kind": "action"})

        assert response.status_code == 200
        assert response.json()["data"]["scope"]["kinds"] == ["action"]

    async def test_product_filter_yields_empty_ledger(self) -> None:
        """过滤到不存在的产品：分组与明细为空。"""
        response = await self.http.get(_COVERAGE, params={"product_key": "no-such-product"})
        data = response.json()["data"]

        assert data["groups"] == []
        assert data["units"] == []
