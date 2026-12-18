#!/usr/bin/env python3
import argparse
import json
from datetime import datetime
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--state", required=True)
ap.add_argument("--site", required=True)
ap.add_argument("--mode", required=True)
ap.add_argument("--label", required=True)
ap.add_argument("--source", required=True)
ap.add_argument("--verdict", required=True)
ap.add_argument("--detail-file", required=True)
ap.add_argument("--paging", required=True)
ap.add_argument("--recording", required=True)
args = ap.parse_args()
detail = ""
if args.detail_file:
    detail = Path(args.detail_file).read_text(encoding="utf-8", errors="replace")
data = {
    "site": args.site,
    "mode": args.mode,
    "label": args.label,
    "source": args.source,
    "verdict": args.verdict,
    "detail": detail,
    "ts": datetime.now().isoformat(timespec="seconds"),
    "paging": args.paging,
    "recording": args.recording,
}
Path(args.state).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
print(args.state)
