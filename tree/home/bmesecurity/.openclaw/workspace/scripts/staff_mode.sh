#!/usr/bin/env bash
# BMESS staff keyword mode runner — Argus
# Modes: home | away | sale | sale_over | setup | taken_down
# Owner playbook parity with Sentry (2026-09-25)
set -euo pipefail

SITE_NAME="${SITE_NAME:-REBUILD_SITE_END}"
SCRIPTS_DIR="${SCRIPTS_DIR:-$HOME/.openclaw/workspace/scripts}"
CONFIG_DIR="${CONFIG_DIR:-$HOME/.openclaw/workspace/config}"
LOG_DIR="${LOG_DIR:-$HOME/.openclaw/workspace/logs}"
STATE_FILE="${STATE_FILE:-$CONFIG_DIR/staff_mode_state.json}"
LOG_FILE="${LOG_FILE:-$LOG_DIR/staff_mode.log}"
SNAP_SH="${SNAP_SH:-$SCRIPTS_DIR/snap.sh}"
PROOF_PY="${PROOF_PY:-$SCRIPTS_DIR/staff_mode_proof.py}"
AGENT_DVR="${AGENT_DVR:-http://localhost:8090}"
VIDEO_BASE="${VIDEO_BASE:-/opt/AgentDVR/Media/WebServerRoot/Media/video}"
TELEGRAM_TOKEN="${TELEGRAM_TOKEN:-REBUILD_TELEGRAM_3_END}"
GROUP_CHAT_ID="${GROUP_CHAT_ID:-REBUILD_GROUP_CHAT_1_END}"
ADDAM_CHAT_ID="${ADDAM_CHAT_ID:-REBUILD_OPERATOR_DM_END}"
EXIT_DELAY_SEC="${EXIT_DELAY_SEC:-30}"
GROW_WAIT_SEC="${GROW_WAIT_SEC:-5}"
MIN_SNAP_BYTES="${SNAP_MIN_BYTES:-5000}"

MODE=""
SOURCE="group"
DRY_RUN=0
SKIP_REPORT=0
PAGING_NOTE=""
PAGING_OK=1
REC_OK=1

mkdir -p "$CONFIG_DIR" "$LOG_DIR" /tmp/snaps /tmp/staff_mode

log() { echo "[$(date "+%F %T")] staff_mode: $*" | tee -a "$LOG_FILE" >&2; }

usage() {
  cat <<EOF
Usage: staff_mode.sh <home|away|sale|sale_over|setup|taken_down> [--source group|dm] [--dry-run] [--no-report]
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    home|away|sale|sale_over|setup|taken_down) MODE="$1"; shift ;;
    --source) SOURCE="${2:-group}"; shift 2 ;;
    --source=*) SOURCE="${1#*=}"; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    --no-report) SKIP_REPORT=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown arg: $1" >&2; usage; exit 2 ;;
  esac
done

if [ -z "$MODE" ]; then usage; exit 2; fi
case "$SOURCE" in group|dm) ;; *) echo "source must be group|dm" >&2; exit 2 ;; esac

mode_label() {
  case "$MODE" in
    home) echo "Home" ;;
    away) echo "Away" ;;
    sale) echo "Sale" ;;
    sale_over) echo "Sale over" ;;
    setup) echo "Set up" ;;
    taken_down) echo "Taken down" ;;
  esac
}

want_paging() { [ "$MODE" = "away" ]; }
want_recording() { [ "$MODE" != "taken_down" ]; }

send_text() {
  local chat="$1" text="$2"
  if [ "$DRY_RUN" -eq 1 ]; then log "DRY-RUN telegram chat=$chat"; return 0; fi
  curl -fsS -X POST "https://api.telegram.org/bot${TELEGRAM_TOKEN}/sendMessage" \
    -d "chat_id=${chat}" --data-urlencode "text=${text}" --max-time 20 \
    >/tmp/staff_mode_tg.json 2>>"$LOG_FILE" || log "WARN telegram text failed chat=$chat"
}

