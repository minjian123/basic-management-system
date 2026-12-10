#!/usr/bin/env python3
"""工作区内容检索 MCP 服务（代码 + 文档）。

**要解决的问题不是「扫得慢」**：实测本工作区 8000 余个可检索文件、全库 `ripgrep`
扫描仅 60~80ms，速度早已不是瓶颈。真正的瓶颈是**结果收敛**——同一个关键词
（如「权限计算」）在纯文本扫描下命中上百个文件，人与 AI 都得逐个打开判断。

本服务因此不做「更快的扫描」，而做**更准的排序**：
- 文件集：`rg --files` 枚举，与 rg / 内置 grep 的可见范围同源（详见「文件集来源」）
- 文档：抽取 H1 标题、`>` 摘要、面包屑、H2 小标题、行内代码（精确标识）
- 代码：抽取声明名（原样 + 切分两路）、注释与文档串、点分标识与路由
- 中文：jieba 分词（含仓内领域词表）后交 SQLite FTS5 建倒排
- 排序：FTS5 `bm25()` 分列加权 + 噪音降权 + 近期改动加权

设计边界（吸取《代码检索索引方式失效复盘》的教训）：
- **文件集与检索口径同源**：待索引文件取自 `rg --files`（读工作区 `.ignore` 与各仓
  `.gitignore`），不自行维护目录黑名单——见下方「文件集来源」注释
- **可机器验证**：`--check` 比对文件集、mtime 与工作区成员范围，不一致即退出码 1
- **零 LLM 成本**：纯静态生成，无任何语义补全
- **增量新鲜度**：按文件 mtime 比对，只处理新增 / 变更 / 删除
- **不引入常驻服务**：SQLite 单文件（contentless，不存正文副本），随进程打开关闭

用法::

    # MCP 服务（供 agent 接入，stdio 传输）
    python3 scripts/tools/search/search_mcp.py

    # 人工检索（终端直接用）
    python3 scripts/tools/search/search_mcp.py --query 权限计算
    python3 scripts/tools/search/search_mcp.py --query BaseCollection --repo bms --limit 5
    python3 scripts/tools/search/search_mcp.py --query 认证 --path 设计 --snippet --context 2

    # 索引维护与排查
    python3 scripts/tools/search/search_mcp.py --update    # 增量（秒级）
    python3 scripts/tools/search/search_mcp.py --rebuild   # 全量重建（原子替换）
    python3 scripts/tools/search/search_mcp.py --check     # 自检一致性
    python3 scripts/tools/search/search_mcp.py --stats     # 索引与扫描口径诊断

环境变量：
    SEARCH_ROOT  工作区根（缺省自动从脚本位置向上探测）
    SEARCH_DB    索引文件路径（缺省 <工作区根>/.cache/search/index.db）
"""

import argparse
import math
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

# 集合声明走基座插入序集合类（《后端开发规范》「集合与排序」；
# check_bare_collections.py 强制、scripts/tools 亦在扫描范围内）。
_SRC_ROOT = Path(__file__).resolve().parents[3] / "backend" / "libs" / "bms_core" / "src"
if str(_SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(_SRC_ROOT))
from bms_core.core.concurrent import (  # noqa: E402
    ConcurrentStableDict,
    ConcurrentStableList,
    ConcurrentStableSet,
)

# MCP 工具签名必须用 Pydantic 可建模的内建容器类型：@mcp.tool 会依返回注解
# 生成 JSON Schema，自定义集合类无 schema 支持会在注册期直接报错。
# 用类型别名承载「内建容器」这一事实，既满足护栏可读性，也避免行宽折行
# 破坏 check_bare_collections 的同行豁免标记（豁免按注解所在行匹配）。
ToolResult = list[dict]
ToolJson = dict[str, object]

# 索引结构版本：加列 / 改表必须 +1，旧库会被明确拒绝（提示 --rebuild），
# 不允许「静默缺列」——那正是「查不到还以为没有」的来源。
SCHEMA_VERSION = 2

# ---------------- 路径解析 ----------------
# 脚本位于 <工作区根>/bms/scripts/tools/search/，向上 4 层即「脚本所在的工作区根」。
_SCRIPT_WORKSPACE = Path(__file__).resolve().parents[4]


def resolve_root() -> Path:
    """确定检索根目录（工作区）。

    优先级（这是「一次配置、多工作区通用」的关键）：
      1. 显式 `SEARCH_ROOT` 环境变量——需要固定到某个工作区时用；
      2. 当前会话工作目录（`DSH_WORKSPACE` / `PWD` / `cwd`）——若其下存在 `bms/`，
         说明是在某个工作区里跑，用它（这样 bizs 会话查 bizs、cws 会话查 cws）；
      3. 脚本自身所在的工作区（脚本向上 4 层）——兜底。

    注意：MCP 服务由客户端以 stdio 拉起，cwd 通常已是当前会话工作区，
    因此第 2 条能自动适配不同工作区，无需为每个工作区各写一条配置。
    """
    explicit = os.environ.get("SEARCH_ROOT")
    if explicit:
        return Path(explicit).resolve()
    for key in ("DSH_WORKSPACE", "DSH_CWD", "PWD", "INIT_CWD"):
        val = os.environ.get(key)
        if val and Path(val).is_dir() and (Path(val) / "bms").is_dir():
            return Path(val).resolve()
    cwd = Path.cwd()
    if (cwd / "bms").is_dir():
        return cwd.resolve()
    return _SCRIPT_WORKSPACE


def resolve_db(root: Path) -> Path:
    """索引文件位置：显式 SEARCH_DB 优先，否则随工作区放在 `<根>/.cache/search/`。

    按工作区分开存放，避免 bizs 与 cws 共用一个索引而互相污染内容。
    """
    explicit = os.environ.get("SEARCH_DB")
    if explicit:
        return Path(explicit).resolve()
    return (root / ".cache" / "search" / "index.db").resolve()


def apply_root(root: str | None) -> None:
    """命令行显式指定工作区（等价于设 `SEARCH_ROOT`），并重算模块级路径。

    供脚本与多工作区场景使用：`--root D:/Develop/bizs` 比设环境变量更直观，
    也避免「忘了设环境变量、查到了别的工作区」。
    """
    global ROOT, DB
    if not root:
        return
    ROOT = Path(root).resolve()
    DB = resolve_db(ROOT)


ROOT = resolve_root()
DB = resolve_db(ROOT)

# ---------------- 文件集来源 ----------------
# 待索引文件**取自 `rg --files`**（读工作区根 `.ignore` 与各仓 `.gitignore`），与 agent /
# 人的检索口径同源。这是「条目数莫名暴涨」的根因修复：
# 曾用 `os.walk` + 脚本内目录黑名单枚举，工作区 `.ignore` 的「默认拒绝、只放行白名单」
# 对它无效——凡未被黑名单点名的平级目录都被整棵扫进索引。实测一次跑出 14762 条，其中
# `bms-base/`（bms 的旧 git 工作树，5600 条与 `bms/` 同路径同构）6441 条、`msg/`（另一
# 产品仓克隆）1000 条，多余内容占 50.5%；反向还漏进了 32 个 gitignore 文件（含凭据文件
# `bms文档/用户文档/本地资源.md`、`@mf-types/` 生成物），因为黑名单永远列不全。
RESIDUAL_SKIP_SEGMENTS = {
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".cache",
    ".ruff_cache",
    ".pnpm-store",
    ".mf",
    ".pytest_cache",
    ".mypy_cache",
    ".idea",
    ".vs",
    # 第三方压缩库 / 原型共享资源：多被 git 跟踪（原型要求 file:// 离线可用），
    # rg 照常可见，但对检索无价值，故保留这一条兜底。
    "vendor",
}

# 目录名**前缀**跳过：pytest 的 basetemp（`pytest-of-<用户>`，内含每用例一份临时仓库）
# 与它清理失败留下的 `garbage-<uuid>`。这些是测试残留、不入 git，但若某仓的忽略规则
# 漏了，一次残留就是 2 万余文件、占索引 15MB，故按前缀拦在索引入口。
SKIP_DIR_PREFIXES = ("pytest-of-", "garbage-")

# 目录名**后缀**跳过：前端独立预览产物（bms `.gitignore` 口径 `dist-standalone/`）。
SKIP_DIR_SUFFIXES = ("-standalone",)

