"""نصب idempotent خط کران نگهبان پنج‌دقیقه‌ای (scripts/probot_cron.sh ensure).

deploy.sh این را در پس‌زمینه صدا می‌زند؛ شکستش هرگز دیپلوی را خراب نمی‌کند.
خطوط دیگر crontab دست نمی‌خورند. فقط خطی با نشانگر یکتا اضافه یا به‌روز می‌شود.
خاموش کردن: PROBOT_CRON_AUTOINSTALL=0
"""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import time
from typing import Optional

from .state_store import atomic_write_json, read_json

MARKER = "# vinor-probot-ensure"
CRON_STATE_NAME = "cron_state.json"
CRON_STAMP_NAME = ".cron.stamp"
CRON_STAMP_FRESH_SEC = 15 * 60


def desired_line(repo_root: str) -> str:
    script = os.path.join(repo_root, "scripts", "probot_cron.sh")
    return f"*/5 * * * * /bin/bash {shlex.quote(script)} ensure >/dev/null 2>&1 {MARKER}"


def _state_path(data_dir: str) -> str:
    return os.path.join(data_dir, CRON_STATE_NAME)


def write_state(data_dir: str, *, installed: bool, result: str) -> None:
    try:
        atomic_write_json(
            _state_path(data_dir),
            {"installed": bool(installed), "result": str(result)[:32], "checked_ts": time.time()},
        )
    except OSError:
        pass


def touch_stamp(data_dir: str) -> None:
    path = os.path.join(data_dir, CRON_STAMP_NAME)
    try:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(str(int(time.time())))
    except OSError:
        pass


def cron_installed(data_dir: str, *, now: Optional[float] = None) -> bool:
    """نصب‌شده = یا آخرین نصب موفق بوده، یا خود کران در ۱۵ دقیقهٔ اخیر اجرا شده."""
    now = time.time() if now is None else now
    try:
        if now - os.path.getmtime(os.path.join(data_dir, CRON_STAMP_NAME)) <= CRON_STAMP_FRESH_SEC:
            return True
    except OSError:
        pass
    st = read_json(_state_path(data_dir)) or {}
    return bool(st.get("installed"))


def install(
    repo_root: str,
    data_dir: str,
    *,
    crontab_cmd: Optional[str] = None,
    timeout: float = 5.0,
) -> str:
    """installed | unchanged | manual | disabled | unavailable | failed"""
    if (os.environ.get("PROBOT_CRON_AUTOINSTALL") or "1").strip() == "0":
        return "disabled"
    cmd = crontab_cmd or os.environ.get("PROBOT_CRONTAB_BIN") or shutil.which("crontab")
    if not cmd:
        write_state(data_dir, installed=False, result="unavailable")
        return "unavailable"
    try:
        cur = subprocess.run(
            [cmd, "-l"], capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL
        )
    except (OSError, subprocess.SubprocessError):
        write_state(data_dir, installed=False, result="failed")
        return "failed"
    if cur.returncode != 0:
        err = (cur.stderr or "").lower()
        if "no crontab" not in err:
            write_state(data_dir, installed=False, result="failed")
            return "failed"
        existing = ""
    else:
        existing = cur.stdout or ""
    lines = existing.splitlines()
    want = desired_line(repo_root)
    if any(
        "probot_cron.sh" in ln and MARKER not in ln and not ln.lstrip().startswith("#")
        for ln in lines
    ):
        # کسی دستی خط نگهبان را گذاشته؛ دو تا نکن
        write_state(data_dir, installed=True, result="manual")
        return "manual"
    kept = [ln for ln in lines if MARKER not in ln]
    if want in lines and len(kept) == len(lines) - 1:
        write_state(data_dir, installed=True, result="unchanged")
        return "unchanged"
    new_text = "\n".join(kept + [want]) + "\n"
    try:
        res = subprocess.run(
            [cmd, "-"], input=new_text, capture_output=True, text=True, timeout=timeout
        )
    except (OSError, subprocess.SubprocessError):
        write_state(data_dir, installed=False, result="failed")
        return "failed"
    if res.returncode != 0:
        write_state(data_dir, installed=False, result="failed")
        return "failed"
    write_state(data_dir, installed=True, result="installed")
    return "installed"
