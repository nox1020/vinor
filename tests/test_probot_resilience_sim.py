# -*- coding: utf-8 -*-
"""شبیه‌سازی واقعی: پروسهٔ واقعی ربات در برابر سرور بلهٔ قلابی محلی، کشتن وسط کار،
ری‌استارت‌های پشت سر هم، و مرحلهٔ پروبات deploy.sh با ربات آویزان/خراب/بدون توکن."""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time

import pytest

pytest.importorskip("telegram")
fcntl = pytest.importorskip("fcntl")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from probot_fake_bale import FakeBale  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable
TOKEN = "111:fake-sim-token"


def _env(data, fake=None, **extra):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PROBOT_", "BALE_"))}
    env.update(
        PROBOT_DATA_DIR=str(data),
        PROBOT_BALE_TOKEN=TOKEN,
        PROBOT_ADMIN_ID="777",
        PROBOT_AUTOSTART="0",
        PROBOT_PYTHON=PY,
        PYTHONPATH=REPO,
        PROBOT_STOP_TIMEOUT_SEC="5",
    )
    if fake is not None:
        env["PROBOT_BALE_API_BASE_URL"] = fake.base_url
    env.update({k: str(v) for k, v in extra.items()})
    return env


def _data_dir(tmp_path):
    data = tmp_path / "probot_data"
    data.mkdir()
    (data / "configs.json").write_text(json.dumps({"admin": 777}), encoding="utf-8")
    return data


def _ctl(env, *args, timeout=60):
    return subprocess.run([PY, "-m", "probot.run", *args], cwd=REPO, env=env,
                          capture_output=True, text=True, timeout=timeout)


def _bot_pids(data):
    """پروسه‌های «probot.run foreground» همین پوشهٔ داده."""
    out = []
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/cmdline", "rb") as f:
                cmd = f.read().replace(b"\0", b" ").decode(errors="ignore")
            if "probot.run foreground" not in cmd:
                continue
            with open(f"/proc/{name}/environ", "rb") as f:
                env = f.read().split(b"\0")
            with open(f"/proc/{name}/stat") as f:
                if f.read().rsplit(")", 1)[1].split()[0] == "Z":
                    continue
        except OSError:
            continue
        if f"PROBOT_DATA_DIR={data}".encode() in env:
            out.append(int(name))
    return out


def _wait(cond, limit):
    end = time.time() + limit
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def fake():
    srv = FakeBale(token=TOKEN, send_delay=0.15).start()
    yield srv
    srv.close()


def _cleanup(env, data):
    _ctl(env, "stop")
    for pid in _bot_pids(data):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


@pytest.mark.parametrize("mode", ["offset", "delete_on_delivery"])
def test_real_process_killed_mid_batch_resumes_exactly_where_it_stopped(tmp_path, mode):
    srv = FakeBale(token=TOKEN, mode=mode, send_delay=0.15).start()
    data = _data_dir(tmp_path)
    env = _env(data, srv)
    try:
        assert _ctl(env, "ensure").returncode == 0
        chats = [50000 + i for i in range(20)]
        for c in chats:
            srv.push_text(c)  # هر پیام از یک کاربر غیرادمین → دقیقاً یک پاسخ
        done = lambda: sum(1 for c in chats if srv.sent_to(c))  # noqa: E731
        assert _wait(lambda: done() >= 6, 60)
        pid = int((data / ".run.flock").read_text().strip())
        os.kill(pid, signal.SIGKILL)  # بدترین حالت: بدون هیچ cleanup
        assert _wait(lambda: not _bot_pids(data), 5)
        st = json.loads(_ctl(env, "status").stdout)
        assert st["running"] is False and st["pid"] is None
        assert st["pending_updates"] >= 1  # ژورنال هنوز کارهای نیمه‌تمام را دارد
        assert _ctl(env, "ensure").returncode == 0
        assert _wait(lambda: done() == len(chats), 60)

        # دور دوم: SIGTERM وسط کار (deploy/restart عادی)
        chats2 = [60000 + i for i in range(10)]
        for c in chats2:
            srv.push_text(c)
        assert _wait(lambda: sum(1 for c in chats2 if srv.sent_to(c)) >= 2, 30)
        t0 = time.monotonic()
        assert _ctl(env, "stop").returncode == 0
        assert time.monotonic() - t0 < 6
        offset_after_term = json.loads(_ctl(env, "status").stdout)["last_update_id"]
        assert offset_after_term is not None
        assert _ctl(env, "ensure").returncode == 0
        assert _wait(lambda: all(srv.sent_to(c) for c in chats2), 60)
        time.sleep(1.0)
        counts = {c: srv.sent_to(c) for c in chats + chats2}
        assert [c for c, n in counts.items() if n == 0] == []  # هیچ پیامی گم نشد
        dups = [c for c, n in counts.items() if n > 1]
        # فقط همان یک پیامی که دقیقاً لحظهٔ SIGKILL در حال پردازش بود ممکن است دوباره اجرا شود؛
        # SIGTERM هیچ تکراری نمی‌سازد.
        assert len(dups) <= 1 and all(c in chats for c in dups)
        assert all(counts[c] == 1 for c in chats2)
        st = json.loads(_ctl(env, "status").stdout)
        assert st["healthy"] is True and st["bale_auth"] == "ok"
        assert st["last_update_id"] == max(u for u in range(1000, 1000 + 30))
        assert st["last_poll_ok_age_sec"] is not None and st["last_poll_ok_age_sec"] < 10
        assert len(_bot_pids(data)) == 1
    finally:
        _cleanup(env, data)
        srv.close()


