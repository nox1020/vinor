# -*- coding: utf-8 -*-
"""مقاوم‌سازی 1probot در برابر دیپلوی و ری‌استارت (offset ماندگار، خاموشی تمیز، نگهبان کران، healthz)."""
from __future__ import annotations

import asyncio
import json
import os
import random
import signal
import subprocess
import sys
import multiprocessing
import time
from pathlib import Path

import pytest

from probot.polling import Backoff, DurablePoller, PollStatus, classify_error
from probot.state_store import StateStore, atomic_write_json, read_json

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable


# --------------------------------------------------------------------------- fakes
class Upd:
    def __init__(self, uid: int):
        self.update_id = uid

    def to_dict(self):
        return {"update_id": self.update_id}


class NetErr(Exception):
    kind = "network"


class AuthErr(Exception):
    kind = "unauthorized"


class FakeBot:
    """getUpdates با معنای offset؛ می‌تواند offset را نادیده بگیرد (تحویل تکراری)."""

    def __init__(self, ids, *, ignore_offset=False, errors=None):
        self.ids = list(ids)
        self.ignore_offset = ignore_offset
        self.errors = list(errors or [])
        self.offsets = []

    async def get_updates(self, offset=None, timeout=0, allowed_updates=None):
        self.offsets.append(offset)
        if self.errors:
            raise self.errors.pop(0)
        await asyncio.sleep(0)
        if offset is not None and not self.ignore_offset:
            self.ids = [i for i in self.ids if i >= offset]
        if not self.ids:
            await asyncio.sleep(0.01)
        return [Upd(i) for i in self.ids[:5]]


class Crash(BaseException):
    """شبیه SIGKILL وسط پردازش: هیچ کد cleanup اجرا نمی‌شود."""


def _poller(store, status, bot, handler, stop, **kw):
    kw.setdefault("backoff", Backoff(base=0.001, cap=0.002, rng=random.Random(1)))
    return DurablePoller(
        bot=bot,
        process_update=handler,
        store=store,
        status=status,
        stop_event=stop,
        decode=lambda d: Upd(int(d["update_id"])),
        encode=lambda u: u.to_dict(),
        long_poll_timeout=0,
        **kw,
    )


async def _run_until(poller, cond, limit=5.0):
    task = asyncio.ensure_future(poller.run())
    end = time.monotonic() + limit
    while time.monotonic() < end and not cond():
        if task.done():
            break
        await asyncio.sleep(0.005)
    poller.stop_event.set()
    try:
        await asyncio.wait_for(task, 2)
    except BaseException as exc:  # Crash بالا می‌آید
        return exc
    return None


# ---------------------------------------------------------------- 1) offset / dedupe
def test_restart_mid_processing_no_loss_no_duplicate(tmp_path):
    store = StateStore(str(tmp_path / "s.db"))
    status = PollStatus(str(tmp_path))
    bot = FakeBot(range(100, 120))
    completed = []
    crash_at = {107}

    async def handler(upd):
        if upd.update_id in crash_at:
            crash_at.discard(upd.update_id)
            raise Crash()  # پروسه وسط پردازش 107 مرد
        completed.append(upd.update_id)

    async def scenario():
        exc = await _run_until(_poller(store, status, bot, handler, asyncio.Event()), lambda: False, 2)
        assert isinstance(exc, Crash)
        assert store.get_offset() == 107  # فقط تا آخرین پیام تمام‌شده جلو رفته
        # «ری‌استارت»: همان دیتابیس، poller تازه
        await _run_until(
            _poller(store, PollStatus(str(tmp_path)), bot, handler, asyncio.Event()),
            lambda: len(completed) >= 20,
        )

    asyncio.run(scenario())
    assert completed == list(range(100, 120))
    assert store.get_offset() == 120
    assert store.last_update_id() == 119
    assert store.pending() == []


def test_server_redelivery_is_not_processed_twice(tmp_path):
    store = StateStore(str(tmp_path / "s.db"))
    bot = FakeBot([1, 2, 3], ignore_offset=True)  # سرور offset را نادیده می‌گیرد
    seen = []

    async def handler(upd):
        seen.append(upd.update_id)

    async def scenario():
        await _run_until(
            _poller(store, PollStatus(str(tmp_path)), bot, handler, asyncio.Event()),
            lambda: len(bot.offsets) >= 6,
        )

    asyncio.run(scenario())
    assert seen == [1, 2, 3]
    assert store.get_offset() == 4


def test_journal_survives_server_that_deletes_on_delivery(tmp_path):
    store = StateStore(str(tmp_path / "s.db"))
    store.journal([(41, json.dumps({"update_id": 41})), (42, json.dumps({"update_id": 42}))])
    bot = FakeBot([])  # سرور دیگر چیزی ندارد
    seen = []

    async def handler(upd):
        seen.append(upd.update_id)

    # توقف به‌محض دیده‌شدن ۴۱ و ۴۲، getUpdates را قبل از ثبت offset قطع می‌کرد.
    # تا ۵ ثانیه صبر کن تا خودِ poller بعد از تخلیهٔ ژورنال offset را ثبت کند.
    asyncio.run(_run_until(
        _poller(store, PollStatus(str(tmp_path)), bot, handler, asyncio.Event()),
        lambda: 43 in bot.offsets,
        limit=5.0,
    ))
    assert seen == [41, 42]
    assert bot.offsets, "offset was never recorded after journal drain"
    assert bot.offsets[0] == 43  # بعد از تخلیهٔ ژورنال از offset درست ادامه می‌دهد


def test_poison_update_is_skipped_after_max_attempts(tmp_path):
    store = StateStore(str(tmp_path / "s.db"))
    seen = []

    async def handler(upd):
        if upd.update_id == 5:
            raise Crash()
        seen.append(upd.update_id)

    for _ in range(3):
        exc = asyncio.run(_run_until(
            _poller(store, PollStatus(str(tmp_path)), FakeBot([5, 6]), handler, asyncio.Event(), max_attempts=3),
            lambda: False, 1,
        ))
        assert isinstance(exc, Crash)
    asyncio.run(_run_until(
        _poller(store, PollStatus(str(tmp_path)), FakeBot([5, 6]), handler, asyncio.Event(), max_attempts=3),
        lambda: 6 in seen,
    ))
    assert seen == [6]
    assert store.get_offset() == 7


