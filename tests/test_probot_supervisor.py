# -*- coding: utf-8 -*-
"""Polling / supervisor resilience for 1probot (Bale bot inside vinor)."""
from __future__ import annotations

import asyncio
import logging
import os
import threading
import time

import pytest

from probot.runtime_guard import (
    HEARTBEAT_STALE_SEC,
    LoopLagWatchdog,
    RedactSecretsFilter,
    configure_rotating_file_logs,
    is_heartbeat_stale,
    polling_task_done_exception,
    polling_task_has_died,
    start_or_replace_scheduler,
    write_heartbeat,
    heartbeat_timestamp,
    read_heartbeat,
)


@pytest.fixture
def probot_env(tmp_path, monkeypatch):
    for name in (
        "PROBOT_BALE_TOKEN",
        "PROBOT_ADMIN_ID",
        "PROBOT_WEB_PASSWORD",
        "PROBOT_ENABLED",
        "PROBOT_AUTOSTART",
    ):
        monkeypatch.delenv(name, raising=False)
    data = tmp_path / "probot_data"
    monkeypatch.setenv("PROBOT_DATA_DIR", str(data))
    monkeypatch.setenv("PROBOT_AUTOSTART", "0")
    data.mkdir(parents=True, exist_ok=True)
    return data


def test_heartbeat_fresh_and_stale(tmp_path):
    now = 1_700_000_000.0
    assert is_heartbeat_stale(
        now=now, heartbeat_ts=now - 10, pid_file_mtime=now - 10, stale_after=180
    ) is False
    assert is_heartbeat_stale(
        now=now, heartbeat_ts=now - 181, pid_file_mtime=now - 200, stale_after=180
    ) is True
    # Just started: no heartbeat yet, pid file is recent → not stale
    assert is_heartbeat_stale(
        now=now, heartbeat_ts=None, pid_file_mtime=now - 5, stale_after=180
    ) is False
    # Been up long enough to have pulsed, but never did → stale
    assert is_heartbeat_stale(
        now=now, heartbeat_ts=None, pid_file_mtime=now - 200, stale_after=180
    ) is True
    # No pid file and no heartbeat: do not claim stale (avoid killing nothing)
    assert is_heartbeat_stale(
        now=now, heartbeat_ts=None, pid_file_mtime=None, stale_after=180
    ) is False


def test_write_heartbeat_has_no_secrets(tmp_path):
    write_heartbeat(str(tmp_path), pid=4242, state="ok")
    data = read_heartbeat(str(tmp_path))
    assert data["pid"] == 4242
    assert data["state"] == "ok"
    assert "token" not in data
    assert heartbeat_timestamp(str(tmp_path)) == pytest.approx(data["ts"])


def test_ensure_restarts_when_heartbeat_stale(probot_env, monkeypatch):
    from probot import runner

    monkeypatch.setenv("PROBOT_BALE_TOKEN", "111:env-token")
    monkeypatch.setenv("PROBOT_ADMIN_ID", "777")
    state = {"running": True}
    monkeypatch.setattr(runner, "is_running", lambda: state["running"])
    monkeypatch.setattr(runner, "heartbeat_is_stale", lambda **kw: state["running"])

    stopped = []

    def fake_stop():
        stopped.append(1)
        state["running"] = False
        return 0

    spawned = []
    monkeypatch.setattr(runner, "stop", fake_stop)
    monkeypatch.setattr(runner, "spawn_detached", lambda: spawned.append(99) or 99)

    assert runner.ensure() == 0
    assert stopped == [1]
    assert spawned == [99]


def test_ensure_leaves_healthy_process_alone(probot_env, monkeypatch):
    from probot import runner

    monkeypatch.setenv("PROBOT_BALE_TOKEN", "111:env-token")
    monkeypatch.setenv("PROBOT_ADMIN_ID", "777")
    monkeypatch.setattr(runner, "is_running", lambda: True)
    monkeypatch.setattr(runner, "heartbeat_is_stale", lambda **kw: False)
    spawned = []
    monkeypatch.setattr(runner, "spawn_detached", lambda: spawned.append(1) or 1)
    monkeypatch.setattr(runner, "stop", lambda: spawned.append("stop"))
    assert runner.ensure() == 0
    assert spawned == []


def test_ensure_does_not_kill_fresh_pid_without_heartbeat(probot_env, monkeypatch):
    from probot import runner, paths

    monkeypatch.setenv("PROBOT_BALE_TOKEN", "111:env-token")
    monkeypatch.setenv("PROBOT_ADMIN_ID", "777")
    os.makedirs(paths.data_dir(), exist_ok=True)
    with open(runner._pid_path(), "w", encoding="utf-8") as fh:
        fh.write("12345")
    monkeypatch.setattr(runner, "is_running", lambda: True)
    spawned = []
    monkeypatch.setattr(runner, "spawn_detached", lambda: spawned.append(1) or 1)
    monkeypatch.setattr(runner, "stop", lambda: spawned.append("stop"))
    assert runner.heartbeat_is_stale() is False
    assert runner.ensure() == 0
    assert spawned == []
    assert HEARTBEAT_STALE_SEC >= 120


