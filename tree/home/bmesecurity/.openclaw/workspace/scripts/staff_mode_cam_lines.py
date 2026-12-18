#!/usr/bin/env python3
import json
import sys
from pathlib import Path

data = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
lines = []
for c in data.get("cameras") or []:
    bits = []
    bits.append("up" if c.get("connected") else "DOWN")
    bits.append("picture ok" if c.get("snap_ok") else "no picture")
    g = c.get("growing")
    if g is True:
        bits.append("disk writing")
    elif g is False:
        bits.append("disk NOT writing")
    mark = "OK" if c.get("pass") else "FAIL"
    lines.append(f"* {c.get('alias')} / {c.get('name')}: {mark} - {', '.join(bits)}")
print("\n".join(lines) if lines else "* No camera objects returned")
