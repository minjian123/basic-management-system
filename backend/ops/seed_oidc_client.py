"""OIDC 客户端种子脚本（幂等）：写入 BMS 兼作 IdP 的联调客户端（仅 dev / E2E 显式执行）。

**16-6 变更**：不再内建 `bms-demo-client` / `bms-demo-secret` 缺省值——客户端标识必填，
密钥只从环境变量 `OIDC_DEMO_CLIENT_SECRET` 读取；生产配置不含演练凭据。
演示客户端由 `deploy/registry/demo.toml` 的 `demo-oidc-client` 声明装载。

用法：

```bash
cd backend
OIDC_DEMO_CLIENT_SECRET=my-secret uv run python -m ops.seed_oidc_client \\
    --client-id bms-demo-client --redirect-uri http://localhost:8080/callback
```

- URL 解析：租户库 `--url` > `BMS_MIGRATION_URL` > 配置租户库 URL；
- 幂等：按 `client_id` 判存——存在即更新（回调 / scope / 状态 / 密钥哈希），不存在即创建；
- `client_secret` 落库只存 PBKDF2 哈希，明文在输出打印供联调。
"""

import argparse
import os

from sqlalchemy.engine import make_url

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import get_settings
from bms_core.tenant.seed.demo import DEMO_CLIENT_REDIRECT_URI, DEMO_CLIENT_SECRET_ENV
from bms_core.tenant.seed.sso import seed_client
from ops._worker import run_with_worker_id

RUN_IMAGE = "*"
"""本脚本只依赖 `bms_core` 与 `ops`（不导入任何服务包），任意服务镜像均可运行。"""


def build_parser() -> argparse.ArgumentParser:
    """构建命令行解析器。

    Returns:
        argparse.ArgumentParser: 解析器。
    """
    parser = argparse.ArgumentParser(description="OIDC 客户端种子（sys_client，幂等；标识必填）")
    parser.add_argument("--url", default="", help="identity 租户库连接串（缺省读 BMS_MIGRATION_URL / 配置）")
    parser.add_argument("--client-id", required=True, help="客户端标识（必填）")
    parser.add_argument("--name", default="BMS Demo Client", help="应用名称")
    parser.add_argument(
        "--redirect-uri", default=None, help="回调地址（可多次传入；缺省单条本地回调）", action="append"
    )
    parser.add_argument("--scope", default="openid", help="scope（空格分隔；缺省 openid）")
    parser.add_argument("--dry-run", action="store_true", help="仅输出目标库与种子清单")
    return parser


def _tenant_url(url: str) -> str:
    """解析租户库 URL（参数 > `BMS_MIGRATION_URL` > 配置租户库 URL）。

    Args:
        url: 命令行传入的 URL（空串表示未指定）。

    Returns:
        str: 租户库连接串。
    """
    if url:
        return url
    env_url = os.environ.get("BMS_MIGRATION_URL", "")
    if env_url:
        return env_url
    return get_settings().database.tenants.url


def main(argv: ConcurrentStableList[str] | None = None) -> int:
    """入口。

    Args:
        argv: 命令行参数。

    Returns:
        int: 退出码。
    """
    args = build_parser().parse_args(argv)
    secret = os.environ.get(DEMO_CLIENT_SECRET_ENV, "").strip()
    if not secret:
        print(f"[seed_oidc_client] 缺少客户端密钥：请设置环境变量 {DEMO_CLIENT_SECRET_ENV}")
        return 2
    url = _tenant_url(args.url)
    redirect_uris = (
        ConcurrentStableList(args.redirect_uri)
        if args.redirect_uri
        else ConcurrentStableList([DEMO_CLIENT_REDIRECT_URI])
    )
    scopes = ConcurrentStableList(item for item in args.scope.split() if item)
    if args.dry_run:
        print(f"[seed_oidc_client] 租户库：{make_url(url).render_as_string(hide_password=True)}")
        print(f"[seed_oidc_client] 客户端：{args.client_id}（redirect_uris={redirect_uris} scopes={scopes}）")
        return 0
    created, updated = run_with_worker_id(
        lambda: seed_client(
            url,
            client_id=args.client_id,
            name=args.name,
            redirect_uris=redirect_uris,
            scopes=scopes,
            secret=secret,
        )
    )
    print(f"[seed_oidc_client] client_id={args.client_id} client_secret={secret}（新增 {created} / 更新 {updated}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
