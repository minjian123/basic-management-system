"""内容检索工具纯函数与口径回归。

覆盖点（对应《内容检索工具部署使用说明》§7 的设计）：
- 结构化抽取：标题 / 摘要 / 面包屑 / 精确标识 / 注释
- 查询语法：多词 AND、`|` 或、`-` 排除、`*` 前缀、驼峰整词变体
- 范围与过滤：工作区成员解析、可见文件过滤原因
- 索引维护：增量增删改、重建原子性、结构版本校验
- 自检与诊断：`--check` 越界判定、`--stats` 口径计数

用例用临时工作区夹具，不读真实工作区内容；需要 ripgrep（文件集来源）。
运行：`python3 -m pytest -o addopts="" scripts/tools/search/tests`
"""

import json
import shutil
import sqlite3
import sys
from pathlib import Path

import pytest

from conftest import load_module

pytestmark = pytest.mark.skipif(shutil.which("rg") is None, reason="需要 ripgrep（索引文件集取自 rg --files）")


def make_workspace(base: Path) -> Path:
    """造一个最小工作区：文档、代码、测试夹具、vendor、依赖目录、超大文件、第二仓。"""
    root = base / "ws"
    root.mkdir()
    (root / ".ignore").write_text("!bms/\n!msg/\n", encoding="utf-8")
    (root / ".gitignore").write_text("/*\n", encoding="utf-8")
    (root / "bms/文档/设计").mkdir(parents=True)
    (root / "bms/文档/设计/权限计算.md").write_text(
        "# 权限计算\n\n> 权限计算把角色与资源折算成最终权限集合。\n\n"
        "[设计](x) › [架构](y) › 权限计算\n\n"
        "## 计算口径\n\n依赖 `RBACService` 与 `BaseCollection`，回滚夹具只在测试里出现。\n",
        encoding="utf-8",
    )
    (root / "bms/app").mkdir(parents=True)
    (root / "bms/app/rbac.py").write_text(
        '"""RBAC 服务：权限计算入口。"""\n\n\n'
        "class RBACService:\n"
        '    """权限计算服务。\n\n    全量重算与增量重算共用一套口径。\n    """\n\n'
        "    # 权限计算前置：校验租户标识\n"
        "    def recompute(self, tenant: str) -> None:\n        pass\n",
        encoding="utf-8",
    )
    (root / "bms/app/base.py").write_text(
        '"""集合基类。"""\n\n\nclass BaseCollection:\n    """插入序并发集合基类。"""\n',
        encoding="utf-8",
    )
    (root / "bms/app/最新latest.md").write_text("# 无关文档\n\n这里没有检索目标词。\n", encoding="utf-8")
    (root / "bms/tests").mkdir()
    (root / "bms/tests/test_x.py").write_text('"""测试夹具。"""\n\n# 权限计算\n', encoding="utf-8")
    (root / "bms/app/vendor").mkdir()
    (root / "bms/app/vendor/lib.js").write_text("// 权限计算 vendor\n", encoding="utf-8")
    (root / "bms/node_modules").mkdir()
    (root / "bms/node_modules/x.js").write_text("// 权限计算 依赖\n", encoding="utf-8")
    (root / "bms/big.txt").write_text("权限计算" + "x" * 2_100_000, encoding="utf-8")
    (root / "msg").mkdir()
    (root / "msg/README.md").write_text(
        "# msg 产品\n\n> 消息产品说明。\n\n## 权限码\n\nmsg:query。\n", encoding="utf-8"
    )
    return root


@pytest.fixture()
def ws(tmp_path, monkeypatch):
    """已建好索引的最小工作区（返回模块实例与工作区根）。"""
    root = make_workspace(tmp_path)
    module = load_module(monkeypatch, root, tmp_path / "index.db")
    assert module.update_index(rebuild=True)["total"] > 0
    return module, root


def test_parse_doc_fields(plain):
    """文档：标题 / 摘要 / 面包屑 / 小标题 / 行内代码与点分标识进精确标识。"""
    content = (
        "# 检索验证\n\n> 一句话摘要。\n\n[甲](a) › [乙](b) › 检索验证\n\n"
        "## 小节一\n\n提到 `RBACService` 与 `msg.query`。\n"
    )
    meta = plain.parse_doc(content)
    assert meta["title"] == "检索验证"
    assert meta["abstract"] == "一句话摘要。"
    assert "›" in meta["crumb"]
    assert "小节一" in meta["heads"]
    assert "RBACService" in meta["idents"]
    assert "msg.query" in meta["idents"]


def test_parse_code_idents_and_comments(plain):
    """代码：声明名进精确标识；模块文档串作摘要；方法文档串与注释进注释列。"""
    meta = plain.parse_code(
        '"""模块说明。"""\n\n'
        "class DemoService:\n"
        '    """方法文档串。"""\n\n'
        "    # 行注释\n"
        "    def run(self) -> None:\n        pass\n",
        ".py",
    )
    assert "DemoService" in meta["idents"]
    assert "run" in meta["idents"]
    assert meta["abstract"] == "模块说明。"
    assert "方法文档串" in meta["comments"]
    assert "行注释" in meta["comments"]


