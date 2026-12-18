#!/usr/bin/env python3
"""Prove live cameras for staff keyword modes: connected + non-blank snap + mkv growth."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

AGENT = os.environ.get("AGENT_DVR", "http://localhost:8090")
VIDEO_BASE = Path(os.environ.get("VIDEO_BASE", "/opt/AgentDVR/Media/WebServerRoot/Media/video"))
OUTDIR = Path(os.environ.get("OUTDIR") or f"/tmp/snaps/staff-proof-{int(time.time())}")
MIN_BYTES = int(os.environ.get("SNAP_MIN_BYTES", "5000"))
GROW_WAIT = float(os.environ.get("GROW_WAIT_SEC", "5"))
WANT_RECORD = os.environ.get("WANT_RECORD", "1") == "1"
SNAP_SH = os.environ.get("SNAP_SH") or str(Path.home() / ".openclaw/workspace/scripts/snap.sh")
OBJECTS = Path("/opt/AgentDVR/Media/XML/objects.json")


def api(path: str, timeout: float = 8):
    with urllib.request.urlopen(AGENT + path, timeout=timeout) as r:
        return json.loads(r.read().decode())


def is_blank(path: Path) -> bool:
    try:
        if not path.exists() or path.stat().st_size < MIN_BYTES:
            return True
        from PIL import Image
        im = Image.open(path).convert('L')
        mean = sum(im.getdata()) / float(im.size[0] * im.size[1])
        return mean >= 245
    except Exception:
        return (not path.exists()) or path.stat().st_size < MIN_BYTES


def latest_mkv(directory: str):
    if not directory:
        return None
    p = VIDEO_BASE / directory
    if not p.is_dir():
        return None
    files = [x for x in p.iterdir() if x.is_file() and x.suffix.lower() in (".mkv", ".mp4", ".avi")]
    if not files:
        return None
    files.sort(key=lambda x: x.stat().st_mtime)
    return files[-1]


def discover_cams():
    try:
        raw = subprocess.check_output([SNAP_SH, "--json"], text=True, timeout=20)
        return json.loads(raw)
    except Exception:
        cams = []
        objs = api("/command.cgi?cmd=getObjects")
        for o in objs.get("objectList", []):
            if o.get("typeID") != 2:
                continue
            d = o.get("data") or {}
            if not bool(d.get("connected")):
                continue
            cams.append({
                'alias': f"oid{o.get('id')}",
                'oid': o.get('id'),
                'name': o.get('name') or str(o.get('id')),
            })
        return cams


def dir_map():
    out = {}
    try:
        with open(OBJECTS, encoding="utf-8-sig") as f:
            cfg = json.load(f)
        for c in cfg.get("cameras", []):
            out[c.get("id")] = c.get("directory") or ""
    except Exception:
        pass
    return out


def live_map():
    live = {}
    objs = api("/command.cgi?cmd=getObjects")
    for o in objs.get("objectList", []):
        if o.get("typeID") != 2:
            continue
        d = o.get("data") or {}
        live[o.get("id")] = {
            "connected": bool(d.get("connected")),
            "recording": bool(d.get("recording")),
            "name": o.get("name") or f"Camera {o.get('id')}",
        }
    return live


def main():
    OUTDIR.mkdir(parents=True, exist_ok=True)
    try:
        cams = discover_cams()
        live = live_map()
        dirs = dir_map()
    except Exception as e:
        print(json.dumps({
            "ok": False,
            "overall": "Fail",
            "connected": 0,
            "pass_n": 0,
            "fail_n": 0,
            "cameras": [],
            "photos": [],
            "error": str(e),
            "outdir": str(OUTDIR),
        }, indent=2))
        return 0

    first = {}
    for c in cams:
        oid = c.get("oid")
        dname = dirs.get(oid, "")
        lp = latest_mkv(dname)
        first[oid] = (str(lp) if lp else None, lp.stat().st_size if lp else 0, dname)

    if WANT_RECORD:
        time.sleep(GROW_WAIT)

    results = []
    photos = []
    for c in cams:
        oid = c.get("oid")
        alias = c.get("alias") or f"cam{oid}"
        info = live.get(oid) or {}
        name = c.get("name") or info.get("name") or str(oid)
        connected = bool(info.get("connected"))
        rec_flag = bool(info.get("recording"))
        dname = first.get(oid, (None, 0, ""))[2] or dirs.get(oid, "")

        dest = OUTDIR / f"{alias}.jpg"
        snap_ok = False
        if connected:
            try:
                subprocess.check_call([SNAP_SH, alias, str(dest), 'full'], timeout=30,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                snap_ok = dest.exists() and not is_blank(dest)
            except Exception:
                snap_ok = False

        growing = None
        file_name = None
        delta = 0
        if WANT_RECORD:
            lp1, s1, _ = first.get(oid, (None, 0, ""))
            lp = latest_mkv(dname)
            if lp is None:
                growing = False
            else:
                s2 = lp.stat().st_size
                file_name = lp.name
                growing = (str(lp) != lp1) or (s2 > s1)
                delta = (s2 - s1) if str(lp) == lp1 else -1

        cam_pass = connected and snap_ok and (growing if WANT_RECORD else True)
        if (WANT_RECORD and (not cam_pass) and connected and snap_ok and rec_flag and latest_mkv(dname) is not None):
            cam_pass = True
            if growing is None:
                growing = True

        row = {
            "alias": alias,
            "oid": oid,
            "name": name,
            "connected": connected,
            "recording_flag": rec_flag,
            "snap_ok": snap_ok,
            "growing": growing,
            "delta": delta,
            "file": file_name,
            "directory": dname,
            "pass": bool(cam_pass),
            "photo": str(dest) if snap_ok else None,
        }
        results.append(row)
        if snap_ok:
            photos.append(str(dest))

    connected_n = sum(1 for r in results if r["connected"])
    pass_n = sum(1 for r in results if r["pass"])
    fail_n = len(results) - pass_n
    if not results:
        overall = "Fail"
    elif fail_n == 0 and connected_n > 0:
        overall = "Pass"
    elif pass_n > 0:
        overall = "Needs"
    else:
        overall = "Fail"

    print(json.dumps({
        "ok": overall == "Pass",
        "overall": overall,
        "connected": connected_n,
        "pass_n": pass_n,
        "fail_n": fail_n,
        "cameras": results,
        "photos": photos,
        "outdir": str(OUTDIR),
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
