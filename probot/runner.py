"""اجرای تک‌نمونهٔ ربات بله (polling) جدا از ورکرهای وب وینور.

    python -m probot.run              # اجرا در پیش‌زمینه (همان پروسهٔ ربات)
    python -m probot.run ensure       # اگر بالا نیست یا heartbeat کهنه است، در پس‌زمینه بالا بیاور (کران)
    python -m probot.run restart      # ری‌استارت امن: SIGTERM، مهلت کوتاه، SIGKILL، بعد ensure
    python -m probot.run deploy-hook  # فقط از deploy.sh و detached: restart + چک سلامت + نصب کران
    python -m probot.run cron-install # نصب idempotent خط کران نگهبان
    python -m probot.run stop
    python -m probot.run status

تک‌نمونه بودن با flock روی instance/probot/.run.flock تضمین می‌شود؛ پس کران، deploy و
autostart وب هم‌زمان هم فقط یک polling می‌سازند. pid و قفل کهنه (پروسهٔ مرده) خودکار پاک می‌شوند.
مهلت خاموش شدن تمیز: PROBOT_STOP_TIMEOUT_SEC (پیش‌فرض ۵ ثانیه)، بعد SIGKILL.
"""
from __future__ import annotations

import json
import logging
import os
import signal
import subprocess
import sys
import time
from typing import Optional

from .paths import REPO_ROOT, data_dir, data_path, is_configured, seed_data_config, token_file, token_source
from .runtime_guard import (
    HEARTBEAT_STALE_SEC,
    heartbeat_timestamp,
    is_heartbeat_stale,
    read_heartbeat,
)
from .state_store import POLL_STATUS_NAME, read_json, read_state_summary

try:
    import fcntl  # type: ignore
except ImportError:  # ویندوز
    fcntl = None

logger = logging.getLogger("probot.runner")

LOCK_NAME = ".run.flock"
CONTROL_LOCK_NAME = ".control.flock"
PID_NAME = ".run.pid"
STAMP_NAME = ".autostart.stamp"
HOOK_GEN_NAME = ".deploy_hook.gen"
LOG_DIR_NAME = "logs"
OUT_LOG = "bot_run_out.txt"
ERR_LOG = "bot_run_err.txt"
MAX_LOG_BYTES = 5 * 1024 * 1024
AUTOSTART_INTERVAL_SEC = 60.0
DEFAULT_STOP_TIMEOUT_SEC = 5.0

_last_autostart_check = 0.0
_last_autostart_error_log = 0.0


def _env_float(name: str, default: float, lo: float, hi: float) -> float:
    try:
        val = float((os.environ.get(name) or "").strip() or default)
    except ValueError:
        val = default
    return max(lo, min(hi, val))


def stop_timeout() -> float:
    """مهلت SIGTERM قبل از SIGKILL (ثانیه). پیش‌فرض ۵؛ حداکثر ۳۰."""
    return _env_float("PROBOT_STOP_TIMEOUT_SEC", DEFAULT_STOP_TIMEOUT_SEC, 0.2, 30.0)


def _lock_path() -> str:
    return data_path(LOCK_NAME)


def _pid_path() -> str:
    return data_path(PID_NAME)


def _read_int_file(path: str) -> int:
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = (f.read() or "").strip()
        return int(raw) if raw.isdigit() else 0
    except OSError:
        return 0


def _read_pid() -> int:
    return _read_int_file(_pid_path())


def _write_pid_atomic(pid: int) -> None:
    tmp = _pid_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(str(int(pid)))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, _pid_path())


def _cmdline(pid: int) -> str:
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            return f.read().replace(b"\x00", b" ").decode(errors="ignore")
    except OSError:
        return ""


def _alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    # zombie (فرزند جمع‌نشده) زنده حساب نمی‌شود
    try:
        with open(f"/proc/{pid}/stat", "r", encoding="utf-8") as f:
            parts = f.read().rsplit(")", 1)
        if len(parts) == 2 and parts[1].split()[0] == "Z":
            return False
    except (OSError, IndexError):
        pass
    return True


def is_running() -> bool:
    """True اگر پروسه‌ای قفل اجرا را نگه داشته باشد."""
    path = _lock_path()
    if fcntl is None:
        return _alive(_read_pid())
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        return False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def owner_pid() -> int:
    """pid صاحب قفل: اول از خود فایل قفل (همان پروسه نوشته)، بعد از .run.pid."""
    pid = _read_int_file(_lock_path())
    if pid and _alive(pid):
        return pid
    pid = _read_pid()
    return pid if _alive(pid) else 0


