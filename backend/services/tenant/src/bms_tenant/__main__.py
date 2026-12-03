"""服务启动入口：`python -m bms_tenant`（读 `[server]` 配置，SIGTERM 先摘流再优雅收尾）。"""

from bms_core.core.run import run_service
from bms_tenant.main import ApplicationFactory

if __name__ == "__main__":  # pragma: no cover - 仅直接执行时生效（模块导入不进入）
    run_service(ApplicationFactory)
