#!/bin/bash
# Watches for connection to Opal/BMESS network (192.168.8.x)
# Sends Telegram DM to Operator the first time it detects a genuine switch.
# Debounce: only clears the flag (and re-arms notification) if off BMESS for >30s.
# This prevents false triggers from brief DHCP renewal flickers (1-4s).

FLAG="/tmp/bmess_network_notified"
OFF_SINCE="/tmp/bmess_off_since"
GATEWAY=$(ip route | grep default | awk '{print $3}' | head -1)
IFACE=$(ip route | grep default | awk '{print $5}' | head -1)

if [[ "$GATEWAY" == 192.168.8.* ]]; then
    # On BMESS — clear the off-since timer
    rm -f "$OFF_SINCE"
    if [ ! -f "$FLAG" ]; then
        touch "$FLAG"
        curl -s -X POST "https://api.telegram.org/botREBUILD_TELEGRAM_3_END/sendMessage" \
            -d "chat_id=REBUILD_DM_CHAT_2_END" \
            -d "text=👁️ Back on the BMESS network. Gateway: ${GATEWAY} via ${IFACE}. Cameras should be reachable." \
            --max-time 10 > /dev/null 2>&1
    fi
else
    # Not on BMESS — only clear the flag if we've been off for >30 seconds
    if [ ! -f "$OFF_SINCE" ]; then
        # First time we noticed — record the timestamp
        date +%s > "$OFF_SINCE"
    else
        OFF_TS=$(cat "$OFF_SINCE")
        NOW=$(date +%s)
        ELAPSED=$(( NOW - OFF_TS ))
        if [ "$ELAPSED" -ge 30 ]; then
            # Been off BMESS for 30+ seconds — this is real, re-arm notification
            rm -f "$FLAG"
        fi
    fi
fi
