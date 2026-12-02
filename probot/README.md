# 1probot داخل وینور

ربات نردبان دیوار روی **بله** (python-telegram-bot 20.7 روی `tapi.bale.ai`) که حالا بخشی از بک‌اند وینور است.

## ساختار

| فایل | کار |
|---|---|
| `bot.py` | ربات بله، polling، زمان‌بندی نردبان (APScheduler) |
| `worker.py` | اجرای فرمان‌های صف‌شدهٔ پنل وب (جدول `web_commands`) |
| `web_app.py` | پنل وب به‌صورت Blueprint زیر `https://vinor.ir/probot/` |
| `dapi.py` | API دیوار و رلهٔ پرداخت |
| `curds.py` | دیتابیس SQLite (`bot.db`) |
| `tokens_manager.py` | `tokens.json` |
| `loadConfig.py`، `paths.py` | تنظیمات: پیش‌فرض‌ها ← `configs.json` ← فایل توکن ← env |
| `runner.py`، `run.py` | اجرای تک‌نمونه: `python -m probot.run`، stop/restart امن، هوک دیپلوی، خلاصهٔ سلامت |
| `polling.py` | حلقهٔ long-polling ماندگار (به‌جای Updater خود PTB)، backoff نمایی با jitter |
| `state_store.py` | `probot_state.db` (sqlite WAL): offset، ژورنال آپدیت‌ها، update_idهای پردازش‌شده، زمان نردبان |
| `cron.py` | نصب idempotent خط کران نگهبان |
| `configs.json.example` | نمونهٔ تنظیمات، بدون مقدار واقعی |
| `configs.json` | پیش‌فرض داخل بسته؛ آخرین پشتیبان وقتی env / فایل توکن / فایل پوشهٔ داده نباشند |

توکن را ترجیحاً در متغیر محیطی (`PROBOT_BALE_TOKEN` یا `PROBOT_TOKEN` یا `BALE_BOT_TOKEN`) یا در فایل بدون‌نسخهٔ `$INSTANCE_PATH/probot/bale_token` بگذارید. این فایل با git pull روی cPanel پاک نمی‌شود و هم `maybe_autostart` و هم `scripts/probot_cron.sh` آن را می‌بینند. اگر هیچ‌کدام نباشد، `instance/probot/configs.json` و در آخر فایل بسته‌شدهٔ `probot/configs.json` به‌عنوان پشتیبان موقت خوانده می‌شوند. `bot.db`، `tokens.json`، لاگ‌ها و نشست‌های دیوار فقط در پوشهٔ داده می‌مانند.

## پوشهٔ داده (خارج از گیت)

رونوشت قابل‌نوشتن `configs.json`، به‌علاوهٔ `bot.db`، `tokens.json`، `web_message_logs.json`، `bale_status.json`، `logs/` و فایل‌های قفل اینجا هستند:

- اگر `PROBOT_DATA_DIR` تنظیم شده باشد، همان مسیر؛
- وگرنه `$INSTANCE_PATH/probot`. روی سرور این می‌شود `/home/vinorir/public_html/vinor/instance/probot`.

deploy به پوشهٔ `instance` دست نمی‌زند و این پوشه gitignore شده است.

## تنظیمات

env بر `configs.json` اولویت دارد:

| env | کلید در configs.json |
|---|---|
| `PROBOT_BALE_TOKEN` / `PROBOT_TOKEN` / `BALE_BOT_TOKEN` | `token` |
| `PROBOT_ADMIN_ID` | `admin` |
| `PROBOT_WEB_PASSWORD` | `web_password` |
| `PROBOT_DIVAR_RELAY_URL` / `PROBOT_DIVAR_RELAY_SECRET` | `divar_relay_url` / `divar_relay_secret` |
| `PROBOT_DATA_DIR` | — |
| `PROBOT_ENABLED=0` | خاموش کردن کامل ربات |
| `PROBOT_AUTOSTART=0` | خاموش کردن روشن‌شدن خودکار از وب |
| `PROBOT_PYTHON` | مسیر پایتون venv (پیش‌فرض `VINOR_VENV_PYTHON` یا خود venv؛ هرگز `lswsgi`) |
| `PROBOT_STOP_TIMEOUT_SEC` | مهلت خاموشی تمیز بعد از SIGTERM، پیش‌فرض ۵ ثانیه (حداکثر ۳۰)، بعد SIGKILL |
| `PROBOT_CRON_AUTOINSTALL=0` | deploy خط کران را نصب نکند |
| `PROBOT_DEPLOY_RESTART=0` | deploy اصلاً به ربات دست نزند |
| `PROBOT_DEPLOY_HOOK_TIMEOUT` | سقف کل هوک پس‌زمینهٔ دیپلوی (پیش‌فرض ۳۰۰ ثانیه) |
| `PROBOT_UPDATE_TIMEOUT_SEC` | سقف پردازش یک پیام (پیش‌فرض ۱۲۰ ثانیه) |
| `PROBOT_BALE_API_BASE_URL` | فقط برای تست با سرور بلهٔ قلابی محلی؛ روی هاست تنظیم نکنید |

