"""冷化文件编解码（Kiwi 3255）：行值编码、嵌套归一、NDJSON 压缩与清单、删除幂等。

口径（14_01）：
- 数据文件是 **NDJSON + gzip**（`mtime=0` 保证同内容同字节，便于比对 sha256）；
- 清单记 `row_count` / `sha256` / 按源月份分组的链头尾（首条 `prev_hash`、末条 `record_hash`、条数）；
- 对象 key = `{prefix}/{租户键}/{源表}/{当前月}/{批次}.ndjson.gz`，清单 key 追加 `.manifest.json`。

本文件是**纯函数 + 真实本地存储**：存储根目录落用例临时目录，不碰仓库 `var/storage`。
"""

from __future__ import annotations

import gzip
import hashlib
import json
from datetime import datetime
from decimal import Decimal

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.storage.local import LocalObjectStorage
from bms_platform.domains.archive.services.cold import (
    MANIFEST_SUFFIX,
    ColdFile,
    build_cold_file,
    delete_cold_file,
    encode_value,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3255)


class TestEncodeValue(PlatformUnitCase):
    """行值归一。"""

    async def test_encodes_time_decimal_and_bytes(self) -> None:
        """时间转 ISO、金额转字符串、字节转十六进制、其余原样。"""
        moment = datetime(2026, 12, 2, 3, 4, 5)

        assert encode_value(moment) == "2026-12-02T03:04:05"
        assert encode_value(Decimal("12.34")) == "12.34"
        assert encode_value(b"\x01\xff") == "01ff"
        assert encode_value(7) == 7
        assert encode_value("文本") == "文本"


