"""审计分片仓储再导出（Kiwi 3237）：与基座同一实现。

`log` 域的分片台账 / 运行期建表 / 链尾读取 / 跨片查询全部上移到 `bms_core.audit.shard_repository`
（06_02），本模块只留再导出。两域共用一份仓储，才不会出现「log 一套、audit 一套」的漂移。
"""

from __future__ import annotations

import pytest

from bms_core.audit import shard_repository as base_repository
from bms_platform.domains.log.repositories import shard as domain_shard
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3237)


class TestLogShardRepositoryReexport(PlatformUnitCase):
    """再导出面与基座同一。"""

    async def test_all_lists_single_symbol(self) -> None:
        """`__all__` 只有 `LogShardRepository` 一项。"""
        assert list(domain_shard.__all__) == ["LogShardRepository"]

    async def test_repository_is_same_class(self) -> None:
        """导出的类就是基座那个类（同一对象，不是子类副本）。"""
        assert domain_shard.LogShardRepository is base_repository.LogShardRepository

    async def test_repository_declares_key_methods(self) -> None:
        """关键读写面仍在（再导出不得顺手裁剪能力）。"""
        for name in ("ensure_shard", "ledger", "last_hash", "insert", "insert_many", "page", "get", "mark_archived"):
            assert hasattr(domain_shard.LogShardRepository, name), name