ساعت‌ها و روزهای فعال را خود ربات و پنل در `configs.json` همان پوشهٔ داده ذخیره می‌کنند.

ترتیب بارگذاری توکن: env، سپس `instance/probot/bale_token`، سپس `instance/probot/configs.json`، سپس فایل بسته‌شدهٔ `probot/configs.json` (پشتیبان موقت). نوشتن ساعت‌ها و روزها همیشه روی فایل پوشهٔ داده است تا deploy درخت بسته را عوض کند ولی تنظیمات زمان اجرا از بین نرود.

اگر توکن و ادمین موجود نباشند (یا `PROBOT_ENABLED=0` باشد)، ربات خاموش است و `/probot` صفحهٔ «فعال نشده» (کد 503) نشان می‌دهد؛ وینور خودش اثری نمی‌بیند.

## گذاشتن توکن در cPanel (پیشنهادی، قبل از حذف توکن از گیت)

این به‌روزرسانی خودِ توکن را از فایل گیت برنمی‌دارد؛ ربات بدون فایل/env هم با پشتیبان بسته‌شده بالا می‌ماند. با این حال بهتر است توکن **جدید** را از همین حالا در سرور بگذارید تا حذف بعدی از گیت ربات را خاموش نکند. مقدار توکن را در هیچ چتی نگذارید.

1. در بله یک توکن **جدید** بسازید؛ توکن قدیم را هنوز باطل نکنید.
2. توکن جدید را فقط در یکی از این دو جا بگذارید:
   - **پیشنهادی (cron و autostart هر دو می‌بینند):** File Manager → `public_html/vinor/instance/probot/bale_token` — یک خط، فقط خود توکن.
   - یا Setup Python App → Environment Variables → `PROBOT_BALE_TOKEN`. متغیرهای این بخش ممکن است به cron نرسند؛ اگر cron هم باید ربات را زنده نگه دارد، همان فایل را بسازید.
3. از Terminal پروژه بررسی کنید (مقدار توکن چاپ نمی‌شود):

```bash
cd /home/vinorir/public_html/vinor
INSTANCE_PATH=/home/vinorir/public_html/vinor/instance \
  /home/vinorir/virtualenv/vinor/3.11/bin/python -m probot.run status
```

در خروجی باید `"configured": true` و `"token_source": "file"` (یا `"env"`) باشد. اگر هنوز فایل/env نگذاشته‌اید، `"token_source": "packaged"` یا `"data_config"` یعنی پشتیبان فعلی است.
4. یک‌بار ربات را از نو بیاورید: `scripts/probot_cron.sh restart`
5. بعد از اینکه پیام در بله رسید، توکن قدیم را در پنل بله باطل کنید. حذف توکن از فایل گیت در یک به‌روزرسانی جدا می‌آید و باید بعد از همین نصب انجام شود.

## اجرا

```bash
python -m probot.run              # اجرا در پیش‌زمینه
python -m probot.run ensure       # اگر بالا نیست یا heartbeat کهنه است، در پس‌زمینه بالا بیاور
python -m probot.run restart      # ری‌استارت امن (SIGTERM، حداکثر ۵ ثانیه، بعد SIGKILL، بعد ensure)
python -m probot.run stop
python -m probot.run status       # JSON (توکن چاپ نمی‌شود)
python -m probot.run cron-install # نصب idempotent خط کران نگهبان
python -m probot.run deploy-hook  # فقط deploy.sh در پس‌زمینه صدا می‌زند
```

- قفل `flock` روی `instance/probot/.run.flock` نمی‌گذارد بیش از یک polling اجرا شود (بله برای polling دوم Conflict می‌دهد). pid صاحب قفل داخل همان فایل و در `.run.pid` نوشته می‌شود.
- pid یا قفل کهنه (پروسهٔ مرده) خودکار پاک می‌شود. پروسه‌ای که قفل را دارد ولی بیش از ۳ دقیقه heartbeat ننوشته، کشته و دوباره اجرا می‌شود.
- restartهای هم‌زمان (چند دیپلوی پشت سر هم، کران، وب) با قفل کوتاه `.control.flock` سریالی می‌شوند و همیشه فقط یک نمونه می‌ماند.
- worker را خود ربات اجرا می‌کند. اگر ربات بمیرد، worker هم خارج می‌شود.
- polling هیچ‌وقت داخل ورکرهای Passenger اجرا نمی‌شود.

