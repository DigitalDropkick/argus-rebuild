#!/usr/bin/env bash
set -euo pipefail

export DISPLAY=:0
export XAUTHORITY=/home/bmesecurity/.Xauthority
URL='http://localhost:8090/?viewIndex=0#Live'
LOG=/tmp/firefox.log
SHOT=/tmp/argus_screen.png
OUT=/home/bmesecurity/.openclaw/workspace/argus_screen.png

# Prefer deb firefox
if [[ -x /usr/bin/firefox ]]; then
  FF=/usr/bin/firefox
elif [[ -x /snap/bin/firefox ]]; then
  FF=/snap/bin/firefox
else
  FF=$(command -v firefox)
fi

pkill -9 -f '[f]irefox' 2>/dev/null || true
pkill -9 -f '[c]hromium' 2>/dev/null || true
pkill -9 -f '[c]hrome' 2>/dev/null || true
sleep 2

nohup "$FF" --no-remote --maximized "$URL" >"$LOG" 2>&1 &
echo "launched pid=$! ff=$FF"
sleep 12

# Close software updater if present
while read -r wid _rest; do
  [[ -n "${wid:-}" ]] || continue
  wmctrl -i -c "$wid" 2>/dev/null || true
done < <(wmctrl -l | grep -iE 'software|update' || true)

FFWID=$(wmctrl -l | grep -i firefox | awk '{print $1}' | head -1 || true)
echo "FFWID=${FFWID:-none}"
if [[ -n "${FFWID:-}" ]]; then
  wmctrl -i -a "$FFWID" || true
  wmctrl -i -r "$FFWID" -b add,maximized_vert,maximized_horz || true
  sleep 1
  xdotool mousemove 960 45 click 1
  sleep 0.3
  xdotool key ctrl+a
  sleep 0.2
  xdotool type --clearmodifiers --delay 25 "$URL"
  sleep 0.3
  xdotool key Return
  sleep 8
  wmctrl -i -a "$FFWID" || true
  wmctrl -i -r "$FFWID" -b add,maximized_vert,maximized_horz || true
fi

scrot "$SHOT"
cp "$SHOT" "$OUT"
echo "shot=$OUT"
ls -la "$SHOT" "$OUT"
wmctrl -l || true
pgrep -af firefox | head -5 || true
