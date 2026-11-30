"""全局检索三契约与提供者（Kiwi 2954）。

为什么钉住：多域聚合 / 审计日志 / 文件内容三个检索端口共用一套降级语义：
① 可检索域是权限并集，域标识与 `doc_type` 对齐，改名即前端跳转失效；
② 三类结果都带 `degraded` / `degrade_reason` / `alternative`——引擎不可用时前端要提示而非空白；
③ 审计检索的时间范围是**必填关键字**（签名即约束，调用方不能漏传）；
④ 三个提供者按各自配置段解析并带契约版本校验。
"""

# pyright: reportPrivateUsage=false, reportAbstractUsage=false, reportArgumentType=false
# pyright: reportUnknownArgumentType=false, reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

import inspect
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.globalsearch import base as globalsearch_base
from bms_core.globalsearch.base import (
    DEFAULT_GLOBAL_SEARCH_SIZE,
    DEGRADE_REASONS,
    GLOBAL_SEARCH_DOMAINS,
    GLOBAL_SEARCH_MAX_PAGE,
    NULL_DEGRADE_REASON,
    NULL_SEARCH_ALTERNATIVE,
    AuditLogHit,
    AuditSearchResult,
    BaseAuditSearch,
    BaseFileContentSearch,
    BaseGlobalSearch,
    FileContentHit,
    FileContentSearchResult,
    GlobalSearchGroup,
    GlobalSearchHit,
    GlobalSearchResult,
    get_audit_search,
    get_file_content_search,
    get_global_search,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2954)


def _request(settings: Settings | None = None) -> Any:
    """构造只读装配配置的请求载体。

    Args:
        settings: 配置对象；None 用缺省配置。

    Returns:
        Any: 请求载体。
    """
    resolved = settings or Settings()
    return cast("Any", SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=resolved))))


class TestGlobalSearchConstants(UnitCase):
    """取值集合与口径常量。"""

    def test_searchable_domains_match_doc_types(self) -> None:
        """七个可检索域与概要设计 `doc_type` 对齐。"""
        assert list(GLOBAL_SEARCH_DOMAINS) == [
            "user",
            "dept",
            "role",
            "dict",
            "purchase",
            "file_meta",
            "help_article",
        ]

    def test_degrade_reasons_are_three(self) -> None:
        """降级原因三值固定；占位原因与替代入口是常量字符串。"""
        assert list(DEGRADE_REASONS) == ["unavailable", "timeout", "fallback"]
        assert NULL_DEGRADE_REASON == "unavailable"
        assert NULL_SEARCH_ALTERNATIVE == "db_fuzzy"

    def test_size_and_page_depth_limits(self) -> None:
        """默认条数 20、分页限深 100 是限流边界。"""
        assert DEFAULT_GLOBAL_SEARCH_SIZE == 20
        assert GLOBAL_SEARCH_MAX_PAGE == 100


class TestGlobalSearchSchemas(UnitCase):
    """数据契约的缺省值。"""

    def test_hit_defaults_to_empty_title_and_highlight(self) -> None:
        """命中项缺省空标题、空高亮、无更新时间。"""
        hit = GlobalSearchHit(doc_type="user", biz_id="u1")

        assert hit.title == ""
        assert not hit.highlight
        assert hit.updated_at is None

    def test_group_defaults_to_no_hits(self) -> None:
        """域名分组缺省无命中、总数 0。"""
        group = GlobalSearchGroup(doc_type="user")

        assert not group.hits
        assert group.total == 0

    def test_result_defaults_to_not_degraded(self) -> None:
        """检索结果缺省未降级（降级必须显式置位）。"""
        result = GlobalSearchResult()

        assert not result.groups
        assert result.total == 0
        assert result.degraded is False
        assert result.degrade_reason is None
        assert result.alternative is None

    def test_audit_hit_defaults(self) -> None:
        """审计命中项缺省空标题、无用户与时间。"""
        hit = AuditLogHit(log_type="operation", record_id="r1")

        assert hit.title == ""
        assert hit.user_id is None
        assert hit.username is None
        assert not hit.highlight
        assert hit.time is None

    def test_audit_result_defaults(self) -> None:
        """审计检索结果缺省空命中、未降级。"""
        result = AuditSearchResult()

        assert not result.hits
        assert result.total == 0
        assert result.degraded is False
        assert result.degrade_reason is None
        assert result.alternative is None

    def test_file_hit_defaults(self) -> None:
        """文件命中项缺省空文件名、无 MIME 与时间。"""
        hit = FileContentHit(file_id="f1")

        assert hit.name == ""
        assert hit.mime_type is None
        assert not hit.highlight
        assert hit.updated_at is None

    def test_file_result_defaults(self) -> None:
        """文件内容检索结果缺省空命中、未降级。"""
        result = FileContentSearchResult()

        assert not result.hits
        assert result.total == 0
        assert result.degraded is False
        assert result.degrade_reason is None
        assert result.alternative is None

    def test_group_keeps_hit_order_and_highlight_pairs(self) -> None:
        """分组保留命中插入序与高亮字段对（前端按序渲染）。"""
        group = GlobalSearchGroup(
            doc_type="dict",
            hits=ConcurrentStableList(
                (
                    GlobalSearchHit(
                        doc_type="dict",
                        biz_id="d1",
                        highlight=ConcurrentStableDict({"name": "<em>字典</em>"}),
                    ),
                    GlobalSearchHit(doc_type="dict", biz_id="d2"),
                )
            ),
            total=2,
        )

        assert [hit.biz_id for hit in group.hits] == ["d1", "d2"]
        assert dict(group.hits[0].highlight) == {"name": "<em>字典</em>"}


