"""Helpers that keep the Bale polling process alive (no import side effects).

Used by ``probot.bot`` and ``probot.runner`` and covered by unit tests.
Does not import ``bot`` (that module chdirs and loads config).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
from typing import Any, Callable, Optional

logger = logging.getLogger("probot.runtime_guard")

HEARTBEAT_NAME = ".heartbeat"
HEARTBEAT_INTERVAL_SEC = 20.0
# Must be well under the 5-minute cron interval, but above a few heartbeats
# plus one long getUpdates (~55s) so a healthy process is never marked stale.
HEARTBEAT_STALE_SEC = 180.0
LOOP_LAG_LIMIT_SEC = 120.0
POLLING_WATCH_INTERVAL_SEC = 15.0

_POLLING_TASK_ATTR = "_Updater__polling_task"


def heartbeat_path(data_dir: str) -> str:
    return os.path.join(data_dir, HEARTBEAT_NAME)


def write_heartbeat(data_dir: str, *, pid: int, state: str = "ok") -> None:
    """Atomically write a heartbeat file. Never include tokens or secrets."""
    path = heartbeat_path(data_dir)
    payload = {
        "ts": time.time(),
        "pid": int(pid),
        "state": str(state or "ok")[:64],
    }
    os.makedirs(data_dir, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh)
    os.replace(tmp, path)


def read_heartbeat(data_dir: str) -> Optional[dict[str, Any]]:
    path = heartbeat_path(data_dir)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError, TypeError):
        return None


def heartbeat_timestamp(data_dir: str) -> Optional[float]:
    data = read_heartbeat(data_dir)
    if data is not None:
        ts = data.get("ts")
        if isinstance(ts, (int, float)):
            return float(ts)
    try:
        return os.path.getmtime(heartbeat_path(data_dir))
    except OSError:
        return None


def is_heartbeat_stale(
    *,
    now: float,
    heartbeat_ts: Optional[float],
    pid_file_mtime: Optional[float],
    stale_after: float = HEARTBEAT_STALE_SEC,
) -> bool:
    """True when a process has been up long enough to pulse, but did not.

    A just-started process (pid file younger than ``stale_after``, no
    heartbeat yet) is not stale, so ``ensure`` will not kill it during boot.
    """
    if stale_after <= 0:
        return False
    if heartbeat_ts is not None:
        return (now - heartbeat_ts) > stale_after
    if pid_file_mtime is None:
        return False
    return (now - pid_file_mtime) > stale_after


def polling_task_of(updater: Any) -> Optional[asyncio.Task]:
    if updater is None:
        return None
    task = getattr(updater, _POLLING_TASK_ATTR, None)
    return task if isinstance(task, asyncio.Task) else None


def polling_task_has_died(updater: Any) -> bool:
    task = polling_task_of(updater)
    return task is not None and task.done()


def polling_task_done_exception(updater: Any) -> Optional[BaseException]:
    task = polling_task_of(updater)
    if task is None or not task.done():
        return None
    if task.cancelled():
        return asyncio.CancelledError()
    try:
        return task.exception()
    except (asyncio.CancelledError, asyncio.InvalidStateError) as exc:
        return exc


def reset_asyncio_loop() -> None:
    """Replace a leftover loop left by ``Application.run_polling(close_loop=False)``.

    Only closes a loop that is not running. If the previous loop is still
    running this is a no-op.
    """
    try:
        loop = asyncio.get_event_loop()
    except RuntimeError:
        loop = None
    if loop is not None:
        if loop.is_running():
            return
        if not loop.is_closed():
            try:
                loop.close()
            except Exception:
                logger.debug("could not close previous event loop", exc_info=True)
    new_loop = asyncio.new_event_loop()
    asyncio.set_event_loop(new_loop)


def start_or_replace_scheduler(current: Any, *, factory: Callable[[], Any], loop: Any) -> Any:
    """Return a running scheduler, replacing one that was already shut down.

    APScheduler 3 can sometimes be started again after ``shutdown()``, but
    AsyncIOScheduler is bound to an event loop and is safer to replace.
    """
    if current is not None:
        running = False
        try:
            running = bool(current.running)
        except Exception:
            running = False
        if running:
            # configure() raises SchedulerAlreadyRunningError while running;
            # the scheduler is already bound to this loop in on_startup.
            return current
        try:
            current.shutdown(wait=False)
        except Exception:
            pass
    sched = factory()
    sched.configure(event_loop=loop)
    sched.start()
    return sched


class LoopLagWatchdog:
    """Daemon thread that exits the process if the asyncio loop stops responding.

    A frozen loop looks like a stopped bot while still holding the flock, so
    cron/autostart would not restart it. The process exits so the lock is
    released and a supervisor can start a fresh instance.
    """

    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        *,
        lag_limit: float = LOOP_LAG_LIMIT_SEC,
        on_frozen: Callable[[float], None],
        poll_interval: float = HEARTBEAT_INTERVAL_SEC,
    ) -> None:
        self._loop = loop
        self._lag_limit = float(lag_limit)
        self._on_frozen = on_frozen
        self._poll_interval = float(poll_interval)
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._run, name="probot-loop-lag", daemon=True
        )

    def start(self) -> "LoopLagWatchdog":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        if self._stop.wait(min(5.0, self._lag_limit)):
            return
        while not self._stop.is_set():
            pinged = threading.Event()

            def _mark() -> None:
                pinged.set()

            try:
                if self._loop.is_closed():
                    return
                self._loop.call_soon_threadsafe(_mark)
            except Exception:
                return
            if not pinged.wait(self._lag_limit):
                try:
                    self._on_frozen(self._lag_limit)
                finally:
                    return
            if self._stop.wait(self._poll_interval):
                return


class RedactSecretsFilter(logging.Filter):
    """Strip known secret strings from log records before they are written."""

    def __init__(self, secrets: list[str] | tuple[str, ...] | None = None) -> None:
        super().__init__()
        self._secrets = [s for s in (secrets or []) if s and len(str(s)) >= 6]

    def filter(self, record: logging.LogRecord) -> bool:
        if not self._secrets:
            return True
        try:
            msg = record.getMessage()
        except Exception:
            return True
        redacted = msg
        for secret in self._secrets:
            if secret in redacted:
                redacted = redacted.replace(secret, "***")
        if redacted != msg:
            record.msg = redacted
            record.args = ()
        return True


def configure_rotating_file_logs(
    log_dir: str,
    *,
    secrets: list[str] | None = None,
    max_bytes: int = 5 * 1024 * 1024,
    backup_count: int = 3,
) -> Optional[logging.Handler]:
    """Attach a rotating file handler to the root logger. Safe to call twice."""
    from logging.handlers import RotatingFileHandler

    os.makedirs(log_dir, exist_ok=True)
    path = os.path.join(log_dir, "probot.log")
    root = logging.getLogger()
    for existing in root.handlers:
        if isinstance(existing, RotatingFileHandler):
            try:
                if os.path.abspath(getattr(existing, "baseFilename", "")) == os.path.abspath(path):
                    return existing
            except Exception:
                pass
    handler = RotatingFileHandler(
        path, maxBytes=max_bytes, backupCount=backup_count, encoding="utf-8"
    )
    handler.setLevel(logging.INFO)
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    handler.addFilter(RedactSecretsFilter(secrets or []))
    if not root.handlers:
        root.setLevel(logging.INFO)
    root.addHandler(handler)
    # Also redact stdout/stderr logging handlers if present
    filt = RedactSecretsFilter(secrets or [])
    for existing in root.handlers:
        existing.addFilter(filt)
    return handler
