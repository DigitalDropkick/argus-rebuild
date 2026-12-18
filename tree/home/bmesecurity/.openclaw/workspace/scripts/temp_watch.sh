#!/bin/bash
# temp_watch.sh — Thermal monitor for Argus
# Cron: every 5 min normally
# At 95°C: spawns a 2-min internal loop, tracks consecutive streak
# Streak 10 → alert Operator | Streak 15 → warn all + screen | Streak 16 → shutdown

BOT="REBUILD_TELEGRAM_3_END"
ADDAM="REBUILD_DM_CHAT_2_END"
GROUP="REBUILD_GROUP_CHAT_1_END"

STREAK_FILE="/tmp/argus_heat_streak"
LOOP_PID_FILE="/tmp/argus_heat_loop.pid"
ALERT_SENT_FILE="/tmp/argus_heat_alert_sent"
WARN_SENT_FILE="/tmp/argus_heat_warn_sent"
COOLDOWN_81="/tmp/temp_alert_cooldown_81"

get_temp() {
  cat /sys/class/thermal/thermal_zone*/temp 2>/dev/null | \
    awk 'BEGIN{max=0} {t=$1/1000; if(t>max)max=t} END{printf "%.0f", max}'
}

send_msg() {
  curl -s -X POST "https://api.telegram.org/bot${BOT}/sendMessage" \
    -d "chat_id=$1" \
    --data-urlencode "text=$2" \
    --max-time 10 >/dev/null
}

screen_warn() {
  sudo -u bmesecurity bash -c "
    WAYLAND_DISPLAY=wayland-0 XDG_RUNTIME_DIR=/run/user/1000 \
    DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus \
    notify-send -u critical -t 60000 '🔴 ARGUS THERMAL WARNING' '$1' 2>/dev/null
  " &
}

heat_check() {
  local TEMP=$(get_temp)
  [ -z "$TEMP" ] && return

  if [ "$TEMP" -ge 95 ]; then
    STREAK=$(cat "$STREAK_FILE" 2>/dev/null || echo 0)
    STREAK=$(( STREAK + 1 ))
    echo "$STREAK" > "$STREAK_FILE"

    # Check 10 — alert Operator
    if [ "$STREAK" -eq 10 ] && [ ! -f "$ALERT_SENT_FILE" ]; then
      send_msg "$ADDAM" "🔴 Argus has been at ${TEMP}°C for 20 minutes straight. Watching closely — will shut down if it doesn't drop."
      touch "$ALERT_SENT_FILE"
    fi

    # Check 15 — final warning to all channels + screen
    if [ "$STREAK" -eq 15 ] && [ ! -f "$WARN_SENT_FILE" ]; then
      MSG="⚠️ ARGUS SHUTDOWN IMMINENT — ${TEMP}°C sustained for 30 minutes. Shutting down in ~2 minutes unless temp drops."
      send_msg "$ADDAM" "$MSG"
      send_msg "$ADDAM" "$MSG"
      screen_warn "${TEMP}°C for 30 min — SHUTDOWN IN ~2 MINUTES"
      touch "$WARN_SENT_FILE"
    fi

    # Check 16 — shut it down
    if [ "$STREAK" -ge 16 ]; then
      MSG="🔴 ARGUS SHUTTING DOWN — ${TEMP}°C sustained too long. Scheduling auto-restart in 15 minutes."
      send_msg "$ADDAM" "$MSG"
      send_msg "$ADDAM" "$MSG"
      screen_warn "SHUTTING DOWN NOW — ${TEMP}°C. Auto-restart in 15 min."
      # Schedule RTC wake in 15 minutes
      rtcwake -m no -s 900 2>/dev/null || true
      sleep 5
      shutdown -h now "Argus thermal shutdown: ${TEMP}°C"
    fi

  else
    # Temp dropped — reset streak
    STREAK=$(cat "$STREAK_FILE" 2>/dev/null || echo 0)
    if [ "$STREAK" -ge 10 ]; then
      send_msg "$ADDAM" "✅ Argus cooled to ${TEMP}°C — crisis averted. Resuming normal monitoring."
    fi
    echo "0" > "$STREAK_FILE"
    rm -f "$ALERT_SENT_FILE" "$WARN_SENT_FILE"

    # Kill 2-min loop if running
    if [ -f "$LOOP_PID_FILE" ]; then
      kill "$(cat "$LOOP_PID_FILE")" 2>/dev/null
      rm -f "$LOOP_PID_FILE"
    fi
  fi
}

# ── Main ────────────────────────────────────────────────────────────────────

# Handle --heat-loop flag (internal 2-min loop process)
if [ "$1" = "--heat-loop" ]; then
  while true; do
    sleep 120
    # Exit loop if no longer needed (temp dropped, PID file gone)
    [ ! -f "$LOOP_PID_FILE" ] && exit 0
    heat_check
  done
fi

# Normal cron entry point
TEMP=$(get_temp)
[ -z "$TEMP" ] && exit 0

# 90°C — alert Operator immediately (5-min cooldown)
if [ "$TEMP" -ge 90 ] && [ "$TEMP" -lt 95 ]; then
  NOW=$(date +%s)
  LAST=$(cat "$COOLDOWN_81" 2>/dev/null || echo 0)
  if [ $(( NOW - LAST )) -gt 300 ]; then
    send_msg "$ADDAM" "🟠 Argus temp: ${TEMP}°C — above 90°C, check airflow!"
    echo "$NOW" > "$COOLDOWN_81"
  fi
fi

# 95°C — start 2-min loop if not already running, then do first heat check
if [ "$TEMP" -ge 95 ]; then
  if [ ! -f "$LOOP_PID_FILE" ] || ! kill -0 "$(cat "$LOOP_PID_FILE")" 2>/dev/null; then
    # Start background 2-min loop
    bash "$0" --heat-loop &
    echo $! > "$LOOP_PID_FILE"
    send_msg "$ADDAM" "🔴 Argus hit ${TEMP}°C — switching to 2-minute checks. Streak timer started."
  fi
  heat_check
fi

# Back in safe zone — send recovery notice if we were previously warned
if [ "$TEMP" -le 75 ]; then
  LAST=$(cat "$COOLDOWN_81" 2>/dev/null || echo 0)
  NOW=$(date +%s)
  if [ $(( NOW - LAST )) -lt 3600 ] && [ "$LAST" -gt 0 ]; then
    send_msg "$ADDAM" "✅ Argus temp back to ${TEMP}°C — all good."
    rm -f "$COOLDOWN_81"
  fi
fi
