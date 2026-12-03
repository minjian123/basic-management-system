"""identity 侧权限数据来源：经 platform 内部只读契约取原始数据，本地跑基座引擎。

identity 不是权限数据所有者，**算法不在本服务**——本模块只做「取数 + 映射」。因此两条口径必须守住：
① 映射不能丢字段（丢一个授权行 = 少一个权限）；② 下游不可达 / 契约非法一律 fail-closed（10007），
**不降级成「无权限」也不放行**。
"""

# 用例直调 `_as_int` 覆盖契约主键还原的四种形态（模块私有纯函数）
# pyright: reportPrivateUsage=false

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.exceptions import ServiceUnavailableError
from bms_identity.permission.source import PlatformContractPermissionDataSource
from tests_support.identity import ScriptedServiceClient
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3447)

_SUBJECT_PATH = "/api/v1/platform/internal/permissions/subject"
_METADATA_PATH = "/api/v1/platform/internal/permissions/metadata"


def _subject_payload() -> ConcurrentStableDict[str, object]:
    """构造一份完整的平台聚合输入（含一个非法角色键）。

    Returns:
        ConcurrentStableDict[str, object]: 响应 `data`。
    """
    return ConcurrentStableDict(
        {
            "role_ids": ["1001", "2002"],
            "role_types": {"1001": "builtin", "ghost": "custom"},
            "grants": [
                {"perm_type": "menu", "target_id": "3003"},
                {"perm_type": "permission", "target_id": "4004"},
            ],
            "data_scope_rules": [
                {"data_source_key": "5005", "policy_type": "select", "config": [{"dept": 1}]},
            ],
            "field_perms": [
                {"form_id": "6006", "field_key": "amount", "visible": False, "editable": False},
            ],
        }
    )


class TestLoadSubject(ServiceUnitCase):
    """按用户取聚合输入。"""

    async def test_maps_full_payload(self) -> None:
        """五类输入逐项映射，且非数字角色键被跳过（键是 JSON 字符串）。"""
        client = ScriptedServiceClient()
        client.respond(_SUBJECT_PATH, body={"code": 0, "data": _subject_payload()})

        data = await PlatformContractPermissionDataSource(client).load_subject(user_id=1001)

        assert list(data.role_ids) == [1001, 2002]
        assert data.role_types[1001] == "builtin"
        assert list(data.role_types) == [1001]
        assert [grant.perm_type for grant in data.grants] == ["menu", "permission"]
        assert data.grants[0].target_id == 3003
        assert data.data_scope_rules[0].data_source_key == "5005"
        assert list(data.data_scope_rules[0].config) == [{"dept": 1}]
        assert data.field_perms[0].field_key == "amount"
        assert data.field_perms[0].visible is False

    async def test_request_shape(self) -> None:
        """请求走 POST、服务 platform、带 `permission` scope 与用户主键。"""
        client = ScriptedServiceClient()
        client.respond(_SUBJECT_PATH, body={"code": 0, "data": {}})

        await PlatformContractPermissionDataSource(client).load_subject(user_id=42)

        request = client.requests[0]
        assert request.service == "platform"
        assert request.method == "POST"
        assert request.path == _SUBJECT_PATH
        assert request.json_body is not None
        assert request.json_body["user_id"] == 42
        assert list(request.policy.scopes) == ["permission"]

    async def test_empty_payload_yields_empty_inputs(self) -> None:
        """空载荷（无角色 / 无授权）映射成空集合，不抛错。"""
        client = ScriptedServiceClient()
        client.respond(_SUBJECT_PATH, body={"code": 0, "data": {}})

        data = await PlatformContractPermissionDataSource(client).load_subject(user_id=1)

        assert list(data.role_ids) == []
        assert list(data.grants) == []
        assert list(data.field_perms) == []

    async def test_non_2xx_fails_closed(self) -> None:
        """下游非 2xx → 10007（不返回空权限）。"""
        client = ScriptedServiceClient()
        client.respond(_SUBJECT_PATH, status_code=503, body={})

        with pytest.raises(ServiceUnavailableError) as exc:
            await PlatformContractPermissionDataSource(client).load_subject(user_id=1)

        self.assert_error(exc.value, code=10007)

    async def test_business_code_non_zero_fails_closed(self) -> None:
        """统一响应业务码非 0 → 10007。"""
        client = ScriptedServiceClient()
        client.respond(_SUBJECT_PATH, body={"code": 40300, "message": "forbidden", "data": {}})

        with pytest.raises(ServiceUnavailableError):
            await PlatformContractPermissionDataSource(client).load_subject(user_id=1)

    async def test_non_object_payload_fails_closed(self) -> None:
        """响应体不是 JSON 对象（数组 / 标量）→ 10007。"""
        client = ScriptedServiceClient()
        client.respond(_SUBJECT_PATH, body=[1, 2, 3])

        with pytest.raises(ServiceUnavailableError):
            await PlatformContractPermissionDataSource(client).load_subject(user_id=1)

    async def test_data_not_object_fails_closed(self) -> None:
        """`data` 不是对象 → 10007（契约非法，不能当空权限用）。"""
        client = ScriptedServiceClient()
        client.respond(_SUBJECT_PATH, body={"code": 0, "data": "oops"})

        with pytest.raises(ServiceUnavailableError):
            await PlatformContractPermissionDataSource(client).load_subject(user_id=1)