def test_processed_set_is_bounded(tmp_path):
    store = StateStore(str(tmp_path / "s.db"), keep=50)
    for uid in range(1, 201):
        store.complete(uid)
    assert store.processed_count() == 50
    assert store.is_processed(200) and not store.is_processed(10)
    assert store.get_offset() == 201


# ------------------------------------------------------------------ 2) SIGTERM path
def test_stop_event_finishes_current_update_and_saves_offset(tmp_path):
    store = StateStore(str(tmp_path / "s.db"))
    stop = asyncio.Event()
    seen = []

    async def handler(upd):
        if upd.update_id == 3:
            stop.set()  # SIGTERM وسط پردازش ۳
            await asyncio.sleep(0.05)
        seen.append(upd.update_id)

    asyncio.run(_run_until(_poller(store, PollStatus(str(tmp_path)), FakeBot([1, 2, 3, 4, 5]), handler, stop), lambda: False, 2))
    assert seen == [1, 2, 3]  # کار جاری تمام شد، کار تازه شروع نشد
    assert store.get_offset() == 4
    assert [u for u, _ in store.pending()] == [4, 5]


def test_stop_interrupts_long_poll_quickly(tmp_path):
    store = StateStore(str(tmp_path / "s.db"))

    class SlowBot(FakeBot):
        async def get_updates(self, **kw):
            await asyncio.sleep(30)
            return []

    async def scenario():
        stop = asyncio.Event()
        p = _poller(store, PollStatus(str(tmp_path)), SlowBot([]), lambda u: None, stop)
        task = asyncio.ensure_future(p.run())
        await asyncio.sleep(0.05)
        t0 = time.monotonic()
        stop.set()
        await asyncio.wait_for(task, 2)
        return time.monotonic() - t0

    assert asyncio.run(scenario()) < 0.5


# ------------------------------------------------------------------ 3) backoff
def test_backoff_is_exponential_with_jitter_and_capped():
    b = Backoff(base=1.0, cap=60.0, rng=random.Random(7))
    delays = [b.next_delay() for _ in range(10)]
    for i, d in enumerate(delays):
        ceiling = min(60.0, 2 ** i)
        assert ceiling / 2 <= d <= ceiling
    assert max(delays) <= 60.0
    assert len({round(d, 6) for d in delays}) == len(delays)  # jitter
    b.reset()
    assert b.next_delay() <= 1.0


def test_network_and_401_errors_retry_without_crash(tmp_path):
    store = StateStore(str(tmp_path / "s.db"))
    status = PollStatus(str(tmp_path))
    errors = [NetErr("boom"), NetErr("boom"), AuthErr("401 Unauthorized")]
    bot = FakeBot([10], errors=errors)
    seen = []
    snapshots = []

    async def handler(upd):
        seen.append(upd.update_id)

    p = _poller(store, status, bot, handler, asyncio.Event())
    orig_failed = status.failed

    def spy(kind):
        orig_failed(kind)
        snapshots.append((kind, read_json(status.path)["auth"]))

    status.failed = spy
    asyncio.run(_run_until(p, lambda: seen == [10]))
    assert seen == [10]
    assert [k for k, _ in snapshots] == ["network", "network", "unauthorized"]
    assert snapshots[-1][1] == "unauthorized"  # 401 روشن در status
    final = read_json(status.path)
    assert final["auth"] == "ok" and final["consecutive_failures"] == 0
    assert isinstance(final["last_poll_ok_ts"], float)
    assert "token" not in json.dumps(final)


def test_classify_error_for_telegram_errors():
    tg = pytest.importorskip("telegram.error")
    assert classify_error(tg.InvalidToken()) == "unauthorized"
    assert classify_error(tg.Conflict("x")) == "conflict"
    assert classify_error(tg.TimedOut()) == "network"
    assert classify_error(tg.NetworkError("httpx.ConnectError")) == "network"
    assert classify_error(ValueError("x")) == "error"


def test_atomic_write_json_leaves_no_tmp(tmp_path):
    path = str(tmp_path / "x.json")
    atomic_write_json(path, {"a": 1})
    atomic_write_json(path, {"a": 2})
    assert read_json(path) == {"a": 2}
    assert [p for p in os.listdir(tmp_path) if p.endswith(".tmp")] == []


