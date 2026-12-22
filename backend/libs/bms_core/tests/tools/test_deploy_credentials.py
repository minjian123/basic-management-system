"""部署自动化前置（09_04）：凭据自检 / 巡检与部署前置断言的可测逻辑。

覆盖 `scripts/tools/deploy/check_credentials.py` 的解析、判定与输出（不触网、不打印凭据值），
以及 `release.py` 中服务标识断言与产品账号清单的纯函数部分。真机分支（容器内服务标识、
产品账号收回→恢复）见任务测试记录。
"""

import importlib.util
import sys
from datetime import date
from pathlib import Path
from types import ModuleType
from typing import cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3526)

_REPO_ROOT = Path(__file__).resolve().parents[5]
_DEPLOY_DIR = _REPO_ROOT / "scripts" / "tools" / "deploy"
if str(_DEPLOY_DIR) not in sys.path:
    sys.path.insert(0, str(_DEPLOY_DIR))


def _load(name: str, filename: str) -> ModuleType:
    """按文件路径加载脚本模块（`scripts/` 不是包，且各仓复用同名脚本）。

    `sys.modules` 先登记再执行：dataclass 解析 `__module__` 依赖模块已在册。
    """
    spec = importlib.util.spec_from_file_location(name, _DEPLOY_DIR / filename)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载脚本模块：{filename}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


check_credentials = _load("check_credentials", "check_credentials.py")
release = _load("deploy_release", "release.py")


class TestCredentialResolution(UnitCase):
    """凭据解析：`.env` 口径、环境变量优先、遮蔽冲突与缺失来源。"""

    def test_parse_env_text_ignores_comments_and_splits_once(self) -> None:
        """`KEY=VALUE` 解析：忽略注释 / 空行，只在首个 `=` 切分。"""
        values = check_credentials.parse_env_text("# 注释\n\nGITLAB_API_URL=http://example/api/v4\nEMPTY=\nA=b=c\n")

        assert values.get("GITLAB_API_URL") == "http://example/api/v4"
        assert values.get("EMPTY") == ""
        assert values.get("A") == "b=c"

    def test_environment_wins_and_flags_conflict(self) -> None:
        """环境变量优先于 `.env`；两者不一致时标记冲突（旧 token 遮蔽实测坑）。"""
        tmp_root = cast("Path", self.tmp_path)
        env_file = tmp_root / ".env"
        env_file.write_text("GITLAB_API_TOKEN=file-token\nGITLAB_REGISTRY_TOKEN=file-reg\n", encoding="utf-8")

        resolved = check_credentials.resolve_credentials(
            tmp_root, ConcurrentStableDict({"GITLAB_API_TOKEN": "env-token"})
        )

        api = resolved.get("GITLAB_API_TOKEN")
        assert api is not None
        assert api.source == "环境变量"
        assert api.conflict is True
        registry = resolved.get("GITLAB_REGISTRY_TOKEN")
        assert registry is not None
        assert registry.source == ".env"
        assert registry.conflict is False

    def test_missing_reports_source(self) -> None:
        """键在环境变量与 `.env` 都不存在时来源为「缺失」。"""
        resolved = check_credentials.resolve_credentials(cast("Path", self.tmp_path), ConcurrentStableDict())

        assert resolved.get("GITLAB_API_TOKEN").source == "缺失"

    def test_conflict_report_mentions_environment_shadow(self) -> None:
        """遮蔽冲突说明指出「环境变量优先」与修复动作。"""
        (cast("Path", self.tmp_path) / ".env").write_text("GITLAB_API_TOKEN=file-token\n", encoding="utf-8")
        credentials = check_credentials.resolve_credentials(
            cast("Path", self.tmp_path), ConcurrentStableDict({"GITLAB_API_TOKEN": "env-token"})
        )

        messages = check_credentials._conflict_report(credentials)

        assert len(messages) == 1
        assert "环境变量优先" in messages[0]


class TestTokenJudgement(UnitCase):
    """有效性判定：缺失 / 不可达 / scope / 撤销 / 到期天数。"""

    def test_missing_and_unreachable_states(self) -> None:
        """缺配置判 missing；缺 API 基址判 unreachable（区分不可达与过期）。"""
        missing = check_credentials.evaluate_token(
            "GITLAB_API_TOKEN", check_credentials.Credential("GITLAB_API_TOKEN", "", "缺失", False), ""
        )
        unreachable = check_credentials.evaluate_token(
            "GITLAB_API_TOKEN", check_credentials.Credential("GITLAB_API_TOKEN", "value", ".env", False), ""
        )

        assert missing.state == "missing"
        assert unreachable.state == "unreachable"

    def test_missing_scope_invalid_and_valid_payload_ok(self) -> None:
        """scope 缺失判 invalid 并给修复入口；齐全且未撤销判 ok。"""
        lacking = check_credentials.judge_payload(
            "GITLAB_REGISTRY_TOKEN",
            ConcurrentStableDict({"scopes": ["read_registry"], "expires_at": "2027-12-10", "revoked": False}),
        )
        accepted = check_credentials.judge_payload(
            "GITLAB_REGISTRY_TOKEN",
            ConcurrentStableDict(
                {
                    "scopes": ["api", "read_registry", "write_registry"],
                    "expires_at": "2027-12-10",
                    "revoked": False,
                    "active": True,
                }
            ),
        )

        assert lacking.state == "invalid"
        assert "write_registry" in lacking.detail
        assert "Access Tokens" in lacking.detail
        assert accepted.state == "ok"
        assert accepted.expires_at == "2027-12-10"

    def test_revoked_payload_invalid(self) -> None:
        """已撤销 / 停用的 token 判 invalid（即使 scope 齐全）。"""
        status = check_credentials.judge_payload(
            "GITLAB_API_TOKEN", ConcurrentStableDict({"scopes": ["api"], "expires_at": "", "revoked": True})
        )

        assert status.state == "invalid"
        assert "撤销" in status.detail

    def test_days_left_handles_missing_and_invalid(self) -> None:
        """剩余天数：无到期日 / 非法格式返回 None，正常日期按天数差。"""
        assert check_credentials.days_left("") is None
        assert check_credentials.days_left("not-a-date") is None
        assert check_credentials.days_left("2026-12-31", date(2026, 12, 11)) == 20