def cleanup_stale() -> list[str]:
    """pid/lock کهنه را وقتی هیچ پروسه‌ای قفل را ندارد پاک می‌کند (برای تست هم برمی‌گرداند)."""
    removed: list[str] = []
    if is_running():
        return removed
    for name in (PID_NAME, ".bot.lock"):
        path = data_path(name)
        pid = _read_int_file(path)
        if os.path.exists(path) and not _alive(pid):
            try:
                os.remove(path)
                removed.append(name)
            except OSError:
                pass
    return removed


def _looks_like_python(path: str) -> bool:
    base = os.path.basename(os.path.realpath(path) or path).lower()
    name = os.path.basename(path).lower()
    return name.startswith("python") or base.startswith("python")


def python_executable() -> str | None:
    """مفسر پایتون venv. زیر LiteSpeed، sys.executable ممکن است lswsgi باشد نه python؛
    هرگز چیزی که پایتون نیست برگردانده نمی‌شود."""
    cands: list[str] = []
    for env_name in ("PROBOT_PYTHON", "VINOR_VENV_PYTHON"):
        cand = (os.environ.get(env_name) or "").strip()
        if cand:
            cands.append(cand)
    venv = (os.environ.get("VIRTUAL_ENV") or "").strip()
    exe = sys.executable or ""
    if exe:
        cands.append(exe)
    for prefix in (sys.prefix, venv, getattr(sys, "base_prefix", "")):
        if prefix:
            for name in ("python3", "python"):
                cands.append(os.path.join(prefix, "bin", name))
    base_exe = getattr(sys, "_base_executable", "") or ""
    if base_exe:
        cands.append(base_exe)
    for cand in cands:
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK) and _looks_like_python(cand):
            return cand
    return None


def _child_env() -> dict:
    env = dict(os.environ)
    env["PYTHONPATH"] = REPO_ROOT + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PROBOT_DATA_DIR"] = data_dir()
    env["PYTHONUNBUFFERED"] = "1"
    return env


def _rotate(path: str) -> None:
    try:
        if os.path.getsize(path) > MAX_LOG_BYTES:
            bak1 = path + ".1"
            bak2 = path + ".2"
            if os.path.exists(bak1):
                os.replace(bak1, bak2)
            os.replace(path, bak1)
    except OSError:
        pass


def _pid_mtime() -> float | None:
    try:
        return os.path.getmtime(_pid_path())
    except OSError:
        return None


def heartbeat_is_stale(*, now: float | None = None, stale_after: float = HEARTBEAT_STALE_SEC) -> bool:
    """True if the running process has stopped pulsing (frozen loop / dead polling)."""
    return is_heartbeat_stale(
        now=time.time() if now is None else now,
        heartbeat_ts=heartbeat_timestamp(data_dir()),
        pid_file_mtime=_pid_mtime(),
        stale_after=stale_after,
    )


def needs_restart() -> bool:
    """True when no process holds the lock, or the process is alive but unresponsive."""
    if not is_running():
        return True
    return heartbeat_is_stale()


def _spawn(args: list[str], *, out_name: str = OUT_LOG, err_name: str = ERR_LOG, extra_env: Optional[dict] = None) -> int | None:
    py = python_executable()
    if not py:
        print("probot: python venv پیدا نشد (PROBOT_PYTHON را تنظیم کنید).", file=sys.stderr)
        return None
    log_dir = data_path(LOG_DIR_NAME)
    os.makedirs(log_dir, exist_ok=True)
    out_p = os.path.join(log_dir, out_name)
    err_p = os.path.join(log_dir, err_name)
    _rotate(out_p)
    _rotate(err_p)
    env = _child_env()
    if extra_env:
        env.update(extra_env)
    with open(out_p, "ab") as out, open(err_p, "ab") as err, open(os.devnull, "rb") as devnull:
        proc = subprocess.Popen(
            [py, "-m", "probot.run", *args],
            cwd=REPO_ROOT,
            env=env,
            stdin=devnull,
            stdout=out,
            stderr=err,
            close_fds=True,
            start_new_session=True,
        )
    return proc.pid


def spawn_detached() -> int | None:
    """پروسهٔ ربات (foreground) را جدا از والد بالا می‌آورد."""
    return _spawn(["foreground"])


def spawn_control(command: str) -> int | None:
    """یک فرمان کنترلی (مثل restart) را جدا اجرا می‌کند تا درخواست وب منتظر نماند."""
    return _spawn([command], out_name="control_out.txt", err_name="control_err.txt")


