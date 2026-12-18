#!/bin/bash
# Disk space alert for Argus — pings Telegram when / hits 80%+
THRESHOLD=80
USED=$(df / | tail -1 | awk '{print $5}' | tr -d '%')
AVAIL=$(df -h / | tail -1 | awk '{print $4}')
USED_H=$(df -h / | tail -1 | awk '{print $3}')
SIZE=$(df -h / | tail -1 | awk '{print $2}')

STATE_FILE=/tmp/.disk-alert-state
LAST_ALERT=0
[ -f "$STATE_FILE" ] && LAST_ALERT=$(cat "$STATE_FILE")
NOW=$(date +%s)
COOLDOWN=14400  # 4 hours between alerts

if [ "$USED" -ge "$THRESHOLD" ]; then
  if [ $((NOW - LAST_ALERT)) -gt $COOLDOWN ]; then
    BOT_TOKEN='REBUILD_TELEGRAM_3_END'
    CHAT_ID='REBUILD_DM_CHAT_2_END'
    MSG="⚠️ Argus disk ${USED}%25 full (${USED_H}/${SIZE}, only ${AVAIL} free). Time to offload before he goes blind."
    curl -s -X POST "https://api.telegram.org/bot${BOT_TOKEN}/sendMessage" \
      -d "chat_id=${CHAT_ID}" \
      -d "text=${MSG}" > /dev/null
    echo "$NOW" > "$STATE_FILE"
  fi
fi
