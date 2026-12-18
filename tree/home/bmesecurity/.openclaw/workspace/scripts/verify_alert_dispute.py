#!/usr/bin/env python3
"""Verify disputed motion alerts independently.

Standing order (Operator 2026-10-04):
When anyone says false alarm / false positive / wrong alert (or similar):
  1) Do NOT accept that claim as truth.
  2) Capture 5 snapshots of the camera, 5 seconds apart.
  3) Compare all 5 frames to each other + the alert frame + known baseline/FP library.
  4) Issue an independent verdict: confirmed_human | verified_false_alarm | uncertain.
  5) Diagnostics/output go to Operator DM only — never BMESS group.
  6) Only after verification, update /learn + reference_library placement.

Usage:
  python3 scripts/verify_alert_dispute.py
  python3 scripts/verify_alert_dispute.py --oid 16
  python3 scripts/verify_alert_dispute.py --oid 16 --claim false_alarm
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import time
import urllib.request
from datetime import datetime
from pathlib import Path

WORKSPACE = Path("/home/bmesecurity/.openclaw/workspace")
REF = WORKSPACE / "reference_library"
LAST_ALERTS = REF / "last_alerts.json"
AGENT = os.environ.get("AGENT_DVR", "http://localhost:8090")
OUT_ROOT = WORKSPACE / "tmp" / "alert_verify"


def grab(oid: int, dest: Path, size: str = "1280x720") -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    urls = [
        f"{AGENT}/grab.jpg?oid={oid}&ot=2&size={size}",
        f"{AGENT}/grab.jpg?oid={oid}&ot=2",
    ]
    last_err = None
    for url in urls:
        try:
            with urllib.request.urlopen(url, timeout=15) as r:
                data = r.read()
            if len(data) >= 3000:
                dest.write_bytes(data)
                return dest
        except Exception as e:
            last_err = e
            continue
    raise RuntimeError(f"failed to grab oid={oid}: {last_err}")


def load_target(oid):
    if not LAST_ALERTS.exists():
        raise SystemExit("no last_alerts.json")
    alerts = json.loads(LAST_ALERTS.read_text())
    if oid is not None:
        key = str(oid)
        if key not in alerts:
            raise SystemExit(f"no recent alert for oid {oid}")
        rec = dict(alerts[key])
        rec["_oid"] = key
        return rec
    items = []
    for k, v in alerts.items():
        vv = dict(v)
        vv["_oid"] = str(k)
        items.append(vv)
    if not items:
        raise SystemExit("recent alerts empty")
    items.sort(key=lambda x: x.get("ts") or "", reverse=True)
    return items[0]


def ensure_cam_dirs(oid: str) -> Path:
    base = REF / f"camera_{oid}"
    for sub in ("normal_baseline", "known_false_positives", "confirmed_anomalies"):
        (base / sub).mkdir(parents=True, exist_ok=True)
    return base


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--oid", type=int, default=None)
    ap.add_argument("--claim", default="false_alarm")
    ap.add_argument("--interval", type=float, default=5.0)
    ap.add_argument("--count", type=int, default=5)
    args = ap.parse_args()

    rec = load_target(args.oid)
    oid = str(rec.get("_oid"))
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out = OUT_ROOT / f"oid{oid}_{stamp}"
    out.mkdir(parents=True, exist_ok=True)

    meta = {
        "oid": oid,
        "claim": args.claim,
        "alert": rec,
        "started": datetime.now().isoformat(timespec="seconds"),
        "snaps": [],
        "note": "Independent verify — operator claim is evidence, not verdict",
        "routing": "Operator DM only; never BMESS group diagnostics",
    }

    alert_path = rec.get("frame_path")
    if alert_path and os.path.exists(alert_path):
        shutil.copy2(alert_path, out / "alert_frame.jpg")

    cam_dir = ensure_cam_dirs(oid)
    for label, src_name in (
        ("baseline", "normal_baseline"),
        ("false_pos", "known_false_positives"),
        ("anomalies_lib", "confirmed_anomalies"),
    ):
        src = cam_dir / src_name
        dst = out / label
        dst.mkdir(exist_ok=True)
        if src.exists():
            for p in sorted(src.glob("*"))[:12]:
                if p.is_file():
                    shutil.copy2(p, dst / p.name)

    for i in range(1, args.count + 1):
        dest = out / f"snap_{i}.jpg"
        grab(int(oid), dest)
        meta["snaps"].append({
            "i": i,
            "path": str(dest),
            "bytes": dest.stat().st_size,
            "ts": datetime.now().isoformat(timespec="seconds"),
        })
        if i < args.count:
            time.sleep(args.interval)

    verdict = {
        "status": "captures_ready",
        "oid": oid,
        "claim": args.claim,
        "outdir": str(out),
        "snap_count": len(meta["snaps"]),
        "interval_s": args.interval,
        "alert_description": rec.get("description"),
        "alert_confidence": rec.get("confidence"),
        "alert_ts": rec.get("ts"),
        "instructions_for_argus": [
            "Compare alert_frame.jpg + snap_1..N",
            "Recheck baseline/ and false_pos/",
            "Do not accept operator false-alarm claim without visual proof",
            "Verdict must be confirmed_human | verified_false_alarm | uncertain",
            "Send diagnostics to Operator DM only",
        ],
    }
    (out / "capture_complete.json").write_text(json.dumps(verdict, indent=2) + chr(10))
    (out / "meta.json").write_text(json.dumps(meta, indent=2) + chr(10))
    print(json.dumps(verdict, indent=2))


if __name__ == "__main__":
    main()