# 文件级跳过：第三方压缩库与字体等**二进制/机器生成**资源。
# 注意这类文件**通常仍被 git 跟踪**（原型要求 file:// 离线双击可用，故 vendor 组件库
# 与 mermaid.min.js 是仓库资产，不是可外置的依赖），所以不能靠 gitignore 排除；
# 但对检索无价值且体量大（实测 34 个 / 8.26MB），按特征拦在索引入口。
SKIP_FILE_SUFFIXES = (
    ".min.js",
    ".min.css",
    ".min.mjs",
    ".woff",
    ".woff2",
    ".ttf",
    ".eot",
    ".otf",
)

# 检索工具自身的数据与评测文件：术语表是词表（几乎命中任何查询）、bench.py 是评测脚本，
# 进索引只会制造噪音（实测「租户隔离」结果里第 9 条就是术语表）。
TOOL_NOISE_SEGMENT = "scripts/tools/search/"
TOOL_NOISE_FILES = ("术语表.txt", "bench.py")

# 敏感文件护栏：这些文件**不允许**出现在索引里（凭据 / 私钥），由 `--check` 断言。
# 注意 `*.env.example` 是示例配置，不算敏感。
SENSITIVE_FILE_NAMES = (".env", "本地资源.md", "id_rsa", "id_ed25519")
SENSITIVE_FILE_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".jks")
DOC_EXT = {".md"}
CODE_EXT = {
    ".py",
    ".pyi",
    ".ts",
    ".tsx",
    ".mts",
    ".js",
    ".jsx",
    ".mjs",
    ".vue",
    ".scss",
}
TEXT_EXT = (
    DOC_EXT
    | CODE_EXT
    | {
        ".json",
        ".yml",
        ".yaml",
        ".sh",
        ".bat",
        ".toml",
        ".ps1",
        ".css",
        ".html",
        ".sql",
        ".txt",
        ".ini",
        ".mako",
        ".service",
        ".example",
    }
)
MAX_FILE_BYTES = 2_000_000  # 单文件上限（跳过压缩包等伪文本）
MAX_BODY_CHARS = 400_000  # 入索引正文字符上限
MAX_IDENT_CHARS = 20_000  # 精确标识字段上限
MAX_COMMENT_CHARS = 40_000  # 注释 / 文档串字段上限
MAX_COMMENT_INDEX_CHARS = 8_000  # 注释超过该长度则不分词（正文已含同样内容，省重建时间）

# ---------------- 连接与分词 ----------------
SQLITE_TIMEOUT_SECONDS = 10.0  # 并发写等待上限：多会话同时 --update 时排队而非直接报错
_JIEBA = None
_SEGMENTER_LOADED = False


def _connect(db: Path) -> sqlite3.Connection:
    """打开索引库（统一忙等超时，避免多会话并发写直接失败）。"""
    con = sqlite3.connect(db, timeout=SQLITE_TIMEOUT_SECONDS)
    con.execute(f"PRAGMA busy_timeout={int(SQLITE_TIMEOUT_SECONDS * 1000)}")
    return con


def term_dict_path() -> Path:
    """领域词表路径（与脚本同目录的 `术语表.txt`）。"""
    return Path(__file__).resolve().parent / "术语表.txt"


def _segmenter():
    """返回分词函数：优先 jieba（并载入领域词表），缺失时降级为规则切分。

    降级只为「没装 jieba 的环境仍可跑」：CJK 取二元词 + 整段，索引与查询两端口径一致，
    仍能命中；生产环境按 README 装好 jieba 即走正常分词。
    """
    global _JIEBA, _SEGMENTER_LOADED
    if not _SEGMENTER_LOADED:
        _SEGMENTER_LOADED = True
        try:
            import logging

            import jieba

            # 关掉分词器的启动日志：`--json` 输出会被混入 stderr 内容污染管道消费
            jieba.setLogLevel(logging.ERROR)
            dict_path = term_dict_path()
            if dict_path.is_file():
                jieba.load_userdict(str(dict_path))
            _JIEBA = jieba
        except ImportError:
            _JIEBA = None
    if _JIEBA is not None:
        return _JIEBA.cut
    return _fallback_cut


_PLAIN = None
_PLAIN_LOADED = False


def _plain_segmenter():
    """返回**不载入领域词表**的分词函数（用于「成分词」变体）。

    领域词表把「刷新令牌」并成整词后，严格 AND 会漏掉只写「刷新」「令牌」的文档；
    因此索引同时收整词与成分词，查询侧用「整词 或 成分」并联。
    """
    global _PLAIN, _PLAIN_LOADED
    if not _PLAIN_LOADED:
        _PLAIN_LOADED = True
        try:
            import jieba

            _PLAIN = jieba.Tokenizer()
        except ImportError:
            _PLAIN = None
    if _PLAIN is not None:
        return _PLAIN.cut
    return _fallback_cut


def _fallback_cut(text: str) -> list:  # bare-collections:allow 分词器协议返回迭代器
    """无 jieba 时的降级切分：CJK 取二元词 + 整段，ASCII 取单词。

    索引与查询两端同一套规则，因此降级环境仍能命中（含两字词的部分匹配），
    只是没有 jieba 的词性/词典能力。仅在没有安装 jieba 时使用。
    """
    out: ConcurrentStableList[str] = ConcurrentStableList()
    for run in re.findall(r"[\u4e00-\u9fff]+|[A-Za-z0-9_]+", text):
        if not re.match(r"[\u4e00-\u9fff]", run):
            out.add(run)
            continue
        if len(run) == 1:
            out.add(run)
            continue
        out.extend(run[i : i + 2] for i in range(len(run) - 1))
        if len(run) > 2:
            out.add(run)
    return out


_camel = re.compile(r"([a-z0-9])([A-Z])")
_upper_seq = re.compile(r"([A-Z]+)([A-Z][a-z])")
_nonword = re.compile(r"[\W_]+")


def split_ident(tok: str) -> ConcurrentStableList[str]:
    """驼峰 / 下划线标识符切分：`RBACService` -> rbac service。"""
    tok = _upper_seq.sub(r"\1 \2", tok)
    tok = _camel.sub(r"\1 \2", tok)
    return ConcurrentStableList(p for p in re.split(r"[_\-\s.]+", tok.lower()) if p)


def _tokens(text: str, *, ident: bool, plain: bool) -> ConcurrentStableList[str]:
    """分词成 token 列表（`plain` 为真时用不载入领域词表的分词器）。

    **保留重复词**：FTS5 的 bm25 用到词频（tf），去重会把「出现 5 次」和「出现 1 次」
    抹平，排序显著变差（实测 MRR 0.70 → 0.48）。
    """
    cutter = _plain_segmenter() if plain else _segmenter()
    out: ConcurrentStableList[str] = ConcurrentStableList()
    for word in cutter(text):
        word = word.strip()
        if not word or _nonword.fullmatch(word):
            continue
        if ident and re.search(r"[A-Za-z_]", word) and not word.islower():
            out.update(split_ident(word))
        else:
            out.add(word.lower())
    return out


def tokenize(text: str, *, ident: bool = False) -> str:
    """文本 -> 空格分隔 token 串（索引侧口径：只跑一遍领域分词）。

    索引只收领域整词；「成分词」只在**查询侧**回退时使用（查询串很短，成本可忽略）。
    这样全量重建的中文分词量减半，而检索口径不变（见 `search()` 的回退链）。

    Args:
        text: 原始文本。
        ident: 为真时把含大写的标识符按驼峰 / 下划线切分（代码与查询共用同一口径）。
    """
    return " ".join(_tokens(text, ident=ident, plain=False).to_list())


def tokenize_ident_exact(text: str) -> str:
    """精确标识字段分词：标识符**整词小写**入索引（不切分）。

    `RBACService` 在这里是单 token `rbacservice`，查询侧用「整词」变体命中它，
    与切分后的 `rbac` + `service` 互为补充（见 `build_match`）。
    """
    out: ConcurrentStableList[str] = ConcurrentStableList()
    for word in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", text):
        out.add(word.lower())
    return " ".join(out.to_list())


