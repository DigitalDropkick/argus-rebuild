#!/bin/bash
# BMESS footage retention — keep only last N days unless explicitly flagged/kept.
# Standing order (2026-09-25, Operator): retain 7 days moving forward unless told
# to keep specific clips.
#
# Safe defaults:
#   - Never touch evidence/
#   - Never touch archive/ (legacy deployment archives; manage separately)
#   - Never touch basenames listed in config/keep_clips.list
#   - Log run summary + sample deletions
#   - Report to Operator DM only
#
# Usage:
#   retain_footage.sh              # apply RETAIN_DAYS (default 7)
#   retain_footage.sh --dry-run    # count/estimate only
#   retain_footage.sh --days 7\n
set -euo pipefail

RETAIN_DAYS=7
DRY_RUN=0
VIDEO_BASE="/opt/AgentDVR/Media/WebServerRoot/Media/video"
EVIDENCE_DIR="/opt/AgentDVR/Media/WebServerRoot/Media/evidence"
KEEP_LIST="/home/bmesecurity/.openclaw/workspace/config/keep_clips.list"
LOG_DIR="/home/bmesecurity/.openclaw/workspace/logs"
MANIFEST="${LOG_DIR}/retention_manifest.log"
RUN_LOG="${LOG_DIR}/retention_last_run.log"
LIST_FILE="${LOG_DIR}/retention_delete_list.txt"
LOCK_FILE="/tmp/bmess_retain_footage.lock"

TELEGRAM_TOKEN="REBUILD_TELEGRAM_3_END"
TELEGRAM_CHAT_ID="REBUILD_DM_CHAT_2_END"  # Operator DM only

while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=1; shift ;;
    --days) RETAIN_DAYS="${2:-7}"; shift 2 ;;
    --days=*) RETAIN_DAYS="${1#*=}"; shift ;;
    -h|--help)
      echo "Usage: $0 [--dry-run] [--days N]"; exit 0 ;;
    *) echo "Unknown arg: $1" >&2; exit 2 ;;
  esac
done

if ! [[ "$RETAIN_DAYS" =~ ^[0-9]+$ ]] || [ "$RETAIN_DAYS" -lt 1 ]; then
  echo "RETAIN_DAYS must be a positive integer" >&2
  exit 2
fi

mkdir -p "$LOG_DIR" "$(dirname "$KEEP_LIST")"
touch "$KEEP_LIST" "$MANIFEST"

if [ -f "$LOCK_FILE" ]; then
  old_pid=$(cat "$LOCK_FILE" 2>/dev/null || true)
  if [ -n "${old_pid:-}" ] && kill -0 "$old_pid" 2>/dev/null; then
    echo "Another retention run is active (pid $old_pid); exiting."
    exit 0
  fi
fi
echo $$ > "$LOCK_FILE"
trap 'rm -f "$LOCK_FILE"' EXIT

send_telegram() {
  curl -s -X POST "https://api.telegram.org/bot${TELEGRAM_TOKEN}/sendMessage" \
    -d "chat_id=${TELEGRAM_CHAT_ID}" \
    --data-urlencode "text=$1" \
    --max-time 15 >/dev/null 2>&1 || true
}

START_TS=$(date +'%Y-%m-%d %H:%M:%S %Z')
START_EPOCH=$(date +%s)
DISK_BEFORE=$(df -h /opt/AgentDVR/Media 2>/dev/null | awk 'NR==2{printf "%s used, %s free (%s)", $3,$4,$5}')
DISK_BEFORE_KB=$(df -k /opt/AgentDVR/Media 2>/dev/null | awk 'NR==2{print $4}')

echo "=== retention run $START_TS ===" | tee "$RUN_LOG"
echo "retain_days=$RETAIN_DAYS dry_run=$DRY_RUN video_base=$VIDEO_BASE" | tee -a "$RUN_LOG"
echo "disk_before=$DISK_BEFORE" | tee -a "$RUN_LOG"

# Build delete list with find (fast). Exclude archive + evidence.
# Media types: recordings + sidecar thumbs/grabs.
: > "$LIST_FILE"
find "$VIDEO_BASE" \
  -mindepth 1 -maxdepth 3 -type f \
  \( -name '*.mkv' -o -name '*.mp4' -o -name '*.avi' -o -name '*.jpg' -o -name '*.jpeg' -o -name '*.png' \) \
  ! -path '*/archive/*' \
  ! -path '*/evidence/*' \
  -mtime +"$RETAIN_DAYS" \
  -print0 2>/dev/null \
  | sort -z \
  > "${LIST_FILE}.raw" || true

# Filter protected basenames from keep list / evidence
PROTECTED=$(mktemp)
{
  if [ -d "$EVIDENCE_DIR" ]; then
    find "$EVIDENCE_DIR" -type f -printf '%f\n' 2>/dev/null || true
  fi
  if [ -s "$KEEP_LIST" ]; then
    sed -E 's/#.*$//; s/^[[:space:]]+//; s/[[:space:]]+$//; /^$/d' "$KEEP_LIST" | while read -r line; do
      basename "$line"
    done
  fi
} | sort -u > "$PROTECTED"