# ------------------------------------------------------------ runner: locks & pids
@pytest.fixture
def pdata(tmp_path, monkeypatch):
    data = tmp_path / "probot_data"
    data.mkdir()
    # بدون توکن بسته‌شده: configs.json پوشهٔ داده از قبل هست
    (data / "configs.json").write_text(json.dumps({"admin": 777}), encoding="utf-8")
    for name in ("PROBOT_BALE_TOKEN", "PROBOT_TOKEN", "BALE_BOT_TOKEN", "PROBOT_ENABLED"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PROBOT_DATA_DIR", str(data))
    monkeypatch.setenv("PROBOT_AUTOSTART", "0")
    return data


def _dead_pid() -> int:
    p = subprocess.Popen([PY, "-c", "pass"])
    p.wait()
    return p.pid


def test_stale_pid_and_bot_lock_are_cleaned(pdata):
    from probot import runner

    dead = _dead_pid()
    (pdata / ".run.pid").write_text(str(dead))
    (pdata / ".bot.lock").write_text(str(dead))
    (pdata / ".run.flock").write_text(str(dead))
    assert runner.is_running() is False
    assert runner.owner_pid() == 0
    assert sorted(runner.cleanup_stale()) == [".bot.lock", ".run.pid"]
    assert not (pdata / ".run.pid").exists()


def test_stale_cleanup_never_touches_a_held_lock(pdata):
    fcntl = pytest.importorskip("fcntl")
    from probot import runner

    (pdata / ".run.pid").write_text(str(_dead_pid()))
    fd = os.open(str(pdata / ".run.flock"), os.O_RDWR | os.O_CREAT)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert runner.cleanup_stale() == []
        assert (pdata / ".run.pid").exists()
    finally:
        os.close(fd)


_HUNG = r"""
import fcntl, os, signal, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT)
fcntl.flock(fd, fcntl.LOCK_EX)
os.ftruncate(fd, 0); os.write(fd, str(os.getpid()).encode())
open(sys.argv[2], "w").write(str(os.getpid()))
print("ready", flush=True)
while True:
    time.sleep(1)
"""


def _start_hung(pdata):
    # cmdline شامل «probot.run» است تا stop آن را مال خودش بداند
    proc = subprocess.Popen(
        [PY, "-c", _HUNG, str(pdata / ".run.flock"), str(pdata / ".run.pid"), "probot.run"],
        stdout=subprocess.PIPE, start_new_session=True,
    )
    assert proc.stdout.readline().strip() == b"ready"
    return proc


def test_stop_escalates_to_sigkill_after_short_timeout(pdata, monkeypatch):
    from probot import runner

    monkeypatch.setenv("PROBOT_STOP_TIMEOUT_SEC", "1")
    proc = _start_hung(pdata)
    try:
        assert runner.is_running()
        t0 = time.monotonic()
        assert runner.stop() == 0
        took = time.monotonic() - t0
        assert 0.9 <= took < 4.0
        assert proc.wait(2) == -signal.SIGKILL
        assert runner.is_running() is False
        assert not (pdata / ".run.pid").exists()
    finally:
        if proc.poll() is None:
            proc.kill()


def test_stop_timeout_default_is_five_seconds(monkeypatch):
    from probot import runner

    monkeypatch.delenv("PROBOT_STOP_TIMEOUT_SEC", raising=False)
    assert runner.stop_timeout() == 5.0
    monkeypatch.setenv("PROBOT_STOP_TIMEOUT_SEC", "2.5")
    assert runner.stop_timeout() == 2.5
    monkeypatch.setenv("PROBOT_STOP_TIMEOUT_SEC", "999")
    assert runner.stop_timeout() == 30.0


def test_python_executable_never_returns_lswsgi(tmp_path, monkeypatch):
    from probot import runner

    fake_prefix = tmp_path / "venv"
    (fake_prefix / "bin").mkdir(parents=True)
    lsw = fake_prefix / "bin" / "lswsgi"
    lsw.write_text("#!/bin/sh\n")
    lsw.chmod(0o755)
    py = fake_prefix / "bin" / "python3"
    py.write_text("#!/bin/sh\n")
    py.chmod(0o755)
    for n in ("PROBOT_PYTHON", "VINOR_VENV_PYTHON", "VIRTUAL_ENV"):
        monkeypatch.delenv(n, raising=False)
    monkeypatch.setattr(sys, "executable", str(lsw))
    monkeypatch.setattr(sys, "prefix", str(fake_prefix))
    assert runner.python_executable() == str(py)
    # env که به چیزی غیر از پایتون اشاره کند نادیده گرفته می‌شود
    monkeypatch.setenv("PROBOT_PYTHON", str(lsw))
    assert runner.python_executable() == str(py)
    py.unlink()
    monkeypatch.setattr(sys, "base_prefix", str(tmp_path / "nothing"))
    monkeypatch.setattr(sys, "_base_executable", str(lsw), raising=False)
    assert runner.python_executable() is None


def test_maybe_autostart_logs_instead_of_swallowing(pdata, monkeypatch, caplog):
    from probot import runner

    monkeypatch.setenv("PROBOT_AUTOSTART", "1")
    monkeypatch.setenv("PROBOT_BALE_TOKEN", "111:env-token")
    # خط مبنا باید بیش از ۳۰۰ ثانیه پشت monotonic باشد. روی رانر تازه
    # time.monotonic() نزدیک صفر است و مقدار ۰.۰ هنوز داخل پنجرهٔ سرکوب است.
    now = time.monotonic()
    monkeypatch.setattr(runner, "_last_autostart_check", now - runner.AUTOSTART_INTERVAL_SEC - 1.0)
    monkeypatch.setattr(runner, "_last_autostart_error_log", now - 301.0)

    def boom():
        raise RuntimeError("spawn failed")

    monkeypatch.setattr(runner, "spawn_detached", boom)
    with caplog.at_level("WARNING", logger="probot.runner"):
        runner.maybe_autostart()
    assert "probot autostart failed: RuntimeError" in caplog.text
    assert "111:env-token" not in caplog.text


# ------------------------------------------------------------------ cron install
def _fake_crontab(tmp_path, *, initial=None, missing_ok=True):
    store = tmp_path / "crontab.txt"
    if initial is not None:
        store.write_text(initial)
    script = tmp_path / "crontab"
    script.write_text(
        "#!/bin/sh\n"
        f'F="{store}"\n'
        'if [ "$1" = "-l" ]; then\n'
        '  if [ -f "$F" ]; then cat "$F"; exit 0; fi\n'
        '  echo "no crontab for user" >&2; exit 1\n'
        "fi\n"
        'if [ "$1" = "-" ]; then cat > "$F"; exit 0; fi\n'
        "exit 2\n"
    )
    script.chmod(0o755)
    return str(script), store


def test_cron_install_is_idempotent_and_keeps_other_lines(tmp_path, monkeypatch):
    from probot import cron

    monkeypatch.delenv("PROBOT_CRON_AUTOINSTALL", raising=False)
    other = "0 3 * * * /usr/bin/backup.sh\nMAILTO=\"\"\n"
    cmd, store = _fake_crontab(tmp_path, initial=other)
    data = str(tmp_path / "d")
    os.makedirs(data)
    assert cron.install("/srv/vinor", data, crontab_cmd=cmd) == "installed"
    assert cron.install("/srv/vinor", data, crontab_cmd=cmd) == "unchanged"
    text = store.read_text()
    assert text.count(cron.MARKER) == 1
    assert "0 3 * * * /usr/bin/backup.sh" in text and 'MAILTO=""' in text
    assert "/srv/vinor/scripts/probot_cron.sh ensure" in text
    # مسیر عوض شد (مخزن جابه‌جا شد): همان یک خط به‌روز می‌شود
    assert cron.install("/srv/vinor2", data, crontab_cmd=cmd) == "installed"
    text = store.read_text()
    assert text.count(cron.MARKER) == 1 and "/srv/vinor2/" in text and "/srv/vinor/" not in text
    assert cron.cron_installed(data)


def test_cron_install_empty_crontab_and_manual_line(tmp_path, monkeypatch):
    from probot import cron

    monkeypatch.delenv("PROBOT_CRON_AUTOINSTALL", raising=False)
    cmd, store = _fake_crontab(tmp_path)  # «no crontab for user»
    data = str(tmp_path / "d")
    os.makedirs(data)
    assert cron.install("/srv/vinor", data, crontab_cmd=cmd) == "installed"
    assert store.read_text().count(cron.MARKER) == 1
    manual = "*/5 * * * * /bin/bash /home/x/vinor/scripts/probot_cron.sh >/dev/null 2>&1\n"
    store.write_text(manual)
    assert cron.install("/srv/vinor", data, crontab_cmd=cmd) == "manual"
    assert store.read_text() == manual  # دو نگهبان نمی‌سازد


def test_cron_install_unavailable_disabled_and_failing(tmp_path, monkeypatch):
    from probot import cron

    data = str(tmp_path / "d")
    os.makedirs(data)
    monkeypatch.setenv("PROBOT_CRON_AUTOINSTALL", "0")
    assert cron.install("/srv/vinor", data, crontab_cmd="/nonexistent") == "disabled"
    monkeypatch.delenv("PROBOT_CRON_AUTOINSTALL")
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.delenv("PROBOT_CRONTAB_BIN", raising=False)
    assert cron.install("/srv/vinor", data) == "unavailable"
    bad = tmp_path / "badcron"
    bad.write_text("#!/bin/sh\necho 'permission denied' >&2\nexit 1\n")
    bad.chmod(0o755)
    assert cron.install("/srv/vinor", data, crontab_cmd=str(bad)) == "failed"
    hang = tmp_path / "hangcron"
    hang.write_text("#!/bin/sh\nsleep 30\n")
    hang.chmod(0o755)
    t0 = time.monotonic()
    assert cron.install("/srv/vinor", data, crontab_cmd=str(hang), timeout=0.5) == "failed"
    assert time.monotonic() - t0 < 3
    assert cron.cron_installed(data) is False


# ------------------------------------------------------------------ healthz
HEALTH_KEYS = {
    "running", "healthy", "heartbeat_age_sec", "token_source",
    "bale_auth", "last_poll_age_sec", "cron_installed",
}


def test_healthz_has_only_safe_fields_and_rate_limit(pdata, tmp_path, monkeypatch):
    fcntl = pytest.importorskip("fcntl")
    from flask import Flask

    from probot import web_app
    from probot.runtime_guard import write_heartbeat

    secret = "999888:SUPER-SECRET-TOKEN-VALUE"
    monkeypatch.setenv("PROBOT_BALE_TOKEN", secret)
    write_heartbeat(str(pdata), pid=424242, state="ok")
    atomic_write_json(str(pdata / "poll_status.json"), {
        "auth": "ok", "last_poll_ok_ts": time.time() - 3, "last_update_id": 5551234,
        "pid": 424242, "detail": secret,
    })
    fd = os.open(str(pdata / ".run.flock"), os.O_RDWR | os.O_CREAT)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        app = Flask(__name__)
        app.register_blueprint(web_app.bp)
        monkeypatch.setattr(web_app, "_HEALTHZ_CACHE", {"ts": 0.0, "body": None})
        from probot import healthz_limit
        monkeypatch.setattr(healthz_limit, "_force_now", 1_700_000_000.0)
        client = app.test_client()
        resp = client.get("/probot/healthz", environ_base={"REMOTE_ADDR": "198.51.100.7"})
        assert resp.status_code == 200
        body = resp.get_json()
        assert set(body) == HEALTH_KEYS
        assert body["running"] is True and body["healthy"] is True
        assert body["token_source"] == "env" and body["bale_auth"] == "ok"
        raw = resp.get_data(as_text=True)
        for leak in (secret, "SUPER-SECRET", "424242", "5551234", str(pdata), "/"):
            assert leak not in raw
        assert "no-store" in resp.headers["Cache-Control"]
        assert resp.headers["X-RateLimit-Limit"] == "30"
        assert resp.headers["X-RateLimit-Remaining"] == "29"
        assert resp.headers["X-RateLimit-Store"] == "primary"
        for i in range(29):
            mid = client.get("/probot/healthz", environ_base={"REMOTE_ADDR": "198.51.100.7"})
            assert mid.status_code == 200, i
            assert mid.headers["X-RateLimit-Remaining"] == str(28 - i)
        # کش ۵ثانیه‌ای بدنه را تکرار می‌کند، ولی شمارش قبل از کش است
        assert set(mid.get_json()) == HEALTH_KEYS
        limited = client.get("/probot/healthz", environ_base={"REMOTE_ADDR": "198.51.100.7"})
        assert limited.status_code == 429
        assert limited.headers["X-RateLimit-Limit"] == "30"
        assert limited.headers["X-RateLimit-Remaining"] == "0"
        assert limited.headers["X-RateLimit-Store"] == "primary"
        assert set(limited.get_json()) == {"error"}
        other = client.get("/probot/healthz", environ_base={"REMOTE_ADDR": "198.51.100.8"})
        assert other.status_code == 200
        assert other.headers["X-RateLimit-Remaining"] == "29"
    finally:
        os.close(fd)


def test_healthz_unauthorized_and_unconfigured(pdata, monkeypatch):
    from flask import Flask

    from probot import web_app

    monkeypatch.setenv("PROBOT_ENABLED", "0")  # پنل غیرفعال، ولی healthz جواب می‌دهد
    atomic_write_json(str(pdata / "poll_status.json"), {"auth": "unauthorized"})
    app = Flask(__name__)
    app.register_blueprint(web_app.bp)
    monkeypatch.setattr(web_app, "_HEALTHZ_CACHE", {"ts": 0.0, "body": None})
    body = app.test_client().get("/probot/healthz").get_json()
    assert set(body) == HEALTH_KEYS
    assert body["bale_auth"] == "unauthorized"
    assert body["running"] is False and body["healthy"] is False




def test_healthz_rate_limit_shared_across_processes(pdata):
    """دو پروسس جدا (مثل دو ورکر Passenger) یک شمارنده را می‌بینند؛ درخواست ۳۱ام ۴۲۹ است."""
    from probot.healthz_limit import rate_ok

    now = 1_700_000_000.0  # پنجرهٔ ثابت تا مرز دقیقه تست را خراب نکند
    # پیش‌گرم: اسکیما ساخته شود قبل از مسابقهٔ دو پروسس
    assert rate_ok("198.51.100.40", now=now) is True

    def _worker(data_dir, ip, n, clock, q, repo):
        import os
        import sys
        import traceback
        sys.path.insert(0, repo)
        os.environ["PROBOT_DATA_DIR"] = data_dir
        try:
            from probot.healthz_limit import rate_ok as _ok
            allowed = denied = 0
            for _ in range(n):
                if _ok(ip, now=clock):
                    allowed += 1
                else:
                    denied += 1
            q.put((allowed, denied, None))
        except Exception:
            q.put((0, 0, traceback.format_exc()))

    # یک درخواست پیش‌گرم + ۲۰ + ۱۰ = ۳۱ام باید رد شود؛ دو ورکر جمعاً ۳۰ مجاز
    q = multiprocessing.Queue()
    p1 = multiprocessing.Process(target=_worker, args=(str(pdata), "198.51.100.40", 20, now, q, REPO))
    p2 = multiprocessing.Process(target=_worker, args=(str(pdata), "198.51.100.40", 10, now, q, REPO))
    p1.start()
    p2.start()
    p1.join(timeout=10)
    p2.join(timeout=10)
    assert p1.exitcode == 0 and p2.exitcode == 0
    r1 = q.get(timeout=2)
    r2 = q.get(timeout=2)
    assert r1[2] is None, r1[2]
    assert r2[2] is None, r2[2]
    allowed = r1[0] + r2[0]
    denied = r1[1] + r2[1]
    # پیش‌گرم + allowed از دو ورکر باید دقیقاً ۳۰ باشد؛ یکی از ۳۱ درخواست ورکرها رد می‌شود
    assert allowed + 1 == 30
    assert denied == 1
    assert rate_ok("198.51.100.40", now=now) is False
    assert rate_ok("198.51.100.41", now=now) is True


def test_healthz_xff_spoof_does_not_bypass_limit(pdata, monkeypatch):
    """همتای عمومی: X-Forwarded-For/X-Real-IP هرگز هویت را عوض نمی‌کند (حتی با ProxyFix تولید)."""
    from flask import Flask
    from werkzeug.middleware.proxy_fix import ProxyFix

    from probot import web_app
    from probot.healthz_limit import client_ip

    monkeypatch.delenv("VINOR_TRUSTED_PROXIES", raising=False)
    assert client_ip("198.51.100.7", "203.0.113.1") == "198.51.100.7"
    assert client_ip("198.51.100.7", "203.0.113.1, 198.51.100.9", "192.0.2.5") == "198.51.100.7"
    # همتای loopback بدون فهرست پروکسی مورد اعتماد: هدر خوانده نمی‌شود
    assert client_ip("127.0.0.1", "203.0.113.1, 198.51.100.7") == "127.0.0.1"

    app = Flask(__name__)
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=0, x_proto=1, x_host=1)
    app.register_blueprint(web_app.bp)
    monkeypatch.setattr(web_app, "_HEALTHZ_CACHE", {"ts": 0.0, "body": None})
    from probot import healthz_limit
    monkeypatch.setattr(healthz_limit, "_force_now", 1_700_000_060.0)
    client = app.test_client()

    def hit(xff: str, peer: str = "198.51.100.7"):
        return client.get(
            "/probot/healthz",
            headers={"X-Forwarded-For": xff},
            environ_base={"REMOTE_ADDR": peer},
        )

    for i in range(30):
        resp = hit(f"203.0.113.{i}, 198.51.100.{i}")
        assert resp.status_code == 200, i
        assert resp.headers["X-RateLimit-Peer"] == "public"
    assert hit("203.0.113.99, 198.51.100.99").status_code == 429
    assert hit("192.0.2.1").status_code == 429
    # همان مقدار XFF از همتای دیگر: سطل جدا
    assert hit("203.0.113.1", peer="198.51.100.8").status_code == 200