class TestGlobalSearchContracts(UnitCase):
    """三个插件端口的键、版本与抽象性。"""

    def test_contracts_declare_plugin_keys_and_versions(self) -> None:
        """三个端口的插件键与契约版本是装配期解析依据。"""
        assert BaseGlobalSearch.plugin_key == "global_search"
        assert BaseAuditSearch.plugin_key == "audit_search"
        assert BaseFileContentSearch.plugin_key == "file_content_search"
        assert BaseGlobalSearch.contract_version == "0.1.0"
        assert BaseAuditSearch.plugin_name == "null"
        assert BaseFileContentSearch.plugin_name == "null"

    def test_contracts_are_abstract(self) -> None:
        """三个契约都不能直接实例化。"""
        for contract in (BaseGlobalSearch, BaseAuditSearch, BaseFileContentSearch):
            with pytest.raises(TypeError):
                contract()

    def test_audit_search_requires_time_range_in_signature(self) -> None:
        """审计检索的起止时间是必填关键字（签名即约束）。"""
        signature = inspect.signature(BaseAuditSearch.audit_logs)

        for name in ("start_time", "end_time"):
            parameter = signature.parameters[name]

            assert parameter.default is inspect.Parameter.empty
            assert parameter.kind is inspect.Parameter.KEYWORD_ONLY


class TestGlobalSearchProviders(UnitCase):
    """依赖注入提供者按配置解析实现。"""

    def _install_resolver(self, resolved: object) -> ConcurrentStableList[tuple[str, str | None, str | None]]:
        """替换插件解析为记录器。

        Args:
            resolved: 解析返回值。

        Returns:
            ConcurrentStableList[tuple[str, str | None, str | None]]: 调用记录。
        """
        calls: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.add((plugin_key, provider, expected_version))
            return resolved

        self.monkeypatch.setattr(globalsearch_base, "resolve_plugin", _resolve)
        return calls

    def test_global_search_provider(self) -> None:
        """多域检索按 `[global_search].provider` 解析。"""
        calls = self._install_resolver("gs")
        settings = Settings.model_validate({"global_search": {"provider": "es"}})

        assert get_global_search(_request(settings)) == "gs"
        assert list(calls) == [("global_search", "es", BaseGlobalSearch.contract_version)]

    def test_audit_search_provider(self) -> None:
        """审计检索按 `[audit_search].provider` 解析。"""
        calls = self._install_resolver("as")
        settings = Settings.model_validate({"audit_search": {"provider": "es"}})

        assert get_audit_search(_request(settings)) == "as"
        assert list(calls) == [("audit_search", "es", BaseAuditSearch.contract_version)]

    def test_file_content_search_provider(self) -> None:
        """文件内容检索按 `[file_content_search].provider` 解析。"""
        calls = self._install_resolver("fs")
        settings = Settings.model_validate({"file_content_search": {"provider": "es"}})

        assert get_file_content_search(_request(settings)) == "fs"
        assert list(calls) == [("file_content_search", "es", BaseFileContentSearch.contract_version)]


class TestGlobalSearchQueryShapes(UnitCase):
    """检索入参形态（时间范围与分页）。"""

    def test_audit_hit_time_is_utc_aware_value(self) -> None:
        """审计命中时间按 UTC 承载，前端统一换算展示。"""
        moment = datetime(2026, 11, 30, 8, 0, tzinfo=UTC)
        hit = AuditLogHit(log_type="login", record_id="r1", time=moment)

        assert hit.time is not None
        assert hit.time == moment
        assert hit.time.tzinfo is UTC