def test_autostart_restarts_stale_process(probot_env, monkeypatch):
    from probot import runner

    monkeypatch.setenv("PROBOT_BALE_TOKEN", "111:env-token")
    monkeypatch.setenv("PROBOT_ADMIN_ID", "777")
    monkeypatch.setenv("PROBOT_AUTOSTART", "1")
    state = {"running": True}
    monkeypatch.setattr(runner, "is_running", lambda: state["running"])
    monkeypatch.setattr(runner, "heartbeat_is_stale", lambda **kw: True)

    stopped = []
    monkeypatch.setattr(runner, "stop", lambda: stopped.append(1) or 0)

    spawned = []
    monkeypatch.setattr(runner, "spawn_detached", lambda: spawned.append("fg") or 1)
    monkeypatch.setattr(runner, "spawn_control", lambda cmd: spawned.append(cmd) or 1)
    monkeypatch.setattr(runner, "_last_autostart_check", 0.0)
    runner.maybe_autostart()
    # درخواست وب منتظر stop نمی‌ماند: restart جدا (detached) اجرا می‌شود
    assert spawned == ["restart"]
    assert stopped == []


def test_start_or_replace_scheduler_after_shutdown():
    from apscheduler.schedulers.asyncio import AsyncIOScheduler

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        first = AsyncIOScheduler()
        first.configure(event_loop=loop)
        first.start()
        assert first.running
        # Same instance is reused while running
        again = start_or_replace_scheduler(first, factory=AsyncIOScheduler, loop=loop)
        assert again is first
        # AsyncIOScheduler.shutdown must run on the scheduler's event loop
        async def _shutdown():
            first.shutdown(wait=False)

        loop.run_until_complete(_shutdown())
        assert not first.running
        second = start_or_replace_scheduler(first, factory=AsyncIOScheduler, loop=loop)
        assert second is not None
        assert second.running
        second.shutdown(wait=False)
    finally:
        loop.close()
        asyncio.set_event_loop(asyncio.new_event_loop())


def test_polling_task_death_is_detectable():
    async def _boom():
        raise RuntimeError("polling died")

    async def _body():
        task = asyncio.create_task(_boom())
        try:
            await task
        except RuntimeError:
            pass

        class Updater:
            def __init__(self, t):
                self._Updater__polling_task = t

        updater = Updater(task)
        assert polling_task_has_died(updater) is True
        assert isinstance(polling_task_done_exception(updater), RuntimeError)

    asyncio.run(_body())


def test_loop_lag_watchdog_fires_when_loop_is_frozen():
    loop = asyncio.new_event_loop()
    hit = threading.Event()
    lag = []

    def on_frozen(limit):
        lag.append(limit)
        hit.set()

    # Loop is created but never run, so call_soon_threadsafe callbacks never fire.
    wd = LoopLagWatchdog(
        loop, lag_limit=0.2, on_frozen=on_frozen, poll_interval=0.05
    ).start()
    try:
        assert hit.wait(3.0), "watchdog should detect a frozen loop"
        assert lag and lag[0] == 0.2
    finally:
        wd.stop()
        loop.close()


def test_redact_secrets_filter_and_rotating_logs(tmp_path):
    filt = RedactSecretsFilter(["super-secret-token-value"])
    record = logging.LogRecord(
        name="t",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="token=super-secret-token-value used",
        args=(),
        exc_info=None,
    )
    assert filt.filter(record) is True
    assert "super-secret-token-value" not in record.getMessage()
    assert "***" in record.getMessage()

    handler = configure_rotating_file_logs(
        str(tmp_path / "logs"), secrets=["super-secret-token-value"]
    )
    assert handler is not None
    log = logging.getLogger("probot.test")
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    log.info("leaked super-secret-token-value")
    handler.flush()
    text = (tmp_path / "logs" / "probot.log").read_text(encoding="utf-8")
    assert "super-secret-token-value" not in text
    assert "***" in text


def test_supervisor_retries_after_run_polling_returns_and_errors():
    """The contract main() must keep: transient failures do not exit the process."""
    calls = {"n": 0}

    def run_once():
        calls["n"] += 1
        if calls["n"] == 1:
            raise ConnectionError("connecterror: network down")
        if calls["n"] == 2:
            return  # run_polling returned (e.g. stop_running after dead polling task)
        raise KeyboardInterrupt()

    stop = {"v": False}
    delays = []

    def wait(_seconds):
        delays.append(_seconds)

    # Mirror of bot.main()'s retry shape, without importing bot.py (chdir + config).
    retry_delay = 5
    max_retry_delay = 60
    from telegram.error import Conflict, InvalidToken, NetworkError, TimedOut

    try:
        while True:
            if stop["v"]:
                break
            try:
                run_once()
                if stop["v"]:
                    break
                wait(2)
                retry_delay = 5
            except KeyboardInterrupt:
                raise
            except InvalidToken:
                wait(retry_delay)
                retry_delay = min(retry_delay * 2, max_retry_delay)
            except Conflict:
                wait(retry_delay)
                retry_delay = min(retry_delay * 2, max_retry_delay)
            except (NetworkError, TimedOut, ConnectionError):
                wait(retry_delay)
                retry_delay = min(retry_delay * 2, max_retry_delay)
    except KeyboardInterrupt:
        pass

    assert calls["n"] == 3
    assert delays[0] == 5  # after ConnectionError
    assert delays[1] == 2  # after clean run_polling return