class TestOutputTables(UnitCase):
    """输出表：巡检状态分级与「绝不回显凭据值」。"""

    def test_expiry_table_marks_expiring_and_expired(self) -> None:
        """巡检表状态：正常 / 临期 / 已过期 / 失效（固定基准日期，不随运行时钟漂移）。"""
        rows = ConcurrentStableList(
            [
                check_credentials.TokenStatus("A", "ok", "有效", ConcurrentStableList(["api"]), "2027-12-10"),
                check_credentials.TokenStatus("B", "ok", "有效", ConcurrentStableList(["api"]), "2026-12-31"),
                check_credentials.TokenStatus("C", "ok", "有效", ConcurrentStableList(["api"]), "2026-12-01"),
                check_credentials.TokenStatus("D", "invalid", "失效", ConcurrentStableList(), ""),
            ]
        )

        table = check_credentials.format_expiry_table(rows, 30, date(2026, 12, 11))

        assert "正常" in table
        assert "临期" in table
        assert "已过期" in table
        assert "失效" in table
        assert "A | 2027-12-10 | 364 | 正常" in table
        assert "B | 2026-12-31 | 20 | 临期" in table
        assert "C | 2026-12-01 | -10 | 已过期" in table
        assert "D | - | - | 失效" in table

    def test_status_table_never_leaks_token_value(self) -> None:
        """自检表只输出来源 / 状态 / scope / 到期日，绝不回显凭据值。"""
        secret = "glpat-this-must-not-appear"
        rows = ConcurrentStableList(
            [
                check_credentials.TokenStatus(
                    "GITLAB_API_TOKEN", "ok", "有效", ConcurrentStableList(["api"]), "2027-12-10"
                )
            ]
        )

        table = check_credentials.format_status_table(rows, ConcurrentStableDict({"GITLAB_API_TOKEN": ".env"}))

        assert secret not in table
        assert "GITLAB_API_TOKEN" in table


class TestDeployHelpers(UnitCase):
    """部署前置辅助：`-jobs` 服务标识期望值与产品账号清单。"""

    def test_expected_service_identity_for_jobs_and_plain(self) -> None:
        """`-jobs` 块的服务标识等于所属服务；普通块等于自身。"""
        assert release._expected_service_identity("platform-jobs") == "platform"
        assert release._expected_service_identity("identity") == "identity"
        assert release._expected_service_identity("event-worker") == "event-worker"

    def test_identity_problems_ignore_infrastructure_blocks(self) -> None:
        """只校验平台服务与其 `-jobs` 块；基础设施 / 组合角色块不参与（真机误报修正）。"""
        blocks = ConcurrentStableDict(
            {
                "platform": ConcurrentStableDict(
                    {"environment": ConcurrentStableDict({"BMS_APP__SERVICE": "platform"})}
                ),
                "platform-jobs": ConcurrentStableDict({"environment": ConcurrentStableDict({})}),
                "identity": ConcurrentStableDict({"environment": ConcurrentStableDict({"BMS_APP__SERVICE": "tenant"})}),
                "mysql": ConcurrentStableDict({"environment": ConcurrentStableDict({})}),
                "event-worker": ConcurrentStableDict({"environment": ConcurrentStableDict({})}),
            }
        )

        problems = release._service_identity_problems(blocks, ConcurrentStableList(["platform", "identity", "tenant"]))

        assert len(problems) == 2
        assert any("platform-jobs" in item and "缺" in item for item in problems)
        assert any("identity" in item and "应为 'identity'" in item for item in problems)
        assert not any("mysql" in item or "event-worker" in item for item in problems)

    def test_product_accounts_merges_env_and_cli_and_deduplicates(self) -> None:
        """产品账号清单取 `.env` + CLI 并去重保序。"""
        env = ConcurrentStableDict({"BMS_PRODUCT_ACCOUNTS": "mdm_app, msg_app"})

        accounts = release._product_accounts(env, ConcurrentStableList(["msg_app", "biz_app"]))

        assert list(accounts) == ["mdm_app", "msg_app", "biz_app"]

    def test_product_accounts_rejects_illegal_identifier(self) -> None:
        """账号名含非法字符即报错（防 SQL 拼接注入）。"""
        with pytest.raises(RuntimeError):
            release._product_accounts(ConcurrentStableDict({"BMS_PRODUCT_ACCOUNTS": "mdm_app;DROP"}), None)
