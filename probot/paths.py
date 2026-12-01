"""مسیرها و تنظیمات 1probot داخل وینور.

داده‌های زمان اجرا (bot.db، tokens.json، لاگ‌ها، قفل‌ها، و رونوشت قابل‌نوشتن configs.json)
در «پوشهٔ داده» نگه داشته می‌شوند و در گیت نیستند:

    PROBOT_DATA_DIR            اگر تنظیم شده باشد
    $INSTANCE_PATH/probot      در غیر این صورت (همان instance وینور که deploy دست نمی‌زند)
    <repo>/instance/probot     اگر INSTANCE_PATH هم نباشد

ترتیب بارگذاری توکن: متغیر محیطی (PROBOT_BALE_TOKEN یا PROBOT_TOKEN یا BALE_BOT_TOKEN)، سپس فایل بدون‌نسخهٔ instance/probot/bale_token (با git pull روی cPanel پاک نمی‌شود و هم maybe_autostart و هم scripts/probot_cron.sh با INSTANCE_PATH آن را می‌بینند)، سپس instance/probot/configs.json، و در آخر فایل بسته‌شدهٔ probot/configs.json به‌عنوان پشتیبان موقت.
نوشتن همیشه روی فایل پوشهٔ داده است تا deploy فایل بسته‌شده را بازنویسی نکند و تنظیمات
زمان اجرا از بین نرود. env بر هر دو فایل اولویت دارد.
"""
from __future__ import annotations

import json
import os

PACKAGE_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(PACKAGE_DIR)

# کلید configs.json  ←  نام متغیر محیطی
# Accepted names for the Bale bot token (first non-empty wins).
TOKEN_ENV_NAMES = ("PROBOT_BALE_TOKEN", "PROBOT_TOKEN", "BALE_BOT_TOKEN")
TOKEN_FILE_NAME = "bale_token"  # instance/probot/bale_token — untracked, survives git pull

ENV_OVERRIDES = {
    "token": "PROBOT_BALE_TOKEN",
    "admin": "PROBOT_ADMIN_ID",
    "web_password": "PROBOT_WEB_PASSWORD",
    "divar_relay_url": "PROBOT_DIVAR_RELAY_URL",
    "divar_relay_secret": "PROBOT_DIVAR_RELAY_SECRET",
    "database": "PROBOT_DATABASE",
}

DEFAULT_CONFIG = {
    "database": "bot.db",
    "times": [8, 22],
    "stop_hour": 22,
    "stop_minute": 0,
    "start_hour": 8,
    "start_minute": 0,
    "active_weekdays": [0, 1, 2, 3, 4, 5, 6],
    "repeat_days": 365,
}


def data_dir(create: bool = True) -> str:
    raw = (os.environ.get("PROBOT_DATA_DIR") or "").strip()
    if raw:
        path = os.path.abspath(os.path.expanduser(raw))
    else:
        inst = (os.environ.get("INSTANCE_PATH") or "").strip()
        base = os.path.abspath(inst) if inst else os.path.join(REPO_ROOT, "instance")
        path = os.path.join(base, "probot")
    if create:
        try:
            os.makedirs(path, exist_ok=True)
        except OSError:
            pass
    return path


def data_path(name: str) -> str:
    if os.path.isabs(name):
        return name
    return os.path.join(data_dir(), name)


def config_file() -> str:
    """مسیر قابل‌نوشتن configs.json در پوشهٔ داده (نه فایل پیش‌فرض بسته‌شده)."""
    return data_path("configs.json")


def packaged_config_file() -> str:
    """پیش‌فرض داخل بسته که در گیت است؛ فقط خواندنی، fallback وقتی فایل پوشهٔ داده نباشد."""
    return os.path.join(PACKAGE_DIR, "configs.json")


def _read_json_dict(path: str) -> dict | None:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def load_file_config() -> dict:
    """محتوای خام configs.json (بدون env). فایل پوشهٔ داده بر پیش‌فرض بسته اولویت دارد.

    برای بازنویسی، همیشه روی config_file() در پوشهٔ داده بنویسید — نه روی فایل بسته.
    """
    data_cfg = _read_json_dict(config_file())
    if data_cfg is not None:
        return data_cfg
    packed = _read_json_dict(packaged_config_file())
    return packed if packed is not None else {}