def test_six_back_to_back_deploy_hooks_leave_exactly_one_bot(tmp_path, fake):
    data = _data_dir(tmp_path)
    env = _env(data, fake, PROBOT_DEPLOY_VERIFY_DELAY="0.3", PROBOT_DEPLOY_VERIFY_TRIES="6",
               PROBOT_CRON_AUTOINSTALL="0", PROBOT_DEPLOY_LOG=str(tmp_path / "deploy.log"))
    try:
        assert _ctl(env, "ensure").returncode == 0
        assert _wait(lambda: len(_bot_pids(data)) == 1, 20)
        procs = []
        for _ in range(6):  # شش دیپلوی پشت سر هم
            procs.append(subprocess.Popen([PY, "-m", "probot.run", "deploy-hook"], cwd=REPO, env=env,
                                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
            time.sleep(0.15)
        procs += [subprocess.Popen([PY, "-m", "probot.run", "ensure"], cwd=REPO, env=env,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) for _ in range(3)]
        for p in procs:
            assert p.wait(120) == 0
        assert _wait(lambda: len(_bot_pids(data)) == 1, 20)
        time.sleep(1.0)
        assert len(_bot_pids(data)) == 1
        fake.push_text(70001)
        assert _wait(lambda: fake.sent_to(70001) == 1, 30)
        log = (tmp_path / "deploy.log").read_text()
        assert "superseded" in log or "busy" in log  # دیپلوی‌های قدیمی‌تر کار تکراری نکردند
        assert "probot_verify_ok" in log
    finally:
        _cleanup(env, data)


# ------------------------------------------------------------ deploy.sh probot step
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


def _deploy_step(tmp_path, *, venv_py, extra_env=None):
    """apply_tree واقعی deploy.sh با git/health/pip خنثی؛ زمان مرحله را برمی‌گرداند."""
    inst = tmp_path / "instance"
    (inst / "deploy").mkdir(parents=True, exist_ok=True)
    script = f"""
set -euo pipefail
source "{REPO}/scripts/deploy.sh"
git() {{ return 0; }}
assert_protected() {{ return 0; }}
health_ok() {{ return 0; }}
exec 9>"$LOCK_FILE"
flock -n 9
start=$(date +%s%N)
apply_tree
end=$(date +%s%N)
echo "elapsed_ms=$(( (end - start) / 1000000 ))"
"""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PROBOT_", "BALE_"))}
    env.update(INSTANCE_PATH=str(inst), VINOR_VENV_PYTHON=str(venv_py), PYTHONPATH=REPO,
               PROBOT_CRON_AUTOINSTALL="0", PROBOT_STOP_TIMEOUT_SEC="2")
    env.update(extra_env or {})
    t0 = time.monotonic()
    res = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, timeout=30)
    wall = time.monotonic() - t0
    # قفل دیپلوی بلافاصله آزاد است (هوک پس‌زمینه fd 9 را نگه نداشته)
    fd = os.open(str(inst / "deploy" / "deploy.lock"), os.O_RDWR | os.O_CREAT)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        lock_free = True
    except OSError:
        lock_free = False
    finally:
        os.close(fd)
    return res, wall, lock_free, inst


def _pip_stub_python(tmp_path, *, hang=False):
    """VENV_PY: pip را خنثی می‌کند؛ hang=True یعنی خود هوک پروبات هم آویزان است."""
    stub = tmp_path / "pystub"
    body = "#!/bin/bash\n"
    body += 'if [[ "$1" == "-m" && "$2" == "pip" ]]; then exit 0; fi\n'
    if hang:
        body += 'if [[ "$*" == *"probot.run deploy-hook"* ]]; then exec sleep 60; fi\n'
    body += f'exec "{PY}" "$@"\n'
    stub.write_text(body)
    stub.chmod(0o755)
    return stub


def _log_events(inst):
    path = inst / "logs" / "deploy.log"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def test_deploy_passes_probot_step_fast_when_bot_is_hung(tmp_path):
    inst = tmp_path / "instance"
    data = inst / "probot"
    data.mkdir(parents=True)
    (data / "configs.json").write_text(json.dumps({"admin": 777}), encoding="utf-8")
    hung = subprocess.Popen([PY, "-c", _HUNG, str(data / ".run.flock"), str(data / ".run.pid"), "probot.run"],
                            stdout=subprocess.PIPE, start_new_session=True)
    assert hung.stdout.readline().strip() == b"ready"
    try:
        res, wall, lock_free, inst = _deploy_step(
            tmp_path, venv_py=_pip_stub_python(tmp_path),
            extra_env={"PROBOT_BALE_TOKEN": TOKEN, "PROBOT_BALE_API_BASE_URL": "http://127.0.0.1:9/bot",
                       "PROBOT_DEPLOY_VERIFY_DELAY": "0.2", "PROBOT_DEPLOY_VERIFY_TRIES": "2"},
        )
        assert res.returncode == 0, res.stderr
        assert wall < 3.0  # کل apply_tree (با ربات آویزان) زیر چند ثانیه
        assert lock_free
        assert any(e["event"] == "probot_restart" and e["detail"] == "scheduled" for e in _log_events(inst))
        # در پس‌زمینه: SIGTERM نادیده گرفته شد → بعد از مهلت SIGKILL
        assert _wait(lambda: hung.poll() is not None, 15)
        assert hung.returncode == -signal.SIGKILL
        # هوک بعد از کشتن، ربات تازه را بالا می‌آورد و چکش می‌کند؛ منتظر پایانش بمان
        assert _wait(lambda: any(e["event"] in ("probot_verify_ok", "probot_verify_failed")
                                 for e in _log_events(inst)), 30)
    finally:
        if hung.poll() is None:
            hung.kill()
        _wait(lambda: False, 0.5)
        for pid in _bot_pids(data):
            os.kill(pid, signal.SIGKILL)


def test_deploy_passes_probot_step_fast_when_hook_itself_hangs(tmp_path):
    res, wall, lock_free, inst = _deploy_step(
        tmp_path, venv_py=_pip_stub_python(tmp_path, hang=True),
        extra_env={"PROBOT_DEPLOY_HOOK_TIMEOUT": "3"},
    )
    assert res.returncode == 0, res.stderr
    assert wall < 3.0
    assert lock_free


def test_deploy_passes_probot_step_fast_without_token(tmp_path):
    inst = tmp_path / "instance"
    (inst / "probot").mkdir(parents=True)
    (inst / "probot" / "configs.json").write_text(json.dumps({"admin": 777}), encoding="utf-8")
    res, wall, lock_free, inst = _deploy_step(tmp_path, venv_py=_pip_stub_python(tmp_path))
    assert res.returncode == 0, res.stderr
    assert wall < 3.0 and lock_free
    assert _wait(lambda: any(e["event"] == "probot_restart" and e["detail"] == "not_configured"
                             for e in _log_events(inst)), 15)
    raw = (inst / "logs" / "deploy.log").read_text()
    assert TOKEN not in raw


def test_deploy_passes_probot_step_when_python_is_broken(tmp_path):
    res, wall, lock_free, inst = _deploy_step(tmp_path, venv_py=tmp_path / "missing-python")
    # pip روی پایتون گمشده شکست می‌خورد → apply_tree شکست می‌خورد (رفتار قبلی deploy)؛
    # مهم این است که مرحلهٔ پروبات هیچ‌وقت علت شکست یا کندی نیست:
    assert wall < 3.0 and lock_free
    src = open(os.path.join(REPO, "scripts", "deploy.sh"), encoding="utf-8").read()
    body = src[src.index("probot_restart() {"):src.index("rollback_to() {")]
    assert "return 1" not in body and "exit 1" not in body