def test_healthz_trusted_proxy_mode_reads_forwarded_for(pdata, monkeypatch):
    """با VINOR_TRUSTED_PROXIES و همتای loopback، پرش راستِ غیرپروکسی کلید است."""
    from flask import Flask
    from werkzeug.middleware.proxy_fix import ProxyFix

    from probot import healthz_limit, web_app
    from probot.healthz_limit import client_ip

    monkeypatch.setenv("VINOR_TRUSTED_PROXIES", "127.0.0.1")
    assert client_ip("127.0.0.1", "203.0.113.1, 198.51.100.7") == "198.51.100.7"
    assert client_ip("127.0.0.1", "203.0.113.1, 198.51.100.1", "198.51.100.7") == "198.51.100.1"
    assert client_ip("127.0.0.1", "", "198.51.100.7") == "198.51.100.7"
    # همتای عمومی حتی اگر در فهرست باشد پروکسی حساب نمی‌شود
    monkeypatch.setenv("VINOR_TRUSTED_PROXIES", "198.51.100.7")
    assert client_ip("198.51.100.7", "203.0.113.1") == "198.51.100.7"
    monkeypatch.setenv("VINOR_TRUSTED_PROXIES", "127.0.0.1")

    app = Flask(__name__)
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=0, x_proto=1, x_host=1)
    app.register_blueprint(web_app.bp)
    monkeypatch.setattr(web_app, "_HEALTHZ_CACHE", {"ts": 0.0, "body": None})
    monkeypatch.setattr(healthz_limit, "_force_now", 1_700_000_100.0)
    client = app.test_client()

    def hit(xff: str):
        return client.get(
            "/probot/healthz",
            headers={"X-Forwarded-For": xff},
            environ_base={"REMOTE_ADDR": "127.0.0.1"},
        )

    keys = set()
    for i in range(30):
        resp = hit(f"203.0.113.{i}, 198.51.100.7")  # پرش چپ جعلی، پرش راست پروکسی
        assert resp.status_code == 200, i
        assert resp.headers["X-RateLimit-Peer"] == "private"
        keys.add(resp.headers["X-RateLimit-Key"])
    assert len(keys) == 1
    assert hit("203.0.113.77, 198.51.100.7").status_code == 429
    assert hit("203.0.113.1, 198.51.100.8").status_code == 200