def _control_lock(timeout: float):
    """قفل کوتاه برای سریالی کردن restart/deploy-hookهای هم‌زمان. None یعنی نشد."""
    if fcntl is None:
        return -1
    fd = os.open(data_path(CONTROL_LOCK_NAME), os.O_RDWR | os.O_CREAT, 0o600)
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except OSError:
            if time.monotonic() >= deadline:
                os.close(fd)
                return None
            time.sleep(0.1)


def _release(fd) -> None:
    if fd is not None and fd != -1:
        try:
            os.close(fd)
        except OSError:
            pass


def ensure(*, from_cron: bool = False) -> int:
    if from_cron:
        from .cron import touch_stamp

        touch_stamp(data_dir())
    if not is_configured():
        print("probot: تنظیم نشده (توکن/ادمین)؛ کاری انجام نشد.")
        return 0
    if is_running():
        if not heartbeat_is_stale():
            print("probot: در حال اجراست.")
            return 0
        print(
            "probot: پروسه زنده است ولی heartbeat کهنه است "
            f"(بیش از {int(HEARTBEAT_STALE_SEC)} ثانیه)؛ راه‌اندازی مجدد..."
        )
        stop()
        if is_running():
            print("probot: نتوانست پروسهٔ متوقف‌شده را آزاد کند.", file=sys.stderr)
            return 1
    cleanup_stale()
    pid = spawn_detached()
    if pid:
        print(f"probot: اجرا شد (pid={pid}).")
        return 0
    return 1


def _signal_tree(pid: int, sig: int) -> None:
    try:
        if os.getpgid(pid) == pid:
            os.killpg(pid, sig)
            return
    except OSError:
        pass
    try:
        os.kill(pid, sig)
    except OSError:
        pass


def _kill_tree(pid: int, marker: str, timeout: float | None = None) -> bool:
    """SIGTERM، صبر تا ``timeout`` (پیش‌فرض PROBOT_STOP_TIMEOUT_SEC)، بعد SIGKILL."""
    timeout = stop_timeout() if timeout is None else float(timeout)
    if not _alive(pid):
        return True
    cmd = _cmdline(pid)
    if cmd and marker not in cmd:
        return True  # PID بازیافت شده؛ مال ما نیست
    _signal_tree(pid, signal.SIGTERM)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _alive(pid):
            return True
        time.sleep(0.05)
    _signal_tree(pid, signal.SIGKILL)
    end = time.monotonic() + 2.0
    while time.monotonic() < end:
        if not _alive(pid):
            return True
        time.sleep(0.05)
    return not _alive(pid)


def stop() -> int:
    t0 = time.monotonic()
    pid = owner_pid()
    if pid:
        _kill_tree(pid, "probot.run")
    wpid = _read_int_file(data_path(".worker.lock"))
    if wpid:
        _kill_tree(wpid, "probot.worker", timeout=min(2.0, stop_timeout()))
    # قفل بعد از مرگ پروسه فوراً آزاد می‌شود؛ کمی صبر برای جمع شدن فرزندان
    for _ in range(20):
        if not is_running():
            break
        time.sleep(0.05)
    cleanup_stale()
    ok = not is_running()
    print(f"probot: متوقف شد ({time.monotonic() - t0:.1f}s)." if ok else "probot: هنوز قفل آزاد نشده.")
    return 0 if ok else 1


def restart() -> int:
    """ری‌استارت امن: فقط یک restart هم‌زمان؛ اگر بالا نیست فقط ensure."""
    fd = _control_lock(timeout=stop_timeout() + 10.0)
    if fd is None:
        print("probot: restart دیگری در جریان است؛ همان کافی است.")
        return 0
    try:
        if is_running():
            stop()
        return ensure()
    finally:
        _release(fd)


# ------------------------------------------------------------------ health
def _poll_status() -> dict:
    return read_json(os.path.join(data_dir(), POLL_STATUS_NAME)) or {}


def health_summary(*, now: float | None = None) -> dict:
    """خروجی امن برای /probot/healthz: بدون توکن، pid، مسیر، شماره یا دادهٔ کاربر."""
    from .cron import cron_installed

    now = time.time() if now is None else now
    running = is_running()
    hb_ts = heartbeat_timestamp(data_dir()) if running else None
    hb_age = round(now - hb_ts, 1) if hb_ts is not None else None
    stale = heartbeat_is_stale(now=now) if running else False
    ps = _poll_status()
    auth = ps.get("auth") if ps.get("auth") in ("ok", "unauthorized") else "unknown"
    last_ok = ps.get("last_poll_ok_ts")
    poll_age = round(now - float(last_ok), 1) if isinstance(last_ok, (int, float)) else None
    src = token_source()
    return {
        "running": bool(running),
        "healthy": bool(running and not stale and auth != "unauthorized"),
        "heartbeat_age_sec": hb_age,
        "token_source": src if src in ("env", "file", "data_config", "packaged", "missing") else "unknown",
        "bale_auth": auth,
        "last_poll_age_sec": poll_age,
        "cron_installed": bool(cron_installed(data_dir(), now=now)),
    }