send_photo() {
  local chat="$1" file="$2" caption="$3"
  if [ "$DRY_RUN" -eq 1 ]; then log "DRY-RUN photo $file"; return 0; fi
  [ -f "$file" ] || return 0
  curl -fsS -X POST "https://api.telegram.org/bot${TELEGRAM_TOKEN}/sendPhoto" \
    -F "chat_id=${chat}" -F "photo=@${file}" -F "caption=${caption}" --max-time 30 \
    >/tmp/staff_mode_tg_photo.json 2>>"$LOG_FILE" || log "WARN telegram photo failed"
}

report_all() {
  local text="$1"; shift || true
  local photos=("$@")
  if [ "$SKIP_REPORT" -eq 1 ]; then log "skip report"; return 0; fi
  send_text "$GROUP_CHAT_ID" "$text"
  local f
  for f in "${photos[@]:-}"; do
    [ -n "${f:-}" ] || continue
    send_photo "$GROUP_CHAT_ID" "$f" "$(basename "$f")"
  done
  if [ "$SOURCE" = "group" ]; then
    send_text "$ADDAM_CHAT_ID" "$text"
    for f in "${photos[@]:-}"; do
      [ -n "${f:-}" ] || continue
      send_photo "$ADDAM_CHAT_ID" "$f" "$(basename "$f")"
    done
  fi
}

disk_line() { df -h /opt/AgentDVR/Media 2>/dev/null | awk 'NR==2{printf "%s used / %s free (%s)", $3,$4,$5}'; }
agent_ok() { curl -fsS --max-time 5 "${AGENT_DVR}/command.cgi?cmd=getStatus" >/tmp/staff_mode_status.json 2>/dev/null; }

set_paging() {
  local onoff="$1"
  if [ "$DRY_RUN" -eq 1 ]; then log "DRY-RUN paging $onoff"; return 0; fi
  if [ "$onoff" = "on" ]; then
    sudo python3 "$SCRIPTS_DIR/night_watch_config.py" on --restart >>"$LOG_FILE" 2>&1 || return 1
    sudo systemctl start bmess-alert-listener >>"$LOG_FILE" 2>&1 || true
    sleep 2
    systemctl is-active --quiet bmess-alert-listener || return 1
  else
    sudo python3 "$SCRIPTS_DIR/night_watch_config.py" off --restart >>"$LOG_FILE" 2>&1 || true
    sudo systemctl stop bmess-alert-listener >>"$LOG_FILE" 2>&1 || true
  fi
  return 0
}

ensure_recording_on() {
  if [ "$DRY_RUN" -eq 1 ]; then log "DRY-RUN ensure recording"; return 0; fi
  sudo python3 "$SCRIPTS_DIR/ensure_recording.py" --persist >>"$LOG_FILE" 2>&1 \
    || python3 "$SCRIPTS_DIR/ensure_recording.py" --persist >>"$LOG_FILE" 2>&1
}

stop_recording_all() {
  if [ "$DRY_RUN" -eq 1 ]; then log "DRY-RUN stop recording"; return 0; fi
  python3 "$SCRIPTS_DIR/staff_mode_stop_recording.py" >>"$LOG_FILE" 2>&1 || true
}

launch_live_grid() {
  if [ "$DRY_RUN" -eq 1 ]; then log "DRY-RUN live grid"; return 0; fi
  if [ -x "$SCRIPTS_DIR/launch_agentdvr_ff.sh" ]; then
    bash "$SCRIPTS_DIR/launch_agentdvr_ff.sh" >>"$LOG_FILE" 2>&1 || true
  else
    DISPLAY=:0 XAUTHORITY=/home/bmesecurity/.Xauthority \
      nohup firefox --maximized "http://localhost:8090/?viewIndex=0#Live" \
      >/tmp/staff_mode_firefox.log 2>&1 &
  fi
}

