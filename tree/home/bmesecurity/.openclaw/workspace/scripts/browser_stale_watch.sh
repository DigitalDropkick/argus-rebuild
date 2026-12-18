#!/usr/bin/env bash
# browser_stale_watch.sh — every 3h: keep on-site Agent DVR live grid fresh.
# If Firefox is missing/stale/blank, soft-reload or hard-relaunch.
# Quiet by default. Use --notify to DM Operator on hard relaunch/failure.
set -euo pipefail

export DISPLAY="${DISPLAY:-:0}"
export XAUTHORITY="${XAUTHORITY:-/home/bmesecurity/.Xauthority}"

ROOT="/home/bmesecurity/.openclaw/workspace"
LOG_DIR="$ROOT/logs"
LOG="$LOG_DIR/browser_stale_watch.log"
STATE="$ROOT/config/browser_stale_watch_state.json"
SHOT="/tmp/browser_stale_watch.png"
LAUNCH="$ROOT/scripts/launch_agentdvr_ff.sh"
URL='http://localhost:8090/?viewIndex=0#Live'
NOTIFY=0
FORCE=0

mkdir -p "$LOG_DIR" "$(dirname "$STATE")"

ts() { date '+%Y-%m-%d %H:%M:%S %Z'; }
log() {
  local line="[$(ts)] $*"
  echo "$line" | tee -a "$LOG"
}

for arg in "$@"; do
  case "$arg" in
    --notify) NOTIFY=1 ;;
    --force) FORCE=1 ;;
    -h|--help)
      echo "Usage: $0 [--notify] [--force]"
      exit 0
      ;;
  esac
done

LOCK=/tmp/browser_stale_watch.lock
exec 9>"$LOCK"
if ! flock -n 9; then
  log "skip: already running"
  exit 0
fi

if ! xdpyinfo >/dev/null 2>&1; then
  log "FAIL: display $DISPLAY not available"
  exit 1
fi

close_updaters() {
  while read -r wid; do
    [[ -n "${wid:-}" ]] || continue
    wmctrl -i -c "$wid" 2>/dev/null || true
  done < <(wmctrl -l 2>/dev/null | grep -iE 'software|updater|Upgrade Available' | awk '{print $1}' || true)
}

firefox_running() {
  pgrep -f '[f]irefox' >/dev/null 2>&1
}

firefox_wid() {
  wmctrl -l 2>/dev/null | grep -iE 'Mozilla Firefox|Firefox' | awk '{print $1}' | head -1 || true
}

agentdvr_up() {
  curl -fsS --max-time 5 'http://localhost:8090/command.cgi?cmd=getStatus' >/dev/null 2>&1
}

analyze_shot() {
  python3 - "$SHOT" <<'PY'
import sys, os
path = sys.argv[1]
try:
    from PIL import Image
    import statistics
except Exception:
    print("missing 0 0")
    sys.exit(0)
if not os.path.isfile(path) or os.path.getsize(path) < 1000:
    print("missing 0 0")
    sys.exit(0)
im = Image.open(path).convert("L").resize((160, 90))
px = list(im.getdata())
mean = sum(px) / len(px)
var = statistics.pvariance(px)
# Nearly black or nearly uniform blank tab/desktop => stale
if mean < 15 or var < 25:
    print(f"blank {mean:.1f} {var:.1f}")
else:
    print(f"ok {mean:.1f} {var:.1f}")
PY
}

soft_reload() {
  local wid="$1"
  log "soft-reload wid=$wid"
  close_updaters
  wmctrl -i -a "$wid" 2>/dev/null || true
  wmctrl -i -r "$wid" -b add,maximized_vert,maximized_horz 2>/dev/null || true
  sleep 0.5
  xdotool mousemove 960 45 click 1
  sleep 0.25
  xdotool key --clearmodifiers ctrl+l
  sleep 0.2
  xdotool key --clearmodifiers ctrl+a
  sleep 0.15
  xdotool type --clearmodifiers --delay 18 "$URL"
  sleep 0.2
  xdotool key Return
  sleep 2
  xdotool key F5
  sleep 7
  wmctrl -i -a "$wid" 2>/dev/null || true
  wmctrl -i -r "$wid" -b add,maximized_vert,maximized_horz 2>/dev/null || true
}

