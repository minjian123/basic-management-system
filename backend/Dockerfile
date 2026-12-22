# BMS 服务运行镜像（按服务参数化；构建上下文为 backend/）
#
# 构建（CI 服务子流水线 service-build 调用，见 deploy/ci/templates/backend-service.yml）：
#   docker build --provenance=false --build-arg SERVICE=platform -t <registry>/bms-platform:<sha> -f backend/Dockerfile backend/
#   （--provenance=false：BuildKit 默认 attestation 清单推送会被 GitLab Registry 拒绝，报 blob unknown）
# 运行（容器编排 / 部署与回滚见 09_02）：
#   docker run --rm -p 8000:8000 -e BMS_ENV=<环境> <image>
# 口径：依赖以 uv.lock 锁定（--frozen）；**镜像只装 bms_core + 目标服务 + ops**（非目标服务源码不入镜像）；\n#       启动入口 python -m bms_{service}。构建期由 service-build 做**导入自检**（容器内 import 入口模块），\n#       缺模块即构建失败并打印缺失模块名——把「镜像缺模块」从运行时前移到构建期（14_03）。
FROM python:3.14-slim

ARG SERVICE
ENV PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple \
    UV_DEFAULT_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple \
    UV_PROJECT_ENVIRONMENT=/opt/bms-venv \
    UV_NO_SYNC=1 \
    SERVICE=${SERVICE}

# 系统包安全更新（Trivy CRITICAL/HIGH 阻断发版；base 镜像自带包常落后于 Debian 安全更新）；
# apt 换清华源（官方 Debian 源国内慢，与 deploy/ci/Dockerfile.backend 同口径）；
# 显式升级已知高危包（2026-12 Trivy 命中 libc6/libc-bin / libzstd1 / libssl3t64 / openssl /
# openssl-provider-legacy / libpcre2-8-0；修复版见本层 apt-get upgrade 实际取到的 debian-security 版本）；
# APT_SECURITY_REFRESH 由 CI 传当日日期并参与本层命令，令安全更新层每日重建，避免旧层缓存复用导致新 CVE 漏修。
ARG APT_SECURITY_REFRESH=manual
RUN echo "apt-security-refresh=${APT_SECURITY_REFRESH}" \
 && sed -i 's|deb.debian.org|mirrors.tuna.tsinghua.edu.cn|g' /etc/apt/sources.list.d/debian.sources \
 && apt-get update \
 && apt-get upgrade -y \
 && apt-get install -y --only-upgrade libpcre2-8-0 libc6 libc-bin libzstd1 libssl3t64 openssl openssl-provider-legacy \
 && rm -rf /var/lib/apt/lists/*

# uv 固定下限：Trivy 命中 GHSA-hq85-5cpj-mr62（uv 内置 CA 信任 emSign 中间 CA，
# CRITICAL，0.13.4 起修复）。不固定上限，但下限卡住，避免基础镜像层沿用旧 uv 再次报红。
RUN pip install --no-cache-dir "uv>=0.13.4"

WORKDIR /opt/bms
# 工作区元数据：uv.lock 与各成员 pyproject（工作区解析需要；成员源码后续按目标服务 COPY）；
# alembic.ini 供基座定位工程根（bms_core.db.migration._find_backend_root 向上搜根）；
# config*.toml 为配置基线 / 环境分层（密钥不入配置文件，经 BMS_ 环境变量注入）
COPY pyproject.toml uv.lock alembic.ini config.toml config.*.toml ./
COPY libs/bms_core/pyproject.toml libs/bms_core/pyproject.toml
COPY services/platform/pyproject.toml services/platform/pyproject.toml
COPY services/identity/pyproject.toml services/identity/pyproject.toml
COPY services/tenant/pyproject.toml services/tenant/pyproject.toml
COPY services/file/pyproject.toml services/file/pyproject.toml
COPY services/notification/pyproject.toml services/notification/pyproject.toml
COPY services/search/pyproject.toml services/search/pyproject.toml
COPY services/ai/pyproject.toml services/ai/pyproject.toml
COPY services/report/pyproject.toml services/report/pyproject.toml
COPY services/workflow/pyproject.toml services/workflow/pyproject.toml
COPY services/open/pyproject.toml services/open/pyproject.toml
COPY services/txn/pyproject.toml services/txn/pyproject.toml
# 第三方依赖层（不装工作区成员；锁文件零漂移）
# `--no-dev`：dev 组含跨仓路径依赖 `engkit`（`../../engkit`，2026-10-27 起），镜像内无该源码；
# 运行镜像也不需要 pytest / ruff 等开发件（实测：路径依赖缺失时含 dev 的 sync 报错、`--no-dev` 正常）
RUN uv sync --frozen --no-dev --no-install-workspace --package "bms-${SERVICE}" && rm -rf /root/.cache

# 工作区成员源码（共享基座库 + 目标服务）
COPY libs/bms_core/src libs/bms_core/src
COPY services/${SERVICE}/src services/${SERVICE}/src
RUN uv sync --frozen --no-dev --package "bms-${SERVICE}" && rm -rf /root/.cache

# 建表能力：alembic（迁移机制保留，当前无脚本）+ 运维脚本（部署流程内一次性建表容器复用本镜像，
# 版本与发布一致；见 09_02 详细设计 4.3）。均为纯 Python / SQL，不引入新依赖。
COPY alembic ./alembic
COPY ops ./ops

# 运行时移除 pip（base 镜像自带；其 vendored msgpack / setuptools 会被镜像扫描按包计洞，
# 运行时不需要 pip——venv 自包含、uv 二进制不受影响）
RUN python -m pip uninstall -y pip

ENV PATH=/opt/bms-venv/bin:$PATH
# 容器内服务标识兜底（09_04）：`[app].service` 不读 `SERVICE`，一镜像一服务，故按构建参数固化；
# 编排显式值优先（deploy/compose/services.yml），本层只保证「直接 docker run / 手工 exec」也拿到标识。
# 与 `SERVICE` 同源，避免两处各写一份服务键。
ENV BMS_APP__SERVICE=${SERVICE}
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"]
CMD ["sh", "-c", "exec python -m bms_${SERVICE}"]