def test_healthz_rate_limit_fails_open(pdata, tmp_path, monkeypatch, caplog):
    """خطای دیتابیس هرگز ۵۰۰ نمی‌دهد؛ Remaining نیست و فقط یک هشدار لاگ می‌شود."""
    import logging

    from flask import Flask

    from probot import healthz_limit
    from probot import web_app

    bad = str(tmp_path / "no" / "such" / "dir" / "x.db")
    monkeypatch.setattr(healthz_limit, "candidate_paths", lambda: [bad])
    monkeypatch.setattr(healthz_limit, "_fail_open_logged", False)
    caplog.set_level(logging.WARNING, logger="probot.healthz")
    assert healthz_limit.rate_ok("198.51.100.7") is True

    app = Flask(__name__)
    app.register_blueprint(web_app.bp)
    monkeypatch.setattr(web_app, "_HEALTHZ_CACHE", {"ts": 0.0, "body": None})
    client = app.test_client()
    resp = client.get("/probot/healthz", environ_base={"REMOTE_ADDR": "198.51.100.7"})
    assert resp.status_code == 200
    assert set(resp.get_json()) == HEALTH_KEYS
    assert resp.headers["X-RateLimit-Limit"] == "30"
    assert resp.headers["X-RateLimit-Store"] == "none"
    assert "X-RateLimit-Remaining" not in resp.headers
    again = client.get("/probot/healthz", environ_base={"REMOTE_ADDR": "198.51.100.7"})
    assert again.status_code == 200
    assert again.headers["X-RateLimit-Store"] == "none"
    assert "X-RateLimit-Remaining" not in again.headers
    messages = [r.message for r in caplog.records if r.name == "probot.healthz"]
    assert messages == ["healthz rate limiter failed open; requests are not being counted"]
    joined = " ".join(messages)
    assert "instance" not in joined and "tmp" not in joined and str(tmp_path) not in joined