hard_relaunch() {
  log "hard-relaunch via launch_agentdvr_ff.sh"
  close_updaters
  bash "$LAUNCH" >>"$LOG" 2>&1 || {
    log "hard-relaunch failed"
    return 1
  }
}

notify_addam() {
  local text="$1"
  [[ "$NOTIFY" -eq 1 ]] || return 0
  local token="REBUILD_TELEGRAM_3_END"
  local chat="REBUILD_DM_CHAT_2_END"
  curl -fsS --max-time 10 \
    -X POST "https://api.telegram.org/bot${token}/sendMessage" \
    --data-urlencode "chat_id=${chat}" \
    --data-urlencode "text=${text}" >/dev/null 2>&1 || true
}

write_state() {
  local action="$1" reason="$2" result="$3"
  python3 - "$STATE" "$action" "$reason" "$result" <<'PY'
import json, sys, datetime
path, action, reason, result = sys.argv[1:5]
data = {
    "ts": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
    "action": action,
    "reason": reason,
    "result": result,
}
open(path, "w").write(json.dumps(data, indent=2) + "\n")
PY
}

ACTION="none"
REASON="healthy"
RESULT="ok"

close_updaters

if ! agentdvr_up; then
  log "WARN: Agent DVR not responding — will still try to keep browser alive"
fi

WID="$(firefox_wid)"
NEED_HARD=0
NEED_SOFT=0

if [[ "$FORCE" -eq 1 ]]; then
  NEED_HARD=1
  REASON="force"
elif ! firefox_running || [[ -z "${WID:-}" ]]; then
  NEED_HARD=1
  REASON="firefox_missing"
else
  rm -f "$SHOT"
  scrot "$SHOT" 2>/dev/null || true
  read -r SHOT_STATUS MEAN VAR <<<"$(analyze_shot)"
  log "shot_status=$SHOT_STATUS mean=${MEAN:-?} var=${VAR:-?} wid=$WID"
  if [[ "$SHOT_STATUS" != "ok" ]]; then
    NEED_SOFT=1
    REASON="stale_or_blank:$SHOT_STATUS"
  else
    # Healthy visual — still gentle reload every run to prevent stream rot
    NEED_SOFT=1
    REASON="scheduled_refresh"
  fi
fi

if [[ "$NEED_HARD" -eq 1 ]]; then
  ACTION="hard_relaunch"
  if hard_relaunch; then
    RESULT="ok"
  else
    RESULT="fail"
  fi
elif [[ "$NEED_SOFT" -eq 1 ]]; then
  ACTION="soft_reload"
  WID="$(firefox_wid)"
  if [[ -z "${WID:-}" ]]; then
    ACTION="hard_relaunch"
    REASON="${REASON}+wid_lost"
    if hard_relaunch; then RESULT="ok"; else RESULT="fail"; fi
  else
    soft_reload "$WID"
    rm -f "$SHOT"
    scrot "$SHOT" 2>/dev/null || true
    read -r SHOT_STATUS MEAN VAR <<<"$(analyze_shot)"
    log "post_reload shot_status=$SHOT_STATUS mean=${MEAN:-?} var=${VAR:-?}"
    if [[ "$SHOT_STATUS" != "ok" ]]; then
      log "soft reload still stale — escalating"
      ACTION="hard_relaunch"
      REASON="${REASON}+soft_failed"
      if hard_relaunch; then RESULT="ok"; else RESULT="fail"; fi
    else
      RESULT="ok"
      cp -f "$SHOT" "$ROOT/argus_screen.png" 2>/dev/null || true
    fi
  fi
fi

write_state "$ACTION" "$REASON" "$RESULT"
log "done action=$ACTION reason=$REASON result=$RESULT"

if [[ "$RESULT" != "ok" ]]; then
  notify_addam "⚠️ Browser watch: action=$ACTION reason=$REASON result=$RESULT at $(ts)"
elif [[ "$ACTION" == "hard_relaunch" ]]; then
  notify_addam "🔄 On-site browser auto-relaunched (reason=$REASON) at $(ts)"
fi

exit 0