def test_build_match_syntax(plain):
    """查询语法：默认 AND、`|` 或、`-` 排除、`*` 前缀、驼峰整词变体。"""
    both = plain.build_match("权限 计算")
    assert '"权限"' in both and '"计算"' in both and " AND " in both and " OR " not in both
    assert " OR " in plain.build_match("权限|租户")
    # 领域整词（术语表「租户隔离」）：严格口径只认整词，放宽口径才补「租户 AND 隔离」
    assert " AND " not in plain.build_match("租户隔离", expand=False)
    assert " AND " in plain.build_match("租户隔离")
    assert "NOT" in plain.build_match("权限 -夹具")
    assert '"权限"*' in plain.build_match("权限*")
    camel = plain.build_match("RBACService")
    assert '"rbacservice"' in camel and '"rbac" AND "service"' in camel
    assert plain.build_match("!!") == ""


def test_workspace_members(plain, tmp_path):
    """成员清单：只收 `.ignore` / `.gitignore` 里 `!<目录>/` 的目录名。"""
    root = tmp_path / "m"
    root.mkdir()
    (root / ".ignore").write_text("!bms/\n!msg/\n!*.md\n", encoding="utf-8")
    (root / ".gitignore").write_text("/*\n!/scripts/\n", encoding="utf-8")
    assert set(plain.workspace_members(root)) == {"bms", "msg", "scripts"}


def test_classify_filters(plain):
    """过滤原因：依赖段 / 扩展名 / 文件级规则 / 工具自身数据各归其因。"""
    assert plain.classify("bms/node_modules/x.js").startswith("兜底段")
    assert plain.classify("bms/app/vendor/lib.js").startswith("兜底段")
    assert plain.classify("bms/logo.png") == "扩展名不在文本白名单"
    assert plain.classify("bms/app/打包.min.js") == "文件级规则（压缩库/字体/发布产物）"
    assert plain.classify("bms/app/rbac.py") == ""
    assert plain.classify("bms/scripts/tools/search/术语表.txt") == "检索工具自身数据（术语表/评测脚本）"
    assert plain.classify("bms/scripts/tools/search/bench.py") == "检索工具自身数据（术语表/评测脚本）"
    assert plain.classify("bms/scripts/tools/search/search_mcp.py") == ""


def test_index_and_search_ordering(ws):
    """索引可用：精确标识排前、路径列不误中、或/覆盖度/仓过滤生效。"""
    module, _ = ws
    top = module.search("RBACService", limit=5)
    assert top, "精确标识查询应有结果"
    assert top[0]["path"] == "bms/app/rbac.py"
    assert "idents" in str(top[0]["matched_fields"])
    assert top[0]["repo"] == "bms"

    hits = module.search("test", limit=5)
    assert hits[0]["path"] == "bms/tests/test_x.py"
    assert all("latest" not in row["path"] for row in hits)

    or_rows = module.search("权限|租户", limit=5)
    assert or_rows and all(row["match_mode"] == "any" for row in or_rows)

    # 多词默认放宽为「任一命中」+ 覆盖度加权：只命中部分词的标 parts，不再整条丢掉
    relaxed = module.search("权限 完全不存在的词", limit=5)
    assert relaxed and all(row["match_mode"] == "parts" for row in relaxed)

    only_msg = module.search("权限", repo="msg", limit=5)
    assert [row["path"] for row in only_msg] == ["msg/README.md"]

    # 零命中不崩（归一化前先判空）：严格与放宽口径都查不到时返回空列表
    assert module.search("完全没有的词汇xyz", limit=5).to_list() == []


def test_check_and_out_of_scope(ws):
    """自检：正常通过；索引里出现越界顶层目录时判不一致并点名。"""
    module, _ = ws
    ok, info = module.check()
    assert ok, info
    assert info["schema_version"] == module.SCHEMA_VERSION

    con = sqlite3.connect(str(module.DB))
    con.execute(
        "INSERT INTO files(path,repo,kind,ext,title,abstract,crumb,idents,mtime,size)"
        " VALUES('外来仓/x.md','外来仓','doc','.md','','','','',0,0)"
    )
    con.commit()
    con.close()
    ok2, info2 = module.check()
    assert not ok2
    assert info2["out_of_scope"] == 1
    assert info2["out_of_scope_dirs"] == ["外来仓"]


def test_incremental_add_change_remove(ws):
    """增量：新增 / 改动 / 删除各计一次，总量正确。"""
    module, root = ws
    before = module.update_index()["total"]

    extra = root / "bms/app/新增.py"
    extra.write_text('"""新增文件。"""\n\ndef added() -> None:\n    pass\n', encoding="utf-8")
    assert module.update_index()["added"] == 1

    extra.write_text('"""新增文件（改）。"""\n\ndef added() -> None:\n    pass\n', encoding="utf-8")
    assert module.update_index()["changed"] == 1

    extra.unlink()
    assert module.update_index()["removed"] == 1
    assert module.update_index()["total"] == before


