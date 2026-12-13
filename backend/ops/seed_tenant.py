"""演示租户注册 CLI 薄壳（实现已下沉 `bms_core.tenant.seed.demo`；16-6）。

命令、参数与退出码保持不变：

```bash
cd backend
uv run python -m ops.seed_tenant --dry-run
uv run python -m ops.seed_tenant
```

口径：`ops/` 属运维通道，本脚本只做入口转发；演示租户注册行（`demo` / `acme`）
只在开发 / 演示环境显式执行，不进入产品初始化数据（产品环境由开通流程创建租户）。
统一编排请用 `python -m ops.seed_platform --with-demo`。
"""

from typing import Any

from bms_core.tenant.seed.demo import build_tenant_parser as build_parser
from bms_core.tenant.seed.demo import tenant_main as main
from bms_core.tenant.seed.tenant import TenantSeed, resolve_url
from ops._worker import worker_id_lease_sync

RUN_IMAGE = "*"
"""本脚本只依赖 `bms_core` 与 `ops`（不导入任何服务包），任意服务镜像均可运行。"""

__all__ = [
    "TenantSeed",
    "build_parser",
    "main",
    "resolve_url",
]


def __getattr__(name: str) -> Any:
    """惰性转发基座模块的模块级属性（如 `SysTenant`）。

    Args:
        name: 属性名。

    Returns:
        Any: 基座模块中的同名属性。

    Raises:
        AttributeError: 基座模块无该属性。
    """
    from bms_core.tenant.seed import tenant as _impl

    return getattr(_impl, name)


if __name__ == "__main__":
    with worker_id_lease_sync():
        raise SystemExit(main())