def test_healthz_rate_limit_uses_fallback_store(pdata, tmp_path, monkeypatch, caplog):
    """اگر مسیر instance قابل‌نوشتن نباشد، شمارنده در مسیر پشتیبان همچنان سقف را اعمال می‌کند."""
    import logging

    from flask import Flask

    from probot import healthz_limit
    from probot import web_app

    primary = str(tmp_path / "no" / "such" / "x.db")
    fallback = str(tmp_path / "fallback.db")
    monkeypatch.setattr(healthz_limit, "candidate_paths", lambda: [primary, fallback])
    monkeypatch.setattr(healthz_limit, "_fallback_logged", False)
    monkeypatch.setattr(healthz_limit, "_force_now", 1_700_000_180.0)
    caplog.set_level(logging.WARNING, logger="probot.healthz")

    app = Flask(__name__)
    app.register_blueprint(web_app.bp)
    monkeypatch.setattr(web_app, "_HEALTHZ_CACHE", {"ts": 0.0, "body": None})
    client = app.test_client()
    first = client.get("/probot/healthz", environ_base={"REMOTE_ADDR": "198.51.100.20"})
    assert first.status_code == 200
    assert first.headers["X-RateLimit-Remaining"] == "29"
    assert first.headers["X-RateLimit-Store"] == "fallback"
    for _ in range(29):
        client.get("/probot/healthz", environ_base={"REMOTE_ADDR": "198.51.100.20"})
    limited = client.get("/probot/healthz", environ_base={"REMOTE_ADDR": "198.51.100.20"})
    assert limited.status_code == 429
    assert limited.headers["X-RateLimit-Remaining"] == "0"
    assert limited.headers["X-RateLimit-Store"] == "fallback"
    assert (tmp_path / "fallback.db").exists()
    assert not (tmp_path / "no" / "such" / "x.db").exists()
    assert any("fallback store" in r.message for r in caplog.records)


def test_healthz_ipv6_prefix_shares_a_bucket(pdata, monkeypatch):
    """آدرس‌های موقت IPv6 در یک /64 یک سطل دارند."""
    from flask import Flask

    from probot import healthz_limit
    from probot import web_app
    from probot.healthz_limit import client_ip

    assert client_ip("2001:db8:1:2::1") == "2001:db8:1:2::/64"
    assert client_ip("2001:db8:1:2:aaaa::9") == "2001:db8:1:2::/64"

    app = Flask(__name__)
    app.register_blueprint(web_app.bp)
    monkeypatch.setattr(web_app, "_HEALTHZ_CACHE", {"ts": 0.0, "body": None})
    monkeypatch.setattr(healthz_limit, "_force_now", 1_700_000_240.0)
    client = app.test_client()
    for i in range(30):
        resp = client.get("/probot/healthz", environ_base={"REMOTE_ADDR": f"2001:db8:1:2::{i+1:x}"})
        assert resp.status_code == 200, i
    limited = client.get("/probot/healthz", environ_base={"REMOTE_ADDR": "2001:db8:1:2:ffff::1"})
    assert limited.status_code == 429
    other = client.get("/probot/healthz", environ_base={"REMOTE_ADDR": "2001:db8:1:3::1"})
    assert other.status_code == 200



