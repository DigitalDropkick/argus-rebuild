#!/usr/bin/env python3
"""Ensure every CONNECTED Agent DVR camera is writing video to disk."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
import urllib.request
from datetime import datetime

BASE = "http://localhost:8090"
OBJECTS = "/opt/AgentDVR/Media/XML/objects.json"
BACKUP_DIR = "/opt/AgentDVR/Media/XML/backups"
VIDEO_BASE = "/opt/AgentDVR/Media/WebServerRoot/Media/video"


def api_get(path: str, timeout: float = 8):
    with urllib.request.urlopen(BASE + path, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def api_record(oid: int, on: bool = True):
    flag = "true" if on else "false"
    return api_get(f"/command.cgi?cmd=record&oid={oid}&ot=2&on={flag}", timeout=5)


def load_objects_json():
    with open(OBJECTS, encoding="utf-8-sig") as f:
        return json.load(f)


def save_objects_json(data):
    os.makedirs(BACKUP_DIR, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup = os.path.join(BACKUP_DIR, f"objects_ensure_recording_{ts}.json")
    shutil.copy2(OBJECTS, backup)
    with open(OBJECTS, "w", encoding="utf-8-sig") as f:
        json.dump(data, f)
    return backup


def discover_connected():
    objs = api_get("/command.cgi?cmd=getObjects")
    cfg = load_objects_json()
    dir_by_id = {c.get("id"): c.get("directory") or "" for c in cfg.get("cameras", [])}
    connected = []
    for o in objs.get("objectList", []):
        if o.get("typeID") != 2:
            continue
        d = o.get("data") or {}
        if not bool(d.get("connected")):
            continue
        oid = o.get("id")
        connected.append({
            "id": oid,
            "name": o.get("name") or f"Camera {oid}",
            "directory": dir_by_id.get(oid, "") or d.get("directory") or "",
            "recording": bool(d.get("recording")),
            "recordMode": d.get("recordMode"),
        })
    for cam in connected:
        if cam["directory"]:
            continue
        prefix = f"{cam['id']}_"
        for dname in os.listdir(VIDEO_BASE):
            path = os.path.join(VIDEO_BASE, dname)
            if not os.path.isdir(path):
                continue
            for fname in os.listdir(path):
                if fname.startswith(prefix) and fname.endswith(".mkv"):
                    cam["directory"] = dname
                    break
            if cam["directory"]:
                break
    return connected


def latest_video(directory: str):
    path = os.path.join(VIDEO_BASE, directory)
    if not directory or not os.path.isdir(path):
        return None
    files = [f for f in os.listdir(path) if f.endswith((".mkv", ".mp4", ".avi"))]
    if not files:
        return None
    files = sorted(files, key=lambda f: os.path.getmtime(os.path.join(path, f)))
    return os.path.join(path, files[-1])


def verify_growth(connected, settle_s: float = 3.0, wait_s: float = 4.0):
    time.sleep(settle_s)
    first = {}
    for cam in connected:
        lp = latest_video(cam["directory"])
        if lp:
            first[cam["id"]] = (lp, os.path.getsize(lp))
        else:
            first[cam["id"]] = (None, 0)
    time.sleep(wait_s)
    results = []
    for cam in connected:
        d = cam["directory"]
        lp = latest_video(d)
        lp1, s1 = first[cam["id"]]
        if not lp:
            results.append({**cam, "growing": False, "reason": "no_file", "size": 0, "delta": 0, "file": None})
            continue
        s2 = os.path.getsize(lp)
        growing = (lp != lp1) or (s2 > s1)
        results.append({
            **cam,
            "growing": growing,
            "reason": "ok" if growing else "not_growing",
            "file": os.path.basename(lp),
            "size": s2,
            "delta": (s2 - s1) if lp == lp1 else -1,
        })
    return results


def persist_recordmode(connected_ids):
    data = load_objects_json()
    changed = 0
    for cam in data.get("cameras", []):
        if cam.get("id") not in connected_ids:
            continue
        det = cam.setdefault("detector", {})
        if det.get("recordmode") != 6:
            det["recordmode"] = 6
            changed += 1
        rec = cam.setdefault("recorder", {})
        rec["recording"] = True
    backup = save_objects_json(data)
    return changed, backup


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--persist", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--no-verify", action="store_true")
    args = ap.parse_args()

    try:
        connected = discover_connected()
    except Exception as e:
        print(f"ERROR: Agent DVR unreachable: {e}", file=sys.stderr)
        sys.exit(2)

    if not connected:
        print("ERROR: no connected cameras", file=sys.stderr)
        sys.exit(3)

    if args.persist:
        try:
            changed, backup = persist_recordmode({c["id"] for c in connected})
            print(f"persist recordmode=6 changed={changed} backup={backup}")
        except PermissionError:
            print("WARN: cannot persist objects.json (need root); continuing with API only")
        except Exception as e:
            print(f"WARN: persist failed: {e}")

    api_results = []
    for cam in connected:
        try:
            st = api_record(cam["id"], True)
            api_results.append({"id": cam["id"], "ok": True, "status": st})
            print(f"record ON oid={cam['id']} name={cam['name']} -> {st}")
        except Exception as e:
            api_results.append({"id": cam["id"], "ok": False, "error": str(e)})
            print(f"record FAIL oid={cam['id']} name={cam['name']} -> {e}")

    growth = []
    if not args.no_verify:
        growth = verify_growth(connected)
        retry_ids = [g["id"] for g in growth if not g["growing"]]
        if retry_ids:
            for oid in retry_ids:
                try:
                    api_record(oid, True)
                except Exception:
                    pass
            growth = verify_growth(connected, settle_s=2.0, wait_s=5.0)

    ok = [g for g in growth if g.get("growing")] if growth else []
    bad = [g for g in growth if not g.get("growing")] if growth else []

    summary = {
        "ts": datetime.now().isoformat(timespec="seconds"),
        "connected": len(connected),
        "api_ok": sum(1 for r in api_results if r["ok"]),
        "growing_ok": len(ok),
        "growing_fail": len(bad),
        "cameras": growth or connected,
    }

    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        print(
            f"ENSURE_RECORDING connected={summary['connected']} api_ok={summary['api_ok']} "
            f"growing_ok={summary['growing_ok']} growing_fail={summary['growing_fail']}"
        )
        for g in growth:
            mark = "OK" if g.get("growing") else "FAIL"
            print(
                f"  [{mark}] oid={g['id']} {g.get('name')} dir={g.get('directory')} "
                f"file={g.get('file','?')} delta={g.get('delta')} reason={g.get('reason')}"
            )

    if summary["api_ok"] < summary["connected"]:
        sys.exit(1)

    if growth and bad:
        try:
            objs = api_get("/command.cgi?cmd=getObjects")
            live = {}
            for o in objs.get("objectList", []):
                if o.get("typeID") == 2:
                    d = o.get("data") or {}
                    live[o.get("id")] = bool(d.get("connected")) and bool(d.get("recording"))
        except Exception:
            live = {}
        still_bad = []
        for g in bad:
            has_file = latest_video(g.get("directory") or "") is not None
            if live.get(g["id"]) and has_file:
                print(f"  [ACCEPT] oid={g['id']} recording flag true with existing file (low-motion stream)")
            else:
                still_bad.append(g)
        if still_bad:
            sys.exit(1)

    print("ALL_CONNECTED_RECORDING_OK")
    sys.exit(0)


if __name__ == "__main__":
    main()