write_state() {
  local verdict="$1" detail_file="$2"
  python3 "$SCRIPTS_DIR/staff_mode_write_state.py" \
    --state "$STATE_FILE" --site "$SITE_NAME" --mode "$MODE" --label "$(mode_label)" \
    --source "$SOURCE" --verdict "$verdict" --detail-file "$detail_file" \
    --paging "$(want_paging && echo on || echo off)" \
    --recording "$(want_recording && echo on || echo off)" >/dev/null
}

prove_live() {
  local outdir="/tmp/snaps/staff-${MODE}-$(date +%Y%m%d-%H%M%S)"
  local proof_file="/tmp/staff_mode/proof_${MODE}_$$.json"
  mkdir -p "$outdir"
  AGENT_DVR="$AGENT_DVR" SNAP_MIN_BYTES="$MIN_SNAP_BYTES" VIDEO_BASE="$VIDEO_BASE" \
  GROW_WAIT_SEC="$GROW_WAIT_SEC" WANT_RECORD="$(want_recording && echo 1 || echo 0)" \
  OUTDIR="$outdir" SNAP_SH="$SNAP_SH" \
    python3 "$PROOF_PY" >"$proof_file"
  cat "$proof_file"
  echo "$proof_file" > /tmp/staff_mode/last_proof_path.txt
}

json_get() {
  # usage: json_get file key
  python3 "$SCRIPTS_DIR/staff_mode_json_get.py" "$1" "$2"
}

cam_lines_from_proof_file() {
  python3 "$SCRIPTS_DIR/staff_mode_cam_lines.py" "$1"
}

photos_from_proof_file() {
  python3 "$SCRIPTS_DIR/staff_mode_json_get.py" "$1" photos_lines
}

doing_line() {
  case "$MODE" in
    home) echo "people on site — stop motion pages, keep recording, live-check cams/disk/grid" ;;
    away) echo "building empty — wait ${EXIT_DELAY_SEC}s, arm paging, prove disk writes" ;;
    sale) echo "customers in house — record on, paging off, live view up, prove disk writes" ;;
    sale_over) echo "sale finished — paging off, keep recording, live-check" ;;
    setup) echo "setting up cameras — paging off, record when live, report partials clearly" ;;
    taken_down) echo "teardown — paging off; recording off only because cams are packed" ;;
  esac
}

LABEL="$(mode_label)"
log "start mode=$MODE source=$SOURCE dry_run=$DRY_RUN"

if ! agent_ok; then
  MSG="Asked: ${LABEL}
Doing: check Agent DVR
Result: Fail
Agent DVR is not responding on ${SITE_NAME}. Cannot prove cameras or recording."
  report_all "$MSG"
  DETAIL_FILE=$(mktemp)
  printf "%s\n" "$MSG" >"$DETAIL_FILE"
  write_state "Fail" "$DETAIL_FILE"
  rm -f "$DETAIL_FILE"
  exit 1
fi

if want_paging; then
  log "Away: exit delay ${EXIT_DELAY_SEC}s before arming paging"
  if [ "$DRY_RUN" -eq 0 ]; then
    sudo systemctl stop bmess-alert-listener >>"$LOG_FILE" 2>&1 || true
    sleep "$EXIT_DELAY_SEC"
  else
    log "DRY-RUN would wait ${EXIT_DELAY_SEC}s with paging still off"
  fi
  if set_paging on; then
    PAGING_NOTE="Motion paging armed after ${EXIT_DELAY_SEC}s exit delay."
  else
    PAGING_OK=0
    PAGING_NOTE="Tried to arm motion paging after exit delay — failed."
  fi
else
  if set_paging off; then
    PAGING_NOTE="Motion paging OFF."
  else
    PAGING_NOTE="Motion paging set OFF (soft)."
  fi
fi

if want_recording; then
  if ! ensure_recording_on; then
    REC_OK=0
    log "ensure_recording reported issues — still evaluating growth"
  fi
else
  stop_recording_all || true
fi

