#!/bin/bash
# One-shot: snapshot all 6 cams -> contact sheet JPEG -> Telegram. Removes its own cron line. Created 2026-12-12 at Operator's request.
# Usage: snap_once.sh [chat_id] (default BMESS group)
cd /home/bmesecurity/.openclaw/workspace
CHAT="${1:-REBUILD_GROUP_CHAT_1_END}"
TOKEN=$(grep -o 'TELEGRAM_TOKEN="[^"]*"' scripts/staff_mode.sh | head -1 | sed -E 's/.*:-([^}]*)\}.*/\1/')
[ -z "$TOKEN" ] && TOKEN=$(sed -nE 's/.*TELEGRAM_TOKEN="\$\{TELEGRAM_TOKEN:-([^}]*)\}".*/\1/p' scripts/staff_mode.sh | head -1)
export LD_LIBRARY_PATH=/opt/AgentDVR/ffmpeg7/lib
D=/tmp/snap_once; mkdir -p $D; rm -f $D/*.jpg
OIDS="12 13 14 15 16 11"; ARGS=""; FC=""; i=0
for o in $OIDS; do
  curl -s -m 10 -o $D/c$o.jpg "http://localhost:8090/grab.jpg?oid=$o&size=640x360"
  ARGS="$ARGS -i $D/c$o.jpg"; FC="$FC[$i:v]scale=640:360[s$i];"; i=$((i+1))
done
FC="$FC[s0][s1][s2]hstack=3[r1];[s3][s4][s5]hstack=3[r2];[r1][r2]vstack=2"
OUT=workspace_snap_once.jpg
/opt/AgentDVR/ffmpeg7/bin/ffmpeg -y -loglevel error $ARGS -filter_complex "$FC" -frames:v 1 -q:v 4 $D/$OUT
CAP="Scheduled camera check $(date '+%a %-I:%M %p'): all 6 cams"
for try in 1 2 3; do
  R=$(curl -s -m 60 -o /dev/null -w '%{http_code}' -F chat_id=$CHAT -F photo=@$D/$OUT -F caption="$CAP" "https://api.telegram.org/bot$TOKEN/sendPhoto")
  echo "[$(date '+%F %T')] snap_once: try $try chat=$CHAT http=$R" >> logs/snap_once.log
  [ "$R" = "200" ] && break
  sleep 5
done
crontab -l | grep -v 'snap_once.sh' | crontab -
echo "[$(date '+%F %T')] snap_once: done, cron line removed" >> logs/snap_once.log