def test_rebuild_is_atomic(ws, monkeypatch):
    """重建中断：旧索引保持可用（临时库清理），不会出现残缺索引。"""
    module, _ = ws
    before = module.check()[1]["indexed"]

    def boom(*_args, **_kwargs):
        raise RuntimeError("模拟中断")

    monkeypatch.setattr(module, "iter_files", boom)
    with pytest.raises(RuntimeError):
        module.update_index(rebuild=True)
    monkeypatch.undo()

    after = module.check()[1]["indexed"]
    assert after == before
    assert not module.DB.with_name(module.DB.name + ".building").exists()


def test_schema_version_guard(ws):
    """结构版本不符：明确提示 --rebuild，而不是静默缺列。"""
    module, _ = ws
    con = sqlite3.connect(str(module.DB))
    con.execute("UPDATE meta SET value='99' WHERE key='schema_version'")
    con.commit()
    con.close()
    with pytest.raises(SystemExit) as exc:
        module.update_index()
    assert "--rebuild" in str(exc.value)


def test_no_autobuild_without_index(plain):
    """测试环境禁用自动重建：无索引时明确报错，绝不静默重建（分钟级、且会写真实索引）。"""
    with pytest.raises(SystemExit) as exc:
        plain.search("权限")
    assert "--rebuild" in str(exc.value)


def test_rg_missing_hint(plain, monkeypatch):
    """缺少 ripgrep：直接给出各平台安装命令，且不静默退回 os.walk（口径不同源）。"""
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    with pytest.raises(SystemExit) as exc:
        plain.rg_files()
    message = str(exc.value)
    assert "winget" in message
    assert "brew" in message
    assert "apt" in message


def test_stats_reports_scan_and_index(ws):
    """诊断：给出 rg 可见 / 可入索引 / 过滤原因与索引分布。"""
    module, _ = ws
    info = module.stats()
    scan = info["scan"]
    assert scan["rg_visible"] > scan["eligible"]
    assert scan["oversized"] == 1
    assert any("兜底段" in reason for reason in scan["filtered"])
    assert info["index"]["schema_version"] == module.SCHEMA_VERSION
    assert info["index"]["files"] == scan["eligible"]
    assert info["index"]["by_repo"]["bms"] > 0


def test_jsonable_handles_nested_collections(plain):
    """`--json` 出口：列表 / 映射 / 嵌套 `also` 都能序列化。

    回归：曾用 `hasattr(to_dict)` 判类型，而 `ConcurrentStableList` 也有 `to_dict`
    （调用即抛 TypeError），导致 `--json` 查询整条链路必崩。
    """
    rows = plain.ConcurrentStableList(
        [plain.ConcurrentStableDict({"path": "a.md", "also": plain.ConcurrentStableList(["b.md", "c.md"])})]
    )
    assert plain._jsonable(rows) == [{"path": "a.md", "also": ["b.md", "c.md"]}]


def test_cli_json_query(ws, monkeypatch, capsys):
    """CLI 出口回归：`-q ... --json` 输出合法 JSON 且结构正确。"""
    module, _ = ws
    monkeypatch.setattr(sys, "argv", ["search_mcp.py", "-q", "RBACService", "--json", "-n", "3"])
    assert module.main() == 0
    rows = json.loads(capsys.readouterr().out)
    assert rows and rows[0]["path"] == "bms/app/rbac.py"
    assert "match_mode" in rows[0]
    assert "id" not in rows[0], "内部 rowid 不应出现在输出里"

    monkeypatch.setattr(sys, "argv", ["search_mcp.py", "--check", "--json"])
    assert module.main() == 0
    info = json.loads(capsys.readouterr().out)
    assert info["indexed"] == info["actual"]
    assert info["sensitive"] == 0


def test_check_sensitive_guard(ws):
    """自检：凭据 / 私钥进了索引就判失败并点名（不依赖 .ignore 恰好挡住）。"""
    module, _ = ws
    assert module._is_sensitive("bms/deploy/.env")
    assert module._is_sensitive("bms/bms文档/用户文档/本地资源.md")
    assert module._is_sensitive("bms/deploy/cert.pem")
    assert not module._is_sensitive("bms/deploy/.env.example")

    con = sqlite3.connect(str(module.DB))
    con.execute(
        "INSERT INTO files(path,repo,kind,ext,title,abstract,crumb,idents,mtime,size)"
        " VALUES('bms/deploy/.env','bms','other','','','','','',0,0)"
    )
    con.commit()
    con.close()
    ok, info = module.check()
    assert not ok
    assert info["sensitive"] == 1
    assert info["sensitive_samples"] == ["bms/deploy/.env"]


def test_snippet_highlights(ws):
    """片段高亮：命中词包粗体，大小写不敏感。"""
    module, _ = ws
    text = module.snippet("bms/app/rbac.py", "rbacservice")
    assert "**RBACService**" in text
