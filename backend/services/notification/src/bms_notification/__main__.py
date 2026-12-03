"""服务启动入口：`python -m bms_notification`（读 `[server]` 配置，SIGTERM 先摘流再优雅收尾）。"""

from bms_core.core.run import run_service
from bms_notification.main import ApplicationFactory

if __name__ == "__main__":  # pragma: no cover - 直接执行才生效（测试内导入走不到启动链）
    run_service(ApplicationFactory)
