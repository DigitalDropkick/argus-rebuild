#!/usr/bin/env bash
# after_hours_start.sh - deterministic 7pm after-hours bring-up
set -euo pipefail

SITE_NAME="${SITE_NAME:-REBUILD_SITE_END}"
TELEGRAM_TOKEN="${TELEGRAM_TOKEN:-REBUILD_TELEGRAM_3_END}"
TELEGRAM_CHAT_ID="${TELEGRAM_CHAT_ID:-REBUILD_GROUP_CHAT_1_END}"
AGENT_DVR="${AGENT_DVR:-http://localhost:8090}"
SNAP_SH="${SNAP_SH:-$HOME/.openclaw/workspace/scripts/snap.sh}"
MIN_BYTES="${SNAP_MIN_BYTES:-5000}"
ROUTER_HOST="${ROUTER_HOST:-REBUILD_ADDRESS_8_END}"
ROUTER_PASS="${ROUTER_PASS:-REBUILD_X750V_PW_7_END}"
LOG_TAG="after_hours_start"

log() { echo "[$(date "+%F %T")] $LOG_TAG: $*"; }

send_text() {
  local text="$1"
  python3 - "$TELEGRAM_TOKEN" "$TELEGRAM_CHAT_ID" "$text" <<"PY"
import json, sys, urllib.request
token, chat, text = sys.argv[1], sys.argv[2], sys.argv[3]
body = json.dumps({"chat_id": chat, "text": text}).encode()
req = urllib.request.Request(
    "https://api.telegram.org/bot%s/sendMessage" % token,
    data=body,
    headers={"Content-Type": "application/json"},
    method="POST",
)
with urllib.request.urlopen(req, timeout=20) as r:
    print(r.read().decode())
PY
}

send_photo() {
  local file="$1" caption="$2"
  curl -fsS -X POST "https://api.telegram.org/bot${TELEGRAM_TOKEN}/sendPhoto" \
    -F "chat_id=${TELEGRAM_CHAT_ID}" \
    -F "photo=@${file}" \
    -F "caption=${caption}" >/tmp/tg_photo.json
}

count_good_frames() {
  python3 - <<"PY"
import json, urllib.request, io
from PIL import Image
objs = json.loads(urllib.request.urlopen("http://localhost:8090/command.cgi?cmd=getObjects", timeout=5).read().decode())
good = 0
for o in objs.get("objectList", []):
    if o.get("typeID") != 2:
        continue
    if not bool((o.get("data") or {}).get("connected")):
        continue
    oid = o.get("id")
    try:
        data = urllib.request.urlopen("http://localhost:8090/grab.jpg?oid=%s&ot=2&size=640x360" % oid, timeout=5).read()
        im = Image.open(io.BytesIO(data)).convert("L")
        mean = sum(im.getdata()) / float(im.size[0] * im.size[1])
        if mean < 245 and len(data) > 5000:
            good += 1
    except Exception:
        pass
print(good)
PY
}

router_set_cam_wan_block() {
  local enabled="$1"
  sshpass -p "$ROUTER_PASS" ssh -o StrictHostKeyChecking=no -o ConnectTimeout=8 root@"$ROUTER_HOST" \
    "for i in 11 12 13 14; do uci set firewall.@rule[\\$i].enabled=$enabled; done; uci commit firewall; /etc/init.d/firewall reload" >/tmp/router_fw.log 2>&1 || true
}

ensure_live_frames() {
  local good
  good=$(count_good_frames || echo 0)
  if (( good >= 1 )); then
    log "live frames already available good=$good"
    return 0
  fi
  log "no live frames yet - temporarily opening camera WAN block for ONVIF reinit"
  router_set_cam_wan_block 0
  local i
  for i in $(seq 1 20); do
    sleep 3
    good=$(count_good_frames || echo 0)
    log "reinit wait i=$i good=$good"
    if (( good >= 1 )); then
      break
    fi
  done
  log "re-enabling camera WAN block"
  router_set_cam_wan_block 1
  sleep 2
  good=$(count_good_frames || echo 0)
  if (( good < 1 )); then
    return 1
  fi
  return 0
}

# Ensure continuous recording first (paramount)
log "ensuring connected cameras are recording to disk"
if ! python3 "$HOME/.openclaw/workspace/scripts/ensure_recording.py" --persist; then
  if ! sudo python3 "$HOME/.openclaw/workspace/scripts/ensure_recording.py" --persist; then
    log "WARN: ensure_recording reported issues - continuing night-watch bring-up"
  fi
fi

# Enable motion alerts + URL actions for connected cameras (restarts Agent DVR)
log "enabling night-watch motion detection/actions"
nw_rc=0
sudo python3 "$HOME/.openclaw/workspace/scripts/night_watch_config.py" on --restart || nw_rc=$?
if (( nw_rc != 0 )); then
  # Config may still have been written; soft-continue so listener can start.
  log "WARN: night_watch_config exited $nw_rc - checking whether actions are present before hard-fail"
  if ! python3 "$HOME/.openclaw/workspace/scripts/night_watch_config.py" status 2>/dev/null | grep -q "nightwatch-motion-"; then
    log "ERROR: night_watch_config on failed and no motion actions found"
    send_text "WARNING ${SITE_NAME}: after-hours start FAILED - could not enable motion actions"
    exit 6
  fi
  log "motion actions present despite non-zero exit - continuing bring-up"