class TestBuildColdFile(PlatformUnitCase):
    """数据文件与清单。"""

    def _rows(self) -> ConcurrentStableList[ConcurrentStableDict[str, object]]:
        """三行源数据：带源月份与链字段的审计行 / 无月份的普通表行 / 载荷是 JSON 字符串的行。"""
        return ConcurrentStableList(
            (
                ConcurrentStableDict(
                    {
                        "id": "101",
                        "archived_at": datetime(2026, 11, 30, 1, 2, 3),
                        "source_month": "202611",
                        "payload": {
                            "module": "user",
                            "prev_hash": "a" * 64,
                            "record_hash": "b" * 64,
                            "amount": Decimal("1.50"),
                        },
                    }
                ),
                ConcurrentStableDict(
                    {
                        "id": "102",
                        "archived_at": datetime(2026, 12, 1, 0, 0, 0),
                        "source_month": None,
                        "payload": {"name": "普通表行"},
                    }
                ),
                ConcurrentStableDict(
                    {
                        "id": "103",
                        "archived_at": datetime(2026, 12, 1, 1, 1, 1),
                        "source_month": None,
                        "payload": '{"name": "字符串载荷"}',
                    }
                ),
            )
        )

    async def test_data_file_is_ndjson_gzip(self) -> None:
        """数据文件是逐行 JSON 的 gzip，行数与输入一致，时间已归一为 ISO。"""
        file, data_bytes, _manifest_bytes = build_cold_file(
            prefix="archive", tenant_key="global", source_table="sys_operation_log", log_id=9, rows=self._rows()
        )

        lines = gzip.decompress(data_bytes).decode("utf-8").strip().split("\n")
        first = json.loads(lines[0])

        assert file.row_count == 3
        assert len(lines) == 3
        assert first["id"] == "101"
        assert first["archived_at"] == "2026-11-30T01:02:03"
        assert first["payload"]["amount"] == "1.50"
        assert json.loads(lines[1])["payload"] == {"name": "普通表行"}
        assert json.loads(lines[2])["payload"] == {"name": "字符串载荷"}

    async def test_file_keys_and_digest(self) -> None:
        """对象 key 按前缀 / 租户 / 源表 / 月份 / 批次派生；清单 key 为数据 key + 后缀；摘要为数据字节 sha256。"""
        file, data_bytes, manifest_bytes = build_cold_file(
            prefix="archive",
            tenant_key="tenant-7",
            source_table="sys_release_manifest_domain",
            log_id=15,
            rows=self._rows(),
        )
        month = datetime.now().strftime("%Y%m")

        assert isinstance(file, ColdFile)
        assert file.data_key == f"archive/tenant-7/sys_release_manifest_domain/{month}/15.ndjson.gz"
        assert file.manifest_key == f"{file.data_key}{MANIFEST_SUFFIX}"
        assert file.sha256 == hashlib.sha256(data_bytes).hexdigest()
        manifest = json.loads(manifest_bytes)
        assert manifest["sha256"] == file.sha256
        assert manifest["row_count"] == 3
        assert manifest["archive_log_id"] == "15"

    async def test_manifest_groups_chain_by_month(self) -> None:
        """清单按源月份分组链头尾：有月份落月份键、无月份落 `plain`，条数逐行累加。"""
        _file, _data_bytes, manifest_bytes = build_cold_file(
            prefix="archive", tenant_key="global", source_table="sys_operation_log", log_id=1, rows=self._rows()
        )
        chain = json.loads(manifest_bytes)["chain"]

        assert set(chain) == {"202611", "plain"}
        assert chain["202611"]["record_count"] == 1
        assert chain["202611"]["first_prev_hash"] == "a" * 64
        assert chain["202611"]["last_record_hash"] == "b" * 64
        assert chain["plain"]["record_count"] == 1
        assert chain["plain"]["first_prev_hash"] is None

    async def test_manifest_skips_non_object_payload(self) -> None:
        """载荷不是对象（JSON 里是字符串 / 数字）时不计入链统计。"""
        rows: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList(
            (
                ConcurrentStableDict(
                    {"id": "201", "archived_at": datetime(2026, 12, 1), "source_month": "202612", "payload": "123"}
                ),
            )
        )

        _file, _data_bytes, manifest_bytes = build_cold_file(
            prefix="archive", tenant_key="global", source_table="sys_demo", log_id=2, rows=rows
        )

        assert json.loads(manifest_bytes)["chain"] == {}

    async def test_normalizes_plain_dict_and_list_payload(self) -> None:
        """普通字典 / 列表载荷递归归一；同月第二行复用已有链统计（覆盖「已在分组内」分支）。"""
        rows: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList(
            (
                ConcurrentStableDict(
                    {
                        "id": "401",
                        "archived_at": datetime(2026, 12, 2),
                        "source_month": "202612",
                        "payload": {"nested": {"k": "v"}, "items": [{"a": 1}, [2, 3]]},
                    }
                ),
                ConcurrentStableDict(
                    {
                        "id": "402",
                        "archived_at": datetime(2026, 12, 2),
                        "source_month": "202612",
                        "payload": {"prev_hash": "x" * 64, "record_hash": "y" * 64},
                    }
                ),
            )
        )

        _file, data_bytes, manifest_bytes = build_cold_file(
            prefix="archive", tenant_key="global", source_table="sys_demo", log_id=4, rows=rows
        )
        first = json.loads(gzip.decompress(data_bytes).decode("utf-8").split("\n")[0])
        chain = json.loads(manifest_bytes)["chain"]

        assert first["payload"]["nested"] == {"k": "v"}
        assert first["payload"]["items"] == [{"a": 1}, [2, 3]]
        assert chain["202612"]["record_count"] == 2

    async def test_serializes_stable_mapping_and_fallback(self) -> None:
        """嵌套插入序映射按普通字典序列化；不可序列化对象回落字符串。"""
        rows: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList(
            (
                ConcurrentStableDict(
                    {
                        "id": "301",
                        "archived_at": None,
                        "source_month": None,
                        "payload": ConcurrentStableDict(
                            {"nested": ConcurrentStableDict({"k": "v"}), "items": [1, 2], "odd": object()}
                        ),
                    }
                ),
            )
        )

        _file, data_bytes, _manifest = build_cold_file(
            prefix="archive", tenant_key="global", source_table="sys_demo", log_id=3, rows=rows
        )
        record = json.loads(gzip.decompress(data_bytes).decode("utf-8").strip())

        assert record["payload"]["nested"] == {"k": "v"}
        assert record["payload"]["items"] == [1, 2]
        assert record["payload"]["odd"].startswith("<object object at")


class TestDeleteColdFile(PlatformUnitCase):
    """删除数据与清单对象。"""

    async def test_delete_removes_both_objects(self) -> None:
        """数据与清单都被删掉；重复删除幂等（本地实现不存在即跳过）。"""
        storage = LocalObjectStorage(root=self.workdir)
        key = "archive/global/sys_demo/202612/1.ndjson.gz"
        await storage.put(key, b"data")
        await storage.put(f"{key}{MANIFEST_SUFFIX}", b"{}")

        await delete_cold_file(storage, key)
        await delete_cold_file(storage, key)

        assert not (self.workdir / key).exists()
        assert not (self.workdir / f"{key}{MANIFEST_SUFFIX}").exists()
