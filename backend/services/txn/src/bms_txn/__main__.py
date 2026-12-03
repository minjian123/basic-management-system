"""服务启动入口：`python -m bms_txn`（读 `[server]` 配置，SIGTERM 先摘流再优雅收尾）。"""

from bms_core.core.run import run_service
from bms_txn.main import ApplicationFactory

if __name__ == "__main__":  # pragma: no cover - 直接执行 `python -m bms_txn` 才生效，测试内 import 不进入
    run_service(ApplicationFactory)