## ادامه دادن دقیقاً از همان‌جا بعد از ری‌استارت

همهٔ این‌ها در `instance/probot/probot_state.db` (sqlite با WAL و `synchronous=FULL`) هستند:

- **offset بله:** هر آپدیت قبل از پردازش در جدول `inbox` ژورنال می‌شود. offset فقط وقتی جلو می‌رود که پردازش همان آپدیت تمام شده باشد؛ ثبت «تمام‌شده» و جلو بردن offset در یک تراکنش است. بعد از ری‌استارت اول ژورنال خالی می‌شود و بعد polling از offset ذخیره‌شده ادامه پیدا می‌کند. اگر بله آپدیت را با تحویل حذف کند هم چیزی گم نمی‌شود.
- **بدون پردازش دوباره:** آخرین ۲۰۰۰ update_id تمام‌شده نگه داشته می‌شود و تکراری‌ها رد می‌شوند.
- **پیام سمی:** آپدیتی که سه بار پشت سر هم پروسه را کشته، کنار گذاشته می‌شود تا ربات در حلقه گیر نکند.
- **مرحلهٔ گفتگوی هر کاربر** از قبل در `bot.db` (جدول `adminp`: `slogin`، `slimit`، `scode`) با WAL ذخیره می‌شود و بعد از ری‌استارت سر جایش است.
- **نردبان:** زمان شروع هر اجرا ثبت می‌شود. نردبانی که قبل از توقف فعال بوده بی‌صدا دوباره زمان‌بندی می‌شود: اجرای بعدی در «آخرین اجرا + فاصله» است. اگر چند اجرا جا مانده باشد، فقط یک اجرای جبرانی انجام می‌شود. اگر ساعت توقف در زمان خاموشی گذشته باشد، همان توقف خودکار الان انجام می‌شود.
- **شروع خودکار روزانه:** اگر ربات در ساعت شروع خاموش بود، بعد از بالا آمدن فقط یک بار جبران می‌شود (روزهای اجراشده در جدول `auto_start_log` ثبت‌اند).

استثنای صادقانه: اگر پروسه دقیقاً وسط اجرای handler یک پیام با SIGKILL کشته شود (فقط وقتی handler بیش از مهلت ۵ ثانیه طول بکشد)، همان یک پیام بعد از بالا آمدن دوباره پردازش می‌شود. با SIGTERM عادی هیچ پیامی تکراری نمی‌شود.

## خاموشی تمیز

`stop` و `restart` به گروه پروسهٔ ربات SIGTERM می‌فرستند. ربات کار جاری را تمام می‌کند، پیام تازه شروع نمی‌کند، long-poll را فوراً قطع می‌کند و خارج می‌شود. offset بعد از هر پیام ذخیره شده است. اگر تا `PROBOT_STOP_TIMEOUT_SEC` (پیش‌فرض ۵ ثانیه) بیرون نیامد، SIGKILL می‌گیرد.

## خطای شبکه و توکن

خطای شبکه، Conflict یا خطای API بله با backoff نمایی و jitter (۱ ثانیه تا ۶۰ ثانیه) دوباره تلاش می‌شود و پروسه کرش نمی‌کند. 401 (توکن نامعتبر) با سقف ۵ دقیقه دوباره تلاش می‌شود و در `status` و `healthz` به‌صورت `bale_auth: "unauthorized"` دیده می‌شود. `instance/probot/poll_status.json` زمان آخرین poll موفق و آخرین update_id را دارد.

## روشن ماندن خودکار و دیپلوی

**دیپلوی هیچ‌وقت منتظر ربات نمی‌ماند.** `scripts/deploy.sh` بعد از سالم شدن سایت فقط `python -m probot.run deploy-hook` را detached (با `setsid`، `timeout`، بدون stdin/stdout، و بدون fd قفل دیپلوی) اجرا می‌کند و بلافاصله ادامه می‌دهد؛ این مرحله چند میلی‌ثانیه طول می‌کشد و هرگز exit code دیپلوی را خراب نمی‌کند. هوک پس‌زمینه:

1. خط کران نگهبان را idempotent نصب می‌کند (خطوط دیگر crontab دست نمی‌خورند؛ نشانگر `# vinor-probot-ensure`). اگر `crontab` نباشد فقط لاگ می‌کند. خاموش کردن: `PROBOT_CRON_AUTOINSTALL=0`.

   ```
   */5 * * * * /bin/bash /home/vinorir/public_html/vinor/scripts/probot_cron.sh ensure >/dev/null 2>&1 # vinor-probot-ensure
   ```

