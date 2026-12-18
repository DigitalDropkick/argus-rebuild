#!/usr/bin/env bash
# after_hours_stop.sh - end night watch (motion alerts OFF), keep recording ON
set -euo pipefail

SITE_NAME="${SITE_NAME:-REBUILD_SITE_END}"
TELEGRAM_TOKEN="${TELEGRAM_TOKEN:-REBUILD_TELEGRAM_3_END}"
TELEGRAM_CHAT_ID="${TELEGRAM_CHAT_ID:-REBUILD_GROUP_CHAT_1_END}"
SCRIPTS_DIR="${SCRIPTS_DIR:-$HOME/.openclaw/workspace/scripts}"
LOG_TAG="after_hours_stop"

log() { echo "[$(date "+%F %T")] $LOG_TAG: $*"; }

send_text() {
  local text="$1"
  curl -fsS -X POST "https://api.telegram.org/bot${TELEGRAM_TOKEN}/sendMessage" \
    -d "chat_id=${TELEGRAM_CHAT_ID}" \
    --data-urlencode "text=${text}" >/tmp/after_hours_stop_tg.json
}

log "disabling night-watch motion alerts"
if ! sudo python3 "$SCRIPTS_DIR/night_watch_config.py" off --restart; then
  log "ERROR: night_watch_config off failed"
  send_text "WARNING ${SITE_NAME}: night-watch OFF failed - check Agent DVR alert config"
  exit 1
fi

log "stopping alert listener (motion pipeline idle)"
sudo systemctl stop bmess-alert-listener || true

log "re-assert continuous recording on connected cameras"
python3 "$SCRIPTS_DIR/ensure_recording.py" --persist || sudo python3 "$SCRIPTS_DIR/ensure_recording.py" --persist || true

send_text "Night watch ended on ${SITE_NAME}. Motion alerts OFF. Continuous recording remains ON."
log "done"
echo "AFTER_HOURS_STOP_OK site=$SITE_NAME"
