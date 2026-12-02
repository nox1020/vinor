"""حلقهٔ long-polling ماندگار برای بله (جایگزین Updater خود PTB).

تفاوت با ``Application.run_polling``:

* هر آپدیت قبل از پردازش در ژورنال ``inbox`` ذخیره می‌شود؛ بعد از ری‌استارت اول ژورنال
  خالی می‌شود و بعد polling از offset ذخیره‌شده ادامه پیدا می‌کند.
* offset فقط بعد از پایان پردازش هر آپدیت جلو می‌رود (یک تراکنش با ثبت در processed).
* update_id تکراری (چه از ژورنال، چه از سرور) دوباره پردازش نمی‌شود.
* آپدیتی که چند بار پشت سر هم پروسه را کشته (پیام سمی) بعد از ``max_attempts`` کنار گذاشته می‌شود.
* خطای شبکه/API با backoff نمایی و jitter دوباره تلاش می‌شود و پروسه کرش نمی‌کند؛
  401 به‌صورت ``auth=unauthorized`` در poll_status.json دیده می‌شود.
* با ``stop_event`` کار جاری تمام می‌شود، آپدیت تازه‌ای شروع نمی‌شود و حلقه برمی‌گردد.

این ماژول کتابخانهٔ تلگرام را فقط برای تشخیص نوع خطا (به‌صورت تنبل) import می‌کند تا تست‌ها
با ربات و سرور قلابی هم اجرا شوند.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import time
from typing import Any, Awaitable, Callable, Optional

from .state_store import POLL_STATUS_NAME, StateStore, atomic_write_json, read_json

logger = logging.getLogger("probot.polling")

AUTH_OK = "ok"
AUTH_UNAUTHORIZED = "unauthorized"
AUTH_UNKNOWN = "unknown"


def _env_float(name: str, default: float, lo: float, hi: float) -> float:
    try:
        val = float((os.environ.get(name) or "").strip() or default)
    except ValueError:
        val = default
    return max(lo, min(hi, val))


class Backoff:
    """backoff نمایی با jitter («equal jitter»): بین نصف و کل سقف همان مرحله."""

    def __init__(
        self,
        *,
        base: float = 1.0,
        cap: float = 60.0,
        rng: Optional[random.Random] = None,
    ) -> None:
        self.base = float(base)
        self.cap = float(cap)
        self.failures = 0
        self._rng = rng or random.Random()

    def next_delay(self, cap: Optional[float] = None) -> float:
        limit = self.cap if cap is None else float(cap)
        ceiling = min(limit, self.base * (2 ** self.failures))
        self.failures += 1
        return ceiling / 2.0 + self._rng.uniform(0, ceiling / 2.0)

    def reset(self) -> None:
        self.failures = 0


def classify_error(exc: BaseException) -> str:
    """unauthorized | conflict | retry_after | network | error"""
    try:
        from telegram.error import Conflict, InvalidToken, NetworkError, RetryAfter, TelegramError
    except Exception:  # pragma: no cover - کتابخانه نصب نیست
        Conflict = InvalidToken = NetworkError = RetryAfter = TelegramError = ()  # type: ignore
    if InvalidToken and isinstance(exc, InvalidToken):
        return "unauthorized"
    text = str(exc).lower()
    if TelegramError and isinstance(exc, TelegramError) and (
        "unauthorized" in text or "401" in text
    ):
        return "unauthorized"
    if Conflict and isinstance(exc, Conflict):
        return "conflict"
    if RetryAfter and isinstance(exc, RetryAfter):
        return "retry_after"
    if NetworkError and isinstance(exc, NetworkError):
        return "network"
    if isinstance(exc, (OSError, asyncio.TimeoutError, ConnectionError)):
        return "network"
    if getattr(exc, "kind", None) in {"unauthorized", "conflict", "network"}:
        return str(exc.kind)  # برای سرور/ربات قلابی تست‌ها
    return "error"


class PollStatus:
    """poll_status.json: auth، زمان آخرین poll موفق و آخرین update_id — بدون توکن یا دادهٔ کاربر."""

    def __init__(self, data_dir: str) -> None:
        self.path = os.path.join(data_dir, POLL_STATUS_NAME)
        prev = read_json(self.path) or {}
        self.state: dict[str, Any] = {
            "auth": prev.get("auth") if prev.get("auth") in (AUTH_OK, AUTH_UNAUTHORIZED) else AUTH_UNKNOWN,
            "last_poll_ok_ts": prev.get("last_poll_ok_ts"),
            "last_update_id": prev.get("last_update_id"),
            "last_error_kind": None,
            "consecutive_failures": 0,
            "pid": os.getpid(),
        }
        self._last_write = 0.0

    def write(self, *, force: bool = False) -> None:
        now = time.time()
        if not force and now - self._last_write < 5.0:
            return
        self._last_write = now
        self.state["updated_ts"] = now
        try:
            atomic_write_json(self.path, self.state)
        except OSError:
            logger.debug("poll status write failed", exc_info=True)

    def ok(self, last_update_id: Optional[int]) -> None:
        changed = self.state.get("auth") != AUTH_OK or self.state.get("consecutive_failures")
        self.state.update(
            auth=AUTH_OK,
            last_poll_ok_ts=time.time(),
            last_error_kind=None,
            consecutive_failures=0,
        )
        if last_update_id is not None:
            self.state["last_update_id"] = int(last_update_id)
        self.write(force=bool(changed))

    def failed(self, kind: str) -> None:
        self.state["last_error_kind"] = kind
        self.state["consecutive_failures"] = int(self.state.get("consecutive_failures") or 0) + 1
        if kind == "unauthorized":
            self.state["auth"] = AUTH_UNAUTHORIZED
        self.write(force=True)


class DurablePoller:
    def __init__(
        self,
        *,
        bot: Any,
        process_update: Callable[[Any], Awaitable[Any]],
        store: StateStore,
        status: PollStatus,
        stop_event: asyncio.Event,
        decode: Callable[[dict], Any],
        encode: Callable[[Any], dict],
        long_poll_timeout: int = 30,
        allowed_updates: Optional[list[str]] = None,
        max_attempts: int = 3,
        update_timeout: Optional[float] = None,
        backoff: Optional[Backoff] = None,
        unauthorized_cap: float = 300.0,
        on_activity: Optional[Callable[[], None]] = None,
        on_state: Optional[Callable[[str, str], None]] = None,
    ) -> None:
        self.bot = bot
        self.process_update = process_update
        self.store = store
        self.status = status
        self.stop_event = stop_event
        self.decode = decode
        self.encode = encode
        self.long_poll_timeout = int(long_poll_timeout)
        self.allowed_updates = allowed_updates
        self.max_attempts = max(1, int(max_attempts))
        self.update_timeout = (
            _env_float("PROBOT_UPDATE_TIMEOUT_SEC", 120.0, 5.0, 3600.0)
            if update_timeout is None
            else float(update_timeout)
        )
        self.backoff = backoff or Backoff(base=1.0, cap=60.0)
        self.unauthorized_cap = float(unauthorized_cap)
        self._on_activity = on_activity or (lambda: None)
        self._on_state = on_state or (lambda state, detail: None)
        self.last_activity = time.time()
        self.processed = 0

    # ----------------------------------------------------------- helpers
    def _touch(self) -> None:
        self.last_activity = time.time()
        try:
            self._on_activity()
        except Exception:
            pass

    @property
    def stopping(self) -> bool:
        return self.stop_event.is_set()

    async def _sleep(self, seconds: float) -> None:
        """خواب قابل قطع با stop_event؛ در تکه‌های ≤۱۵ ثانیه فعالیت را ثبت می‌کند."""
        deadline = time.monotonic() + max(0.0, seconds)
        while not self.stopping:
            left = deadline - time.monotonic()
            if left <= 0:
                return
            try:
                await asyncio.wait_for(self.stop_event.wait(), timeout=min(15.0, left))
            except asyncio.TimeoutError:
                self._touch()

    async def _fetch(self) -> Optional[list]:
        """getUpdates که با stop_event لغو می‌شود. None یعنی توقف درخواست شد."""
        offset = self.store.get_offset()
        fetch = asyncio.ensure_future(
            self.bot.get_updates(
                offset=offset,
                timeout=self.long_poll_timeout,
                allowed_updates=self.allowed_updates,
            )
        )
        stopper = asyncio.ensure_future(self.stop_event.wait())
        try:
            done, _ = await asyncio.wait({fetch, stopper}, return_when=asyncio.FIRST_COMPLETED)
        except BaseException:
            fetch.cancel()
            stopper.cancel()
            raise
        if fetch in done:
            stopper.cancel()
            return list(fetch.result() or [])
        fetch.cancel()
        try:
            await fetch
        except BaseException:
            pass
        return None

    async def _run_one(self, update_id: int, update: Any) -> None:
        if self.store.is_processed(update_id):
            self.store.complete(update_id, outcome="duplicate")
            return
        attempts = self.store.begin(update_id)
        if attempts > self.max_attempts:
            logger.error("update %s skipped after %s attempts (poison)", update_id, attempts - 1)
            self.store.complete(update_id, outcome="poison")
            return
        self._touch()
        outcome = "ok"
        try:
            await asyncio.wait_for(self.process_update(update), timeout=self.update_timeout)
        except asyncio.TimeoutError:
            outcome = "timeout"
            logger.error("update %s handler timed out after %.0fs", update_id, self.update_timeout)
        except asyncio.CancelledError:
            # پروسه دارد بسته می‌شود؛ ثبت نکن تا بعد از ری‌استارت دوباره پردازش شود
            raise
        except Exception as exc:  # handler خطا داد؛ پیام را گیر نینداز
            outcome = "error"
            logger.error("update %s handler failed: %s", update_id, type(exc).__name__)
        self.store.complete(update_id, outcome=outcome)
        self.processed += 1
        self._touch()

    async def drain_journal(self) -> int:
        """آپدیت‌های ژورنال‌شده‌ای که قبل از توقف تمام نشده بودند."""
        count = 0
        for uid, payload in self.store.pending():
            if self.stopping:
                break
            try:
                update = self.decode(json.loads(payload))
            except Exception:
                logger.error("journaled update %s could not be decoded; skipped", uid)
                self.store.complete(uid, outcome="undecodable")
                continue
            await self._run_one(uid, update)
            count += 1
        return count

    async def run(self) -> None:
        await self.drain_journal()
        while not self.stopping:
            self._touch()
            try:
                updates = await self._fetch()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                kind = classify_error(exc)
                self.status.failed(kind)
                self._on_state(
                    "unauthorized" if kind == "unauthorized" else ("conflict" if kind == "conflict" else "retrying"),
                    type(exc).__name__,
                )
                if kind == "retry_after":
                    delay = float(getattr(exc, "retry_after", 5) or 5)
                elif kind == "unauthorized":
                    delay = self.backoff.next_delay(cap=self.unauthorized_cap)
                else:
                    delay = self.backoff.next_delay()
                logger.warning("getUpdates failed (%s); retry in %.1fs", kind, delay)
                await self._sleep(delay)
                continue
            if updates is None:
                break
            self.backoff.reset()
            if updates:
                encoded = []
                for upd in updates:
                    try:
                        encoded.append((int(upd.update_id), json.dumps(self.encode(upd), ensure_ascii=False)))
                    except Exception:
                        encoded.append((int(upd.update_id), "{}"))
                fresh = set(self.store.journal(encoded))
                for upd in sorted(updates, key=lambda u: int(u.update_id)):
                    uid = int(upd.update_id)
                    if self.stopping:
                        break  # در ژورنال می‌ماند و بعد از ری‌استارت پردازش می‌شود
                    if uid not in fresh:
                        # قبلاً پردازش شده (تکراری سرور)؛ فقط offset را جلو ببر
                        self.store.complete(uid, outcome="duplicate")
                        continue
                    await self._run_one(uid, upd)
            self.status.ok(self.store.last_update_id())
            self._on_state("connected", "")
