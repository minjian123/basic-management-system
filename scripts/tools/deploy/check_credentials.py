#!/usr/bin/env python3
"""部署凭据自检与有效期巡检（09_04 §3.2）。

两个子命令（**只依赖标准库**，可在部署机直接运行）：

- `check`：读取 `deploy/.env`（或环境变量）的 `GITLAB_API_URL` / `GITLAB_API_TOKEN` /
  `GITLAB_REGISTRY_TOKEN`，调 GitLab API 校验有效性与 scope；退出码 0 全部有效、1 有失效 /
  缺权限、2 API 不可达（区分「不可达」与「已过期」，不可达不触发告警风暴）。
- `expiry [--days 30]`：取各 token 的 `expires_at`，输出「键 / 到期日 / 剩余天数 / 状态」；
  剩余天数低于阈值告警；退出码 0 无告警、1 有临期或失效、2 API 不可达。

口径（09_04 设计 §3.2）：

- **不打印 token 明文**：只输出「有效 / scope / 到期日 / 剩余天数」；
- **报告生效来源**：环境变量优先于 `deploy/.env`（实测踩坑：旧 `GITLAB_API_TOKEN` 残留环境变量
  遮蔽 `.env` 新值，改 `.env` 后仍 401）——两处不一致即报错，避免「改了却没用」；
- 到期日以 GitLab API 为唯一事实源，本地 `.env` 不保存到期日。

用法：

```bash
python3 scripts/tools/deploy/check_credentials.py --deploy-dir deploy check
python3 scripts/tools/deploy/check_credentials.py --deploy-dir deploy expiry --days 30
```
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
"""仓库根（`scripts/tools/deploy/check_credentials.py` 上溯 3 级）。"""

_SRC_ROOT = REPO_ROOT / "backend" / "libs" / "bms_core" / "src"
if str(_SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(_SRC_ROOT))

from bms_core.core.concurrent import (  # noqa: E402
    ConcurrentStableDict,
    ConcurrentStableList,
)

GITLAB_URL_KEY = "GITLAB_API_URL"
"""GitLab API 基址键（含 `/api/v4`）。"""

CREDENTIAL_KEYS = ("GITLAB_API_TOKEN", "GITLAB_REGISTRY_TOKEN")
"""受检凭据键（CI 触发用 API token；镜像推拉用 registry token）。"""

REQUIRED_SCOPES = ConcurrentStableDict(
    {
        "GITLAB_API_TOKEN": ConcurrentStableList(["api"]),
        "GITLAB_REGISTRY_TOKEN": ConcurrentStableList(["read_registry", "write_registry"]),
    }
)
"""各凭据必需的 scope（缺任一项即判「缺权限」）。"""

FIX_HINT = (
    "修复入口：GitLab → User Settings → Access Tokens 新建 PAT"
    "（勾选 api / read_registry / write_registry），写入 deploy/.env"
)
"""失效 / 缺权限时的统一指路文案。"""


@dataclass(frozen=True)
class Credential:
    """一条凭据的解析结果。

    Attributes:
        key: 环境变量键名。
        value: 凭据值（**只在内存中使用，不打印**）。
        source: 生效来源（`环境变量` / `.env` / `缺失`）。
        conflict: 环境变量与 `.env` 是否不一致（不一致即遮蔽风险）。
    """

    key: str
    value: str
    source: str
    conflict: bool


@dataclass(frozen=True)
class TokenStatus:
    """一条凭据的自检结果。

    Attributes:
        key: 环境变量键名。
        state: `ok` / `invalid` / `missing` / `unreachable`。
        detail: 可读说明（不含凭据值）。
        scopes: token 的 scope 清单。
        expires_at: 到期日（`YYYY-MM-DD`，未知为空串）。
    """

    key: str
    state: str
    detail: str
    scopes: ConcurrentStableList[str]
    expires_at: str


def parse_env_text(text: str) -> ConcurrentStableDict[str, str]:
    """解析 `.env` 文本（`KEY=VALUE`，忽略注释与空行）。

    Args:
        text: 文件内容。

    Returns:
        ConcurrentStableDict[str, str]: 键值表（值保留原始字符串，不去引号）。
    """
    values: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values.set(key.strip(), value.strip())
    return values


def _environment(environ: ConcurrentStableDict[str, str] | None = None) -> ConcurrentStableDict[str, str]:
    """取进程环境（缺省 `os.environ` 转插入序集合类，供 `Mapping` 之外的统一口径使用）。"""
    if environ is not None:
        return environ
    return ConcurrentStableDict({key: os.environ[key] for key in os.environ})


def resolve_credentials(
    deploy_dir: Path, environ: ConcurrentStableDict[str, str] | None = None
) -> ConcurrentStableDict[str, Credential]:
    """按「环境变量优先、`.env` 兜底」解析凭据，并标记遮蔽冲突。

    Args:
        deploy_dir: deploy 目录（读 `.env`）。
        environ: 进程环境（缺省 `os.environ`；测试注入用）。

    Returns:
        ConcurrentStableDict[str, Credential]: 键 → 凭据解析结果。
    """
    env_path = deploy_dir / ".env"
    file_values = (
        parse_env_text(env_path.read_text(encoding="utf-8")) if env_path.is_file() else (ConcurrentStableDict())
    )
    source_env = _environment(environ)
    resolved: ConcurrentStableDict[str, Credential] = ConcurrentStableDict()
    for key in CREDENTIAL_KEYS:
        from_env = source_env.get(key, "")
        from_file = file_values.get(key, "")
        if from_env:
            resolved.set(
                key,
                Credential(
                    key=key,
                    value=from_env,
                    source="环境变量",
                    conflict=bool(from_file) and from_file != from_env,
                ),
            )
        elif from_file:
            resolved.set(key, Credential(key=key, value=from_file, source=".env", conflict=False))
        else:
            resolved.set(key, Credential(key=key, value="", source="缺失", conflict=False))
    return resolved


def resolve_api_url(deploy_dir: Path, environ: ConcurrentStableDict[str, str] | None = None) -> str:
    """取 GitLab API 基址（环境变量优先、`.env` 兜底）。

    Args:
        deploy_dir: deploy 目录。
        environ: 进程环境（缺省 `os.environ`）。

    Returns:
        str: 基址（缺失返回空串）。
    """
    source_env = _environment(environ)
    from_env = source_env.get(GITLAB_URL_KEY, "")
    if from_env:
        return from_env
    env_path = deploy_dir / ".env"
    if not env_path.is_file():
        return ""
    return parse_env_text(env_path.read_text(encoding="utf-8")).get(GITLAB_URL_KEY, "")


def _fetch_token_payload(api_url: str, token: str, *, timeout: float = 15.0) -> tuple[str, str, object]:
    """调用 `/personal_access_tokens/self` 取 token 自述信息。

    Args:
        api_url: GitLab API 基址（含 `/api/v4`）。
        token: 凭据值（只进请求头，不回显）。
        timeout: 请求超时（秒）。

    Returns:
        tuple[str, str, object]: `(状态, 说明, 载荷)`；状态取 `ok` / `invalid` / `unreachable`。
    """
    url = f"{api_url.rstrip('/')}/personal_access_tokens/self"
    request = urllib.request.Request(url, headers={"PRIVATE-TOKEN": token})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            return "invalid", f"HTTP {exc.code}（token 失效 / 无权限）", None
        return "invalid", f"HTTP {exc.code}", None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return "unreachable", f"不可达：{exc}", None
    return "ok", "", payload


def evaluate_token(key: str, credential: Credential, api_url: str, *, timeout: float = 15.0) -> TokenStatus:
    """判定单条凭据的有效性、scope 与到期日。

    Args:
        key: 凭据键名。
        credential: 凭据解析结果。
        api_url: GitLab API 基址。
        timeout: 请求超时（秒）。

    Returns:
        TokenStatus: 判定结果（不含凭据值）。
    """
    if not credential.value:
        return TokenStatus(
            key=key,
            state="missing",
            detail=f"未配置（来源：{credential.source}）；{FIX_HINT}",
            scopes=ConcurrentStableList(),
            expires_at="",
        )
    if not api_url:
        return TokenStatus(
            key=key,
            state="unreachable",
            detail=f"缺少 {GITLAB_URL_KEY}（来源：环境变量 / deploy/.env）",
            scopes=ConcurrentStableList(),
            expires_at="",
        )
    state, detail, payload = _fetch_token_payload(api_url, credential.value, timeout=timeout)
    if state != "ok" or not isinstance(payload, dict):
        return TokenStatus(
            key=key,
            state=state,
            detail=f"{detail}；{FIX_HINT}" if state == "invalid" else detail,
            scopes=ConcurrentStableList(),
            expires_at="",
        )
    return judge_payload(key, _as_stable(payload))


def _as_stable(value: object) -> ConcurrentStableDict[str, object]:
    """把 JSON 返回体转为插入序集合类（非映射返回空集）。"""
    if isinstance(value, Mapping):
        return ConcurrentStableDict({str(key): item for key, item in value.items()})
    return ConcurrentStableDict()


def judge_payload(key: str, payload: ConcurrentStableDict[str, object]) -> TokenStatus:
    """按 token 自述信息判定状态（纯函数：供单测直接驱动，不触网）。

    Args:
        key: 凭据键名（决定必需 scope）。
        payload: `/personal_access_tokens/self` 返回体（scopes / expires_at / revoked / active）。

    Returns:
        TokenStatus: 判定结果。
    """
    required = REQUIRED_SCOPES.get(key, ConcurrentStableList())
    raw_scopes = payload.get("scopes")
    items = raw_scopes if isinstance(raw_scopes, list) else []
    scopes = ConcurrentStableList(str(item) for item in items)
    missing = ConcurrentStableList(name for name in required if name not in scopes)
    expires_at = str(payload.get("expires_at") or "")
    if payload.get("revoked") is True or payload.get("active") is False:
        return TokenStatus(
            key=key,
            state="invalid",
            detail=f"token 已撤销 / 停用；{FIX_HINT}",
            scopes=scopes,
            expires_at=expires_at,
        )
    if missing:
        return TokenStatus(
            key=key,
            state="invalid",
            detail=f"缺 scope：{', '.join(missing)}；{FIX_HINT}",
            scopes=scopes,
            expires_at=expires_at,
        )
    return TokenStatus(key=key, state="ok", detail="有效", scopes=scopes, expires_at=expires_at)


def days_left(expires_at: str, today: date | None = None) -> int | None:
    """计算剩余天数（无到期日返回 None）。

    Args:
        expires_at: 到期日（`YYYY-MM-DD`）。
        today: 基准日期（缺省当天）。

    Returns:
        int | None: 剩余天数（已过期可为负）。
    """
    if not expires_at:
        return None
    try:
        deadline = date.fromisoformat(expires_at[:10])
    except ValueError:
        return None
    base = today or datetime.now(UTC).date()
    return (deadline - base).days


def format_status_table(rows: ConcurrentStableList[TokenStatus], sources: ConcurrentStableDict[str, str]) -> str:
    """渲染自检结果表（键 / 来源 / 状态 / scope / 到期日）。

    Args:
        rows: 逐凭据判定结果。
        sources: 键 → 生效来源。

    Returns:
        str: 多行文本表。
    """
    lines = ConcurrentStableList(["键 | 来源 | 状态 | scope | 到期日"])
    for row in rows:
        scope_text = ",".join(row.scopes) if row.scopes else "-"
        expires = row.expires_at or "-"
        lines.add(f"{row.key} | {sources.get(row.key, '-')} | {row.state} | {scope_text} | {expires}")
        lines.add(f"  说明：{row.detail}")
    return "\n".join(lines)


def format_expiry_table(
    rows: ConcurrentStableList[TokenStatus],
    threshold: int,
    today: date | None = None,
) -> str:
    """渲染到期巡检表（键 / 到期日 / 剩余天数 / 状态）。

    Args:
        rows: 逐凭据判定结果。
        threshold: 临期阈值（天）。
        today: 基准日期（缺省当天）。

    Returns:
        str: 多行文本表。
    """
    lines = ConcurrentStableList(["键 | 到期日 | 剩余天数 | 状态"])
    for row in rows:
        remaining = days_left(row.expires_at, today)
        if row.state in ("missing", "invalid"):
            status = "失效"
            remaining_text = "-"
        elif remaining is None:
            status = "未知"
            remaining_text = "-"
        elif remaining < 0:
            status = "已过期"
            remaining_text = str(remaining)
        elif remaining <= threshold:
            status = "临期"
            remaining_text = str(remaining)
        else:
            status = "正常"
            remaining_text = str(remaining)
        lines.add(f"{row.key} | {row.expires_at or '-'} | {remaining_text} | {status}")
    return "\n".join(lines)


def _conflict_report(
    credentials: ConcurrentStableDict[str, Credential],
) -> ConcurrentStableList[str]:
    """生成遮蔽冲突说明（环境变量与 `.env` 不一致）。"""
    messages = ConcurrentStableList[str]()
    for key, credential in credentials.items():
        if credential.conflict:
            messages.add(
                f"{key}：环境变量优先于 deploy/.env 且两者不一致（生效来源=环境变量）——"
                "请 `unset` 残留环境变量或同步两处，否则改 .env 不生效"
            )
    return messages


def cmd_check(deploy_dir: Path) -> int:
    """执行 `check`：有效性 + scope，退出码 0/1/2。

    Args:
        deploy_dir: deploy 目录。

    Returns:
        int: 退出码。
    """
    api_url = resolve_api_url(deploy_dir)
    credentials = resolve_credentials(deploy_dir)
    sources = ConcurrentStableDict({key: item.source for key, item in credentials.items()})
    rows = ConcurrentStableList(evaluate_token(key, item, api_url) for key, item in credentials.items())
    print(format_status_table(rows, sources))
    conflicts = _conflict_report(credentials)
    for message in conflicts:
        print(f"[凭据来源] {message}", file=sys.stderr)
    states = ConcurrentStableList(row.state for row in rows)
    if "unreachable" in states:
        print(
            f"[凭据自检] GitLab API 不可达（{GITLAB_URL_KEY} 缺失或网络不通），退出码 2",
            file=sys.stderr,
        )
        return 2
    if conflicts or any(state in ("invalid", "missing") for state in states):
        print("[凭据自检] 未通过：见上表与修复入口", file=sys.stderr)
        return 1
    print("[凭据自检] 通过")
    return 0


def cmd_expiry(deploy_dir: Path, threshold: int) -> int:
    """执行 `expiry`：到期日与剩余天数，退出码 0/1/2。

    Args:
        deploy_dir: deploy 目录。
        threshold: 临期阈值（天）。

    Returns:
        int: 退出码。
    """
    api_url = resolve_api_url(deploy_dir)
    credentials = resolve_credentials(deploy_dir)
    rows = ConcurrentStableList(evaluate_token(key, item, api_url) for key, item in credentials.items())
    print(format_expiry_table(rows, threshold))
    if any(row.state == "unreachable" for row in rows):
        print(
            f"[凭据巡检] GitLab API 不可达（{GITLAB_URL_KEY} 缺失或网络不通），退出码 2",
            file=sys.stderr,
        )
        return 2
    alarming = ConcurrentStableList(
        row
        for row in rows
        if row.state in ("missing", "invalid")
        or (days_left(row.expires_at) is not None and (days_left(row.expires_at) or 0) <= threshold)
    )
    if alarming:
        print(
            f"[凭据巡检] {len(alarming)} 项临期 / 失效（阈值 {threshold} 天）",
            file=sys.stderr,
        )
        return 1
    print(f"[凭据巡检] 无告警（阈值 {threshold} 天）")
    return 0


def _parse_args(argv: ConcurrentStableList[str] | None) -> argparse.Namespace:
    """解析命令行参数。"""
    parser = argparse.ArgumentParser(description="部署凭据自检 / 有效期巡检（09_04）")
    parser.add_argument("--deploy-dir", default=str(REPO_ROOT / "deploy"), help="deploy 目录（读 .env）")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check", help="校验 token 有效性与 scope（退出码 0/1/2）")
    expiry = sub.add_parser("expiry", help="列到期日与剩余天数（退出码 0/1/2）")
    expiry.add_argument("--days", type=int, default=30, help="临期阈值（天，缺省 30）")
    return parser.parse_args(list(argv) if argv is not None else None)


def main(argv: ConcurrentStableList[str] | None = None) -> int:
    """CLI 入口。"""
    args = _parse_args(argv)
    deploy_dir = Path(args.deploy_dir).resolve()
    if not deploy_dir.is_dir():
        print(f"错误：deploy 目录不存在：{deploy_dir}", file=sys.stderr)
        return 2
    if args.command == "check":
        return cmd_check(deploy_dir)
    return cmd_expiry(deploy_dir, args.days)


if __name__ == "__main__":
    raise SystemExit(main())