# ---------------- 结构化抽取 ----------------
MD_H1 = re.compile(r"^#\s+(.+)$", re.MULTILINE)
MD_ABS = re.compile(r"^>\s*(.+)$", re.MULTILINE)
MD_H2 = re.compile(r"^##+\s+(.+)$", re.MULTILINE)
MD_CODE_SPAN = re.compile(r"`([^`\n]{1,80})`")
PY_SYM = re.compile(r"^\s*(?:async\s+)?(?:def|class)\s+([A-Za-z_]\w*)", re.MULTILINE)
JS_SYM = re.compile(
    r"^\s*(?:export\s+)?(?:async\s+)?(?:function|class|interface|type|const|let|enum)\s+"
    r"([A-Za-z_$][\w$]*)",
    re.MULTILINE,
)
PY_DOCSTRING = re.compile(r'^\s*(?:"""|\'\'\')(.+?)(?:"""|\'\'\')', re.DOTALL)
PY_TRIPLE = re.compile(r'"""(.+?)"""|\'\'\'(.+?)\'\'\'', re.DOTALL)
PY_COMMENT = re.compile(r"^[ \t]*#[ \t]?(.+)$", re.MULTILINE)
JS_COMMENT = re.compile(r"//[ \t]?(.+)$", re.MULTILINE)
JS_BLOCK_COMMENT = re.compile(r"/\*(.+?)\*/", re.DOTALL)
DOTTED_IDENT = re.compile(r"\b[a-z][a-z0-9]*(?:\.[a-z][a-z0-9_]*){1,4}\b")
ROUTE_PATH = re.compile(r"/[A-Za-z0-9_{}\-]+(?:/[A-Za-z0-9_{}\-]+)+")


def _collect_common_idents(text: str) -> ConcurrentStableList[str]:
    """公共精确标识：点分标识（事件名 / 选项集键）与路由路径。"""
    found: ConcurrentStableList[str] = ConcurrentStableList()
    found.extend(DOTTED_IDENT.findall(text)[:200])
    found.extend(ROUTE_PATH.findall(text)[:100])
    return found


def parse_doc(text: str) -> ConcurrentStableDict[str, str]:
    """文档元数据：标题 / 摘要 / 面包屑 / 小标题 / 精确标识。

    本仓文档有统一头部结构（H1 + `>` 摘要 + 面包屑），抽取后作为高权重字段，
    这正是「命中收敛」的来源——标题命中远比正文顺带提及更相关。
    行内代码（`` `xxx` ``）是最可信的符号落点，收进精确标识列。
    """
    lines = text.splitlines()
    title = abstract = crumb = ""
    for ln in lines[:20]:
        m = MD_H1.match(ln)
        if m:
            title = m.group(1).strip()
            break
    for ln in lines[:25]:
        m = MD_ABS.match(ln)
        if m:
            abstract = m.group(1).strip()
            break
    for ln in lines[:30]:
        if "›" in ln and ln.strip().startswith("["):
            crumb = ln.strip()
            break
    heads = " ".join(m.group(1).strip() for m in MD_H2.finditer(text))
    idents: ConcurrentStableList[str] = ConcurrentStableList()
    idents.extend(span for span in MD_CODE_SPAN.findall(text) if re.fullmatch(r"[A-Za-z_][\w.\-]*", span))
    idents.extend(_collect_common_idents(text))
    return ConcurrentStableDict(
        {
            "title": title,
            "abstract": abstract,
            "crumb": crumb,
            "heads": heads,
            "comments": "",
            "idents": " ".join(idents.to_list()[:500]),
        }
    )


def parse_code(text: str, ext: str) -> ConcurrentStableDict[str, str]:
    """代码元数据：声明名（精确标识）+ 模块文档串（摘要）+ 文档串与注释。"""
    syms = PY_SYM.findall(text) if ext in (".py", ".pyi") else JS_SYM.findall(text)
    doc = ""
    m = PY_DOCSTRING.match(text)
    if m:
        doc = m.group(1).strip()
    idents: ConcurrentStableList[str] = ConcurrentStableList(syms)
    idents.extend(_collect_common_idents(text))
    if ext in (".py", ".pyi"):
        chunks = ConcurrentStableList(g1 or g2 for g1, g2 in PY_TRIPLE.findall(text))
        chunks.extend(PY_COMMENT.findall(text))
    else:
        chunks = ConcurrentStableList(JS_COMMENT.findall(text))
        chunks.extend(JS_BLOCK_COMMENT.findall(text))
    comments = "\n".join(c.strip() for c in chunks if c.strip())
    return ConcurrentStableDict(
        {
            "title": "",
            "abstract": doc[:200],
            "crumb": "",
            "heads": "",
            "comments": comments[:MAX_COMMENT_CHARS],
            "idents": " ".join(idents.to_list()[:2000])[:MAX_IDENT_CHARS],
        }
    )


def parse_other(text: str) -> ConcurrentStableDict[str, str]:
    """配置 / 脚本等文本：只收公共精确标识（路由、点分标识）。"""
    return ConcurrentStableDict(
        {
            "title": "",
            "abstract": "",
            "crumb": "",
            "heads": "",
            "comments": "",
            "idents": " ".join(_collect_common_idents(text)[:500])[:MAX_IDENT_CHARS],
        }
    )


