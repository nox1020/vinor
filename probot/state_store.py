"""وضعیت ماندگار پروسهٔ ربات بله (بدون import تلگرام و بدون اثر جانبی).

همه‌چیز در یک فایل sqlite با WAL داخل پوشهٔ داده است (instance/probot/probot_state.db):

* ``kv``                 offset بعدی getUpdates و آخرین update_id تمام‌شده
* ``inbox``              آپدیت‌هایی که از بله گرفته شده ولی پردازششان تمام نشده (ژورنال)
* ``processed_updates``  مجموعهٔ محدود update_idهای تمام‌شده برای جلوگیری از پردازش دوباره
* ``inflight``           آپدیتی که الان در حال پردازش است و تعداد تلاش‌ها (ضد پیام سمی)
* ``ladder_runs``        زمان آخرین اجرای نردبان هر چت (برای ادامهٔ بعد از ری‌استارت بدون اجرای دوباره)
* ``auto_start_log``     روزهایی که شروع خودکار نردبان برای هر چت اجرا شده (برای جبران بدون تکرار)

وضعیت مرحلهٔ گفتگوی هر کاربر از قبل در bot.db (جدول adminp: slogin/slimit/scode) با WAL
ذخیره می‌شود و این ماژول به آن دست نمی‌زند.

قاعده: offset فقط وقتی جلو می‌رود که پردازش همان آپدیت تمام شده باشد، و ثبت «تمام‌شده» و
جلو بردن offset در یک تراکنش انجام می‌شود.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from typing import Any, Iterable, Optional

STATE_DB_NAME = "probot_state.db"
PROCESSED_KEEP = 2000
POLL_STATUS_NAME = "poll_status.json"


def atomic_write_json(path: str, payload: Any) -> None:
    """نوشتن اتمیک: فایل موقت + fsync + os.replace + fsync پوشه."""
    directory = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(directory, exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    try:
        dfd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(dfd)
    except OSError:
        pass
    finally:
        os.close(dfd)


def read_json(path: str) -> Optional[dict]:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError, TypeError):
        return None


class StateStore:
    """دسترسی امن به وضعیت ماندگار. هر متد اتصال کوتاه خودش را باز می‌کند."""

    def __init__(self, path: str, *, keep: int = PROCESSED_KEEP) -> None:
        self.path = path
        self.keep = max(10, int(keep))
        self._lock = threading.Lock()
        os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
        with self._conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS kv(
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS inbox(
                    update_id INTEGER PRIMARY KEY,
                    payload TEXT NOT NULL,
                    received_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS processed_updates(
                    update_id INTEGER PRIMARY KEY,
                    processed_at REAL NOT NULL,
                    outcome TEXT NOT NULL DEFAULT 'ok'
                );
                CREATE TABLE IF NOT EXISTS inflight(
                    update_id INTEGER PRIMARY KEY,
                    attempts INTEGER NOT NULL,
                    started_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS ladder_runs(
                    chatid INTEGER PRIMARY KEY,
                    last_started REAL,
                    last_finished REAL
                );
                CREATE TABLE IF NOT EXISTS auto_start_log(
                    chatid INTEGER NOT NULL,
                    day TEXT NOT NULL,
                    at REAL NOT NULL,
                    PRIMARY KEY(chatid, day)
                );
                """
            )

    # ------------------------------------------------------------------ infra
    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=FULL")
        conn.execute("PRAGMA busy_timeout=30000")
        return _ClosingConnection(conn)

    def _get(self, conn, key: str) -> Optional[str]:
        row = conn.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    @staticmethod
    def _set(conn, key: str, value: Any) -> None:
        conn.execute(
            "INSERT INTO kv(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)),
        )

    # ----------------------------------------------------------------- offset
    def get_offset(self) -> Optional[int]:
        with self._conn() as conn:
            raw = self._get(conn, "offset")
        return int(raw) if raw not in (None, "") else None

    def last_update_id(self) -> Optional[int]:
        with self._conn() as conn:
            raw = self._get(conn, "last_update_id")
        return int(raw) if raw not in (None, "") else None

    def is_processed(self, update_id: int) -> bool:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT 1 FROM processed_updates WHERE update_id=?", (int(update_id),)
            ).fetchone()
        return row is not None

    # ------------------------------------------------------------------ inbox
    def journal(self, updates: Iterable[tuple[int, str]]) -> list[int]:
        """آپدیت‌های تازه را قبل از پردازش ذخیره می‌کند؛ پردازش‌شده‌ها کنار گذاشته می‌شوند."""
        added: list[int] = []
        now = time.time()
        with self._lock, self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                for uid, payload in updates:
                    uid = int(uid)
                    if conn.execute(
                        "SELECT 1 FROM processed_updates WHERE update_id=?", (uid,)
                    ).fetchone():
                        continue
                    conn.execute(
                        "INSERT OR IGNORE INTO inbox(update_id, payload, received_at) VALUES(?,?,?)",
                        (uid, payload, now),
                    )
                    added.append(uid)
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        return added

    def pending(self) -> list[tuple[int, str]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT update_id, payload FROM inbox ORDER BY update_id"
            ).fetchall()
        return [(int(r[0]), str(r[1])) for r in rows]

    def begin(self, update_id: int) -> int:
        """شروع پردازش؛ شمارهٔ تلاش (از ۱) را برمی‌گرداند و ماندگار می‌کند."""
        uid = int(update_id)
        with self._lock, self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT attempts FROM inflight WHERE update_id=?", (uid,)
                ).fetchone()
                attempts = (int(row[0]) if row else 0) + 1
                conn.execute(
                    "INSERT INTO inflight(update_id, attempts, started_at) VALUES(?,?,?) "
                    "ON CONFLICT(update_id) DO UPDATE SET attempts=excluded.attempts, "
                    "started_at=excluded.started_at",
                    (uid, attempts, time.time()),
                )
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        return attempts

    def complete(self, update_id: int, outcome: str = "ok") -> None:
        """یک تراکنش: ثبت در processed، حذف از inbox/inflight، جلو بردن offset."""
        uid = int(update_id)
        with self._lock, self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    "INSERT OR REPLACE INTO processed_updates(update_id, processed_at, outcome) "
                    "VALUES(?,?,?)",
                    (uid, time.time(), str(outcome)[:32]),
                )
                conn.execute("DELETE FROM inbox WHERE update_id=?", (uid,))
                conn.execute("DELETE FROM inflight WHERE update_id=?", (uid,))
                cur_off = self._get(conn, "offset")
                new_off = uid + 1
                if cur_off in (None, "") or int(cur_off) < new_off:
                    self._set(conn, "offset", new_off)
                last = self._get(conn, "last_update_id")
                if last in (None, "") or int(last) < uid:
                    self._set(conn, "last_update_id", uid)
                self._set(conn, "last_processed_at", time.time())
                conn.execute(
                    "DELETE FROM processed_updates WHERE update_id NOT IN ("
                    "SELECT update_id FROM processed_updates ORDER BY update_id DESC LIMIT ?)",
                    (self.keep,),
                )
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise

    def processed_count(self) -> int:
        with self._conn() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM processed_updates").fetchone()[0])

    # ----------------------------------------------------------------- ladder
    def ladder_started(self, chatid: int, ts: Optional[float] = None) -> None:
        ts = time.time() if ts is None else float(ts)
        with self._lock, self._conn() as conn:
            conn.execute(
                "INSERT INTO ladder_runs(chatid, last_started) VALUES(?,?) "
                "ON CONFLICT(chatid) DO UPDATE SET last_started=excluded.last_started",
                (int(chatid), ts),
            )

    def ladder_finished(self, chatid: int, ts: Optional[float] = None) -> None:
        ts = time.time() if ts is None else float(ts)
        with self._lock, self._conn() as conn:
            conn.execute(
                "INSERT INTO ladder_runs(chatid, last_finished) VALUES(?,?) "
                "ON CONFLICT(chatid) DO UPDATE SET last_finished=excluded.last_finished",
                (int(chatid), ts),
            )

    def ladder_last_started(self, chatid: int) -> Optional[float]:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT last_started FROM ladder_runs WHERE chatid=?", (int(chatid),)
            ).fetchone()
        return float(row[0]) if row and row[0] is not None else None

    # ------------------------------------------------------------- auto start
    def mark_auto_start(self, chatid: int, day: str) -> bool:
        """True اگر برای این روز تازه ثبت شد؛ False اگر قبلاً اجرا شده بود."""
        with self._lock, self._conn() as conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO auto_start_log(chatid, day, at) VALUES(?,?,?)",
                (int(chatid), str(day), time.time()),
            )
            conn.execute(
                "DELETE FROM auto_start_log WHERE day < date(?, '-30 day')", (str(day),)
            )
            return cur.rowcount > 0

    def auto_start_done(self, chatid: int, day: str) -> bool:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT 1 FROM auto_start_log WHERE chatid=? AND day=?", (int(chatid), str(day))
            ).fetchone()
        return row is not None

    def get_flag(self, key: str) -> Optional[str]:
        with self._conn() as conn:
            return self._get(conn, f"flag:{key}")

    def set_flag(self, key: str, value: str) -> None:
        with self._lock, self._conn() as conn:
            self._set(conn, f"flag:{key}", value)


class _ClosingConnection:
    """sqlite3.Connection که با with بسته می‌شود (نه فقط commit)."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def __enter__(self) -> sqlite3.Connection:
        return self._conn

    def __exit__(self, *exc) -> None:
        self._conn.close()

    def __getattr__(self, name):
        return getattr(self._conn, name)


def read_state_summary(data_dir: str) -> dict:
    """خلاصهٔ فقط‌خواندنی برای status/healthz (بدون ساختن فایل اگر وجود ندارد)."""
    path = os.path.join(data_dir, STATE_DB_NAME)
    out: dict = {"last_update_id": None, "pending_updates": None}
    if not os.path.isfile(path):
        return out
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)
        try:
            row = conn.execute("SELECT value FROM kv WHERE key='last_update_id'").fetchone()
            out["last_update_id"] = int(row[0]) if row and str(row[0]).strip() else None
            out["pending_updates"] = int(conn.execute("SELECT COUNT(*) FROM inbox").fetchone()[0])
        finally:
            conn.close()
    except (sqlite3.Error, ValueError):
        pass
    return out
