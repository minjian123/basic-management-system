"""作业库键提供者（Kiwi 2888）。

为什么钉住：worker 只处理**本服务**库里的作业，库键清单错了会跨服务抢活（写出别人的数据）或漏扫
自己的租户库（作业永远不执行）。三处必须钉死：① 平台链由本服务标识派生且排在最前；② 租户链由
租户注册库的 `db_basis` 派生；③ 清单按 TTL 缓存——每次 tick 都查注册库会把调度周期拖成秒级抖动。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.db.engine import EngineFactory
from bms_core.jobs import keys as keys_module
from bms_core.jobs.keys import JobDbKeys
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2888)


class _RecordingFactory:
    """引擎工厂替身：只回答「注册库地址」（本模块只用到 `resolved_url`）。"""

    def __init__(self, url: str = "postgresql+psycopg://registry/db") -> None:
        """初始化。

        Args:
            url: 注册库连接串。
        """
        self.url = url
        self.asked: ConcurrentStableList[str] = ConcurrentStableList()

    def resolved_url(self, db_key: str) -> str:
        """记录并返回注册库地址。"""
        self.asked.add(db_key)
        return self.url


class _KeysCase(UnitCase):
    """公共前置：装置租户引用返回值。"""

    def install_refs(self, bases: ConcurrentStableList[str]) -> ConcurrentStableList[Any]:
        """装租户引用（返回可继续追加的集合，供缓存失效用例复用）。

        Args:
            bases: 租户库名基清单。

        Returns:
            ConcurrentStableList[Any]: 引用集合（用例可再追加）。
        """
        refs: ConcurrentStableList[Any] = ConcurrentStableList(_ref(basis) for basis in bases)
        self.monkeypatch.setattr(keys_module, "tenant_refs", _async_returning(refs))
        return refs

    def build(
        self,
        factory: _RecordingFactory,
        *,
        service_key: str,
        include_platform_chain: bool = True,
        ttl_seconds: float = 60.0,
    ) -> JobDbKeys:
        """构造库键提供者。

        Args:
            factory: 引擎工厂替身。
            service_key: 服务标识。
            include_platform_chain: 是否含平台链。
            ttl_seconds: 缓存有效期。

        Returns:
            JobDbKeys: 提供者实例。
        """
        return JobDbKeys(
            registry_factory=cast("EngineFactory", factory),
            service_key=service_key,
            ttl_seconds=ttl_seconds,
            include_platform_chain=include_platform_chain,
        )


class TestKeyList(_KeysCase):
    """库键清单：平台链在前、租户链随后。"""

    async def test_platform_chain_first(self) -> None:
        """平台库键由服务标识派生并排在最前。"""
        self.install_refs(ConcurrentStableList())
        keys = self.build(_RecordingFactory(), service_key="platform")

        result = await keys()

        assert list(result) == ["platform_platform"]

    async def test_tenant_chain_derived_from_registry(self) -> None:
        """租户库键按注册库的 `db_basis` 派生（本服务前缀）。"""
        self.install_refs(ConcurrentStableList(["acme", "globex"]))
        keys = self.build(_RecordingFactory(), service_key="file")

        result = await keys()

        assert list(result) == ["platform_file", "tenant_file_acme", "tenant_file_globex"]

    async def test_registry_lookup_uses_tenant_unit_key(self) -> None:
        """解析注册库地址时按租户单元平台键取值（不借用本服务键）。"""
        factory = _RecordingFactory()
        self.install_refs(ConcurrentStableList())
        keys = self.build(factory, service_key="file")

        await keys()

        assert list(factory.asked) == ["platform_tenant"]

    async def test_platform_chain_can_be_excluded(self) -> None:
        """可只扫租户链（纯租户 worker 的口径）。"""
        self.install_refs(ConcurrentStableList(["acme"]))
        keys = self.build(_RecordingFactory(), service_key="file", include_platform_chain=False)

        result = await keys()

        assert list(result) == ["tenant_file_acme"]


class TestCache(_KeysCase):
    """TTL 缓存：命中不查注册库、过期重算。"""

    async def test_cached_within_ttl(self) -> None:
        """TTL 内重复调用不重复查注册库。"""
        factory = _RecordingFactory()
        self.install_refs(ConcurrentStableList(["acme"]))
        keys = self.build(factory, service_key="file", ttl_seconds=60.0)

        first = await keys()
        second = await keys()

        assert list(first) == list(second)
        assert len(factory.asked) == 1

    async def test_expired_cache_is_recomputed(self) -> None:
        """缓存失效后重新解析（新开租户最迟一个 TTL 纳入）。"""
        factory = _RecordingFactory()
        refs = self.install_refs(ConcurrentStableList(["acme"]))
        keys = self.build(factory, service_key="file", ttl_seconds=0.0)

        await keys()
        refs.add(_ref("globex"))
        result = await keys()

        assert "tenant_file_globex" in list(result)
        assert len(factory.asked) == 2


def _ref(basis: str) -> Any:
    """构造最小租户引用（只带 `db_basis`）。

    Args:
        basis: 租户库名基。

    Returns:
        Any: 引用对象。
    """
    return SimpleNamespace(db_basis=basis)


def _async_returning(value: Any) -> Any:
    """把值包装成异步取值函数（`tenant_refs` 的签名）。

    Args:
        value: 返回值。

    Returns:
        Any: 异步函数。
    """

    async def _call(url: str) -> Any:
        del url
        return value

    return _call