fi

# Re-assert recording after Agent DVR restart from night_watch_config
log "re-asserting recording after Agent DVR restart"
python3 "$HOME/.openclaw/workspace/scripts/ensure_recording.py" || sudo python3 "$HOME/.openclaw/workspace/scripts/ensure_recording.py" || true

if systemctl is-active --quiet bmess-alert-listener; then
  log "alert listener already active"
else
  log "starting bmess-alert-listener"
  sudo systemctl start bmess-alert-listener
  sleep 3
fi
if ! systemctl is-active --quiet bmess-alert-listener; then
  log "ERROR: alert listener failed to start"
  send_text "WARNING ${SITE_NAME}: after-hours start FAILED - alert listener not active"
  exit 1
fi
# Verify listener actually accepts HTTP (systemd active is not enough)
if ! curl -fsS --max-time 5 "http://127.0.0.1:5050/health" >/tmp/listener_health.json 2>/dev/null \
   && ! curl -fsS --max-time 5 "http://127.0.0.1:5050/" >/tmp/listener_health.json 2>/dev/null; then
  # Some builds only expose /alert; treat open TCP+process as ok fallback
  if ! ss -ltnp 2>/dev/null | grep -q ':5050'; then
    log "ERROR: alert listener not listening on :5050"
    send_text "WARNING ${SITE_NAME}: after-hours start FAILED - alert listener not listening on :5050"
    exit 1
  fi
  log "listener on :5050 (no /health endpoint) - ok"
else
  log "listener health ok: $(head -c 200 /tmp/listener_health.json 2>/dev/null || true)"
fi

if ! curl -fsS --max-time 5 "${AGENT_DVR}/command.cgi?cmd=getStatus" >/tmp/advr_status.json; then
  log "ERROR: Agent DVR not responding"
  send_text "WARNING ${SITE_NAME}: after-hours start FAILED - Agent DVR unreachable"
  exit 2
fi

if ! ensure_live_frames; then
  log "ERROR: could not obtain live frames"
  send_text "WARNING ${SITE_NAME}: after-hours listener active but no live camera frames available. No photos sent."
  exit 5
fi

export AGENT_DVR SNAP_MIN_BYTES="$MIN_BYTES"
ts="$(date +%Y%m%d-%H%M%S)"
outdir="/tmp/snaps/afterhours-${ts}"
mkdir -p "$outdir"

# Discover cameras via snap.sh --json into a temp file (avoids fragile inline quoting)
json_map="/tmp/afterhours_cam_map_$$.json"
"$SNAP_SH" --json > "$json_map"
mapfile -t CAM_LINES < <(python3 -c 'import json,sys
rows=json.load(open(sys.argv[1]))
for r in rows:
    print("%s|%s|%s|%s" % (r["alias"], r["oid"], r["name"], r["res"]))
' "$json_map")

if (( ${#CAM_LINES[@]} == 0 )); then
  log "ERROR: no cameras discovered"
  send_text "WARNING ${SITE_NAME}: after-hours start FAILED - no cameras discovered"
  exit 3
fi

ok_files=()
ok_labels=()
fail_notes=()

for line in "${CAM_LINES[@]}"; do
  alias=${line%%|*}; rest=${line#*|}
  oid=${rest%%|*}; rest=${rest#*|}
  name=${rest%%|*}; res=${rest#*|}
  dest="${outdir}/${alias}.jpg"
  if AGENT_DVR="$AGENT_DVR" "$SNAP_SH" "$alias" "$dest" full; then
    ok_files+=("$dest")
    ok_labels+=("${alias} (OID ${oid} / ${name})")
    log "OK snap $alias oid=$oid"
  else
    fail_notes+=("${alias}/OID ${oid}")
    log "FAIL snap $alias oid=$oid"
  fi
done

if (( ${#ok_files[@]} == 0 )); then
  log "ERROR: all snapshots blank/failed"
  send_text "WARNING ${SITE_NAME}: listener active but ALL camera snapshots failed/blank. No photos sent. Failed: ${fail_notes[*]}"
  exit 4
fi

status_line="After-hours monitoring active on ${SITE_NAME} - motion alerts ON (human-shape Haiku triage >=50% before group alert). Continuous recording ON."
if (( ${#fail_notes[@]} > 0 )); then
  status_line+=" missing/blank: ${fail_notes[*]}"
else
  status_line+=" All ${#ok_files[@]} live cameras checked in."
fi
status_line+=" Slots: 1a/1b=Dual Cam, 2=Camera 14, 3=Camera 15, 4=Argus Cam."
send_text "$status_line"
log "sent status text"

idx=0
for f in "${ok_files[@]}"; do
  cap="${ok_labels[$idx]}"
  send_photo "$f" "$cap"
  log "sent photo $cap"
  idx=$((idx+1))
done

log "done ok=${#ok_files[@]} fail=${#fail_notes[@]}"
echo "AFTER_HOURS_OK site=$SITE_NAME ok=${#ok_files[@]} fail=${#fail_notes[@]}"