def status() -> int:
    running = is_running()
    stale = heartbeat_is_stale() if running else False
    hb = read_heartbeat(data_dir()) if running else None
    hb_age = None
    if running:
        ts = heartbeat_timestamp(data_dir())
        if ts is not None:
            hb_age = round(time.time() - ts, 1)
    ps = _poll_status()
    summary = read_state_summary(data_dir())
    last_ok = ps.get("last_poll_ok_ts")
    info = {
        "configured": is_configured(),
        "token_source": token_source(),
        "token_file": token_file(),
        "running": running,
        "healthy": bool(running and not stale and ps.get("auth") != "unauthorized"),
        "heartbeat_stale": stale,
        "heartbeat_age_sec": hb_age,
        "heartbeat_state": (hb or {}).get("state") if isinstance(hb, dict) else None,
        "pid": owner_pid() if running else None,
        "bale_auth": ps.get("auth") or "unknown",
        "last_update_id": summary.get("last_update_id"),
        "pending_updates": summary.get("pending_updates"),
        "last_poll_ok_at": last_ok,
        "last_poll_ok_age_sec": round(time.time() - float(last_ok), 1) if isinstance(last_ok, (int, float)) else None,
        "last_error_kind": ps.get("last_error_kind"),
    }
    try:
        from .cron import cron_installed

        info["cron_installed"] = cron_installed(data_dir())
    except Exception:
        info["cron_installed"] = None
    try:
        with open(data_path("bale_status.json"), "r", encoding="utf-8") as f:
            st = json.load(f)
        info["bale_state"] = st.get("state")
        info["updated_at"] = st.get("updated_at")
    except (OSError, ValueError):
        pass
    try:
        with open(data_path("divar_payment_check.json"), "r", encoding="utf-8") as f:
            pc = json.load(f)
        info["divar_payment"] = pc.get("state")
        info["divar_payment_checked_at"] = pc.get("checked_at")
    except (OSError, ValueError):
        pass
    print(json.dumps(info, ensure_ascii=False))
    return 0


# ------------------------------------------------------------- deploy hook
def _deploy_log(event: str, detail: str = "") -> None:
    """هم‌شکل log_json در deploy.sh؛ فقط حروف امن، بدون راز."""
    path = (os.environ.get("PROBOT_DEPLOY_LOG") or "").strip()
    safe = "".join(ch for ch in str(detail) if ch.isalnum() or ch in "_.:/-")[:120]
    line = json.dumps(
        {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "event": event, "detail": safe}
    )
    if not path:
        print(line)
        return
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def _up_since(t0: float) -> bool:
    if not is_running():
        return False
    ts = heartbeat_timestamp(data_dir())
    return ts is not None and ts >= t0 and not heartbeat_is_stale()


def verify_up(t0: float, *, tries: int, first_delay: float, max_delay: float, sleep=time.sleep) -> bool:
    delay = first_delay
    for attempt in range(1, max(1, tries) + 1):
        sleep(delay)
        if _up_since(t0):
            _deploy_log("probot_verify_ok", f"attempt{attempt}")
            return True
        _deploy_log("probot_verify_wait", f"attempt{attempt}")
        if not is_running():
            ensure()
        delay = min(max_delay, delay * 2)
    return False


def deploy_hook() -> int:
    """فقط از deploy.sh در پس‌زمینه: restart امن، چک بالا آمدن، نصب کران. همیشه 0."""
    gen = str(time.time_ns())
    try:
        with open(data_path(HOOK_GEN_NAME), "w", encoding="utf-8") as f:
            f.write(gen)
    except OSError:
        pass
    fd = _control_lock(timeout=stop_timeout() + 30.0)
    try:
        try:
            from .cron import install

            _deploy_log("probot_cron", install(REPO_ROOT, data_dir()))
        except Exception as e:
            _deploy_log("probot_cron", f"error_{type(e).__name__}")
        if fd is None:
            _deploy_log("probot_hook", "busy")
            return 0
        if _read_int_file(data_path(HOOK_GEN_NAME)) != int(gen):
            _deploy_log("probot_hook", "superseded")  # دیپلوی جدیدتری همین کار را می‌کند
            return 0
        if not is_configured():
            _deploy_log("probot_restart", "not_configured")
            return 0
        t0 = time.time()
        if is_running():
            stop()
        rc = ensure()
        _deploy_log("probot_restart", "started" if rc == 0 else "spawn_failed")
        ok = verify_up(
            t0,
            tries=int(_env_float("PROBOT_DEPLOY_VERIFY_TRIES", 5, 1, 20)),
            first_delay=_env_float("PROBOT_DEPLOY_VERIFY_DELAY", 3.0, 0.05, 60.0),
            max_delay=30.0,
        )
        if not ok:
            _deploy_log("probot_verify_failed", "cron_and_autostart_will_retry")
        return 0
    except Exception as e:  # هرگز
        _deploy_log("probot_hook", f"error_{type(e).__name__}")
        return 0
    finally:
        _release(fd)


