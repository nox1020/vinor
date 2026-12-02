#!/usr/bin/env bash
# 1probot keep-alive for cPanel cron (every 5 minutes is enough).
# deploy.sh installs this line itself (idempotent, marker "# vinor-probot-ensure"):
#   */5 * * * * /bin/bash /home/vinorir/public_html/vinor/scripts/probot_cron.sh ensure >/dev/null 2>&1 # vinor-probot-ensure
# Opt out with PROBOT_CRON_AUTOINSTALL=0 in the deploy environment.
# Usage: scripts/probot_cron.sh [ensure|restart|stop|status]   (default: ensure)
# "ensure" starts the bot if it is down, and also restarts it when the process
# is alive but the heartbeat is stale (frozen event loop / dead polling).
# "ensure" is a no-op when the bot is healthy or not configured.
# Token load order (see probot/paths.py):
#   env PROBOT_BALE_TOKEN / PROBOT_TOKEN / BALE_BOT_TOKEN
#   or $INSTANCE_PATH/probot/bale_token  (untracked; survives cPanel git pull)
#   or $INSTANCE_PATH/probot/configs.json
#   or packaged probot/configs.json (temporary fallback)
# This script exports INSTANCE_PATH so python -m probot.run sees the data-dir file.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="${VINOR_VENV_PYTHON:-/home/vinorir/virtualenv/vinor/3.11/bin/python}"
if [[ ! -x "$PY" ]]; then
  PY="$(command -v python3)"
fi
export INSTANCE_PATH="${INSTANCE_PATH:-$ROOT/instance}"
export VINOR_VENV_PYTHON="$PY"
cd "$ROOT"
CMD="${1:-ensure}"
if [[ "$CMD" == "ensure" ]]; then
  # --from-cron: stamp (instance/probot/.cron.stamp) proves the guard really runs
  exec "$PY" -m probot.run ensure --from-cron
fi
exec "$PY" -m probot.run "$CMD"
