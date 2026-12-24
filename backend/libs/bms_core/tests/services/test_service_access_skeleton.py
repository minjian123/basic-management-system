"""独立服务接入最小骨架清单与校验（Kiwi 3636）：清单文档与代码事实、既有文档回写、公开红线。"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from bms_core.api.health import router as health_router
from bms_core.audit.base import AuditCapturer
from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.core.error_codes import ErrorCode
from bms_core.core.exceptions import WebhookEventNotSubscribableError
from bms_core.events.contracts import (
    EventContractRegistry,
    require_subscribable_events,
    validate_subscribable_events,
)
from bms_core.events.platform_events import register_platform_event_contracts
from bms_core.models.identity.client import SysClient
from bms_core.oauth.ip_whitelist import ip_allowed
from bms_core.oauth.scope_checker import OAuthScopeChecker
from bms_core.oauth.scopes import (
    OIDC_SCOPES,
    OPEN_SCOPES,
    PLATFORM_OPEN_SCOPES,
    known_scopes,
    open_scopes,
    product_scopes,
    validate_scopes,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3636)

REPO_ROOT = Path(__file__).resolve().parents[5]
"""仓库根（`bms/`）。"""

SKELETON_PATH = REPO_ROOT / "bms文档" / "规范" / "独立服务接入最小骨架清单.md"
"""权威清单路径。"""

REQUIRED_HEADINGS: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(
    (
        "## 1. 定位与适用范围",
        "## 2. 两类独立服务接入形态",
        "## 3. 客户端注册要素（`sys_client`）",
        "## 4. 最小 scope 集合单一来源",
        "## 5. 必供项",
        "## 6. 平台版本兼容承诺",
        "## 7. 接入验收五项判据",
        "## 8. 轻量校验与维护约定",
        "## 9. 参考文档",
    )
)
"""清单必备章节。"""

REQUIRED_ANCHORS: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(
    (
        'id="scope"',
        'id="kinds"',
        'id="client"',
        'id="scopes"',
        'id="required"',
        'id="compat"',
        'id="accept"',
        'id="verify"',
        'id="ref"',
    )
)
"""清单章节锚点（对外契约）。"""

CLIENT_ELEMENTS: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(
    (
        "客户端标识与凭据",
        "授权类型",
        "重定向地址",
        "最小 scope 集合",
        "IP 白名单",
    )
)
"""`sys_client` 注册五要素。"""

ACCEPTANCE_CRITERIA: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(
    (
        "注册唯一性",
        "契约测试通过",
        "权限与审计复用",
        "前端模块可加载",
        "数据隔离",
    )
)
"""接入验收五项判据。"""


class _SkeletonCase(UnitCase):
    """本文件共用：读取清单与文档。"""

    def skeleton_text(self) -> str:
        """读取权威清单正文。

        Returns:
            str: 清单正文。
        """
        return SKELETON_PATH.read_text(encoding="utf-8")

    def doc_text(self, relative: str) -> str:
        """读取仓库内文档正文。

        Args:
            relative: 相对仓库根的路径。

        Returns:
            str: 文档正文。
        """
        return (REPO_ROOT / relative).read_text(encoding="utf-8")

    def section(self, text: str, start_marker: str, end_marker: str) -> str:
        """截取文档章节。

        Args:
            text: 全文。
            start_marker: 起始标题前缀。
            end_marker: 结束标题前缀。

        Returns:
            str: 章节文本。
        """
        start = text.index(start_marker)
        end = text.index(end_marker)
        return text[start:end]


class TestSkeletonDocumentShape(_SkeletonCase):
    """权威清单章节、两轨与五部分要素齐备。"""

    def test_skeleton_exists_with_sections_and_anchors(self) -> None:
        """清单文件存在，九个章节标题与对外锚点齐备。"""
        assert SKELETON_PATH.is_file()
        text = self.skeleton_text()

        for heading in REQUIRED_HEADINGS:
            assert heading in text, heading
        for anchor in REQUIRED_ANCHORS:
            assert anchor in text, anchor

    def test_two_tracks_and_five_client_elements(self) -> None:
        """两类独立服务分轨、五要素齐备、动态派生产品域 scope 且写 scope 显式授予。"""
        text = self.skeleton_text()

        assert "产品服务（默认轨）" in text
        assert "外部独立服务（隔离轨）" in text
        assert "不注册 `sys_module`" in text
        for element in CLIENT_ELEMENTS:
            assert element in text, element
        assert "`{product_key}:read`" in text
        assert "`{product_key}:write`" in text
        assert "自动派生" in text
        assert "显式授予" in text
        assert "不另立独立的接入骨架版本号" in text

    def test_key_paths_codes_and_terms(self) -> None:
        """清单写出关键接口路径、错误码与基座入口术语。"""
        text = self.skeleton_text()

        for token in (
            "/api/v1/open/clients",
            "/api/v1/webhooks",
            "/healthz",
            "/readyz",
            "80111",
            "80112",
            "81106",
            "82104",
            "AuditCapturer",
            "require_subscribable_events",
            "sys_client",
        ):
            assert token in text, token


class TestScopeAlignment(_SkeletonCase):
    """最小 scope 集合：清单分组与代码登记一致、写 scope 不推导。"""

    def test_platform_and_oidc_scope_registration(self) -> None:
        """平台基础与 OIDC 标准 scope 与清单一致（写标记仅 `open:write`）。"""
        assert [record.scope for record in PLATFORM_OPEN_SCOPES] == ["open:read", "open:write"]
        assert [record.write for record in PLATFORM_OPEN_SCOPES] == [False, True]
        assert [record.scope for record in OIDC_SCOPES] == ["openid", "profile", "email"]
        assert all(record.write is False for record in OIDC_SCOPES)

        text = self.skeleton_text()
        for token in ("open:read", "open:write", "openid", "profile", "email"):
            assert f"`{token}`" in text, token

    def test_product_scopes_auto_derived_and_marked_write(self) -> None:
        """产品域 scope 按产品键自动派生（只读 + 写标记），清单不硬编码具体产品。"""
        scopes = product_scopes("mdm")

        assert [record.scope for record in scopes] == ["mdm:read", "mdm:write"]
        assert [record.write for record in scopes] == [False, True]

        text = self.skeleton_text()
        assert "mdm:read" not in text
        assert "mdm:write" not in text
        assert "`{product_key}:read`" in text
        assert "`{product_key}:write`" in text

    def test_known_scopes_covers_registered_groups(self) -> None:
        """登记集合覆盖平台基础、OIDC 标准与静态登记视图全部 scope。"""
        known = known_scopes()
        static = open_scopes()

        assert len(OPEN_SCOPES) >= 5
        for record in (*PLATFORM_OPEN_SCOPES, *OIDC_SCOPES):
            assert record.scope in known
        for record in static:
            assert record.scope in known

    def test_validate_scopes_rejects_unregistered(self) -> None:
        """未登记 scope 返回明细、登记集合内 scope 通过。"""
        unknown = validate_scopes(ConcurrentStableList(("open:read", "bogus:read")))

        assert list(unknown) == ["bogus:read"]
        assert list(validate_scopes(ConcurrentStableList(("open:read", "open:write", "openid")))) == []

    def test_write_scope_requires_explicit_grant(self) -> None:
        """只读 scope 不推导写 scope；显式授予才放行写接口需求；未登记需求一律拒绝。"""
        checker = OAuthScopeChecker()

        assert checker.check(ConcurrentStableList(("open:read",)), "open:write") is False
        assert checker.check(ConcurrentStableList(("open:read", "open:write")), "open:write") is True
        assert checker.check(ConcurrentStableList(("open:read",)), "open:read") is True
        assert checker.check(ConcurrentStableList(("open:read",)), "unknown:read") is False
        assert checker.check(ConcurrentStableList(), "open:read") is False

        text = self.skeleton_text()
        assert "不因持有只读 scope 自动获得" in text
        assert "OAuthScopeChecker" in text


class TestClientElementAlignment(_SkeletonCase):
    """`sys_client` 注册要素：表字段、错误码、契约路径与 IP 白名单行为一致。"""

    def test_sys_client_model_columns_match_elements(self) -> None:
        """模型表名 `sys_client` 与五要素对应列存在。"""
        columns = ConcurrentStableList(column.name for column in SysClient.__table__.columns)

        assert SysClient.__tablename__ == "sys_client"
        for column in (
            "code",
            "client_secret_hash",
            "redirect_uris",
            "grant_types",
            "scopes",
            "ip_whitelist",
            "status",
        ):
            assert column in columns, column

        text = self.skeleton_text()
        assert "`sys_client.grant_types`" in text
        assert "`sys_client.redirect_uris`" in text
        assert "`sys_client.scopes`" in text
        assert "`sys_client.ip_whitelist`" in text

    def test_error_codes_and_contract_paths(self) -> None:
        """错误码常量与公开契约路径存在且与清单一致。"""
        assert ErrorCode.CLIENT_NOT_FOUND == 80111
        assert ErrorCode.CLIENT_INVALID == 80112
        assert ErrorCode.OPEN_SCOPE_NOT_GRANTED == 81106
        assert ErrorCode.WEBHOOK_EVENT_NOT_SUBSCRIBABLE == 82104

        identity = json.loads((REPO_ROOT / "deploy" / "contracts" / "identity.json").read_text(encoding="utf-8"))
        open_contract = json.loads((REPO_ROOT / "deploy" / "contracts" / "open.json").read_text(encoding="utf-8"))

        assert "/api/v1/open/clients" in identity["paths"]
        assert "/api/v1/open/clients/{client_id}" in identity["paths"]
        assert "/api/v1/webhooks" in open_contract["paths"]

        text = self.skeleton_text()
        assert "/api/v1/open/clients" in text
        assert "/api/v1/webhooks" in text

    def test_ip_whitelist_behavior_matches_document(self) -> None:
        """IP 白名单：IPv4 / IPv6 单地址与 CIDR 放行、空集合不限制、脏值不命中。"""
        assert ip_allowed("10.0.0.1", ("10.0.0.0/8",)) is True
        assert ip_allowed("2001:db8::1", ("2001:db8::/32",)) is True
        assert ip_allowed("203.0.113.9", ("10.0.0.0/8",)) is False
        assert ip_allowed("10.0.0.1", ()) is True
        assert ip_allowed("not-an-ip", ("10.0.0.0/8",)) is False
        assert ip_allowed("10.0.0.1", ("bad-entry",)) is False

        text = self.skeleton_text()
        assert "IPv4 / IPv6 单地址或 CIDR 网段" in text
        assert "空集合不限制来源" in text


class TestRequiredItemsAlignment(_SkeletonCase):
    """必供项：探针路由、审计基座与事件订阅声明口径与实现一致。"""

    def test_health_router_provides_probes(self) -> None:
        """探针路由基座提供 `/healthz` 与 `/readyz`。"""
        routes = ConcurrentStableList(route.path for route in health_router.routes)

        assert "/healthz" in routes
        assert "/readyz" in routes

        text = self.skeleton_text()
        assert "`/healthz`" in text
        assert "`/readyz`" in text
        assert "探针路由基座" in text

    def test_audit_and_subscription_entrypoints_exist(self) -> None:
        """审计基座可导入；事件订阅校验按可订阅集合放行、不可订阅抛 82104。"""
        assert AuditCapturer is not None

        registry = EventContractRegistry()
        register_platform_event_contracts(registry)
        assert require_subscribable_events(ConcurrentStableList(("wf.task.created",)), registry=registry) is None

        errors = validate_subscribable_events(
            ConcurrentStableList(("open.call.logged", "unknown.event")),
            registry=registry,
        )
        assert list(errors) == ["事件不可订阅：open.call.logged", "未登记事件类型：unknown.event"]

        with pytest.raises(WebhookEventNotSubscribableError) as caught:
            require_subscribable_events(ConcurrentStableList(("open.call.logged",)), registry=registry)
        assert caught.value.code == 82104

        text = self.skeleton_text()
        assert "审计基座（`AuditCapturer` 与审计链组）" in text
        assert "`/api/v1/webhooks`" in text
        assert "`require_subscribable_events`" in text
        assert "应用装配期声明消费组" in text


class TestCompatibilityAndCriteria(_SkeletonCase):
    """平台版本兼容承诺与接入验收五项判据。"""

    def test_compatibility_commitment(self) -> None:
        """兼容承诺含公告、过渡期、迁移步骤、主版本兼容与不另立版本号。"""
        text = self.skeleton_text()

        for token in (
            "提前至少一个次版本公告",
            "过渡期（新旧并存）",
            "迁移步骤",
            "主版本兼容",
            "不另立独立的接入骨架版本号",
            "模块契约与产品下线",
        ):
            assert token in text, token

    def test_five_criteria_subjects_and_gates(self) -> None:
        """五项判据名称、平台侧 / 产品侧主体与门禁落点齐备。"""
        text = self.skeleton_text()

        for criterion in ACCEPTANCE_CRITERIA:
            assert criterion in text, criterion
        for token in (
            "平台侧",
            "产品侧",
            "ModuleRegistry.validate()",
            "ProductRegistry.validate()",
            "ops.check_modules",
            "check_service_declarations",
            "oasdiff",
            "require_permission",
            "AuditCapturer",
            "check_service_boundaries.py",
            "contract_gate",
            "engkit links",
            "check_base",
        ):
            assert token in text, token

    def test_public_document_redline(self) -> None:
        """公开文档红线：不出现内网地址、账号、凭据与本地资源信息。"""
        text = self.skeleton_text()
        lowered = text.lower()

        assert re.search(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", text) is None
        for token in ("deploy/.env", "本地资源.md", "mjbk", "mjw", "mjpc", "client_secret=", "password="):
            assert token not in lowered, token


class TestCrossReferences(_SkeletonCase):
    """文档首页 / 基座清单登记与既有文档回写指向权威清单。"""

    def test_home_and_base_manifest_register_skeleton(self) -> None:
        """文档首页与基座文档清单登记本清单。"""
        home = self.doc_text("bms文档/文档首页.md")
        manifest = self.doc_text("bms文档/基座文档清单.md")

        assert "规范/独立服务接入最小骨架清单.md" in home
        assert "独立服务接入最小骨架清单.md" in manifest
        assert SKELETON_PATH.is_file()

    def test_architecture_and_planning_backfill(self) -> None:
        """架构 09 / 11 与平台可扩展性规划指向权威清单，架构 11 不再保留判据明细段。"""
        architecture09 = self.doc_text("bms文档/设计/架构设计/09_架构设计_接口与集成.md")
        architecture11 = self.doc_text("bms文档/设计/架构设计/11_架构设计_子系统_模块注册.md")
        planning = self.doc_text("bms文档/规划/平台可扩展性规划.md")

        assert "../../规范/独立服务接入最小骨架清单.md" in architecture09
        assert "独立服务接入最小骨架清单" in architecture09

        assert "../../规范/独立服务接入最小骨架清单.md" in architecture11
        assert "五项判据的验收主体" in architecture11
        assert "判据门禁映射（2026-10-07）" not in architecture11

        assert "../规范/独立服务接入最小骨架清单.md" in planning
        assert "独立服务接入最小骨架清单" in planning

    def test_stage2_requirement_and_design_backfill(self) -> None:
        """阶段二需求 12-1 / 12-2 与 12_02 详细设计 §9 指向权威清单且明细去重。"""
        requirement = self.doc_text("bms文档/项目/02_后端基座与服务化地基/需求/12_需求_产品服务接入.md")
        requirement_12_1 = self.section(requirement, "## 2. 需求 12-1", "## 3. 需求 12-2")
        requirement_12_2 = self.section(requirement, "## 3. 需求 12-2", "## 4. 需求 12-3")

        assert "../../../规范/独立服务接入最小骨架清单.md" in requirement_12_1
        assert "../../../规范/独立服务接入最小骨架清单.md" in requirement_12_2
        assert "事件订阅声明" in requirement_12_2

        detail = self.doc_text(
            "bms文档/项目/02_后端基座与服务化地基/任务/12_产品服务接入/"
            "12_产品服务接入_02_产品服务接入/设计/01_详细设计_02_产品服务接入.md"
        )
        section = self.section(detail, "## 9. 接入骨架（必供项与验收判据）", "## 10. 测试设计与验收映射")

        assert "../../../../../../规范/独立服务接入最小骨架清单.md" in section
        assert "判据落点（本任务交付，不新增脚本——复用既有门禁）" in section
        assert "| ① 注册唯一性 |" in section
        assert "| `sys_client` 注册要素 | client 标识 / 凭据" not in section
        assert "| 必供项 | 健康检查（`/healthz` / `/readyz`）、审计接入、事件订阅声明 |" not in section

    def test_skeleton_links_resolve_without_cross_layer_links(self) -> None:
        """清单内相对链接全部可达、锚点有效，且不出现跨层相对链接。"""
        text = self.skeleton_text()

        for forbidden in ("(../规划/", "(../设计/", "(../项目/", "(../需求/", "(../任务/"):
            assert forbidden not in text, forbidden

        targets = re.findall(r"\]\(([^)]+)\)", text)
        assert len(targets) > 0
        for target in targets:
            path_part, _, anchor = target.partition("#")
            if not path_part:
                continue
            resolved = (SKELETON_PATH.parent / path_part).resolve()
            assert resolved.is_file(), target
            if anchor:
                target_text = resolved.read_text(encoding="utf-8")
                assert f'id="{anchor}"' in target_text, target