def foreground() -> int:
    if not is_configured():
        print("probot: توکن بله یا شناسهٔ ادمین تنظیم نشده؛ ربات اجرا نشد.", file=sys.stderr)
        return 0
    lock_fd = None
    if fcntl is not None:
        lock_fd = os.open(_lock_path(), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(lock_fd)
            print("probot: نمونهٔ دیگری در حال اجراست؛ خروج.")
            return 0
        try:
            os.ftruncate(lock_fd, 0)
            os.write(lock_fd, str(os.getpid()).encode())
            os.fsync(lock_fd)
        except OSError:
            pass
    _write_pid_atomic(os.getpid())
    # قفل flock مال ماست؛ .bot.lock قدیمی (از پروسهٔ کشته‌شده) دیگر معنایی ندارد
    try:
        os.remove(data_path(".bot.lock"))
    except OSError:
        pass
    # توابع ذخیرهٔ ساعت‌ها configs.json پوشهٔ داده را می‌خوانند و بازنویسی می‌کنند.
    # اگر فایل نباشد، پیش‌فرض بسته‌شده کپی می‌شود — نه یک {} خالی که توکن را بپوشاند.
    seed_data_config()
    try:
        from . import bot  # import = chdir به پوشهٔ داده + مقداردهی

        bot.serve()
    finally:
        try:
            if _read_pid() == os.getpid():
                os.remove(_pid_path())
        except OSError:
            pass
        if lock_fd is not None:
            os.close(lock_fd)
    return 0


def _log_autostart_error(exc: BaseException) -> None:
    global _last_autostart_error_log
    now = time.monotonic()
    if now - _last_autostart_error_log < 300.0:
        return
    _last_autostart_error_log = now
    logger.warning("probot autostart failed: %s: %s", type(exc).__name__, str(exc)[:200])


def maybe_autostart() -> None:
    """از درخواست‌های وب وینور صدا زده می‌شود: حداکثر هر ۶۰ ثانیه یک بررسی سبک.
    polling هرگز داخل ورکر وب اجرا نمی‌شود؛ فقط یک پروسهٔ جدا (detached) ساخته می‌شود.
    هیچ‌وقت درخواست وب را منتظر stop نگه نمی‌دارد."""
    global _last_autostart_check
    if (os.environ.get("PROBOT_AUTOSTART") or "1").strip() == "0":
        return
    now = time.monotonic()
    if now - _last_autostart_check < AUTOSTART_INTERVAL_SEC:
        return
    _last_autostart_check = now
    try:
        stamp = data_path(STAMP_NAME)
        try:
            if time.time() - os.path.getmtime(stamp) < AUTOSTART_INTERVAL_SEC:
                return
        except OSError:
            pass
        if not is_configured():
            return
        if is_running():
            if not heartbeat_is_stale():
                return
            # قفل نگه داشته شده ولی heartbeat نمی‌آید: restart را جدا اجرا کن
            with open(stamp, "w", encoding="utf-8") as f:
                f.write(str(int(time.time())))
            spawn_control("restart")
            return
        with open(stamp, "w", encoding="utf-8") as f:
            f.write(str(int(time.time())))
        spawn_detached()
    except Exception as exc:
        _log_autostart_error(exc)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    cmd = (args[0] if args else "foreground").strip().lower()
    if cmd in ("foreground", "run"):
        return foreground()
    if cmd in ("ensure", "start"):
        return ensure(from_cron="--from-cron" in args[1:])
    if cmd == "stop":
        return stop()
    if cmd == "restart":
        return restart()
    if cmd == "deploy-hook":
        return deploy_hook()
    if cmd == "cron-install":
        from .cron import install

        print(json.dumps({"cron": install(REPO_ROOT, data_dir())}))
        return 0
    if cmd == "status":
        return status()
    print(__doc__)
    return 2
