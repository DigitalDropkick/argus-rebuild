#!/usr/bin/env python3
import json
import sys
from pathlib import Path

path = Path(sys.argv[1])
key = sys.argv[2]
data = json.loads(path.read_text(encoding="utf-8"))
if key == "photos_lines":
    for p in data.get("photos") or []:
        if p:
            print(p)
elif key == "photos":
    print("\n".join(data.get("photos") or []))
else:
    val = data.get(key, "")
    print(val if val is not None else "")