def test_healthz_store_paths_are_absolute_and_cwd_independent(tmp_path, monkeypatch):
    """مسیر اصلی نسبت به ریشهٔ اپ مطلق است؛ پشتیبان tempfile.gettempdir() نیست."""
    import tempfile

    from probot import healthz_limit

    app = tmp_path / "app"
    home = tmp_path / "home"
    private_tmp = tmp_path / "private-tmp"
    cwd = tmp_path / "other-cwd"
    for d in (app, home, private_tmp, cwd):
        d.mkdir()
    monkeypatch.setattr(healthz_limit, "app_root", lambda: app)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("TMPDIR", str(private_tmp))
    monkeypatch.setenv("TEMP", str(private_tmp))
    monkeypatch.setenv("TMP", str(private_tmp))
    monkeypatch.delenv("PROBOT_DATA_DIR", raising=False)
    monkeypatch.setenv("INSTANCE_PATH", "instance")  # نسبی — نباید از cwd تبعیت کند
    monkeypatch.chdir(cwd)

    primary = Path(healthz_limit.db_path())
    assert primary.is_absolute()
    assert primary == app / "instance" / "probot" / "healthz_ratelimit.db"
    assert cwd not in primary.parents

    fallback = Path(healthz_limit.fallback_db_path())
    assert fallback.is_absolute()
    assert fallback == home / ".vinor" / "healthz_ratelimit.db"
    # حتی اگر TMPDIR/gettempdir برای ورکر خصوصی باشد، پشتیبان آنجا نیست.
    assert private_tmp.resolve() not in fallback.parents
    assert fallback.parent == (home / ".vinor")


