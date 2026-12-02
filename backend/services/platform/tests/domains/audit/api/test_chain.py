"""审计链校验端点（Kiwi 3312）：月份参数解析与真校验结果。

口径（06_02）：链被篡改是「查到事实」而不是接口失败——端点对 `valid=false` 仍返回 200 + 业务码 0，
把断裂定位放在 `data` 里；权限码是 `log:manage`（链校验属审计管理员的管理动作）。
"""

# pyright: reportArgumentType=false
# 理由：月份参数解析返回「清单或 None」，用例先断言非空再逐项比较（运行期已由断言兜住）。

from __future__ import annotations

import pytest

from bms_platform.domains.audit.api.chain import parse_months
from tests_support.cases import PlatformSessionCase
from tests_support.data_audit import seed_data_audit
from tests_support.log import current_month

pytestmark = pytest.mark.kiwi_id(3312)

_API = "/api/v1/audit/chain/verify"


class TestMonthParsing(PlatformSessionCase):
    """月份参数解析（纯函数）。"""

    async def test_none_and_blank_return_none(self) -> None:
        """未传 / 全空白 → None（表示台账全部月份）。"""
        assert parse_months(None) is None
        assert parse_months("   ") is None
        assert parse_months(" , , ") is None

    async def test_comma_separated_with_spaces(self) -> None:
        """逗号分隔、逐项去空白、保序。"""
        assert list(parse_months(" 202601 , 202602 ")) == ["202601", "202602"]

    async def test_single_month(self) -> None:
        """单月原样返回。"""
        parsed = parse_months("202603")

        assert parsed is not None
        assert list(parsed) == ["202603"]


class TestVerifyEndpoint(PlatformSessionCase):
    """链校验端点。"""

    async def test_requires_login(self) -> None:
        """未带令牌 401。"""
        response = await self.http.get(_API, headers={"Authorization": ""})

        assert response.status_code == 401

    async def test_verify_current_month(self) -> None:
        """指定当月：合法链、月份清单恰为当月、无断裂定位。"""
        session = self.session
        await seed_data_audit(
            session,
            event_id=self.slug("chain"),
            tenant_id=self.user_id(),
            table_name=self.slug("tbl"),
            field="name",
            model_id=self.user_id(),
            operator_id=self.user_id(),
            domain_key=self.slug("dom"),
            minutes_ago=1,
        )

        response = await self.http.get(_API, params={"months": current_month()})
        body = response.json()

        assert body["code"] == 0
        assert body["data"]["log_type"] == "data_audit"
        assert body["data"]["valid"] is True
        assert body["data"]["checked_months"] == [current_month()]
        assert body["data"]["checked_records"] >= 1
        assert body["data"]["broken_month"] is None
        assert body["data"]["broken_index"] is None
        assert body["data"]["broken_record_id"] is None

    async def test_verify_all_months_by_default(self) -> None:
        """不传月份：校验台账全部月份（结果含当月）。"""
        response = await self.http.get(_API)
        body = response.json()

        assert body["code"] == 0
        assert current_month() in body["data"]["checked_months"]
        assert body["data"]["valid"] is True