SKIP_PROTECTED=0
if [ -s "$PROTECTED" ]; then
  # Keep only non-protected paths
  : > "$LIST_FILE"
  while IFS= read -r -d '' path; do
    base=$(basename "$path")
    if grep -Fxq "$base" "$PROTECTED"; then
      SKIP_PROTECTED=$((SKIP_PROTECTED + 1))
      continue
    fi
    printf '%s\0' "$path" >> "$LIST_FILE"
  done < "${LIST_FILE}.raw"
else
  mv "${LIST_FILE}.raw" "$LIST_FILE"
fi
rm -f "${LIST_FILE}.raw" "$PROTECTED"

# Counts / bytes estimate without loading everything into bash arrays
CANDIDATES=$(tr -cd '\0' < "$LIST_FILE" | wc -c)
# portable count of null-separated entries:
CANDIDATES=$(grep -z -c '^' "$LIST_FILE" 2>/dev/null || echo 0)
BYTES_EST=0
if [ "${CANDIDATES:-0}" -gt 0 ]; then
  # stat sizes via xargs; may take a bit but far faster than per-file shell loops for delete
  BYTES_EST=$(cat "$LIST_FILE" | sudo xargs -0 -r stat -c%s 2>/dev/null | awk '{s+=$1} END{printf "%.0f", s+0}')
fi
BYTES_GB=$(awk -v b="${BYTES_EST:-0}" 'BEGIN{printf "%.1f", b/1024/1024/1024}')

echo "candidates=$CANDIDATES est_gb=$BYTES_GB protected_skipped=$SKIP_PROTECTED" | tee -a "$RUN_LOG"
echo "[$START_TS] RETENTION begin days=$RETAIN_DAYS dry_run=$DRY_RUN candidates=$CANDIDATES est_gb=$BYTES_GB protected_skipped=$SKIP_PROTECTED disk_before=$DISK_BEFORE" >> "$MANIFEST"

SAMPLE=$(cat "$LIST_FILE" | tr '\0' '\n' | head -8 | xargs -r -n1 basename 2>/dev/null | sed 's/^/• /' || true)

if [ "${CANDIDATES:-0}" -eq 0 ]; then
  MSG="👁️ Footage retention
Keep window: last ${RETAIN_DAYS} days
Nothing older than ${RETAIN_DAYS} days to remove.
Disk: ${DISK_BEFORE}"
  echo "nothing_to_do" | tee -a "$RUN_LOG"
  echo "[$(date +'%Y-%m-%d %H:%M:%S %Z')] nothing to do" >> "$MANIFEST"
  send_telegram "$MSG"
  exit 0
fi

if [ "$DRY_RUN" -eq 1 ]; then
  MSG="👁️ Footage retention DRY-RUN
Keep window: last ${RETAIN_DAYS} days
Would remove: ${CANDIDATES} files (~${BYTES_GB} GB)
Protected skipped: ${SKIP_PROTECTED}
Disk now: ${DISK_BEFORE}
${SAMPLE}"
  echo "dry_run_complete" | tee -a "$RUN_LOG"
  echo "[$(date +'%Y-%m-%d %H:%M:%S %Z')] DRY-RUN candidates=$CANDIDATES est_gb=$BYTES_GB" >> "$MANIFEST"
  send_telegram "$MSG"
  exit 0
fi

# Actual delete via sudo xargs (root-owned AgentDVR files)
# Use rm -f; continue on individual errors
set +e
cat "$LIST_FILE" | sudo xargs -0 -r rm -f --
RM_STATUS=$?
set -e

# Also drop empty leftover is unnecessary

DISK_AFTER=$(df -h /opt/AgentDVR/Media 2>/dev/null | awk 'NR==2{printf "%s used, %s free (%s)", $3,$4,$5}')
DISK_AFTER_KB=$(df -k /opt/AgentDVR/Media 2>/dev/null | awk 'NR==2{print $4}')
FREED_KB=$(( DISK_AFTER_KB - DISK_BEFORE_KB ))
if [ "$FREED_KB" -lt 0 ]; then FREED_KB=0; fi
FREED_GB=$(awk -v b="$FREED_KB" 'BEGIN{printf "%.1f", b/1024/1024}')

REMAIN_OLD=$(find "$VIDEO_BASE" -mindepth 1 -maxdepth 2 -type f -name '*.mkv' ! -path '*/archive/*' -mtime +"$RETAIN_DAYS" 2>/dev/null | wc -l)
END_TS=$(date +'%Y-%m-%d %H:%M:%S %Z')
ELAPSED=$(( $(date +%s) - START_EPOCH ))

SUMMARY="deleted_candidates=$CANDIDATES freed_gb=$FREED_GB remain_old_mkv=$REMAIN_OLD rm_status=$RM_STATUS elapsed_s=$ELAPSED disk_after=$DISK_AFTER"
echo "$SUMMARY" | tee -a "$RUN_LOG"
echo "[$END_TS] $SUMMARY" >> "$MANIFEST"
echo "==========================================" >> "$MANIFEST"

MSG="👁️ Footage retention applied
Keep window: last ${RETAIN_DAYS} days
Removed: ${CANDIDATES} files
Space freed: ~${FREED_GB} GB (est target ${BYTES_GB} GB)
Protected skipped: ${SKIP_PROTECTED}
Old mkv remaining: ${REMAIN_OLD}
Disk before: ${DISK_BEFORE}
Disk after: ${DISK_AFTER}
Daily cron: 3:15 AM
Keep list: config/keep_clips.list
${SAMPLE}"

send_telegram "$MSG"
exit 0