def seed_data_config() -> str:
    """اگر فایل پوشهٔ داده نباشد، پیش‌فرض بسته (یا {}) را آنجا کپی می‌کند.

    deploy درخت بسته را عوض می‌کند؛ بعد از اولین نوشتن، فایل پوشهٔ داده برنده است.
    """
    dest = config_file()
    if os.path.isfile(dest):
        return dest
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    data = _read_json_dict(packaged_config_file()) or {}
    tmp = dest + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, dest)
    return dest


def token_file() -> str:
    """مسیر فایل محرمانهٔ یک‌خطی توکن (gitignored، ماندگار بعد از deploy)."""
    return data_path(TOKEN_FILE_NAME)


def _token_is_usable(value) -> bool:
    tok = str(value or "").strip()
    if not tok:
        return False
    upper = tok.upper()
    if upper.startswith("YOUR_") or upper in {"CHANGE_ME", "PLACEHOLDER", "TODO"}:
        return False
    return True


def read_token_file() -> str:
    """خواندن توکن از instance/probot/bale_token بدون لو دادن مقدار."""
    path = token_file()
    try:
        raw = open(path, "r", encoding="utf-8").read()
    except OSError:
        return ""
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line and line.split("=", 1)[0].strip().lower() in {"token", "bale_token", "probot_bale_token"}:
            line = line.split("=", 1)[1].strip().strip(chr(34)+chr(39))
        return line if _token_is_usable(line) else ""
    return ""


def _token_from_env() -> str:
    for name in TOKEN_ENV_NAMES:
        val = (os.environ.get(name) or "").strip()
        if _token_is_usable(val):
            return val
    return ""


def token_source(cfg: dict | None = None) -> str:
    """منبع توکن را بدون برگرداندن خود توکن گزارش می‌کند: env|file|data_config|packaged|missing."""
    if _token_from_env():
        return "env"
    if _token_is_usable(read_token_file()):
        return "file"
    data_cfg = _read_json_dict(config_file()) or {}
    if _token_is_usable(data_cfg.get("token") or data_cfg.get("bale_token")):
        return "data_config"
    packed = _read_json_dict(packaged_config_file()) or {}
    if _token_is_usable(packed.get("token") or packed.get("bale_token")):
        return "packaged"
    return "missing"


def load_config() -> dict:
    """پیش‌فرض‌ها + configs.json + فایل توکن + env (env برنده است)."""
    cfg = dict(DEFAULT_CONFIG)
    cfg.update(load_file_config())
    for key, env_name in ENV_OVERRIDES.items():
        if key == "token":
            continue  # handled below with aliases + secret file
        val = (os.environ.get(env_name) or "").strip()
        if val:
            cfg[key] = val
    file_tok = read_token_file()
    if _token_is_usable(file_tok):
        cfg["token"] = file_tok
    env_tok = _token_from_env()
    if env_tok:
        cfg["token"] = env_tok
    if not _token_is_usable(cfg.get("token")) and _token_is_usable(cfg.get("bale_token")):
        cfg["token"] = cfg["bale_token"]
    if not _token_is_usable(cfg.get("token")):
        cfg["token"] = ""
    return cfg


def _admin_ok(value) -> bool:
    try:
        return int(str(value).strip()) > 0
    except (TypeError, ValueError):
        return False


def is_configured(cfg: dict | None = None) -> bool:
    """ربات فقط وقتی فعال است که توکن بله و شناسهٔ ادمین معتبر داشته باشیم."""
    if (os.environ.get("PROBOT_ENABLED") or "").strip() == "0":
        return False
    cfg = load_config() if cfg is None else cfg
    tok = str(cfg.get("token") or "").strip()
    if not tok or tok.upper().startswith("YOUR_"):
        return False
    return _admin_ok(cfg.get("admin"))
