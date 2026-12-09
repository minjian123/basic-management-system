"""内容检索工具测试夹具。

按指定工作区加载一份独立模块实例：模块级的检索根与索引路径在导入时解析，
因此每个用例用临时目录 + 独立环境变量，互不干扰。
"""

import importlib.util
import sys
import uuid
from pathlib import Path

import pytest

MODULE_PATH = Path(__file__).resolve().parents[1] / "search_mcp.py"


def load_module(monkeypatch, root: Path, db: Path):
    """按 `root` / `db` 加载一份模块实例。

    强制禁用自动重建（`SEARCH_NO_AUTOBUILD`）并校验索引路径落在临时目录：
    测试**任何情况下**都不得写真实工作区索引（那是分钟级操作，且会污染检索结果）。
    """
    monkeypatch.setenv("SEARCH_ROOT", str(root))
    monkeypatch.setenv("SEARCH_DB", str(db))
    monkeypatch.setenv("SEARCH_NO_AUTOBUILD", "1")
    name = f"search_mcp_{uuid.uuid4().hex}"
    spec = importlib.util.spec_from_file_location(name, MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    resolved = module.DB.resolve()
    assert resolved.is_relative_to(db.resolve().parent), f"索引路径越界：{resolved}"
    return module


@pytest.fixture()
def plain(monkeypatch, tmp_path):
    """未建索引的模块实例（只测纯函数）。"""
    root = tmp_path / "ws"
    root.mkdir()
    return load_module(monkeypatch, root, tmp_path / "index.db")
