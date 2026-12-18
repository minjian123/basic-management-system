"""测试运行模型边界护栏反例（Kiwi 3555）：本仓规则段下旧装配 / 系统档替身 / 本地复位确实拦得住。

口径同 `test_guard_premises`：用**预检实际加载的那份 `engkit.toml`** 跑反例——规则段被改宽
（如删掉旧装配符号、把系统档方法判据拿掉）时 engkit 内置自测不会红，只有仓侧反例会红。

覆盖：S1 旧装配符号 / 旧辅助模块导入 / 旧排障开关硬禁零豁免；S2 系统档 HTTP 方法与系统档宿主 /
基座模块 / 测试模块顶层禁止替身与本地全局复位；局部单元 / 组件直调方法、替身定义模块、纯字符串
提及不误判；真实仓全量扫描零违规；薄包装脚本自测可跑。
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from engkit.base import test_system as guard
from engkit.config import Config, load

from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3555)

_REPO_ROOT = Path(__file__).resolve().parents[5]
"""仓根（`backend/libs/bms_core/tests/testing/x.py` 向上五级）。"""

_TEST_FILE = "backend/services/demo/tests/test_demo.py"
"""测试文件相对路径（方法级判定载体）。"""

_SYSTEM_FILE = "backend/tests_support/case_providers.py"
"""系统档宿主模块相对路径。"""

_ALLOW_FILE = "backend/tests_support/component_app.py"
"""替身定义 / 局部组件壳模块相对路径。"""


class _GuardCase(UnitCase):
    """反例共用：加载本仓规则段并扫描一段源码。"""

    def rules(self) -> guard.TestSystemRules:
        """取本仓 `[rules.test_system]`。

        Returns:
            guard.TestSystemRules: 规则段（预检用的同一份）。

        Raises:
            AssertionError: 规则段缺失（说明 `engkit.toml` 结构变了）。
        """
        config: Config = load(_REPO_ROOT / "engkit.toml")
        rule = config.test_system_rules
        assert rule is not None, "engkit.toml 缺 [rules.test_system]，护栏无法生效"
        return rule

    def scan(self, source: str, rel_path: str = _TEST_FILE) -> str:
        """按仓规则扫描一段源码并拼接规则码。

        Args:
            source: 源码文本。
            rel_path: 相对仓根路径（决定测试文件 / 系统模块分类）。

        Returns:
            str: 命中规则码（按出现顺序逗号拼接；无命中为空串）。
        """
        hits = guard.scan_hits(rel_path, source, self.rules())
        return ",".join(hit.code for hit in hits)


class TestOldModelHardBan(_GuardCase):
    """S1 旧装配 / 旧夹具 / 旧排障开关硬禁、零豁免。"""

    async def test_old_assembly_symbols_and_imports_blocked(self) -> None:
        """旧装配符号、旧辅助模块导入、旧排障开关均被拦。"""
        assert self.scan("def test_a():\n    assembled_system()\n") == "S1"
        assert self.scan("async def test_a(self):\n    await in_process_service_calls('x')\n") == "S1"
        assert self.scan("from tests_support import app_state\n") == "S1"
        assert self.scan("from bms_core.testing.fixtures import ensure_shared_db\n") == "S1"
        assert self.scan("import tests_support.permission_grants\n") == "S1"
        env_subscript = 'import os\n\n\ndef test_a():\n    os.environ["BMS_TEST_ASSEMBLED"] = "1"\n'
        assert self.scan(env_subscript) == "S1"
        env_setenv = 'def test_a(monkeypatch):\n    monkeypatch.setenv("BMS_TEST_FAKE_TENANT", "1")\n'
        assert self.scan(env_setenv) == "S1"

    async def test_old_symbol_banned_even_in_allow_file(self) -> None:
        """替身定义模块的白名单不放过旧装配符号（S1 零豁免）。"""
        source = "def build():\n    assembled_system()\n"
        assert self.scan(source, _ALLOW_FILE) == "S1"


class TestSystemBoundarySubstitution(_GuardCase):
    """S2 系统档替身 / 本地全局复位按方法级与模块边界判定。"""

    async def test_system_http_method_using_substitutes_blocked(self) -> None:
        """系统档 HTTP 方法内引用替身 / 本地复位即拦。"""
        fake_http = "async def test_a(self):\n    await self.http.get('/x')\n    FakeTenantSource()\n"
        assert self.scan(fake_http) == "S2"
        service_http = (
            "async def test_a(self):\n"
            "    async with service_http('txn') as client:\n"
            "        await client.get('/x')\n"
            "    install_fake_redis_client()\n"
        )
        assert self.scan(service_http) == "S2"
        reset_http = "async def test_a(self):\n    self.http.post('/x')\n    reset_permission_cache_store()\n"
        assert self.scan(reset_http) == "S2"

    async def test_system_module_or_top_level_using_substitutes_blocked(self) -> None:
        """系统档宿主 / 基座模块与测试模块顶层引用替身同样被拦。"""
        assert self.scan("def build():\n    install_fake_redis_client()\n", _SYSTEM_FILE) == "S2"
        assert self.scan("FAKE = FakeTenantSource()\n") == "S2"

    async def test_local_component_and_allow_file_not_flagged(self) -> None:
        """局部单元 / 组件直调方法、替身定义模块与纯字符串提及不误判。"""
        local_unit = "def test_a():\n    reset_permission_cache_store()\n"
        assert self.scan(local_unit) == ""
        local_component = "async def test_a(self):\n    return FakeTenantSource()\n"
        assert self.scan(local_component) == ""
        allow_source = "def build():\n    return FakeTenantSource()\n"
        assert self.scan(allow_source, _ALLOW_FILE) == ""
        prose = 'NOTE = "assembled_system / FakeTenantSource / BMS_TEST_ASSEMBLED"\n'
        assert self.scan(prose) == ""


class TestGuardSelfCheckAndRepoScan(_GuardCase):
    """内置自测、真实仓全量扫描与薄包装脚本。"""

    async def test_builtin_self_test_passes(self) -> None:
        """engkit 内置判定向量按本仓规则段全部通过。"""
        assert guard.self_test(self.rules()) == 0

    async def test_repo_full_scan_clean(self) -> None:
        """真实仓全量扫描零违规（旧模型无残留）。"""
        config: Config = load(_REPO_ROOT / "engkit.toml")
        assert guard.run(config) == 0

    async def test_wrapper_script_self_test(self) -> None:
        """薄包装脚本 `--self-test` 可执行且退出码 0。"""
        script = _REPO_ROOT / "scripts" / "tools" / "base_check" / "check_test_system.py"
        proc = subprocess.run(
            [sys.executable, str(script), "--self-test"],
            cwd=str(_REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0
        assert "check_test_system self-test" in proc.stdout
