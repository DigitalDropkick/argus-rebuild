#!/bin/bash
# location_reminder.sh - fires at Argus boot, group chat only, no direct Operator ping
TELEGRAM_TOKEN="REBUILD_TELEGRAM_3_END"
TELEGRAM_CHAT="REBUILD_GROUP_CHAT_1_END"
curl -s -X POST "https://api.telegram.org/bot/sendMessage" --data-urlencode "chat_id=" --data-urlencode "text=Argus is online and ready. Please confirm camera zones." > /dev/null 2>&1