2. ری‌استارت امن می‌کند. اگر دیپلوی جدیدتری در صف باشد، هوک قدیمی کنار می‌کشد.
3. با status و heartbeat چند بار با فاصلهٔ رو به افزایش چک می‌کند که ربات واقعاً بالا آمده؛ اگر نیامده دوباره ensure می‌کند.
4. نتیجه را با رویدادهای `probot_cron`، `probot_restart`، `probot_verify_ok`، `probot_verify_wait` و `probot_verify_failed` در `instance/logs/deploy.log` می‌نویسد.

اگر ربات خراب یا آویزان باشد یا توکن نداشته باشد، بازیابی با کران نگهبان (هر ۵ دقیقه، `ensure --from-cron` که `.cron.stamp` هم می‌زند) و `maybe_autostart` وب (حداکثر هر ۶۰ ثانیه، بدون منتظر نگه داشتن درخواست وب؛ restart را جدا اجرا می‌کند و خطاهایش را لاگ می‌کند) است.

cron متغیرهای env اپ پایتون cPanel را ندارد؛ برای cron توکن را در `instance/probot/bale_token` بگذارید.

## سلامت از بیرون: `/probot/healthz`

`GET https://vinor.ir/probot/healthz` بدون ورود. فقط این فیلدها را برمی‌گرداند:

```json
{"running": true, "healthy": true, "heartbeat_age_sec": 4.2, "token_source": "file",
 "bale_auth": "ok", "last_poll_age_sec": 3.1, "cron_installed": true}
```

`token_source` فقط نام منبع است (`env`، `file`، `data_config`، `packaged`، `missing`). `bale_auth` یکی از `ok`، `unauthorized` یا `unknown` است. توکن، pid، مسیر، شماره یا دادهٔ کاربر در خروجی نیست. نرخ: ۳۰ درخواست در دقیقه برای هر IP (و ۲۴۰ در کل)، با کش ۵ ثانیه‌ای.

وضعیت کامل‌تر محلی با `python -m probot.run status`: `last_update_id`، `pending_updates`، `last_poll_ok_age_sec`، `bale_auth`، `cron_installed`، `heartbeat_age_sec`. لاگ چرخشی در `instance/probot/logs/probot.log` است (توکن ستاره می‌شود).

### systemd (اختیاری، اگر سرور VPS باشد نه فقط cPanel)

واحد نمونه در `scripts/probot.service` است. روی این هاست (cPanel + LiteSpeed) از همان cron بالا استفاده کنید، نه systemd، مگر دسترسی root و واحدهای کاربر داشته باشید.

## راه‌اندازی روی سرور (یک بار)

1. پیش‌فرض بسته‌شده کافی است تا ربات بالا بیاید. در صورت نیاز همچنان می‌توانید:
   - cPanel → Setup Python App → اپ vinor → Environment variables: `PROBOT_BALE_TOKEN` و `PROBOT_ADMIN_ID` را بگذارید و Restart بزنید (env برنده است)، یا
   - `configs.json` را در `/home/vinorir/public_html/vinor/instance/probot/` بگذارید (این فایل بر پیش‌فرض بسته اولویت دارد).
2. **انتقال داده از هاست قبلی (اختیاری):** `bot.db` و `tokens.json` را در همان پوشه کپی کنید. این کار باید وقتی انجام شود که ربات قبلی متوقف شده است.
3. **ربات قبلی را خاموش کنید.** دو نمونه با یک توکن Conflict می‌دهند.
4. یک بار `https://vinor.ir/probot/` را باز کنید. ربات ظرف یک دقیقه بالا می‌آید. وضعیت «ربات بله» در پنل دیده می‌شود.
5. خط کران را اولین دیپلوی خودش نصب می‌کند. بعد از آن `https://vinor.ir/probot/healthz` باید `"cron_installed": true` نشان دهد.

## پنل وب

- آدرس: `https://vinor.ir/probot/`
- ورود با شمارهٔ دیوار ثبت‌شده در ربات و رمز پنلی که ربات می‌فرستد.
- کلیدهای session با پیشوند `probot_` جدا هستند و ورود و خروج پنل روی ورود وینور اثری ندارد.
- فرم‌ها توکن CSRF وینور دارند.
- فقط `/probot/divar-relay` که ماشین‌به‌ماشین است و با `X-Relay-Secret` محافظت می‌شود، از CSRF معاف است.
