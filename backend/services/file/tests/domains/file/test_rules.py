"""文件域规则（Kiwi 3376）：白名单解析、扩展名归一、内容嗅探、双校验、预览判定与对象 key。

全部是纯函数（无 IO）：用真实文件头 magic 驱动嗅探分支，用真实白名单语义驱动双校验分支，
不碰对象存储、不碰库。
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_file.domains.file.rules import (
    DEFAULT_WHITELIST,
    WhitelistEntry,
    is_previewable,
    normalize_extension,
    object_key_for,
    parse_whitelist,
    resolve_mime,
    sniff_mime,
)
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3376)

_PDF = b"%PDF-1.7\n%..."
_PNG = bytes.fromhex("89504e470d0a1a0a") + b"rest"
_JPEG = bytes.fromhex("ffd8ffe0") + b"rest"
_GIF87 = b"GIF87a rest"
_GIF89 = b"GIF89a rest"
_WEBP = b"RIFF" + bytes(4) + b"WEBP" + b"rest"
_ZIP = b"PK\x03\x04" + b"rest"
_TEXT = b"plain text body"
_BINARY = b"\x00\x01\x02\x03"


def _whitelist() -> ConcurrentStableDict[str, WhitelistEntry]:
    """解析默认白名单（与平台参数缺省同源）。

    Returns:
        ConcurrentStableDict[str, WhitelistEntry]: 扩展名 → 条目。
    """
    return parse_whitelist(DEFAULT_WHITELIST)


class TestParseWhitelist(ServiceUnitCase):
    """白名单解析。"""

    def test_parses_mime_and_extensions(self) -> None:
        """一个 MIME 可带多个扩展名，同条目内共享同一规范 MIME。"""
        mapping = parse_whitelist("image/jpeg:JPG|jpeg , text/plain:txt")

        assert mapping["jpg"].mime == "image/jpeg"
        assert mapping["jpeg"].mime == "image/jpeg"
        assert mapping["txt"].mime == "text/plain"
        assert list(mapping["jpg"].extensions) == ["jpg", "jpeg"]

    def test_skips_invalid_chunks(self) -> None:
        """缺冒号 / 空 MIME / 空扩展名的分段一律跳过，不产生半条记录。"""
        mapping = parse_whitelist("no-colon, :txt, image/png: , image/gif:gif")

        assert list(mapping) == ["gif"]

    def test_empty_and_duplicate_extensions(self) -> None:
        """空串返回空映射；同一扩展名出现在多条时**后者覆盖**（配置冲突以最后一条为准）。"""
        assert list(parse_whitelist("")) == []
        duplicate = parse_whitelist("text/plain:txt,text/csv:txt")

        assert duplicate["txt"].mime == "text/csv"


class TestNormalizeExtension(ServiceUnitCase):
    """扩展名归一。"""

    def test_lowercases_and_strips_dot(self) -> None:
        """大小写归一、去点；取最后一段。"""
        assert normalize_extension("报告.PDF") == "pdf"
        assert normalize_extension("a.b.c.TxT") == "txt"

    def test_missing_or_illegal(self) -> None:
        """无点 / 超长 / 含非法字符一律返回 None（不让怪异后缀进白名单查询）。"""
        assert normalize_extension("noext") is None
        assert normalize_extension("a.this-extension-is-too-long") is None
        assert normalize_extension("a.b c") is None

    def test_trailing_dot(self) -> None:
        """结尾只有点（空后缀）视为无扩展名。"""
        assert normalize_extension("file.") is None


class TestSniffMime(ServiceUnitCase):
    """头部字节嗅探。"""

    def test_known_magics(self) -> None:
        """PDF / PNG / JPEG / GIF 两个版本 / WEBP / ZIP 各自命中。"""
        assert sniff_mime(_PDF) == "application/pdf"
        assert sniff_mime(_PNG) == "image/png"
        assert sniff_mime(_JPEG) == "image/jpeg"
        assert sniff_mime(_GIF87) == "image/gif"
        assert sniff_mime(_GIF89) == "image/gif"
        assert sniff_mime(_WEBP) == "image/webp"
        assert sniff_mime(_ZIP) == "application/zip"

    def test_text_and_unknown(self) -> None:
        """可解码 UTF-8 视为文本；含 NUL 或非 UTF-8 且含高位字节无法判定返回 None。"""
        assert sniff_mime(_TEXT) == "text/plain"
        assert sniff_mime(b"") is None
        assert sniff_mime(_BINARY) is None
        # 非 UTF-8、含 >= 0x80 的字节：既不是文本也不是已知容器（解码失败回退分支）
        assert sniff_mime(b"\xff\xfe\xfa") is None


class TestResolveMime(ServiceUnitCase):
    """双校验（扩展名 + 内容）。"""

    def test_text_extension_with_text_content(self) -> None:
        """文本扩展名 + 文本内容通过，返回白名单规范 MIME（不采信客户端声明）。"""
        assert resolve_mime(name="a.txt", head=_TEXT, whitelist=_whitelist()) == "text/plain"
        assert resolve_mime(name="a.csv", head=b"a,b\n1,2", whitelist=_whitelist()) == "text/csv"

    def test_ooxml_requires_zip_container(self) -> None:
        """OOXML 三类只认 ZIP 容器（改扩展名成 docx 的纯文本会被拒）。"""
        assert resolve_mime(name="a.docx", head=_ZIP, whitelist=_whitelist()).startswith("application/vnd.openxml")

        with pytest.raises(ValueError, match="ZIP"):
            resolve_mime(name="a.docx", head=_TEXT, whitelist=_whitelist())

    def test_missing_extension(self) -> None:
        """缺扩展名即拒（不允许无扩展名上传）。"""
        with pytest.raises(ValueError, match="扩展名"):
            resolve_mime(name="README", head=_TEXT, whitelist=_whitelist())

    def test_extension_not_whitelisted(self) -> None:
        """扩展名不在白名单即拒（exe 不在缺省白名单内）。"""
        with pytest.raises(ValueError, match="白名单"):
            resolve_mime(name="a.exe", head=_TEXT, whitelist=_whitelist())

    def test_content_unrecognizable(self) -> None:
        """内容无法识别即拒（不按扩展名放行）。"""
        with pytest.raises(ValueError, match="无法识别"):
            resolve_mime(name="a.txt", head=_BINARY, whitelist=_whitelist())

    def test_content_mismatch(self) -> None:
        """内容与扩展名不相容即拒（PNG 冒充 PDF）。"""
        with pytest.raises(ValueError, match="不相容"):
            resolve_mime(name="a.pdf", head=_PNG, whitelist=_whitelist())

    def test_image_extension_with_image_content(self) -> None:
        """图片扩展名与图片内容相容即通过。"""
        assert resolve_mime(name="a.png", head=_PNG, whitelist=_whitelist()) == "image/png"


class TestPreviewAndObjectKey(ServiceUnitCase):
    """预览判定与对象 key 派生。"""

    def test_previewable_types(self) -> None:
        """图片与 PDF 可在线预览；文本与 Office 文档不可。"""
        assert is_previewable("image/png") is True
        assert is_previewable("application/pdf") is True
        assert is_previewable("text/plain") is False
        assert is_previewable("application/vnd.openxmlformats-officedocument.wordprocessingml.document") is False

    def test_object_key_with_tenant_and_time(self) -> None:
        """`{租户}/files/{年}/{月}/{主键}`，月补零；租户为空回落 `global`。"""
        stamp = datetime(2026, 3, 9, 8, 30, tzinfo=UTC)

        assert object_key_for(tenant="demo", file_id=42, now=stamp) == "demo/files/2026/03/42"
        assert object_key_for(tenant=None, file_id=7, now=stamp) == "global/files/2026/03/7"

    def test_object_key_defaults_to_now(self) -> None:
        """不传时间时用当前 UTC（路径形态稳定，不含非法字符）。"""
        key = object_key_for(tenant="demo", file_id=1)

        assert key.startswith("demo/files/")
        assert key.endswith("/1")
        assert ":" not in key