def test_healthz_one_store_across_private_tmp_and_cwd(tmp_path):
    """اگر مسیر اصلی ننویسد، ورکرها با TMPDIR و cwd متفاوت همان پشتیبان $HOME را می‌بینند."""

    blocked = tmp_path / "blocked"
    blocked.write_text("not-a-dir", encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()
    now = 1_700_000_300.0

    def _worker(repo, data_dir, home_dir, tmp_dir, cwd, n, clock, q):
        import os
        import sys
        import traceback
        from pathlib import Path
        sys.path.insert(0, repo)
        os.environ["PROBOT_DATA_DIR"] = data_dir
        os.environ["HOME"] = home_dir
        os.environ["TMPDIR"] = tmp_dir
        os.environ["TEMP"] = tmp_dir
        os.environ["TMP"] = tmp_dir
        os.environ.pop("INSTANCE_PATH", None)
        Path(tmp_dir).mkdir(parents=True, exist_ok=True)
        Path(cwd).mkdir(parents=True, exist_ok=True)
        os.chdir(cwd)
        try:
            from probot.healthz_limit import rate_ok as _ok
            allowed = denied = 0
            for _ in range(n):
                if _ok("198.51.100.50", now=clock):
                    allowed += 1
                else:
                    denied += 1
            q.put((allowed, denied, None))
        except Exception:
            q.put((0, 0, traceback.format_exc()))

    q = multiprocessing.Queue()
    p1 = multiprocessing.Process(
        target=_worker,
        args=(REPO, str(blocked / "data"), str(home), str(tmp_path / "tmp-a"), str(tmp_path / "cwd-a"), 20, now, q),
    )
    p2 = multiprocessing.Process(
        target=_worker,
        args=(REPO, str(blocked / "data"), str(home), str(tmp_path / "tmp-b"), str(tmp_path / "cwd-b"), 11, now, q),
    )
    p1.start()
    p2.start()
    p1.join(timeout=10)
    p2.join(timeout=10)
    assert p1.exitcode == 0 and p2.exitcode == 0
    r1 = q.get(timeout=2)
    r2 = q.get(timeout=2)
    assert r1[2] is None, r1[2]
    assert r2[2] is None, r2[2]
    assert r1[0] + r2[0] == 30
    assert r1[1] + r2[1] == 1
    assert (home / ".vinor" / "healthz_ratelimit.db").exists()


def test_healthz_key_normalization_is_stable(monkeypatch):
    from probot.healthz_limit import client_ip, normalize_ip_key

    monkeypatch.setenv("VINOR_TRUSTED_PROXIES", "loopback")

    assert normalize_ip_key("198.51.100.7:443") == "198.51.100.7"
    assert normalize_ip_key("::ffff:198.51.100.7") == "198.51.100.7"
    assert normalize_ip_key("2001:DB8:1:2::1") == "2001:db8:1:2::/64"
    assert normalize_ip_key("[2001:db8:1:2::1]:443") == "2001:db8:1:2::/64"
    # پشت پروکسی: X-Real-IP و پرش راست XFF بعد از normalize یک کلید می‌دهند
    assert client_ip("127.0.0.1", "203.0.113.1, 198.51.100.7", "198.51.100.7") == "198.51.100.7"
    assert client_ip("127.0.0.1", "203.0.113.1, 198.51.100.7:443") == "198.51.100.7"
    assert client_ip("::ffff:198.51.100.7", "203.0.113.1") == "198.51.100.7"



def test_healthz_sqlite_uses_delete_journal_not_wal(pdata, monkeypatch):
    """شمارنده روی journal_mode=DELETE است تا -shm بین ورکرها لازم نباشد."""
    import sqlite3

    from probot.healthz_limit import db_path, rate_ok

    monkeypatch.setattr("probot.healthz_limit._force_now", 1_700_000_400.0)
    assert rate_ok("198.51.100.60") is True
    path = db_path()
    mode = sqlite3.connect(path).execute("PRAGMA journal_mode").fetchone()[0]
    assert mode.lower() == "delete"
    assert not Path(path + "-wal").exists()
    assert not Path(path + "-shm").exists()


def test_healthz_diagnostic_headers_do_not_leak_ip_or_pid(pdata, monkeypatch):
    from flask import Flask

    from probot import healthz_limit
    from probot import web_app

    monkeypatch.setattr(web_app, "_HEALTHZ_CACHE", {"ts": 0.0, "body": None})
    monkeypatch.setattr(healthz_limit, "_force_now", 1_700_000_460.0)
    app = Flask(__name__)
    app.register_blueprint(web_app.bp)
    client = app.test_client()
    ip = "198.51.100.70"
    first = client.get("/probot/healthz", environ_base={"REMOTE_ADDR": ip})
    second = client.get("/probot/healthz", environ_base={"REMOTE_ADDR": ip})
    other = client.get("/probot/healthz", environ_base={"REMOTE_ADDR": "198.51.100.71"})
    assert first.status_code == 200
    key = first.headers["X-RateLimit-Key"]
    worker = first.headers["X-RateLimit-Worker"]
    assert len(key) == 8 and all(c in "0123456789abcdef" for c in key)
    assert len(worker) == 6 and all(c in "0123456789abcdef" for c in worker)
    raw = first.get_data(as_text=True) + "".join(first.headers.values())
    assert ip not in raw
    assert "198.51.100" not in raw
    assert str(os.getpid()) not in first.headers["X-RateLimit-Worker"]
    assert str(os.getpid()) not in first.headers["X-RateLimit-Key"]
    # همان کلاینت: کلید و ورکر ثابت؛ Remaining کم می‌شود
    assert second.headers["X-RateLimit-Key"] == key
    assert second.headers["X-RateLimit-Worker"] == worker
    assert int(second.headers["X-RateLimit-Remaining"]) == int(first.headers["X-RateLimit-Remaining"]) - 1
    # کلاینت دیگر: کلید متفاوت، همان ورکر
    assert other.headers["X-RateLimit-Key"] != key
    assert other.headers["X-RateLimit-Worker"] == worker
    assert other.headers["X-RateLimit-Store"] == "primary"


def test_healthz_key_shared_worker_distinct_across_processes(pdata):
    """دو پروسس برای یک IP یک Key دارند، Worker متفاوت است، و شمارنده مشترک می‌ماند."""
    now = 1_700_000_520.0

    def _worker(repo, data_dir, ip, n, clock, q, secret):
        import os
        import sys
        import traceback
        sys.path.insert(0, repo)
        os.environ["PROBOT_DATA_DIR"] = data_dir
        os.environ["SECRET_KEY"] = secret
        try:
            from probot.healthz_limit import fingerprints, normalize_ip_key, rate_ok
            key_fp, worker_fp = fingerprints(normalize_ip_key(ip), clock)
            allowed = denied = 0
            for _ in range(n):
                if rate_ok(ip, now=clock):
                    allowed += 1
                else:
                    denied += 1
            q.put((allowed, denied, key_fp, worker_fp, None))
        except Exception:
            q.put((0, 0, "", "", traceback.format_exc()))

    secret = os.environ.get("SECRET_KEY") or "pytest-dummy-secret-key"
    q = multiprocessing.Queue()
    p1 = multiprocessing.Process(target=_worker, args=(REPO, str(pdata), "198.51.100.80", 20, now, q, secret))
    p2 = multiprocessing.Process(target=_worker, args=(REPO, str(pdata), "198.51.100.80", 11, now, q, secret))
    p1.start()
    p2.start()
    p1.join(timeout=10)
    p2.join(timeout=10)
    assert p1.exitcode == 0 and p2.exitcode == 0
    r1 = q.get(timeout=2)
    r2 = q.get(timeout=2)
    assert r1[4] is None, r1[4]
    assert r2[4] is None, r2[4]
    assert r1[2] == r2[2] and len(r1[2]) == 8  # same Key
    assert r1[3] != r2[3] and len(r1[3]) == 6  # different Worker
    assert r1[0] + r2[0] == 30
    assert r1[1] + r2[1] == 1


# ------------------------------------------------------------------ ladder after restart
@pytest.fixture
def bot_module(tmp_path, monkeypatch):
    """import probot.bot به پوشهٔ داده chdir می‌کند؛ پوشهٔ داده را موقت و cwd را برگردان."""
    pytest.importorskip("telegram")
    cwd = os.getcwd()
    monkeypatch.setenv("PROBOT_DATA_DIR", str(tmp_path / "probot_bot_data"))
    monkeypatch.setenv("PROBOT_AUTOSTART", "0")
    try:
        from probot import bot

        yield bot
    finally:
        os.chdir(cwd)


def test_ladder_next_run_after_restart_never_doubles_or_skips(bot_module):
    ladder_next_run_at = bot_module.ladder_next_run_at

    now = 1_000_000.0
    # آخرین اجرا ۲ دقیقه پیش، فاصله ۱۰ دقیقه → ۸ دقیقهٔ دیگر (نه فوراً)
    assert ladder_next_run_at(now=now, last_started=now - 120, interval_minutes=10) == now + 480
    # چند اجرا جا مانده → فقط یک اجرای جبرانی، ۱۰ ثانیهٔ بعد
    assert ladder_next_run_at(now=now, last_started=now - 3600, interval_minutes=10) == now + 10
    # سابقه نداریم (اولین دیپلوی) → یک فاصلهٔ کامل
    assert ladder_next_run_at(now=now, last_started=None, interval_minutes=10) == now + 600


def test_auto_start_catch_up_runs_once_and_seeds_on_first_deploy(bot_module, tmp_path, monkeypatch):
    from datetime import datetime

    bot = bot_module

    store = StateStore(str(tmp_path / "s.db"))
    monkeypatch.setattr(bot, "STATE", store)
    tz = bot.TEHRAN_TZ
    monkeypatch.setattr(bot, "now_tehran", lambda: datetime(2026, 12, 2, 9, 30, tzinfo=tz))
    monkeypatch.setattr(bot, "get_start_time_from_config", lambda: (8, 0))
    monkeypatch.setattr(bot, "get_auto_start_target_admin_ids", lambda primary_chatid=None: [777])
    monkeypatch.setattr(bot, "is_today_active_weekday", lambda: True)
    monkeypatch.setattr(bot, "is_stop_time_in_past", lambda: False)
    monkeypatch.setattr(bot.curd, "getJob", lambda chatid: None)
    calls = []

    async def fake_auto_start(chatid):
        calls.append(chatid)

    monkeypatch.setattr(bot, "auto_start_nardeban", fake_auto_start)
    # اولین اجرای نسخهٔ جدید: جبران نمی‌کند (ممکن است کاربر امروز دستی متوقف کرده باشد)
    assert asyncio.run(bot.catch_up_auto_start()) == {777: "seeded"}
    assert calls == []
    # روز بعد، ربات در ساعت ۸ خاموش بود → دقیقاً یک بار جبران
    monkeypatch.setattr(bot, "now_tehran", lambda: datetime(2026, 12, 3, 8, 20, tzinfo=tz))
    assert asyncio.run(bot.catch_up_auto_start()) == {777: "caught_up"}
    assert asyncio.run(bot.catch_up_auto_start()) == {777: "done"}  # ری‌استارت دوم: تکرار نمی‌شود
    assert calls == [777]
