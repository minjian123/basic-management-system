"""默认会话安全（Kiwi 2860）。

为什么钉住：会话 id 必须与 `sys_session` 主键、JWT `jti` **同源**（三处同值才能用一份 id 串起登录态）；
指纹必须只由密钥 + ip + UA 决定且不落原始值——指纹若随请求头空白差异漂移，设备一致性校验会把正常用户
踢下线；黑名单键落在 global 域，租户解析完成前就要能判定登出，键前缀写错等于登出不生效。
"""

from __future__ import annotations

import pytest

from bms_core.core.config import Settings
from bms_core.security.session import (
    BLACKLIST_KEY_PREFIX,
    DefaultSessionSecurity,
    DefaultSessionSecurityFactory,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2860)


class TestSessionId(UnitCase):
    """会话 id：雪花十进制串。"""

    def test_new_session_id_is_snowflake_digits(self) -> None:
        """会话 id 为十进制雪花串（可直接作 `sys_session.id` 与 JWT `jti`）。"""
        security = DefaultSessionSecurity(secret_key="s3cr3t")

        session_id = security.new_session_id()

        assert session_id.isdigit()
        assert int(session_id) > 0

    def test_new_session_id_is_unique(self) -> None:
        """连续两次生成不同（同一毫秒也不撞）。"""
        security = DefaultSessionSecurity(secret_key="s3cr3t")

        assert security.new_session_id() != security.new_session_id()


class TestFingerprint(UnitCase):
    """会话指纹：HMAC 摘要，稳定且不含原始值。"""

    def test_same_input_yields_same_fingerprint(self) -> None:
        """同一 ip + UA 恒定同值（多实例共用密钥即可比对）。"""
        security = DefaultSessionSecurity(secret_key="s3cr3t")

        first = security.fingerprint(ip="10.0.0.8", user_agent="Mozilla/5.0")
        second = security.fingerprint(ip="10.0.0.8", user_agent="Mozilla/5.0")

        assert first == second
        assert len(first) == 64
        assert first.islower()
        assert "10.0.0.8" not in first

    def test_device_change_changes_fingerprint(self) -> None:
        """ip / UA 任一变化即换指纹（换设备可被识别）。"""
        security = DefaultSessionSecurity(secret_key="s3cr3t")
        base = security.fingerprint(ip="10.0.0.8", user_agent="Mozilla/5.0")

        assert security.fingerprint(ip="10.0.0.9", user_agent="Mozilla/5.0") != base
        assert security.fingerprint(ip="10.0.0.8", user_agent="curl/8") != base

    def test_missing_ip_and_user_agent_are_allowed(self) -> None:
        """ip / UA 缺失按空串参与摘要（不抛错、不退化为固定串）。"""
        security = DefaultSessionSecurity(secret_key="s3cr3t")

        empty = security.fingerprint(ip=None, user_agent=None)

        assert empty == security.fingerprint(ip="", user_agent="")
        assert empty != security.fingerprint(ip="10.0.0.8", user_agent=None)

    def test_secret_key_changes_fingerprint(self) -> None:
        """密钥不同即指纹不同（跨环境不可复用）。"""
        assert DefaultSessionSecurity(secret_key="a").fingerprint(ip="1.1.1.1", user_agent="ua") != (
            DefaultSessionSecurity(secret_key="b").fingerprint(ip="1.1.1.1", user_agent="ua")
        )


class TestBlacklistKey(UnitCase):
    """会话黑名单键：global 域前缀 + 会话 id。"""

    def test_key_belongs_to_global_scope(self) -> None:
        """键为 `bms:global:token:blacklist:{jti}`。"""
        security = DefaultSessionSecurity(secret_key="s3cr3t")

        assert security.blacklist_key("jti-1") == f"{BLACKLIST_KEY_PREFIX}:jti-1"
        assert BLACKLIST_KEY_PREFIX == "bms:global:token:blacklist"


class TestFactory(UnitCase):
    """工厂：从 `[security].secret_key` 取密钥。"""

    def test_reads_secret_key_from_settings(self) -> None:
        """配置的密钥决定指纹（同一 ip / UA 与显式构造一致）。"""
        settings = Settings.model_validate({"security": {"secret_key": "from-config"}})

        security = DefaultSessionSecurityFactory(settings).create()

        assert isinstance(security, DefaultSessionSecurity)
        assert security.plugin_name == "default"
        assert security.fingerprint(ip="1.1.1.1", user_agent="ua") == DefaultSessionSecurity(
            secret_key="from-config"
        ).fingerprint(ip="1.1.1.1", user_agent="ua")

    def test_empty_secret_key_still_works(self) -> None:
        """密钥为空时构造不抛错（生产由启动校验拦；此处只钉不住构造）。"""
        security = DefaultSessionSecurityFactory(Settings()).create()

        assert security.new_session_id().isdigit()