case "$MODE" in
  home|sale|sale_over|setup) launch_live_grid || true ;;
esac

PROOF_FILE="/tmp/staff_mode/proof_${MODE}_$$.json"
outdir="/tmp/snaps/staff-${MODE}-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$outdir"
if [ "$DRY_RUN" -eq 1 ]; then
  GROW_WAIT_SEC=1
fi
AGENT_DVR="$AGENT_DVR" SNAP_MIN_BYTES="$MIN_SNAP_BYTES" VIDEO_BASE="$VIDEO_BASE" \
GROW_WAIT_SEC="$GROW_WAIT_SEC" WANT_RECORD="$(want_recording && echo 1 || echo 0)" \
OUTDIR="$outdir" SNAP_SH="$SNAP_SH" \
  python3 "$PROOF_PY" >"$PROOF_FILE"
log "proof file=$PROOF_FILE overall=$(json_get "$PROOF_FILE" overall)"

VERDICT="$(json_get "$PROOF_FILE" overall)"
mapfile -t PHOTOS < <(photos_from_proof_file "$PROOF_FILE")

if [ "$MODE" = "taken_down" ]; then
  CONN="$(json_get "$PROOF_FILE" connected)"
  if [ "$CONN" = "0" ]; then VERDICT="Pass"; fi
fi

if [ "$PAGING_OK" -ne 1 ] && [ "$MODE" = "away" ] && [ "$VERDICT" = "Pass" ]; then VERDICT="Needs"; fi
if [ "$REC_OK" -ne 1 ] && want_recording && [ "$VERDICT" = "Pass" ]; then VERDICT="Needs"; fi

CAM_LINES="$(cam_lines_from_proof_file "$PROOF_FILE")"
DISK="$(disk_line)"
DOING="$(doing_line)"

build_msg() {
  local verdict="$1"
  local repair_note="${2:-}"
  cat <<EOF
Asked: ${LABEL}
Doing: ${DOING}${repair_note}
Result: ${verdict}

${PAGING_NOTE}
Recording: $(want_recording && echo ON || echo OFF)
Disk: ${DISK}
${CAM_LINES}
EOF
}

MSG="$(build_msg "$VERDICT")"

if [ "$VERDICT" = "Fail" ] && want_recording && [ "$DRY_RUN" -eq 0 ]; then
  log "Fail — repair pass"
  ensure_recording_on || true
  sleep 3
  outdir="/tmp/snaps/staff-${MODE}-repair-$(date +%Y%m%d-%H%M%S)"
  mkdir -p "$outdir"
  AGENT_DVR="$AGENT_DVR" SNAP_MIN_BYTES="$MIN_SNAP_BYTES" VIDEO_BASE="$VIDEO_BASE" \
  GROW_WAIT_SEC="$GROW_WAIT_SEC" WANT_RECORD="1" OUTDIR="$outdir" SNAP_SH="$SNAP_SH" \
    python3 "$PROOF_PY" >"$PROOF_FILE"
  VERDICT="$(json_get "$PROOF_FILE" overall)"
  mapfile -t PHOTOS < <(photos_from_proof_file "$PROOF_FILE")
  CAM_LINES="$(cam_lines_from_proof_file "$PROOF_FILE")"
  MSG="$(build_msg "$VERDICT" " (repair pass)")"
fi

DETAIL_FILE=$(mktemp)
printf "%s\n" "$MSG" >"$DETAIL_FILE"
write_state "$VERDICT" "$DETAIL_FILE"
rm -f "$DETAIL_FILE"

report_all "$MSG" "${PHOTOS[@]:-}"

log "done mode=$MODE verdict=$VERDICT photos=${#PHOTOS[@]}"
echo "STAFF_MODE_OK site=$SITE_NAME mode=$MODE verdict=$VERDICT"
printf "%s\n" "$MSG"

case "$VERDICT" in
  Pass) exit 0 ;;
  Needs) exit 2 ;;
  *) exit 1 ;;
esac
