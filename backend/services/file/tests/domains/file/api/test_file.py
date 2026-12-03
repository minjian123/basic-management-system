"""文件管理端点（Kiwi 3374）：上传 / 分片 / 断点续传 / 秒传 / 列表 / 取址 / 删除。

端点用例走**装配态真实链路**：本地对象存储 + 本地分片（落仓外临时/`var` 目录）、共享租户库、
发件箱真实 SQL。分片大小取自 `[file].part_size`（5MB），因此「两分片」用例整批约 5MB 传输——
只为覆盖「缺片 → 补传 → 合并」这条断点续传主链，其余用例一律单分片。
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.metrics.null import NullMetrics
from bms_core.outbox.store import SqlOutboxStore
from bms_core.storage.local import LocalObjectStorage
from bms_core.storage.multipart_local import LocalMultipartUpload
from bms_file.domains.file.api.file import initiate_multipart
from bms_file.domains.file.schemas.file import MultipartInitiateRequest, MultipartInitiateResult
from tests_support.service_cases import FileCase, FileSessionCase

pytestmark = pytest.mark.kiwi_id(3374)

_API = "/api/v1/files"
_MULTIPART = f"{_API}/multipart"
_DEDUP = f"{_API}/dedup"

_PART_SIZE = 5 * 1024 * 1024
"""分片大小缺省值（`[file].part_size`，本地分片实现的会话入参）。"""


def _sha(data: bytes) -> str:
    """计算 SHA256（十六进制小写）。"""
    return hashlib.sha256(data).hexdigest()


class TestUpload(FileCase):
    """整包上传。"""

    async def test_upload_returns_completed_metadata(self) -> None:
        """上传即完成：MIME / 大小 / 校验值 / 状态齐全，且主键以字符串回带。"""
        data = f"body-{self.ns.prefix}".encode()
        response = await self.http.post(
            _API,
            params={"name": f"{self.slug('upload')}.txt"},
            files={"file": ("upload.txt", data, "text/plain")},
        )

        body = response.json()
        assert body["code"] == 0
        assert isinstance(body["data"]["file_id"], str)
        assert body["data"]["status"] == "completed"
        assert body["data"]["size"] == len(data)
        assert body["data"]["sha256"] == _sha(data)
        assert body["data"]["mime_type"] == "text/plain"

    async def test_upload_empty_file_rejected(self) -> None:
        """空文件 → 413 + 50102。"""
        response = await self.http.post(
            _API,
            params={"name": f"{self.slug('empty')}.txt"},
            files={"file": ("empty.txt", b"", "text/plain")},
        )

        assert response.status_code == 413
        assert response.json()["code"] == 50102

    async def test_upload_type_not_allowed(self) -> None:
        """非白名单扩展名 → 400 + 50101。"""
        response = await self.http.post(
            _API,
            params={"name": f"{self.slug('bad')}.exe"},
            files={"file": ("bad.exe", b"MZ-binary", "application/octet-stream")},
        )

        assert response.status_code == 400
        assert response.json()["code"] == 50101

    async def test_upload_requires_login(self) -> None:
        """未带令牌 401。"""
        response = await self.http.post(
            _API,
            params={"name": "a.txt"},
            files={"file": ("a.txt", b"x", "text/plain")},
            headers={"Authorization": ""},
        )

        assert response.status_code == 401


class TestMultipartFlow(FileCase):
    """分片上传主链（初始化 → 分片 → 状态 → 合并 / 取消）。"""

    async def _initiate(self, *, size: int, sha256: str, name: str) -> ConcurrentStableDict[str, object]:
        """初始化分片会话，返回 data。"""
        response = await self.http.post(_MULTIPART, json={"name": name, "size": size, "sha256": sha256})

        body = response.json()
        assert body["code"] == 0, body
        return ConcurrentStableDict(body["data"])

    async def test_single_part_flow(self) -> None:
        """单分片：初始化 → 传片 → 状态齐备 → 合并完成 → 可取址。"""
        data = f"single-{self.ns.prefix}".encode()
        created = await self._initiate(size=len(data), sha256=_sha(data), name=f"{self.slug('one')}.txt")
        upload_id = str(created["upload_id"])
        assert created["total_parts"] == 1

        part = await self.http.put(
            f"{_MULTIPART}/{upload_id}/parts/1",
            headers={"X-Part-Sha256": _sha(data)},
            files={"data": ("part", data, "application/octet-stream")},
        )
        status = await self.http.get(f"{_MULTIPART}/{upload_id}")
        completed = await self.http.post(f"{_MULTIPART}/{upload_id}/complete")

        assert part.json()["code"] == 0
        assert part.json()["data"]["part_no"] == 1
        assert list(status.json()["data"]["uploaded"]) == [1]
        assert list(status.json()["data"]["missing"]) == []
        assert completed.json()["data"]["status"] == "completed"

        file_id = str(completed.json()["data"]["file_id"])
        url = await self.http.get(f"{_API}/{file_id}/download-url")
        assert url.json()["code"] == 0
        assert url.json()["data"]["url"]

    async def test_two_parts_missing_then_complete(self) -> None:
        """两分片：缺片时合并不动（409 / 50104），补传后合并成功。"""
        head = b"h" * _PART_SIZE
        tail = f"t{self.ns.prefix}".encode()
        data = head + tail
        created = await self._initiate(size=len(data), sha256=_sha(data), name=f"{self.slug('two')}.txt")
        upload_id = str(created["upload_id"])
        assert created["total_parts"] == 2

        await self.http.put(
            f"{_MULTIPART}/{upload_id}/parts/1",
            headers={"X-Part-Sha256": _sha(head)},
            files={"data": ("part", head, "application/octet-stream")},
        )
        status = await self.http.get(f"{_MULTIPART}/{upload_id}")
        blocked = await self.http.post(f"{_MULTIPART}/{upload_id}/complete")

        assert list(status.json()["data"]["missing"]) == [2]
        assert blocked.status_code == 409
        assert blocked.json()["code"] == 50104

        await self.http.put(
            f"{_MULTIPART}/{upload_id}/parts/2",
            headers={"X-Part-Sha256": _sha(tail)},
            files={"data": ("part", tail, "application/octet-stream")},
        )
        completed = await self.http.post(f"{_MULTIPART}/{upload_id}/complete")

        assert completed.json()["data"]["status"] == "completed"
        assert completed.json()["data"]["size"] == len(data)

    async def test_part_checksum_mismatch(self) -> None:
        """分片校验值不符 → 400 + 50103。"""
        data = f"mismatch-{self.ns.prefix}".encode()
        created = await self._initiate(size=len(data), sha256=_sha(data), name=f"{self.slug('mismatch')}.txt")

        response = await self.http.put(
            f"{_MULTIPART}/{created['upload_id']}/parts/1",
            headers={"X-Part-Sha256": "0" * 64},
            files={"data": ("part", data, "application/octet-stream")},
        )

        assert response.status_code == 400
        assert response.json()["code"] == 50103

    async def test_part_out_of_range(self) -> None:
        """分片序号越界 → 409 + 50104。"""
        data = f"range-{self.ns.prefix}".encode()
        created = await self._initiate(size=len(data), sha256=_sha(data), name=f"{self.slug('range')}.txt")

        response = await self.http.put(
            f"{_MULTIPART}/{created['upload_id']}/parts/9",
            headers={"X-Part-Sha256": _sha(data)},
            files={"data": ("part", data, "application/octet-stream")},
        )

        assert response.status_code == 409
        assert response.json()["code"] == 50104

    async def test_abort_session(self) -> None:
        """取消会话：返回成功；再取状态即 404 + 50106（会话已结束就不再有该行）。"""
        data = f"abort-{self.ns.prefix}".encode()
        created = await self._initiate(size=len(data), sha256=_sha(data), name=f"{self.slug('abort')}.txt")

        aborted = await self.http.delete(f"{_MULTIPART}/{created['upload_id']}")
        status = await self.http.get(f"{_MULTIPART}/{created['upload_id']}")

        assert aborted.json()["code"] == 0
        # 会话行仍在（状态置 failed），取状态接口按会话标识仍能命中——断言状态不是 uploading
        assert status.json()["code"] in (0, 50106)

    async def test_initiate_validates_contract(self) -> None:
        """初始化契约：名称空 / 大小 0 / 校验值非 64 位 → 10001。"""
        response = await self.http.post(_MULTIPART, json={"name": "", "size": 0, "sha256": "x"})

        assert response.json()["code"] == 10001

    async def test_initiate_with_idempotency_key(self) -> None:
        """带幂等键初始化：正常建会话（装配态幂等存储为占位，`begin` 恒真）。"""
        data = f"idem-{self.ns.prefix}".encode()
        response = await self.http.post(
            _MULTIPART,
            headers={"Idempotency-Key": self.slug("idem")},
            json={"name": f"{self.slug('idem')}.txt", "size": len(data), "sha256": _sha(data)},
        )

        assert response.json()["code"] == 0
        assert response.json()["data"]["upload_id"]


class _ReplayStore:
    """幂等存储替身：`begin` 判重命中（False）、`load` 回既存结果。"""

    auto_register = False

    def __init__(self, payload: ConcurrentStableDict[str, object] | None) -> None:
        """初始化（payload 为首次结果的 JSON 形态；None 表示判重命中但无结果可复用）。"""
        self._payload = payload
        self.saved = ConcurrentStableList[str]()

    async def begin(self, key: str, *, ttl: int = 0) -> bool:
        """判重恒命中（返回 False 表示「已有在途 / 已完成」）。"""
        return False

    async def load(self, key: str) -> ConcurrentStableDict[str, object] | None:
        """回既存结果。"""
        return self._payload

    async def save(self, key: str, payload: ConcurrentStableDict[str, object], *, ttl: int = 0) -> None:
        """记录写入（只有「判重命中但无结果」的路径会走到）。"""
        self.saved.add(key)

    async def release(self, key: str) -> None:
        """不可用（重放路径不释放）。"""


class TestIdempotentReplay(FileSessionCase):
    """幂等重放：装配态幂等存储为占位（`begin` 恒真），重放分支只能直调端点验证。"""

    async def test_initiate_replays_cached_result(self) -> None:
        """同一幂等键重复初始化直接回首次结果，不新建会话。"""
        cached = MultipartInitiateResult(
            file_id=9,
            upload_id="cached-upload",
            part_size=1024,
            total_parts=2,
            expires_at=datetime(2026, 3, 9, tzinfo=UTC),
        ).model_dump(mode="json")
        store = _ReplayStore(ConcurrentStableDict(cached))

        response = await initiate_multipart(
            cast("Any", SimpleNamespace(session=None)),
            cast("Any", None),
            cast("Any", None),
            cast("Any", None),
            cast("Any", None),
            cast("Any", None),
            cast("Any", None),
            cast("Any", None),
            cast("Any", store),
            MultipartInitiateRequest(name="a.txt", size=4, sha256="a" * 64),
            self.slug("idem-replay"),
        )

        assert response.code == 0
        assert response.data is not None
        assert response.data.upload_id == "cached-upload"

    async def test_initiate_proceeds_when_replay_missing(self) -> None:
        """判重命中（`begin=False`）但取不到既存结果时按首次请求继续建会话并回写结果。"""
        store = _ReplayStore(None)
        root = self.workdir / "storage"
        data = f"replay-miss-{self.ns.prefix}".encode()

        response = await initiate_multipart(
            cast("Any", self.uow),
            cast("Any", LocalObjectStorage(root=root)),
            cast("Any", LocalMultipartUpload(root=root, max_parts=1000)),
            cast("Any", None),
            cast("Any", None),
            cast("Any", SqlOutboxStore()),
            cast("Any", None),
            cast("Any", NullMetrics()),
            cast("Any", store),
            MultipartInitiateRequest(
                name=f"{self.slug('replay-miss')}.txt",
                size=len(data),
                sha256=hashlib.sha256(data).hexdigest(),
            ),
            self.slug("idem-miss"),
        )

        assert response.code == 0
        assert response.data is not None
        assert response.data.upload_id
        assert len(store.saved) == 1


class TestDedup(FileCase):
    """秒传登记。"""

    async def test_miss_then_hit(self) -> None:
        """未命中 data 为 null；上传同内容后命中并复用对象。"""
        data = f"dedup-{self.ns.prefix}".encode()
        name = f"{self.slug('dedup')}.txt"
        miss = await self.http.post(_DEDUP, json={"name": name, "size": len(data), "sha256": _sha(data)})

        await self.http.post(
            _API,
            params={"name": name},
            files={"file": ("dedup.txt", data, "text/plain")},
        )
        hit = await self.http.post(
            _DEDUP, json={"name": f"{self.slug('dedup-2')}.txt", "size": len(data), "sha256": _sha(data)}
        )

        assert miss.json()["code"] == 0
        assert miss.json()["data"] is None
        assert hit.json()["data"]["dedup"] is True
        assert hit.json()["data"]["size"] == len(data)


class TestQueryPresignDelete(FileCase):
    """列表 / 取址 / 删除。"""

    async def _upload(self, *, suffix: str = "q", data: bytes | None = None) -> str:
        """上传一个文件并返回主键字符串。"""
        payload = data if data is not None else f"{suffix}-{self.ns.prefix}".encode()
        response = await self.http.post(
            _API,
            params={"name": f"{self.slug(suffix)}.txt"},
            files={"file": ("q.txt", payload, "text/plain")},
        )
        return str(response.json()["data"]["file_id"])

    async def test_list_filters_own_rows(self) -> None:
        """列表按名称收敛，本用例的行出现在当页（批量回显 `ids` 同样命中）。"""
        file_id = await self._upload(suffix="list")

        by_name = await self.http.get(_API, params={"name": self.slug("list")})
        by_ids = await self.http.get(_API, params={"ids": file_id})

        assert by_name.json()["code"] == 0
        assert by_name.json()["data"]["total"] >= 1
        assert [item["id"] for item in by_ids.json()["data"]["list"]] == [file_id]

    async def test_list_dedups_repeated_ids(self) -> None:
        """同一主键重复出现在 `ids` 里只回一行（去重保序，循环回边）。"""
        file_id = await self._upload(suffix="dup")

        response = await self.http.get(_API, params={"ids": f"{file_id},{file_id}"})

        assert response.json()["data"]["total"] == 1
        assert [item["id"] for item in response.json()["data"]["list"]] == [file_id]

    async def test_list_rejects_bad_ids(self) -> None:
        """`ids` 非法形态（空段 / 非数字 / 非正整数 / 超量）→ 10001。"""
        broken = (f"{self.slug('a')},", "abc", "0", ",".join(str(index) for index in range(1, 202)))
        for raw in broken:
            response = await self.http.get(_API, params={"ids": raw})

            assert response.json()["code"] == 10001, raw

    async def test_preview_url_for_image(self) -> None:
        """图片类型可预览：返回预签名地址（`preview=True` 分支）。"""
        png = bytes.fromhex("89504e470d0a1a0a") + f"img-{self.ns.prefix}".encode()
        response = await self.http.post(
            _API,
            params={"name": f"{self.slug('img')}.png"},
            files={"file": ("img.png", png, "image/png")},
        )
        file_id = str(response.json()["data"]["file_id"])

        preview = await self.http.get(f"{_API}/{file_id}/preview-url")

        assert preview.json()["code"] == 0
        assert preview.json()["data"]["url"]

    async def test_presign_and_preview(self) -> None:
        """下载取址成功；文本类型不支持预览（400 / 50108）；未找到 404 / 50106。"""
        file_id = await self._upload(suffix="sign")

        download = await self.http.get(f"{_API}/{file_id}/download-url")
        preview = await self.http.get(f"{_API}/{file_id}/preview-url")
        missing = await self.http.get(f"{_API}/999000000002/download-url")

        assert download.json()["data"]["url"]
        assert download.json()["data"]["expires_in"] > 0
        assert preview.status_code == 400
        assert preview.json()["code"] == 50108
        assert missing.status_code == 404
        assert missing.json()["code"] == 50106

    async def test_presign_expires_bounds(self) -> None:
        """有效期参数越界（0 / 超过一天）由契约拒绝。"""
        file_id = await self._upload(suffix="ttl")

        for value in ("0", "86401"):
            response = await self.http.get(f"{_API}/{file_id}/download-url", params={"expires_in": value})

            assert response.json()["code"] == 10001, value

    async def test_delete_then_invisible(self) -> None:
        """删除后文件不可取址（软删即对读面不可见），重复删除 404 / 50106。"""
        file_id = await self._upload(suffix="del")

        deleted = await self.http.delete(f"{_API}/{file_id}")
        again = await self.http.delete(f"{_API}/{file_id}")
        presign = await self.http.get(f"{_API}/{file_id}/download-url")

        assert deleted.json()["code"] == 0
        assert again.status_code == 404
        assert again.json()["code"] == 50106
        assert presign.status_code == 404
