# -*- coding: utf-8 -*-
"""Rate-limit failed /probot/login attempts per IP and per phone."""
from __future__ import annotations

import json
import os
import time

from .paths import data_path

FAILURES_FILE = "login_failures.json"
# 10 failures in 15 minutes, then lockout for the rest of the window.
LIMIT = 10
WINDOW_SEC = 15 * 60


def _path() -> str:
    return data_path(FAILURES_FILE)


def _load() -> dict:
    try:
        with open(_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(data: dict) -> None:
    dest = _path()
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    tmp = dest + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, dest)


def _prune(entries: list, now: float) -> list:
    cutoff = now - WINDOW_SEC
    return [float(ts) for ts in entries if isinstance(ts, (int, float)) and ts >= cutoff]


def _key(kind: str, value: str) -> str:
    return f"{kind}:{value or 'unknown'}"


def locked(ip: str, phone: str) -> bool:
    now = time.time()
    data = _load()
    for kind, value in (("ip", ip), ("phone", phone)):
        entries = _prune(data.get(_key(kind, value)) or [], now)
        if len(entries) >= LIMIT:
            return True
    return False


def record_failure(ip: str, phone: str) -> None:
    now = time.time()
    data = _load()
    for kind, value in (("ip", ip), ("phone", phone)):
        key = _key(kind, value)
        data[key] = _prune(data.get(key) or [], now) + [now]
    # drop empty/old keys
    cutoff = now - WINDOW_SEC
    data = {k: v for k, v in data.items() if any(isinstance(ts, (int, float)) and ts >= cutoff for ts in (v or []))}
    _save(data)
