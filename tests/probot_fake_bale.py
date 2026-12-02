# -*- coding: utf-8 -*-
"""سرور بلهٔ قلابی محلی (Bot API سازگار) برای شبیه‌سازی ری‌استارت ربات.

فقط getMe، getUpdates (با معنای offset تلگرام/بله)، sendMessage و چند متد بی‌خطر.
mode="offset": آپدیت تا وقتی getUpdates با offset بزرگ‌تر نیاید روی سرور می‌ماند.
mode="delete_on_delivery": آپدیت به‌محض تحویل حذف می‌شود (بدترین حالت؛ ژورنال باید نجاتش دهد).
"""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs


class FakeBale:
    def __init__(self, *, token: str, mode: str = "offset", send_delay: float = 0.0, poll_wait: float = 0.5):
        self.token = token
        self.mode = mode
        self.send_delay = float(send_delay)
        self.poll_wait = float(poll_wait)
        self.lock = threading.Condition()
        self.queue: list[dict] = []
        self.next_id = 1000
        self.sent: list[dict] = []
        self.get_updates_offsets: list = []
        self.unauthorized = False
        self.fail_next = 0
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}/bot"

    def start(self) -> "FakeBale":
        self.thread.start()
        return self

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def push_text(self, chat_id: int, text: str = "/start") -> int:
        with self.lock:
            uid = self.next_id
            self.next_id += 1
            self.queue.append({
                "update_id": uid,
                "message": {
                    "message_id": uid,
                    "date": int(time.time()),
                    "chat": {"id": chat_id, "type": "private", "first_name": "t"},
                    "from": {"id": chat_id, "is_bot": False, "first_name": "t"},
                    "text": text,
                    "entities": [{"type": "bot_command", "offset": 0, "length": len(text)}] if text.startswith("/") else [],
                },
            })
            self.lock.notify_all()
            return uid

    def sent_to(self, chat_id: int) -> int:
        with self.lock:
            return sum(1 for m in self.sent if int(m.get("chat_id", 0)) == int(chat_id))

    # ------------------------------------------------------------------
    def _api(self, method: str, params: dict):
        if self.unauthorized:
            return 401, {"ok": False, "error_code": 401, "description": "Unauthorized"}
        if method == "getMe":
            return 200, {"ok": True, "result": {"id": 1, "is_bot": True, "first_name": "fake", "username": "fake_bot",
                                                 "can_join_groups": False, "can_read_all_group_messages": False,
                                                 "supports_inline_queries": False}}
        if method == "getUpdates":
            if self.fail_next > 0:
                self.fail_next -= 1
                return 502, {"ok": False, "error_code": 502, "description": "Bad Gateway"}
            offset = params.get("offset")
            timeout = min(float(params.get("timeout") or 0), self.poll_wait)
            with self.lock:
                self.get_updates_offsets.append(offset)
                if offset is not None:
                    self.queue = [u for u in self.queue if u["update_id"] >= int(offset)]
                if not self.queue and timeout > 0:
                    self.lock.wait(timeout)
                batch = list(self.queue[:100])
                if self.mode == "delete_on_delivery":
                    ids = {u["update_id"] for u in batch}
                    self.queue = [u for u in self.queue if u["update_id"] not in ids]
            return 200, {"ok": True, "result": batch}
        if method == "sendMessage":
            if self.send_delay:
                time.sleep(self.send_delay)
            with self.lock:
                self.sent.append({"chat_id": params.get("chat_id"), "text": params.get("text")})
                mid = len(self.sent)
            return 200, {"ok": True, "result": {"message_id": mid, "date": int(time.time()),
                                                 "chat": {"id": int(params.get("chat_id") or 0), "type": "private"},
                                                 "text": params.get("text") or ""}}
        if method in ("deleteWebhook", "setMyCommands", "answerCallbackQuery"):
            return 200, {"ok": True, "result": True}
        return 200, {"ok": True, "result": True}

    def _handler(self):
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                prefix = f"/bot{fake.token}/"
                if not self.path.startswith(prefix):
                    self._send(404, {"ok": False, "error_code": 404, "description": "Not Found"})
                    return
                method = self.path[len(prefix):].split("?")[0]
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b""
                ctype = (self.headers.get("Content-Type") or "").lower()
                params: dict = {}
                if "json" in ctype and raw:
                    params = json.loads(raw.decode())
                elif raw:
                    for k, v in parse_qs(raw.decode()).items():
                        val = v[-1]
                        try:
                            params[k] = json.loads(val)
                        except ValueError:
                            params[k] = val
                code, body = fake._api(method, params)
                self._send(code, body)

            do_GET = do_POST

            def _send(self, code, body):
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                try:
                    self.wfile.write(data)
                except OSError:
                    pass

        return H
