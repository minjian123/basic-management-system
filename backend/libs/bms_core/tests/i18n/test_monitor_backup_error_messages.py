"""监控与备份错误码、HTTP 映射、异常类与双语文案（01_02；Kiwi 3639）。

口径：
- `93101~93108`（监控 / 缓存）与 `94001~94005`（备份）共 13 码进入全局 `ErrorCode`，落 9xxxx 段；
- HTTP 状态按语义写入 `ERROR_CODE_HTTP_STATUS`（非 200），与异常类默认 `http_status` 双源一致；
- 异常类挂 `MonitorError` / `BackupError` 两个子段基（均属 `BizError`），缺省消息回落 `error.{code}`；
- 中英双语文案与详细设计 §5.1 逐字一致，并经 `MESSAGE_SEEDS` / `default_message` 可读。
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.error_codes import ERROR_CODE_HTTP_STATUS, ErrorCode
from bms_core.core.exceptions import (
    BackupAlreadyRunningError,
    BackupError,
    BackupExecutionFailedError,
    BackupFileNotFoundError,
    BackupRestoreVerifyInvalidError,
    BackupTaskExistsError,
    BizError,
    CacheCleanFailedError,
    CacheDependencyUnavailableError,
    CachePersistentKeyForbiddenError,
    CachePrefixInvalidError,
    CachePrefixUnknownError,
    CacheRefreshFailedError,
    GrafanaConfigUnavailableError,
    MonitorDependencyQueryFailedError,
    MonitorError,
)
from bms_core.i18n.error_seed import ERROR_MESSAGES
from bms_core.i18n.seed import MESSAGE_SEEDS, default_message
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3639)

_MONITOR_BACKUP_CODES: ConcurrentStableList[tuple[int, str, Callable[..., BizError], str, str, int]] = (
    ConcurrentStableList(
        (
            (
                93101,
                "CACHE_PREFIX_UNKNOWN",
                CachePrefixUnknownError,
                "缓存前缀不在允许清理的白名单内",
                "Cache prefix is not in the allowed whitelist",
                400,
            ),
            (93102, "CACHE_PREFIX_INVALID", CachePrefixInvalidError, "缓存前缀非法", "Invalid cache prefix", 400),
            (
                93103,
                "CACHE_PERSISTENT_KEY_FORBIDDEN",
                CachePersistentKeyForbiddenError,
                "持久状态类缓存键禁止清理",
                "Persistent state cache keys cannot be cleaned",
                403,
            ),
            (
                93104,
                "CACHE_DEPENDENCY_UNAVAILABLE",
                CacheDependencyUnavailableError,
                "缓存依赖不可用",
                "Cache dependency unavailable",
                503,
            ),
            (93105, "CACHE_CLEAN_FAILED", CacheCleanFailedError, "缓存清理失败", "Cache clean failed", 500),
            (93106, "CACHE_REFRESH_FAILED", CacheRefreshFailedError, "热数据刷新失败", "Cache refresh failed", 500),
            (
                93107,
                "GRAFANA_CONFIG_UNAVAILABLE",
                GrafanaConfigUnavailableError,
                "Grafana 入口配置不可用",
                "Grafana entry configuration unavailable",
                503,
            ),
            (
                93108,
                "MONITOR_DEPENDENCY_QUERY_FAILED",
                MonitorDependencyQueryFailedError,
                "依赖状态查询失败",
                "Dependency status query failed",
                503,
            ),
            (
                94001,
                "BACKUP_TASK_EXISTS",
                BackupTaskExistsError,
                "备份任务已存在（同名重复）",
                "Backup task already exists",
                409,
            ),
            (
                94002,
                "BACKUP_ALREADY_RUNNING",
                BackupAlreadyRunningError,
                "备份任务正在执行，暂不可重复触发",
                "Backup task is already running",
                409,
            ),
            (
                94003,
                "BACKUP_EXECUTION_FAILED",
                BackupExecutionFailedError,
                "备份执行失败",
                "Backup execution failed",
                500,
            ),
            (
                94004,
                "BACKUP_FILE_NOT_FOUND",
                BackupFileNotFoundError,
                "备份文件不存在或已过期清理",
                "Backup file not found or expired",
                404,
            ),
            (
                94005,
                "BACKUP_RESTORE_VERIFY_INVALID",
                BackupRestoreVerifyInvalidError,
                "恢复演练登记失败：备份记录非成功状态或不存在",
                "Restore verification registration failed: backup record is not successful or does not exist",
                409,
            ),
        )
    )
)
"""确认的 13 个错误码（成员名 / 异常类 / 中英文案 / HTTP 状态）。"""


class TestMonitorBackupErrorCodes(UnitCase):
    """错误码枚举、HTTP 映射与异常类。"""

    def test_error_code_members_and_no_duplicates(self) -> None:
        """13 码进入 `ErrorCode` 且全局无重复值；既有 930xx / 950xx / 7xxxx 未被改动。"""
        values = [code.value for code in ErrorCode]
        assert len(values) == len(set(values))
        for code, name, *_ in _MONITOR_BACKUP_CODES:
            member = ErrorCode[name]
            assert int(member) == code
        assert int(ErrorCode.ARCHIVE_QUERY_RANGE_EXCEEDED) == 93008
        assert int(ErrorCode.RECYCLE_RECORD_NOT_FOUND) == 95001
        assert int(ErrorCode.TASK_NOT_FOUND) == 70001

    def test_http_status_map_matches_confirmed_states(self) -> None:
        """13 码均写入 `ERROR_CODE_HTTP_STATUS`，状态与确认口径一致。"""
        for code, name, _exc, _zh, _en, status in _MONITOR_BACKUP_CODES:
            assert ERROR_CODE_HTTP_STATUS[ErrorCode[name]] == status, f"{code} 映射不一致"

    def test_exception_classes_defaults_and_inheritance(self) -> None:
        """叶类挂对应子段基，默认状态 / 码与映射一致，缺省消息回落 `error.{code}`，`data` 透传。"""
        for code, _name, exc_cls, _zh, _en, status in _MONITOR_BACKUP_CODES:
            exc = exc_cls()
            assert isinstance(exc, BizError)
            assert isinstance(exc, MonitorError if code < 94000 else BackupError)
            assert exc.code == code
            assert exc.http_status == status
            assert exc.message is None
            assert str(exc) == f"error.{code}"
            payload = {"k": "v"}
            with_data = exc_cls("自定义提示", data=payload)
            assert with_data.message == "自定义提示"
            assert str(with_data) == "自定义提示"
            assert with_data.data is payload

    def test_monitor_and_backup_sub_bases_are_distinct(self) -> None:
        """`MonitorError` 与 `BackupError` 均直接继承 `BizError` 且互不隶属。"""
        assert isinstance(CachePrefixUnknownError(), MonitorError)
        assert not isinstance(CachePrefixUnknownError(), BackupError)
        assert isinstance(BackupTaskExistsError(), BackupError)
        assert not isinstance(BackupTaskExistsError(), MonitorError)


class TestMonitorBackupErrorMessages(UnitCase):
    """中英双语文案种子与 `MESSAGE_SEEDS` 派生。"""

    def test_error_messages_match_design_verbatim(self) -> None:
        """13 条中英双语文案与详细设计 §5.1 逐字一致、双语非空且不相同。"""
        messages: ConcurrentStableDict[int, tuple[str, str]] = ConcurrentStableDict()
        for code, zh, en in ERROR_MESSAGES:
            messages.set(code, (zh, en))
        for code, _name, _exc, zh, en, _status in _MONITOR_BACKUP_CODES:
            assert messages.get(code) == (zh, en), f"{code} 文案不一致"
            assert zh.strip() and en.strip()
            assert zh != en
            assert default_message(f"error.{code}", "zh-CN") == zh
            assert default_message(f"error.{code}", "en-US") == en

    def test_message_seeds_include_all_monitor_backup_codes(self) -> None:
        """`MESSAGE_SEEDS` 含全部 `error.{code}` 键且与 `ERROR_MESSAGES` 一致。"""
        seeds = ConcurrentStableDict((key, (zh, en)) for key, zh, en in MESSAGE_SEEDS)
        for code, _name, _exc, zh, en, _status in _MONITOR_BACKUP_CODES:
            assert seeds.get(f"error.{code}") == (zh, en)
