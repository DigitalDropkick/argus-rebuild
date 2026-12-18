#!/usr/bin/env bash
# snap.sh - Argus camera snapshot helper
# Auto-discovers LIVE connected Agent DVR cameras and rejects blank placeholders.
#
# Usage:
#   snap.sh                       # all live slot cams (cam1a cam1b cam2 cam3 cam4)
#   snap.sh cam1                  # named camera
#   snap.sh cam1 /tmp/x.jpg       # custom output path
#   snap.sh cam1 - thumb          # thumbnail to stdout
#   snap.sh --json                # discovered cam map as JSON
#   snap.sh --all-objects         # include every connected camera object
#
set -euo pipefail
AGENT_DVR="${AGENT_DVR:-http://localhost:8090}"
MIN_BYTES="${SNAP_MIN_BYTES:-5000}"
INCLUDE_ALL="${SNAP_INCLUDE_ALL:-0}"

# Aliases come from config/camera_numbering.json (locked 2026-10-12):
#   cam1a=OID12 Dual A, cam1b=OID13 Dual B, cam2=OID14, cam3=OID15, cam4=OID16 Argus Cam
# Retired: OID11 (old cam3 @ .10). Stale blanks: OID 4/5/6/7.

if [[ "${1:-}" == "--all-objects" ]]; then INCLUDE_ALL=1; shift; fi

discover_cams() {
  INCLUDE_ALL="$INCLUDE_ALL" python3 - <<'PY'
import json, urllib.request, os, sys
agent = os.environ.get("AGENT_DVR", "http://localhost:8090")
include_all = os.environ.get('INCLUDE_ALL', '0') == '1'
# Slot map comes from config/camera_numbering.json (locked 2026-10-12).
# Aliases: cam1a, cam1b, cam2, cam3, cam4. Retired OIDs are never snapped.
preferred = {}
retired = set()
try:
    _cfg = json.load(open(os.environ.get("CAM_NUMBERING") or os.path.expanduser("~/.openclaw/workspace/config/camera_numbering.json")))
    for _s in _cfg["slots"]:
        preferred["cam" + str(_s["slot"])] = int(_s["oid"])
    retired = {int(r["oid"]) for r in _cfg.get("retired", [])}
except Exception as e:
    print("WARN: camera_numbering.json unreadable (%s) - falling back to built-in map" % e, file=sys.stderr)
    preferred = {"cam1a": 12, "cam1b": 13, "cam2": 14, "cam3": 15, "cam4": 16}
    retired = {11}
# 2026-12-09 (Nick, standing): Camera 5 (OID 11, the den view) is always included in snapshot sets.
# Not a locked slot in camera_numbering.json; added here only so snaps include it.
preferred["cam5"] = 11
retired.discard(11)
try:
    with urllib.request.urlopen(agent + "/command.cgi?cmd=getObjects", timeout=8) as r:
        data = json.loads(r.read().decode())
except Exception as e:
    print("discover failed: %s" % e, file=sys.stderr)
    sys.exit(2)
live_by_oid = {}
for obj in data.get("objectList", []):
    if obj.get("typeID") != 2:
        continue
    oid = obj.get("id")
    name = obj.get("name") or ("Camera %s" % oid)
    d = obj.get("data") or {}
    # Require true stream connection, not just Agent object online flag
    connected = bool(d.get("connected"))
    w = int(d.get("width") or 640)
    h = int(d.get("height") or 360)
    if not connected or oid in retired:
        continue
    live_by_oid[oid] = (name, w, h)
rows = []
used = set()
for alias, oid in preferred.items():
    if oid in live_by_oid:
        name, w, h = live_by_oid[oid]
        rows.append((alias, oid, name, "%sx%s" % (w, h)))
        used.add(oid)
if include_all:
    idx = 1
    for oid, (name, w, h) in sorted(live_by_oid.items()):
        if oid in used:
            continue
        while True:
            alias = "cam%s" % idx
            if not any(alias == r[0] for r in rows):
                break
            idx += 1
        rows.append((alias, oid, name, "%sx%s" % (w, h)))
        idx += 1
for alias, oid, name, res in rows:
    print("%s|%s|%s|%s" % (alias, oid, name, res))
PY
}

is_blank_jpeg() {
  local f="$1"
  [[ -f "$f" ]] || return 0
  local sz
  sz=$(stat -c%s "$f" 2>/dev/null || echo 0)
  if (( sz < MIN_BYTES )); then
    return 0
  fi
  python3 - "$f" <<'PY'
import sys
from PIL import Image
p = sys.argv[1]
im = Image.open(p).convert("L")
px = list(im.getdata())
mean = sum(px) / len(px)
sys.exit(0 if mean > 245 else 1)
PY
}

grab_one() {
  local name="$1" out="$2" mode="${3:-full}"
  local meta oid res url tries=0
  meta=$(discover_cams | awk -F'|' -v n="$name" '$1==n{print; exit}')
  [[ -n "$meta" ]] || { echo "unknown or offline camera: $name" >&2; return 2; }
  oid=$(echo "$meta" | cut -d'|' -f2)
  res=$(echo "$meta" | cut -d'|' -f4)
  url="${AGENT_DVR}/grab.jpg?oid=${oid}&ot=2"
  [[ "$mode" == "full" ]] && url="${url}&size=${res}"
  if [[ "$out" == "-" ]]; then
    curl -fsS "$url"
    return 0
  fi
  # retry a few times - Agent DVR can report connected before first decoded frame
  while (( tries < 5 )); do
    curl -fsS -o "$out" "$url" || true
    if [[ -f "$out" ]] && ! is_blank_jpeg "$out"; then
      echo "$out"
      return 0
    fi
    tries=$((tries+1))
    sleep 1
  done
  echo "BLANK_FRAME oid=$oid file=$out" >&2
  return 3
}

cam="${1:-all}"; out="${2:-}"; mode="${3:-full}"

if [[ "$cam" == "--json" ]]; then
  discover_cams | python3 -c 'import sys,json
rows=[]
for line in sys.stdin:
    a,o,n,r=line.strip().split("|",3)
    rows.append({"alias":a,"oid":int(o),"name":n,"res":r})
print(json.dumps(rows, indent=2))'
  exit 0
fi

if [[ "$cam" == "all" ]]; then
  mkdir -p /tmp/snaps
  ts="$(date +%Y%m%d-%H%M%S)"
  fail=0
  ok=0
  while IFS='|' read -r name oid cname res; do
    dest="/tmp/snaps/${name}-${ts}.jpg"
    if grab_one "$name" "$dest" "$mode"; then
      ok=$((ok+1))
    else
      fail=$((fail+1))
      rm -f "$dest"
    fi
  done < <(discover_cams)
  echo "snap_summary ok=$ok fail=$fail ts=$ts" >&2
  (( ok > 0 )) || exit 4
  exit 0
fi

[[ -z "$out" ]] && { mkdir -p /tmp/snaps; out="/tmp/snaps/${cam}-$(date +%Y%m%d-%H%M%S).jpg"; }
grab_one "$cam" "$out" "$mode"
