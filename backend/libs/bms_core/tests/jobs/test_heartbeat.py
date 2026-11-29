"""作业心跳写入与健康检查（Kiwi 2890）。

为什么钉住：作业 worker 不提供服务端口，镜像内置的 `/healthz` 必然失败——它靠**容器本地心跳文件**
自证存活。这里三处最容易出错：① 父目录不存在时 `write_heartbeat` 必须自建（否则首轮就抛 OSError）；
② 年龄计算必须支持注入时钟（用例不能真的等 30 秒）；③ 健康检查退出码必须严格（缺失 1、超时 1、
新鲜 0），编排文件按退出码判活，判错会杀掉健康容器或放过卡死的容器。
"""

from __future__ import annotations

import os
import runpy
import sys
import time
from pathlib import Path

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.jobs.heartbeat import (
    DEFAULT_HEARTBEAT_PATH,
    DEFAULT_HEARTBEAT_TIMEOUT_SECONDS,
    build_parser,
    check_heartbeat,
    heartbeat_age,
    main,
    write_heartbeat,
)
from bms_core.testing.case import Case

pytestmark = pytest.mark.kiwi_id(2890)


class TestWrite(Case):
    """写入：自建父目录、重复刷新不报错。"""

    def test_creates_parent_directories(self, tmp_path: Path) -> None:
        """父目录缺失时自动创建并落文件。"""
        target = tmp_path / "nested" / "deeper" / "heartbeat"

        write_heartbeat(target)

        assert target.exists()

    def test_refresh_updates_mtime(self, tmp_path: Path) -> None:
        """重复写入只刷新 mtime（不抛错、不重建）。"""
        target = tmp_path / "heartbeat"
        write_heartbeat(target)
        first = target.stat().st_mtime

        write_heartbeat(target)

        assert target.stat().st_mtime >= first

    def test_default_path_is_absolute(self) -> None:
        """缺省路径为容器本地绝对路径（配置与命令行共用）。"""
        assert DEFAULT_HEARTBEAT_PATH.startswith("/")


class TestAge(Case):
    """年龄：文件缺失返回 None、注入时钟可算差值。"""

    def test_missing_file_returns_none(self, tmp_path: Path) -> None:
        """文件不存在时返回 None（健康检查据此判不健康）。"""
        assert heartbeat_age(tmp_path / "absent") is None

    def test_age_uses_injected_clock(self, tmp_path: Path) -> None:
        """年龄 = 注入的当前时间 - 文件 mtime。"""
        target = tmp_path / "heartbeat"
        write_heartbeat(target)
        modified = target.stat().st_mtime

        assert heartbeat_age(target, now=modified + 5.0) == pytest.approx(5.0, abs=0.01)


class TestCheck(Case):
    """新鲜判定：阈值内健康、超时或缺失不健康。"""

    def test_fresh_file_is_healthy(self, tmp_path: Path) -> None:
        """刚写入的文件判定健康。"""
        target = tmp_path / "heartbeat"
        write_heartbeat(target)

        assert check_heartbeat(target, now=target.stat().st_mtime + 1.0) is True

    def test_stale_file_is_unhealthy(self, tmp_path: Path) -> None:
        """超过阈值判定不健康。"""
        target = tmp_path / "heartbeat"
        write_heartbeat(target)

        assert check_heartbeat(target, timeout_seconds=10.0, now=target.stat().st_mtime + 11.0) is False

    def test_missing_file_is_unhealthy(self, tmp_path: Path) -> None:
        """文件缺失判定不健康。"""
        assert check_heartbeat(tmp_path / "absent") is False


class TestParser(Case):
    """命令行解析：缺省参数来源与环境变量覆盖。"""

    def test_parser_defaults(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """缺省路径与超时取模块常量。"""
        monkeypatch.delenv("BMS_JOBS__HEARTBEAT_PATH", raising=False)
        monkeypatch.delenv("BMS_JOBS__HEARTBEAT_TIMEOUT_SECONDS", raising=False)

        args = build_parser().parse_args([])

        assert args.check is False
        assert args.path == DEFAULT_HEARTBEAT_PATH
        assert args.timeout == DEFAULT_HEARTBEAT_TIMEOUT_SECONDS

    def test_parser_reads_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """环境变量覆盖缺省值（编排文件常用的注入方式）。"""
        monkeypatch.setenv("BMS_JOBS__HEARTBEAT_PATH", "/tmp/custom-heartbeat")
        monkeypatch.setenv("BMS_JOBS__HEARTBEAT_TIMEOUT_SECONDS", "7")

        args = build_parser().parse_args([])

        assert args.path == "/tmp/custom-heartbeat"
        assert args.timeout == 7.0


class TestMain(Case):
    """退出码：健康 0、缺失 1、超时 1（编排按退出码判活）。"""

    def test_healthy_exit_zero(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """心跳新鲜时退出码 0 且不写错误。"""
        target = tmp_path / "heartbeat"
        write_heartbeat(target)

        code = main(ConcurrentStableList(["--path", str(target), "--timeout", "60"]))

        assert code == 0
        assert capsys.readouterr().err == ""

    def test_missing_exit_one(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """心跳文件缺失时退出码 1 并写错误说明。"""
        code = main(ConcurrentStableList(["--path", str(tmp_path / "absent")]))

        assert code == 1
        assert "心跳文件不存在" in capsys.readouterr().err

    def test_stale_exit_one(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """心跳超时时退出码 1 并打印年龄与阈值。"""
        target = tmp_path / "heartbeat"
        write_heartbeat(target)
        stale = time.time() - 120
        os.utime(target, (stale, stale))

        code = main(ConcurrentStableList(["--path", str(target), "--timeout", "1"]))

        assert code == 1
        output = capsys.readouterr().err
        assert "心跳超时" in output
        assert "1.0s" in output

    def test_module_entry_point_exits_zero(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """以模块方式执行（`python -m bms_core.jobs.heartbeat`）时按检查结果退出。"""
        target = tmp_path / "heartbeat"
        write_heartbeat(target)
        monkeypatch.setattr(sys, "argv", ["heartbeat", "--path", str(target), "--timeout", "60"])

        with pytest.raises(SystemExit) as exc:
            runpy.run_module("bms_core.jobs.heartbeat", run_name="__main__")

        assert exc.value.code == 0