class TestKeyNormalization(ServiceUnitCase):
    """契约里的主键还原（JSON 键恒为字符串，本地引擎要整数）。"""

    async def test_accepts_int_and_rejects_bad_values(self) -> None:
        """整数原样、数字串还原、非数字与其它类型返回 None。"""
        from bms_identity.permission.source import _as_int

        assert _as_int(1001) == 1001
        assert _as_int("1001") == 1001
        assert _as_int("ghost") is None
        assert _as_int(1.5) is None


class TestLoadMetadata(ServiceUnitCase):
    """权限元数据索引（菜单 → 表单、权限码主键 → 权限码）。"""

    async def test_maps_indexes(self) -> None:
        """两张索引逐项落位，非数字键跳过。"""
        client = ScriptedServiceClient()
        client.respond(
            _METADATA_PATH,
            body={
                "code": 0,
                "data": {
                    "version": 9,
                    "menu_forms": {"11": [21, 22], "ghost": [23]},
                    "permission_codes": {"31": "session:query", "ghost": "session:kick"},
                },
            },
        )

        metadata = await PlatformContractPermissionDataSource(client).load_metadata(locale="zh-CN")

        assert metadata.version == 9
        assert list(metadata.menu_forms[11]) == [21, 22]
        assert list(metadata.menu_forms) == [11]
        assert metadata.permission_codes[31] == "session:query"
        assert list(metadata.permission_codes) == [31]

    async def test_request_shape(self) -> None:
        """请求走 GET、带 `locale` 查询参数与 `permission` scope。"""
        client = ScriptedServiceClient()
        client.respond(_METADATA_PATH, body={"code": 0, "data": {}})

        await PlatformContractPermissionDataSource(client).load_metadata(locale="en-US")

        request = client.requests[0]
        assert request.method == "GET"
        assert request.path == _METADATA_PATH
        assert request.query is not None
        assert request.query["locale"] == "en-US"

    async def test_invalid_version_falls_to_default(self) -> None:
        """缺 `version` 时按契约缺省 0（不因版本字段缺失整份失败）。"""
        client = ScriptedServiceClient()
        client.respond(_METADATA_PATH, body={"code": 0, "data": {}})

        metadata = await PlatformContractPermissionDataSource(client).load_metadata()

        assert metadata.version == 0

    async def test_non_2xx_fails_closed(self) -> None:
        """下游非 2xx → 10007。"""
        client = ScriptedServiceClient()
        client.respond(_METADATA_PATH, status_code=500, body={})

        with pytest.raises(ServiceUnavailableError):
            await PlatformContractPermissionDataSource(client).load_metadata()
