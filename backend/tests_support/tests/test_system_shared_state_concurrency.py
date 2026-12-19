# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportIndexIssue=false
# 理由：运行清单与宿主运行级 Redis 配置按运行期结构断言；测试直接读取宿主内部配置助手（与 T5 同口径）。
"""共享状态并发验收（T12，15_07，Kiwi 3558）。

覆盖：

- 多 worker 并发经真实全局宿主访问同一 txn 服务实例：所有节点就绪且观察到同一 pid / base_url；
- 共享真实 Redis：运行级前缀计数键跨节点保留（无逐例清空前缀）、10 服务 WorkerId 租约键可查；
- 共享库（生产同构 5 库）下每个节点以唯一命名空间经真实 HTTP 写入交易全局事务并可查；
- 用例之间服务进程实例不变（无逐例重启 / 复位）；同一文件 `-n 0` 串行与 `-n 6` 并行结果一致。
"""

from __future__ import annotations

import pytest
import redis

from bms_txn.domains.txn.repositories.ledger import GlobalTxnBranchRepository, GlobalTxnRepository
from tests_support import test_system_host as host
from tests_support.service_cases import TxnSessionCase
from tests_support.system_manifest import read_manifest, validate_manifest_ready
from tests_support.txn import payload_of

pytestmark = pytest.mark.kiwi_id(3558)

CONCURRENCY_SLOTS = 12
"""并发节点数：xdist `-n 6` 下每个 worker 分摊 2 个节点，`-n 0` 串行逐个执行同一断言。"""


class TestSharedStateConcurrency(TxnSessionCase):
    """T12 真实验收：多 worker 并发访问同一已启动系统（共享 Redis / 共享库 / 实例不变）。"""

    @pytest.mark.parametrize("slot", range(CONCURRENCY_SLOTS))
    async def test_concurrent_slot_shares_system_state(self, slot: int) -> None:
        """并发节点：实例全程不变、共享 Redis 键跨节点保留、唯一命名空间经真实 HTTP 落库可查。"""
        manifest = read_manifest()
        unhealthy = validate_manifest_ready(manifest)
        assert not unhealthy, unhealthy
        assert len(manifest.services) == 10

        txn = manifest.services["txn"]
        instance = f"{txn.pid}|{txn.base_url}"
        redis_url, db, prefix = host._redis_settings(manifest.run_id)
        client = redis.Redis.from_url(redis_url, db=db, decode_responses=True, socket_timeout=3.0)
        try:
            # 同一服务实例：所有并发节点记录并观察到同一 pid / base_url
            instances_key = f"{prefix}:t12:instances"
            client.hset(instances_key, f"slot:{slot}", instance)
            assert {str(value) for value in client.hvals(instances_key)} == {instance}

            # 共享真实 Redis：运行前缀计数键只增不减且无过期；10 服务 WorkerId 租约键在共享实例可查
            visits_key = f"{prefix}:t12:visits"
            previous = client.incr(visits_key)
            assert previous >= 1
            assert client.ttl(visits_key) == -1
            keys = [str(key) for key in client.scan_iter(match=f"{prefix}:*", count=200)]
            assert any(f":test:{service_key}:worker_id:v2:" in key for key in keys for service_key in manifest.services)
            assert visits_key in keys

            # 共享库唯一命名空间：真实 HTTP 开启全局事务，再经生产同构平台库断言主记录与分支行
            branch_id = self.branch_id()
            async with self.service_http("identity") as http:
                response = await http.post(
                    "/api/v1/txn/global",
                    json={"branches": [{"branch_id": branch_id, "service": "identity", "db_key": "platform"}]},
                )
            assert response.status_code == 200, response.text
            payload = payload_of(response)
            assert payload["code"] == 0
            data = payload["data"]
            txn_id = data["global_txn_id"]
            assert data["state"] == "active"
            assert data["branches"][0]["branch_id"] == branch_id
            assert await GlobalTxnRepository(self.session).get_by_global_txn_id(txn_id) is not None
            branches = await GlobalTxnBranchRepository(self.session).list_by_txn(txn_id)
            assert [str(item.branch_id) for item in branches] == [branch_id]

            # 用例之间服务进程未重启 / 共享键未被逐例清理
            after = read_manifest()
            assert {key: record.pid for key, record in after.services.items()} == {
                key: record.pid for key, record in manifest.services.items()
            }
            assert client.hget(instances_key, f"slot:{slot}") == instance
        finally:
            client.close()