# ---------------- 索引 ----------------
# FTS 表用 contentless + contentless_delete：不存正文副本（省约 1/3 体积），
# 同时支持按 rowid 删除——增量更新必须能删旧行。
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
  key TEXT PRIMARY KEY,
  value TEXT
);
CREATE TABLE IF NOT EXISTS files (
  id INTEGER PRIMARY KEY,
  path TEXT UNIQUE NOT NULL,
  repo TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL,
  ext TEXT,
  title TEXT,
  abstract TEXT,
  crumb TEXT,
  idents TEXT,
  mtime REAL,
  size INTEGER
);
CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(
  title, idents, abstract, path, crumb, comments, body,
  content='',
  contentless_delete=1,
  tokenize='porter unicode61',
  prefix='2 3 4'
);
"""


def _ensure_schema(con: sqlite3.Connection, root: Path) -> None:
    """建表并校验结构版本；版本不符直接失败（不静默缺列）。"""
    con.executescript(SCHEMA)
    row = con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    if row is None:
        remaining = con.execute("SELECT COUNT(*) FROM files").fetchone()[0]
        if remaining:
            raise SystemExit(f"索引库缺少结构版本标记（旧版本索引，现有 {remaining} 条），请运行 --rebuild 重建")
        con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('schema_version',?)", (str(SCHEMA_VERSION),))
    elif int(row[0]) != SCHEMA_VERSION:
        raise SystemExit(f"索引结构版本 {row[0]} 与当前 {SCHEMA_VERSION} 不符，请运行 --rebuild 重建")
    con.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('root',?)", (str(root),))


def _skip_segment(name: str) -> bool:
    """路径段是否兜底跳过：依赖 / 缓存 / vendor、pytest 残留、构建产物后缀。"""
    if name in RESIDUAL_SKIP_SEGMENTS:
        return True
    if name.startswith(SKIP_DIR_PREFIXES):
        return True
    return name.endswith(SKIP_DIR_SUFFIXES)


def _skip_file(rel: str) -> bool:
    """文件是否跳过。

    两类：
      1. 第三方压缩库与字体——多数仍被 git 跟踪，但对检索无价值；
      2. 模块发布版本目录（`frontend/releases/<模块>/<版本>/`）下的构建产物——
         与 `.ignore` 同口径：版本目录为产物不入检索，但 `release-log.*` 治理留痕保留。
    """
    name = rel.rsplit("/", 1)[-1].lower()
    if name.endswith(SKIP_FILE_SUFFIXES):
        return True
    return "/releases/" in f"/{rel}" and not name.startswith("release-log.")


def classify(rel: str) -> str:
    """可见文件为何不入索引：空串表示可入索引，否则返回原因（诊断与过滤共用）。"""
    if any(_skip_segment(seg) for seg in rel.split("/")[:-1]):
        return "兜底段（依赖/缓存/vendor/pytest 残留）"
    if Path(rel).suffix.lower() not in TEXT_EXT:
        return "扩展名不在文本白名单"
    if _skip_file(rel):
        return "文件级规则（压缩库/字体/发布产物）"
    if _is_tool_noise(rel):
        return "检索工具自身数据（术语表/评测脚本）"
    return ""


def _is_tool_noise(rel: str) -> bool:
    """是否检索工具自身的数据 / 评测文件（词表与 bench 会把任何查询都顶上来）。"""
    return f"/{rel}".find(f"/{TOOL_NOISE_SEGMENT}") >= 0 and rel.rsplit("/", 1)[-1] in TOOL_NOISE_FILES


def _is_sensitive(rel: str) -> bool:
    """路径是否属于凭据 / 私钥（`--check` 的硬护栏用）。"""
    name = rel.rsplit("/", 1)[-1].lower()
    return name in SENSITIVE_FILE_NAMES or name.endswith(SENSITIVE_FILE_SUFFIXES)


RG_MISSING_HINT = (
    "未找到 rg（ripgrep）：索引文件集取自 `rg --files`，ripgrep 是硬前置依赖，"
    "请先安装并确保在 PATH 中。\n"
    "  按平台安装（任选其一）：\n"
    "    Windows：winget install --id BurntSushi.ripgrep.MSVC --source winget\n"
    "    macOS：brew install ripgrep\n"
    "    Debian / Ubuntu：sudo apt install ripgrep\n"
    "  验证：rg --version；装完请新开一个终端（PATH 变更只对新进程生效）。"
)


def rg_files(root: Path | None = None) -> ConcurrentStableList[str]:
    """`rg --files` 枚举工作区可见文件（相对根、正斜杠）。

    可见范围由工作区根 `.ignore`（白名单反消除）与各仓 `.ignore` / `.gitignore` 决定，
    与 agent 用 rg 检索时看到的范围完全一致。

    Raises:
        SystemExit: 未安装 rg，或 rg 执行失败（不静默退回 os.walk——那会重新引入
            黑名单口径，正是「索引与检索不同源」问题的来源）。
    """
    root = root or ROOT
    exe = shutil.which("rg")
    if not exe:
        raise SystemExit(RG_MISSING_HINT)
    proc = subprocess.run(
        [exe, "--files"],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        raise SystemExit(f"`rg --files` 执行失败（退出码 {proc.returncode}）：{proc.stderr.strip()}")
    return ConcurrentStableList(
        rel for rel in (ln.strip().replace("\\", "/") for ln in proc.stdout.splitlines()) if rel
    )


def iter_files(root: Path | None = None):
    """遍历待索引文件（文件集来自 rg，再套格式 / 体积 / 兜底过滤）。"""
    root = root or ROOT
    for rel in rg_files(root):
        if classify(rel):
            continue
        p = root / rel
        try:
            st = p.stat()
        except OSError:
            continue
        if st.st_size > MAX_FILE_BYTES:
            continue
        yield p, st


def _drop(con: sqlite3.Connection, rel: str) -> None:
    old = con.execute("SELECT id FROM files WHERE path=?", (rel,)).fetchone()
    if old:
        con.execute("DELETE FROM fts WHERE rowid=?", (old[0],))
        con.execute("DELETE FROM files WHERE id=?", (old[0],))


def index_file(con: sqlite3.Connection, p: Path, st, root: Path) -> str:
    """写入 / 覆盖一个文件的索引。返回 `ok` / `decode`（非 UTF-8 已降级）/ `error`。"""
    try:
        raw = p.read_bytes()
    except OSError:
        return "error"
    try:
        text = raw.decode("utf-8")
        status = "ok"
    except UnicodeDecodeError:
        text = raw.decode("utf-8", errors="ignore")
        status = "decode"
    rel = str(p.relative_to(root)).replace("\\", "/")
    ext = p.suffix.lower()
    if ext in DOC_EXT:
        kind = "doc"
        meta = parse_doc(text)
    elif ext in CODE_EXT:
        kind = "code"
        meta = parse_code(text, ext)
    else:
        kind = "other"
        meta = parse_other(text)

    repo = rel.split("/", 1)[0] if "/" in rel else ""
    _drop(con, rel)
    cur = con.execute(
        "INSERT INTO files(path,repo,kind,ext,title,abstract,crumb,idents,mtime,size) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (
            rel,
            repo,
            kind,
            ext,
            meta["title"],
            meta["abstract"],
            meta["crumb"],
            meta["idents"],
            st.st_mtime,
            st.st_size,
        ),
    )
    # 小标题并入 title 列：搜「继承链」能直接命中章节
    title_field = f"{meta['title']} {meta['heads']}"
    comments = meta["comments"]
    comments_field = tokenize(comments, ident=(kind == "code")) if len(comments) <= MAX_COMMENT_INDEX_CHARS else ""
    con.execute(
        "INSERT INTO fts(rowid,title,idents,abstract,path,crumb,comments,body) VALUES(?,?,?,?,?,?,?,?)",
        (
            cur.lastrowid,
            tokenize(title_field),
            tokenize_ident_exact(meta["idents"]),
            tokenize(meta["abstract"]),
            tokenize(rel.replace("/", " "), ident=True),
            tokenize(meta["crumb"]),
            comments_field,
            tokenize(text[:MAX_BODY_CHARS], ident=(kind == "code")),
        ),
    )
    return status


def update_index(
    root: Path | None = None, db: Path | None = None, *, rebuild: bool = False
) -> ConcurrentStableDict[str, object]:
    """增量（或全量重建）索引。返回变更统计。

    重建走「临时库 -> 原子替换」：中途失败 / 被中断时旧索引保持可用，
    不会出现「删了库、还没建完」的残缺状态。
    """
    root = root or ROOT
    db = db or DB
    db.parent.mkdir(parents=True, exist_ok=True)
    target = db.with_name(db.name + ".building") if rebuild else db
    if rebuild and target.exists():
        target.unlink()
    added = changed = removed = decode_warnings = 0
    try:
        con = _connect(target)
        try:
            _ensure_schema(con, root)
            known = ConcurrentStableDict(con.execute("SELECT path, mtime FROM files").fetchall())
            seen: ConcurrentStableSet[str] = ConcurrentStableSet()
            for p, st in iter_files(root):
                rel = str(p.relative_to(root)).replace("\\", "/")
                seen.add(rel)
                prev = known.get(rel)
                if prev is not None and abs(prev - st.st_mtime) < 1e-6:
                    continue
                status = index_file(con, p, st, root)
                if status == "error":
                    continue
                if status == "decode":
                    decode_warnings += 1
                if prev is None:
                    added += 1
                else:
                    changed += 1
            for rel in known:
                if rel not in seen:
                    _drop(con, rel)
                    removed += 1
            total = con.execute("SELECT COUNT(*) FROM files").fetchone()[0]
            con.execute(
                "INSERT OR REPLACE INTO meta(key,value) VALUES('built_at',?)",
                (datetime.now().isoformat(timespec="seconds"),),
            )
            con.execute(
                "INSERT OR REPLACE INTO meta(key,value) VALUES('decode_warnings',?)",
                (str(decode_warnings),),
            )
            con.commit()
        finally:
            con.close()
    except BaseException:
        if rebuild and target.exists():
            target.unlink()
        raise
    if rebuild:
        os.replace(target, db)
    return ConcurrentStableDict(
        {
            "added": added,
            "changed": changed,
            "removed": removed,
            "total": total,
            "decode_warnings": decode_warnings,
        }
    )


# ---------------- 检索 ----------------
# 分列权重，顺序必须与 FTS 建表列序一致：title, idents, abstract, path, crumb, comments, body
WEIGHTS_SQL = "8.0, 6.0, 4.0, 3.0, 2.0, 1.5, 1.0"

# 噪音降权：测试夹具 / 锁文件里「隔离」「配置」等词高频出现，但极少是用户想找的内容，
# 按后缀与目录降权而非直接排除（保留可达性）。
NOISE_SUFFIXES = ("conftest.py", "__init__.py", ".lock", "pnpm-lock.yaml")
NOISE_DIRS = ("tests/", "test/", "资源/")
NOISE_PENALTY = 0.35

# 近期改动加权：开发期「正在改的文件」更可能是目标。
FRESH_BONUS = 0.2
FRESH_HALF_LIFE_DAYS = 30.0

# 文件名命中加权：文件名往往就是主题落点（如 `12_架构设计_子系统_多租户路由.md`），
# 与「路径列参与 bm25」互补——路径列按词命中，这里只奖励「文件名里就有这个词」。
FILENAME_BONUS = 0.5

# 覆盖度加权（2026-12-10 起）：多词查询默认放宽为「任一命中」，再按「命中词数 / 查询词数」
# 放大分数——命中越全越靠前，但只差一个词的权威文档不会再因严格 AND 被整条丢掉。
# 1.0 表示全覆盖额外 ×2.0（两词命中 ×1.5、三词命中 ×1.33），是召回与精度的折中。
COVERAGE_BONUS = 1.0

# 放宽门槛：严格整词命中已经够多（≥ 该值且 ≥ 本页所需）时不再放宽成分词——候选越多，
# 「少一个词」的长文档越容易把权威文档挤下去；只有结果稀薄时才用放宽换召回。
EXPAND_MIN = 50

# 候选池：放宽口径的候选明显多于严格整词，池子太小会把「少一个词」的相关文档挡在池外，
# 覆盖度加权就成了摆设；但池子越大逐行修正越慢（实测 200 条约 32ms、100 条约 19ms，
# 排序结果一致），故取 100 为基准，分页越深越大。
POOL_MIN = 100
POOL_FACTOR = 8

_SAFE_TERM = re.compile(r"[A-Za-z0-9_\u4e00-\u9fff]+")


def _quote(tok: str, prefix: bool = False) -> str:
    """FTS5 词项：前缀查询的 `*` 必须写在引号**外**（`"权限"*`），否则会被当成字面量。"""
    return f'"{tok}"*' if prefix else f'"{tok}"'


def _conjunction(tokens: ConcurrentStableList[str], prefix: bool) -> str:
    """一组 token -> `AND` 子句。"""
    return " AND ".join(_quote(tok, prefix) for tok in tokens)


def _term_expression(term: str, *, plain: bool = False, expand: bool = True) -> str:
    """单个查询词 -> FTS5 子表达式。

    三条命中路径用「或」并联，避免严格 AND 把精确命中挤掉：
      1. 驼峰标识符**整词**（命中 `idents` 列高权重，如 `RBACService`）；
      2. 领域分词结果（如「刷新令牌」整词）；
      3. 成分词（不载入领域词表的切分，「刷新」「令牌」分写也能命中）——
         领域词表让整词优先，但**不能让分写写法直接搜不到**。
    `expand=False` 时只保留整词写法（严格口径，供「整词命中」加权判定用）。
    """
    prefix = term.endswith("*")
    raw = term.rstrip("*").strip()
    if not raw:
        return ""
    variants: ConcurrentStableList[str] = ConcurrentStableList()
    if not plain and any(ch.isupper() for ch in raw) and _SAFE_TERM.fullmatch(raw):
        variants.add(_quote(raw.lower(), prefix))
    tokens = _tokens(raw, ident=True, plain=plain)
    if tokens:
        variants.add(_conjunction(tokens, prefix))
        if expand and not plain:
            parts = _tokens(raw, ident=True, plain=True)
            if parts and parts.to_list() != tokens.to_list():
                variants.add(_conjunction(parts, prefix))
    unique = ConcurrentStableList(dict.fromkeys(variants.to_list()))
    if not unique:
        return ""
    return "(" + " OR ".join(f"({variant})" for variant in unique.to_list()) + ")"


def build_match(query: str, *, any_term: bool = False, plain: bool = False, expand: bool = True) -> str:
    """查询 -> FTS5 MATCH 表达式。

    语法（与文档 §7.4 一致）：
      - `词1 词2`：多词 AND（默认）
      - `词1 | 词2`：显式「或」分组
      - `-词`：排除
      - `词*`：前缀
    `any_term` 放宽为「任一命中」，`plain` 改用成分词（领域词表不生效），
    `expand=False` 关掉「领域整词 + 成分词」双写法（严格整词口径）。

    Args:
        query: 原始查询串。
        any_term: 是否放宽为「任一命中」。
        plain: 是否用成分词分词（领域整词不生效）。
        expand: 是否附带成分词写法（False 只认领域整词）。

    Returns:
        FTS5 MATCH 表达式；无有效词时返回空串。
    """
    group_exprs: ConcurrentStableList[str] = ConcurrentStableList()
    negatives: ConcurrentStableList[str] = ConcurrentStableList()
    for group_text in query.split("|"):
        term_exprs: ConcurrentStableList[str] = ConcurrentStableList()
        for term in group_text.split():
            if term.startswith("-") and len(term) > 1:
                neg = _term_expression(term[1:], plain=plain, expand=expand)
                if neg:
                    negatives.add(neg)
                continue
            expr = _term_expression(term, plain=plain, expand=expand)
            if expr:
                term_exprs.add(expr)
        if term_exprs:
            inner = " OR " if any_term else " AND "
            group_exprs.add("(" + inner.join(dict.fromkeys(term_exprs.to_list())) + ")")
    if not group_exprs:
        return ""
    joiner = " OR " if (any_term or len(group_exprs) > 1) else " AND "
    expr = joiner.join(group_exprs.to_list())
    if any_term:
        expr = "(" + expr + ")"
    if negatives:
        expr += " NOT (" + " OR ".join(dict.fromkeys(negatives.to_list())) + ")"
    return expr


def _utc_date(mtime: float) -> str:
    """mtime -> 日期串（结果字段用）。"""
    return datetime.fromtimestamp(mtime).strftime("%Y-%m-%d")


def _score_adjust(rel: str, age_days: float, tokens: ConcurrentStableList[str]) -> float:
    """bm25 分数修正：文件名命中 × 噪音降权 × 近期改动加权。"""
    low = rel.lower()
    name = low.rsplit("/", 1)[-1]
    gain = 1.0
    if any(tok in name for tok in tokens):
        gain *= 1.0 + FILENAME_BONUS
    if name.endswith(NOISE_SUFFIXES) or any(d in low for d in NOISE_DIRS):
        gain *= 1.0 - NOISE_PENALTY
    gain *= 1.0 + FRESH_BONUS * math.exp(-max(age_days, 0.0) / FRESH_HALF_LIFE_DAYS)
    return gain


def _query_rows(
    match: str,
    query_tokens: ConcurrentStableList[str],
    *,
    kind: str | None,
    repo: str | None,
    path: str | None,
    pool: int,
) -> ConcurrentStableList[ConcurrentStableDict[str, object]]:
    """执行一次 MATCH 查询并加修正分（不含分页与归一化）。"""
    sql = f"""
    SELECT f.id, f.path, f.repo, f.kind, f.title, f.abstract, f.crumb, f.idents, f.mtime,
           bm25(fts, {WEIGHTS_SQL}) AS score
    FROM fts JOIN files f ON f.id = fts.rowid
    WHERE fts MATCH ?
    """
    params: ConcurrentStableList[object] = ConcurrentStableList([match])
    if kind in ("doc", "code", "other"):
        sql += " AND f.kind = ?"
        params.add(kind)
    if repo:
        sql += " AND f.repo = ?"
        params.add(repo)
    if path:
        sql += " AND f.path LIKE ?"
        params.add(f"%{path}%")
    sql += " ORDER BY score LIMIT ?"
    params.add(pool)
    con = _connect(DB)
    con.row_factory = sqlite3.Row
    try:
        raw_rows = con.execute(sql, params.to_list()).fetchall()
    except sqlite3.OperationalError:
        return ConcurrentStableList()
    finally:
        con.close()
    now = time.time()
    scored: ConcurrentStableList[tuple[float, ConcurrentStableDict[str, object]]] = ConcurrentStableList()
    for row in raw_rows:
        item = ConcurrentStableDict(dict(row))
        age_days = (now - float(item["mtime"])) / 86400.0
        matched: ConcurrentStableList[str] = ConcurrentStableList()
        haystacks = {
            "title": f"{item['title']}",
            "abstract": f"{item['abstract']}",
            "crumb": f"{item['crumb']}",
            "idents": f"{item['idents']}",
            "path": f"{item['path']}",
        }
        for field, hay in haystacks.items():
            low = hay.lower()
            if any(tok in low for tok in query_tokens):
                matched.add(field)
        # 正文 / 注释命中无法从元数据反查（contentless 不存正文），命中列留空时标「正文」
        item["matched_fields"] = ",".join(matched.to_list()) or "正文"
        item["updated"] = _utc_date(float(item["mtime"]))
        raw_score = -float(item["score"]) * _score_adjust(str(item["path"]), age_days, query_tokens)
        item.pop("mtime", None)
        item.pop("crumb", None)
        item.pop("idents", None)
        scored.add((raw_score, item))
    # 按未舍入的原始分排序；归一化与覆盖度加权留到 search()（要先乘覆盖度再归一化）
    ordered_pairs = scored.sorted_by(lambda pair: pair[0], reverse=True)
    for raw_score, item in ordered_pairs:
        item["score"] = raw_score
    return ConcurrentStableList(item for _, item in ordered_pairs)


def _coverage_counts(
    tokens: ConcurrentStableList[str],
    ids: ConcurrentStableList[int],
) -> ConcurrentStableDict[int, int]:
    """候选行各自命中了几个查询词（覆盖度加权用）。

    contentless 表不存正文，无法从元数据反推命中词数，只能回查 FTS：对每个 token 查一次
    「哪些候选 id 命中」，候选只有池子大小（数百条），按 id 列表 IN 过滤，单次约 1ms。
    表达式与查询侧同口径（`_term_expression`），所以「刷新令牌」整词与「刷新 + 令牌」分写
    都算命中该词。
    """
    counts: ConcurrentStableDict[int, int] = ConcurrentStableDict((fid, 0) for fid in ids)
    if not tokens or not ids:
        return counts
    placeholders = ",".join("?" * len(ids))
    con = _connect(DB)
    try:
        for token in tokens:
            expr = _term_expression(token)
            if not expr:
                continue
            sql = (
                "SELECT DISTINCT f.id FROM fts JOIN files f ON f.id = fts.rowid "
                f"WHERE fts MATCH ? AND f.id IN ({placeholders})"
            )
            params: ConcurrentStableList[object] = ConcurrentStableList([expr, *ids])
            for (fid,) in con.execute(sql, params.to_list()):
                if fid in counts:
                    counts[fid] += 1
    finally:
        con.close()
    return counts


def search(
    query: str,
    kind: str | None = None,
    repo: str | None = None,
    path: str | None = None,
    limit: int = 10,
    offset: int = 0,
    group_by_title: bool = False,
) -> ConcurrentStableList[ConcurrentStableDict[str, object]]:
    """按相关性检索，返回精简结果（路径 / 仓库 / 类型 / 标题 / 摘要 / 分数等）。

    流程：严格整词口径 FTS5 bm25 初筛（领域词表精确优先）-> 结果稀薄（< `EXPAND_MIN`）
    时放宽成分词 + 覆盖度加权（命中词越全越靠前）-> 噪音降权与近期加权 ->
    同题合并（可选）-> 归一化与分页。
    每行 `match_mode` 标命中程度：`all` 全部查询词 / `parts` 部分命中 / `any` 显式 `|` 查询。
    """
    limit = max(1, min(int(limit), 50))
    offset = max(0, int(offset))
    if not DB.exists():
        if os.environ.get("SEARCH_NO_AUTOBUILD"):
            raise SystemExit(f"索引不存在：{DB}（已设 SEARCH_NO_AUTOBUILD，请先手动 --rebuild）")
        update_index()
    tokens = ConcurrentStableList(t for t in tokenize(query, ident=True).split() if t)
    if not tokens:
        return ConcurrentStableList()
    explicit_or = "|" in query
    strict_match = build_match(query, expand=False)
    if not strict_match:
        return ConcurrentStableList()
    pool = max(POOL_MIN, (offset + limit) * POOL_FACTOR)
    # 默认走严格整词口径（领域词表就是为精确优先而建）；结果稀薄时才放宽成分词并用覆盖度加权。
    rows = _query_rows(strict_match, tokens, kind=kind, repo=repo, path=path, pool=pool)
    if explicit_or:
        rows = _query_rows(build_match(query, any_term=True), tokens, kind=kind, repo=repo, path=path, pool=pool)
    for row in rows:
        row["match_mode"] = "any" if explicit_or else "all"
    if not explicit_or and len(rows) < max(EXPAND_MIN, offset + limit):
        broad_match = build_match(query, any_term=True)
        if broad_match and broad_match != strict_match:
            broad = _query_rows(broad_match, tokens, kind=kind, repo=repo, path=path, pool=pool)
            if broad:
                rows = broad
                ids = ConcurrentStableList(int(row["id"]) for row in rows)
                counts = _coverage_counts(tokens, ids)
                total = len(tokens)
                for row in rows:
                    matched = counts.get(int(row["id"]), 0)
                    row["match_mode"] = "all" if matched == total else ("parts" if matched else "any")
                    row["score"] = float(row["score"]) * (1.0 + COVERAGE_BONUS * matched / total)
                rows = ConcurrentStableList(rows.sorted_by(lambda row: float(row["score"]), reverse=True))
    if not rows:
        return ConcurrentStableList()
    # 归一化为相对分（本次查询首条 = 100），必须在覆盖度加权之后做
    top = max(float(row["score"]) for row in rows)
    for row in rows:
        row["score"] = round(float(row["score"]) / top * 100.0, 1) if top else 0.0
        row.pop("id", None)
    result: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList()
    seen_titles: ConcurrentStableDict[str, ConcurrentStableDict[str, object]] = ConcurrentStableDict()
    for row in rows:
        if group_by_title:
            key = str(row["title"]).strip().lower()
            if key and key in seen_titles:
                holder = seen_titles[key]
                others = holder.get("also")
                if not isinstance(others, ConcurrentStableList):
                    others = ConcurrentStableList()
                    holder["also"] = others
                if len(others) < 3:
                    others.add(row["path"])
                continue
            if key:
                seen_titles[key] = row
        result.add(row)
    return ConcurrentStableList(result[offset : offset + limit])


def _highlight(text: str, tokens: ConcurrentStableList[str]) -> str:
    """把命中词包成 Markdown 粗体（终端与 MCP 返回的 Markdown 文本都能读）。"""
    terms = sorted((tok for tok in tokens if tok), key=len, reverse=True)
    if not terms:
        return text
    pattern = "|".join(re.escape(term) for term in terms)
    return re.sub(rf"(?i)({pattern})", r"**\1**", text)


def snippet(rel: str, query: str, *, width: int = 160, context: int = 0) -> str:
    """取命中片段：按「命中词数最多」选行，可带前后各 `context` 行，命中词加粗。"""
    p = ROOT / rel
    try:
        lines = p.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return ""
    tokens = ConcurrentStableList(dict.fromkeys(t for t in tokenize(query, ident=True).split() if t))
    if not tokens or not lines:
        return ""
    best_index = -1
    best_hits = 0
    for index, line in enumerate(lines):
        low = line.lower()
        hits = sum(1 for tok in tokens if tok in low)
        if hits > best_hits:
            best_hits = hits
            best_index = index
    if best_index < 0:
        return ""
    context = max(0, min(context, 5))
    start = max(0, best_index - context)
    end = min(len(lines), best_index + context + 1)
    out: ConcurrentStableList[str] = ConcurrentStableList()
    for index in range(start, end):
        text = lines[index].strip()
        if len(text) > width:
            text = text[:width] + "…"
        out.add(f"L{index + 1}: {_highlight(text, tokens)}")
    return "\n".join(out.to_list())


# ---------------- 自检与诊断 ----------------
def workspace_members(root: Path | None = None) -> ConcurrentStableSet[str]:
    """工作区成员目录：根 `.ignore` / `.gitignore` 里 `!<目录>/` 反消除行的目录名。

    `.gitignore` 首行 `/*` 是「能提交什么」的白名单，`.ignore` 用 `!xxx/` 反消除恢复检索
    可见性；两者合起来就是「这个工作区由哪些仓组成」。自检据此判定索引有没有越界。
    """
    root = root or ROOT
    members: ConcurrentStableSet[str] = ConcurrentStableSet()
    for name in (".ignore", ".gitignore"):
        f = root / name
        if not f.is_file():
            continue
        for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
            entry = line.strip()
            if not entry.startswith("!") or not entry.endswith("/"):
                continue
            member = entry[1:].strip().strip("/")
            if member and "/" not in member and not member.startswith("*"):
                members.add(member)
    return members


def check(root: Path | None = None, db: Path | None = None) -> tuple[bool, ConcurrentStableDict[str, object]]:
    """索引一致性自检：文件集、mtime、工作区成员范围三样都比（可被脚本判失败）。"""
    root = root or ROOT
    db = db or DB
    if not db.exists():
        return False, ConcurrentStableDict({"error": "索引不存在，请先 --rebuild"})
    con = _connect(db)
    indexed = ConcurrentStableDict(con.execute("SELECT path, mtime FROM files").fetchall())
    version_row = con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    con.close()
    version = int(version_row[0]) if version_row else 0
    actual = ConcurrentStableDict(
        {str(p.relative_to(root)).replace("\\", "/"): st.st_mtime for p, st in iter_files(root)}
    )
    stale = ConcurrentStableList(k for k, v in actual.items() if k in indexed and abs(indexed[k] - v) > 1e-6)
    missing = ConcurrentStableList(k for k in actual if k not in indexed)
    extra = ConcurrentStableList(k for k in indexed if k not in actual)
    # 范围自检：索引里出现的顶层目录必须是工作区成员（或工作区根自身文件）。
    # 这条与 extra 互补——成员变动（移出 .ignore）而索引未重建时，extra 靠文件集也能发现，
    # 但范围判定能直接把「越界的那个目录」点出来，不必逐个文件比对。
    members = workspace_members(root)
    members.add("")
    indexed_top: ConcurrentStableSet[str] = ConcurrentStableSet(
        rel.split("/", 1)[0] if "/" in rel else "" for rel in indexed
    )
    out_of_scope = ConcurrentStableList(sorted(top for top in indexed_top if top not in members))
    # 敏感文件护栏：凭据 / 私钥一旦进了索引，检索服务就会把它们的内容摘要暴露出去。
    sensitive = ConcurrentStableList(sorted(rel for rel in indexed if _is_sensitive(rel)))
    ok = not (stale or missing or extra or out_of_scope or sensitive) and version == SCHEMA_VERSION
    samples = ConcurrentStableList(stale.to_list() + missing.to_list() + extra.to_list())
    return ok, ConcurrentStableDict(
        {
            "schema_version": version,
            "expected_version": SCHEMA_VERSION,
            "indexed": len(indexed),
            "actual": len(actual),
            "stale": len(stale),
            "missing": len(missing),
            "extra": len(extra),
            "out_of_scope": len(out_of_scope),
            "out_of_scope_dirs": out_of_scope.to_list()[:5],
            "sensitive": len(sensitive),
            "sensitive_samples": sensitive.to_list()[:5],
            "samples": samples.to_list()[:5],
        }
    )


def stats(root: Path | None = None, db: Path | None = None) -> ConcurrentStableDict[str, object]:
    """索引与扫描口径诊断：条目分布 + 「可见 -> 可入索引 -> 被过滤原因」。"""
    root = root or ROOT
    db = db or DB
    info: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    visible = rg_files(root)
    reasons: ConcurrentStableDict[str, int] = ConcurrentStableDict()
    eligible = 0
    oversized = 0
    for rel in visible:
        reason = classify(rel)
        if reason:
            reasons[reason] = reasons.get(reason, 0) + 1
            continue
        try:
            size = (root / rel).stat().st_size
        except OSError:
            continue
        if size > MAX_FILE_BYTES:
            oversized += 1
            continue
        eligible += 1
    info["scan"] = ConcurrentStableDict(
        {
            "rg_visible": len(visible),
            "eligible": eligible,
            "filtered": reasons.to_dict(),
            "oversized": oversized,
        }
    )
    if not db.exists():
        info["index"] = ConcurrentStableDict({"error": "索引不存在，请先 --rebuild"})
        return info
    con = _connect(db)
    con.row_factory = sqlite3.Row
    try:
        meta = ConcurrentStableDict(con.execute("SELECT key, value FROM meta").fetchall())
        total, size_sum = con.execute("SELECT COUNT(*), COALESCE(SUM(size),0) FROM files").fetchone()
        by_repo = ConcurrentStableDict(con.execute("SELECT repo, COUNT(*) FROM files GROUP BY repo ORDER BY 2 DESC"))
        by_ext = ConcurrentStableDict(con.execute("SELECT ext, COUNT(*) FROM files GROUP BY ext ORDER BY 2 DESC"))
        top_size = ConcurrentStableList(
            f"{row['path']}（{row['size'] // 1024} KB）"
            for row in con.execute("SELECT path, size FROM files ORDER BY size DESC LIMIT 5")
        )
        top_recent = ConcurrentStableList(
            f"{_utc_date(row['mtime'])} {row['path']}"
            for row in con.execute("SELECT path, mtime FROM files ORDER BY mtime DESC LIMIT 5")
        )
    finally:
        con.close()
    info["index"] = ConcurrentStableDict(
        {
            "schema_version": int(meta.get("schema_version", 0)),
            "built_at": meta.get("built_at", ""),
            "files": total,
            "bytes": size_sum,
            "decode_warnings": int(meta.get("decode_warnings", 0)),
            "by_repo": by_repo.to_dict(),
            "by_ext": by_ext.to_dict(),
            "top_size": top_size.to_list(),
            "top_recent": top_recent.to_list(),
        }
    )
    return info


# ---------------- MCP 服务 ----------------
# 工具边界必须返回**纯内建类型**（list[dict] 等），原因有两条：
#  1) @mcp.tool 依返回注解生成 Pydantic JSON Schema，自定义集合类无法建模
#     （注册期直接抛 PydanticInvalidForJsonSchema）；
#  2) MCP 结果按 JSON 序列化回传，直接返回集合类对象会被 repr 成
#     "ConcurrentStableDict([('path', ...)])" 这种串——既费 token 又难解析。
# 内部实现仍用插入序集合类（裸集合护栏要求），仅在出口做一次转换；
# MCP 依赖延迟到 `build_server()`，使纯函数（解析 / 口径 / 自检）可脱离 mcp 包测试。
INSTRUCTIONS = (
    "工作区内容检索（代码 + 文档，按相关性排序）。"
    "适合「知道要什么、不知道在哪」：返回精简结果（路径/仓库/标题/摘要/分数/命中列），"
    "不必逐个打开文件判断。"
    "已知精确符号或正则表达式时不要用它，直接用 grep / rg 更快更准；"
    "需要看上下文时用 search_with_snippet。"
    "中文查询自动分词，多词按覆盖度加权（命中词越全越靠前）；可用 | 表示或、前缀 - 表示排除。"
    "命中过多时用 kind、repo 或 path 收敛。"
    "结果基于最近一次索引快照：文件刚改过或结果偏旧时，先调 index_update（秒级增量）再查。"
)


def _to_plain(
    rows: ConcurrentStableList[ConcurrentStableDict[str, object]],
) -> list:  # bare-collections:allow 内部辅助函数，出口即转内建容器
    """把检索结果行转为纯内建 dict 列表（MCP 出口用）。"""
    return [r.to_dict() for r in rows]


def build_server():
    """构造 MCP 服务并注册三个工具（延迟导入，便于无 mcp 包环境跑纯函数测试）。"""
    from mcp.server.mcpserver import MCPServer

    server = MCPServer(name="bizs-search", instructions=INSTRUCTIONS)
    # 预热成分词器：会话内首次触发「稀薄结果放宽」时不再付一次性词典加载（约 0.3s）。
    # 注意 jieba.cut 是生成器，必须真正迭代一次才会装载词典。
    _tokens("预热", ident=True, plain=True)

    @server.tool(
        description=(
            "按相关性检索工作区代码与文档（找落点用）。中文自动分词；多词按覆盖度加权"
            "（命中词越全越靠前），可用 | 表示或、前缀 - 表示排除、词尾 * 表示前缀。"
            "已知精确符号或正则时请直接用 rg，不要用本工具。"
            "返回按相关度降序的精简结果，含路径、仓库、类型、标题、摘要、相对分、命中列、"
            "match_mode（all 全部词 / parts 部分命中 / any 显式或查询）。"
            "结果基于最近一次索引快照；文件刚改过或结果偏旧时先调 index_update（秒级增量）。"
        )
    )
    def search_content(
        query: str,
        kind: str | None = None,
        repo: str | None = None,
        path: str | None = None,
        limit: int = 10,
        offset: int = 0,
        group_by_title: bool = False,
    ) -> ToolResult:  # bare-collections:allow MCP 工具须内建容器
        """query: 检索词；kind: doc/code/other；repo: 顶层仓名；path: 路径子串；limit: 1-50；offset: 分页偏移。"""
        return _to_plain(
            search(
                query,
                kind=kind,
                repo=repo,
                path=path,
                limit=limit,
                offset=offset,
                group_by_title=group_by_title,
            )
        )

    @server.tool(description="增量更新检索索引（按 mtime 比对，只处理新增/变更/删除的文件，秒级）。")
    def index_update() -> ToolJson:  # bare-collections:allow MCP 须内建容器
        return dict(update_index().to_dict())

    @server.tool(
        description=(
            "检索并返回命中行片段，命中词已加粗（需要看上下文时用，比返回整个文件省 token）。"
            "结果基于最近一次索引快照；文件刚改过或结果偏旧时先调 index_update。"
        )
    )
    def search_with_snippet(
        query: str,
        limit: int = 5,
        kind: str | None = None,
        repo: str | None = None,
        context: int = 1,
    ) -> ToolResult:  # bare-collections:allow MCP 工具须内建容器
        """在 search_content 基础上附加命中行片段（context: 命中行前后各几行，默认 1）。"""
        rows = _to_plain(search(query, kind=kind, repo=repo, limit=limit))
        for row in rows:
            row["snippet"] = snippet(str(row["path"]), query, context=context)
        return rows

    return server


# ---------------- 命令行 ----------------
def _fmt_stats(stats_value: object) -> str:
    """把集合统计（ConcurrentStableDict 或 dict）格式化为可读的一行。"""
    if hasattr(stats_value, "to_dict"):
        stats_value = stats_value.to_dict()
    return "{" + ", ".join(f"'{k}': {v!r}" for k, v in dict(stats_value).items()) + "}"


def _jsonable(value: object) -> object:
    """把插入序集合类递归转成可 JSON 序列化的内建结构（CLI `--json` 出口用）。

    不能靠 `hasattr(value, "to_dict")` 判类型：`ConcurrentStableList` 也有 `to_dict`，
    但调用即抛 `TypeError`（列表不是映射）。必须按具体类型分派，否则查询结果
    （顶层是列表）在 `--json` 下必崩。
    """
    if isinstance(value, ConcurrentStableDict):
        return {key: _jsonable(item) for key, item in value.to_dict().items()}
    if isinstance(value, (ConcurrentStableList, list, tuple)):
        return [_jsonable(item) for item in value]
    return value


def _print_check(ok: bool, info: ConcurrentStableDict[str, object]) -> None:
    """自检结果的可读输出。"""
    if "error" in info:
        print(f"不一致：{info['error']}")
        return
    print(("一致性通过" if ok else "不一致") + "：")
    print(
        f"  索引条目 {info['indexed']} / 实际 {info['actual']}"
        f"（结构版本 {info['schema_version']}，期望 {info['expected_version']}）"
    )
    print(f"  过期 {info['stale']} / 缺失 {info['missing']} / 多余 {info['extra']} / 越界 {info['out_of_scope']}")
    if info["out_of_scope_dirs"]:
        print(f"  越界目录：{', '.join(info['out_of_scope_dirs'])}")
    if info.get("sensitive"):
        print(f"  敏感文件（不得入索引）：{', '.join(info['sensitive_samples'])}")
    if info["samples"]:
        print(f"  样例：{', '.join(info['samples'])}")


def _print_stats(info: ConcurrentStableDict[str, object]) -> None:
    """诊断信息可读输出。"""
    scan = info["scan"]
    print("扫描口径：")
    print(f"  rg 可见 {scan['rg_visible']} / 可入索引 {scan['eligible']} / 超过体积上限 {scan['oversized']}")
    for reason, count in dict(scan["filtered"]).items():
        print(f"    过滤·{reason}：{count}")
    index_info = info["index"]
    if "error" in index_info:
        print(f"索引：{index_info['error']}")
        return
    print(
        f"索引：{index_info['files']} 条 / {index_info['bytes'] / 1048576:.1f} MB"
        f"（结构版本 {index_info['schema_version']}，构建于 {index_info['built_at']}，"
        f"非 UTF-8 降级 {index_info['decode_warnings']} 个）"
    )
    print("  按仓：" + "，".join(f"{k or '(根)'}={v}" for k, v in dict(index_info["by_repo"]).items()))
    print("  按扩展名：" + "，".join(f"{k}={v}" for k, v in dict(index_info["by_ext"]).items()))
    print("  体积 Top5：" + "；".join(index_info["top_size"]))
    print("  最近改动 Top5：" + "；".join(index_info["top_recent"]))


def _built_at() -> str:
    """最近一次索引构建时间（查询结果的新鲜度提示用）；索引缺失 / 读失败时返回空串。"""
    if not DB.exists():
        return ""
    try:
        con = _connect(DB)
        try:
            row = con.execute("SELECT value FROM meta WHERE key='built_at'").fetchone()
        finally:
            con.close()
    except sqlite3.Error:
        return ""
    return str(row[0]) if row else ""


def main() -> int:
    ap = argparse.ArgumentParser(
        description="工作区内容检索（MCP 服务 / 命令行）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--query", "-q", help="检索词（不给则启动 MCP 服务）")
    ap.add_argument("--root", help="显式指定工作区根（等价于 SEARCH_ROOT）")
    ap.add_argument("--kind", choices=["doc", "code", "other"], help="按类型过滤")
    ap.add_argument("--repo", help="按顶层仓过滤（如 bms / msg / mdm）")
    ap.add_argument("--path", help="路径子串过滤（如 设计、backend）")
    ap.add_argument("--limit", "-n", type=int, default=10, help="返回条数（1-50）")
    ap.add_argument("--offset", type=int, default=0, help="分页偏移")
    ap.add_argument("--group-title", action="store_true", help="同标题文档合并（附 also 其他路径）")
    ap.add_argument("--snippet", action="store_true", help="附带命中行片段")
    ap.add_argument("--context", type=int, default=0, help="片段前后行数（0-5）")
    ap.add_argument("--update", action="store_true", help="增量更新索引")
    ap.add_argument("--rebuild", action="store_true", help="全量重建索引（原子替换）")
    ap.add_argument("--check", action="store_true", help="自检索引一致性（文件集 / mtime / 成员范围）")
    ap.add_argument("--stats", action="store_true", help="索引与扫描口径诊断")
    ap.add_argument("--json", action="store_true", help="JSON 输出（查询 / 自检 / 统计通用）")
    args = ap.parse_args()
    apply_root(args.root)

    if args.rebuild:
        print(_fmt_stats(update_index(rebuild=True)))
        return 0
    if args.update:
        print(_fmt_stats(update_index()))
        return 0
    if args.check:
        ok, info = check()
        if args.json:
            import json

            print(json.dumps(_jsonable(info), ensure_ascii=False, indent=2))
        else:
            _print_check(ok, info)
        return 0 if ok else 1
    if args.stats:
        info = stats()
        if args.json:
            import json

            print(json.dumps(_jsonable(info), ensure_ascii=False, indent=2))
        else:
            _print_stats(info)
        return 0
    if not args.query:
        build_server().run(transport="stdio")  # 默认作为 MCP 服务运行
        return 0

    rows = search(
        args.query,
        kind=args.kind,
        repo=args.repo,
        path=args.path,
        limit=args.limit,
        offset=args.offset,
        group_by_title=args.group_title,
    )
    if args.json:
        import json

        print(json.dumps(_jsonable(rows), ensure_ascii=False, indent=2))
        return 0
    print(f"查询「{args.query}」-> {len(rows)} 条（工作区根：{ROOT}）")
    built_at = _built_at()
    if built_at:
        print(f"  索引构建于 {built_at}；刚改过文件或结果偏旧时跑 --update 刷新（秒级）")
    if not rows:
        print("  未命中。可用 --stats 查看是否被过滤规则挡掉，或改写查询词。")
        return 0
    if any(str(r.get("match_mode")) == "parts" for r in rows):
        print("  注意：部分结果只命中部分查询词（match_mode=parts），已按覆盖度排序")
    for r in rows:
        detail = f"{r['repo'] or '根'}, {r['updated']}, 命中 {r['matched_fields'] or '-'}"
        print(f"  [{r['score']:6.2f}] {r['kind']:4s} {r['path']}  ({detail})")
        if r["abstract"]:
            print(f"           {str(r['abstract'])[:100]}")
        if "also" in r:
            print(f"           同标题其他：{', '.join(r['also'])}")
        if args.snippet:
            sn = snippet(str(r["path"]), args.query, context=args.context)
            if sn:
                for line in sn.splitlines():
                    print(f"           {line}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
