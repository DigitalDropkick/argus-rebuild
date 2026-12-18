#!/bin/bash
# agentdvr_watchdog.sh — Auto-reconnect cameras that drop from Agent DVR
# Runs every 5 minutes via cron

BOT="REBUILD_TELEGRAM_3_END"
CHAT="REBUILD_DM_CHAT_2_END"
ALERT_COOLDOWN="/tmp/agentdvr_alert_cooldown"

CAMERA_OIDS="4 5 6 7"
RECONNECTED=""

for OID in $CAMERA_OIDS; do
  # Try to grab a frame
  SNAP=$(curl -s "http://localhost:8090/grab.jpg?oid=${OID}&ot=2" -o /tmp/wd_cam${OID}.jpg -w "%{http_code}" 2>/dev/null)
  SIZE=$(stat -c%s /tmp/wd_cam${OID}.jpg 2>/dev/null || echo 0)

  if [ "$SIZE" -lt 1000 ]; then
    # Camera dropped — kick reconnect
    curl -s "http://localhost:8090/command.cgi?cmd=disconnect&oid=${OID}&ot=2" > /dev/null
    sleep 2
    curl -s "http://localhost:8090/command.cgi?cmd=connect&oid=${OID}&ot=2" > /dev/null
    RECONNECTED="${RECONNECTED} OID${OID}"
  fi
done

# Alert if any cameras were reconnected (1hr cooldown)
if [ -n "$RECONNECTED" ]; then
  NOW=$(date +%s)
  LAST=$(cat "$ALERT_COOLDOWN" 2>/dev/null || echo 0)
  if [ $(( NOW - LAST )) -gt 3600 ]; then
    curl -s -X POST "https://api.telegram.org/bot${BOT}/sendMessage" \
      -d "chat_id=${CHAT}" \
      -d "text=👁️ Argus auto-reconnected cameras:${RECONNECTED} — back online." \
      --max-time 10 > /dev/null
    echo "$NOW" > "$ALERT_COOLDOWN"
  fi
fi
