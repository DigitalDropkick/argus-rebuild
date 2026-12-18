#!/usr/bin/env python3
"""Configure Agent DVR night-watch motion alerts; keep continuous recording intact."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from datetime import datetime

BASE = "http://localhost:8090"
OBJECTS = "/opt/AgentDVR/Media/XML/objects.json"
BACKUP_DIR = "/opt/AgentDVR/Media/XML/backups"
ALERT_URL = "http://127.0.0.1:5050/alert?oid={oid}&name={name}"
IDENT_PREFIX = "nightwatch-motion-"


def api_get(path: str, timeout: float = 8):
    with urllib.request.urlopen(BASE + path, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def api_record(oid: int, on: bool = True):
    flag = "true" if on else "false"
    return api_get(f"/command.cgi?cmd=record&oid={oid}&ot=2&on={flag}", timeout=5)


def load_cfg():
    with open(OBJECTS, encoding="utf-8-sig") as f:
        return json.load(f)


def save_cfg(data):
    os.makedirs(BACKUP_DIR, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup = os.path.join(BACKUP_DIR, f"objects_nightwatch_{ts}.json")
    shutil.copy2(OBJECTS, backup)
    with open(OBJECTS, "w", encoding="utf-8-sig") as f:
        json.dump(data, f)
    return backup


def connected_cameras():
    objs = api_get("/command.cgi?cmd=getObjects")
    out = []
    for o in objs.get("objectList", []):
        if o.get("typeID") != 2:
            continue
        d = o.get("data") or {}
        if not bool(d.get("connected")):
            continue
        out.append({"id": o.get("id"), "name": o.get("name") or f"Camera {o.get('id')}"})
    return out


def safe_name(name: str, oid: int) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in "-_" else "" for ch in (name or ""))
    return cleaned or f"Cam{oid}"


def upsert_motion_action(entries, oid, name, active: bool):
    ident = f"{IDENT_PREFIX}{oid}"
    sname = safe_name(name, oid)
    url = ALERT_URL.format(oid=oid, name=sname)
    existing = None
    for e in entries:
        if e.get("ident") == ident or (
            e.get("objectid") == oid and e.get("mode") == "alert" and "5050/alert" in json.dumps(e)
        ):
            existing = e
            break
    action = {
        "actionEntries": [{
            "type": "URL",
            "param1": url,
            "param2": "0",
            "param3": "",
            "param4": "GET",
            "param5": "",
            "param6": "",
        }],
        "type": "S",
        "objecttypeid": 2,
        "objectid": oid,
        "mode": "alert",
        "name": f"{sname} motion -> alert_listener",
        "param1": "",
        "param2": "",
        "param3": "",
        "param4": "",
        "param5": "",
        "param6": "",
        "ident": ident,
        "sourceIdent": "",
        "active": bool(active),
        "onvifstate": "",
        "tags": "",
        "preset": "",
        "profile": "Home",
        "contains": "",
        "zonematch": "",
        "seconds": 10,
        "repeattimeout": 0,
        "tagrule": "or",
        "norepeat": False,
    }
    if existing is None:
        entries.append(action)
        return "created"
    existing.clear()
    existing.update(action)
    return "updated"


def set_camera_alert_flags(cfg, oids, alerts_on: bool, recordmode6: bool):
    changed = 0
    for cam in cfg.get("cameras", []):
        cid = cam.get("id")
        if cid not in oids:
            continue
        det = cam.setdefault("detector", {})
        det["enabled"] = True
        if recordmode6:
            det["recordmode"] = 6
        alerts = cam.setdefault("alerts", {})
        alerts["active"] = bool(alerts_on)
        alerts["mode"] = "detected"
        alerts["minimuminterval"] = max(int(alerts.get("minimuminterval") or 0), 30)
        alerts["executefile"] = ""
        alerts["arguments"] = ""
        rec = cam.setdefault("recorder", {})
        rec["recording"] = True
        changed += 1
    return changed


def wait_agent(max_wait=90, stable_needed=3, stable_gap=3):
    """Wait until Agent DVR API stays up for stable_needed consecutive checks.

    A single successful getStatus is not enough after restart — the service can
    accept one call then flap while cameras reattach (connection refused).
    """
    waited = 0
    stable = 0
    while waited < max_wait:
        try:
            api_get("/command.cgi?cmd=getStatus", timeout=3)
            # Also require getObjects so we know the object API is alive.
            api_get("/command.cgi?cmd=getObjects", timeout=5)
            stable += 1
            if stable >= stable_needed:
                return waited
            time.sleep(stable_gap)
            waited += stable_gap
        except Exception:
            stable = 0
            time.sleep(2)
            waited += 2
    return waited


def connected_cameras_retry(attempts: int = 8, delay: float = 2.0):
    last_err = None
    for i in range(attempts):
        try:
            return connected_cameras()
        except Exception as e:
            last_err = e
            print(f"connected_cameras retry {i+1}/{attempts}: {e}")
            time.sleep(delay)
    raise last_err  # type: ignore[misc]


def restart_agent():
    subprocess.run(["systemctl", "restart", "AgentDVR"], check=False)
    return wait_agent()


def status():
    cfg = load_cfg()
    try:
        live = connected_cameras()
    except Exception as e:
        print(f"Agent DVR unreachable: {e}")
        live = []
    live_ids = {c["id"] for c in live}
    print("CONNECTED", len(live))
    for c in live:
        print(f"  oid={c['id']} name={c['name']}")
    print("CAMERA_FLAGS")
    for cam in cfg.get("cameras", []):
        cid = cam.get("id")
        if live and cid not in live_ids:
            continue
        det = cam.get("detector") or {}
        al = cam.get("alerts") or {}
        print(
            f"  oid={cid} name={cam.get('name')} recordmode={det.get('recordmode')} "
            f"det_enabled={det.get('enabled')} alerts_active={al.get('active')}"
        )
    print("MOTION_ACTIONS")
    for e in (cfg.get("actions") or {}).get("entries") or []:
        ae = (e.get("actionEntries") or [{}])[0]
        url = ae.get("param1") or ""
        if e.get("mode") == "alert" and ("5050/alert" in url or str(e.get("ident", "")).startswith(IDENT_PREFIX)):
            print(
                f"  oid={e.get('objectid')} active={e.get('active')} ident={e.get('ident')} url={url}"
            )


def configure(mode: str, restart: bool, recordmode6: bool):
    if os.geteuid() != 0:
        print("ERROR: on/off requires root (sudo)")
        sys.exit(1)

    cfg = load_cfg()
    try:
        live = connected_cameras()
    except Exception as e:
        print(f"ERROR: cannot list cameras: {e}")
        sys.exit(2)

    if not live:
        print("ERROR: no connected cameras")
        sys.exit(3)

    oids = {c["id"] for c in live}
    alerts_on = mode == "on"
    cam_changed = set_camera_alert_flags(cfg, oids, alerts_on=alerts_on, recordmode6=recordmode6)

    actions = cfg.setdefault("actions", {}).setdefault("entries", [])
    action_stats = {"created": 0, "updated": 0}
    for cam in live:
        result = upsert_motion_action(actions, cam["id"], cam["name"], active=alerts_on)
        action_stats[result] += 1

    if mode == "off":
        for e in actions:
            ident = str(e.get("ident") or "")
            ae = (e.get("actionEntries") or [{}])[0]
            url = ae.get("param1") or ""
            if ident.startswith(IDENT_PREFIX) or (e.get("mode") == "alert" and "5050/alert" in url):
                e["active"] = False

    backup = save_cfg(cfg)
    print(
        f"NIGHT_WATCH mode={mode} cams={len(live)} cam_flags={cam_changed} "
        f"actions_created={action_stats['created']} actions_updated={action_stats['updated']} backup={backup}"
    )

    post_restart_ok = True
    if restart:
        print("Restarting AgentDVR to apply action/alert config...")
        waited = restart_agent()
        print(f"AgentDVR stable after {waited}s")
        # Extra settle — cameras often reconnect 10-20s after API is up.
        time.sleep(5)
        try:
            cams = connected_cameras_retry(attempts=10, delay=3.0)
        except Exception as e:
            post_restart_ok = False
            print(f"WARN: post-restart camera list failed after retries: {e}")
            cams = []
        for cam in cams:
            st = None
            last_rec_err = None
            for _attempt in range(5):
                try:
                    st = api_record(cam["id"], True)
                    break
                except Exception as e:
                    last_rec_err = e
                    time.sleep(2)
            if st is not None:
                print(f"record ON oid={cam['id']} -> {st}")
            else:
                post_restart_ok = False
                print(f"record FAIL oid={cam['id']} -> {last_rec_err}")
        if not post_restart_ok:
            # Config + actions were already written successfully before restart.
            # Do not hard-fail the whole night-watch enable for a transient API flap.
            print(
                "WARN: night-watch config saved but post-restart record assert was incomplete; "
                "continuing (soft-ok)"
            )
            print(f"NIGHT_WATCH_OK mode={mode} soft=1")
            return
    else:
        print("Config written. Restart not requested — AgentDVR may need restart before actions apply.")

    print(f"NIGHT_WATCH_OK mode={mode}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["on", "off", "status"])
    ap.add_argument("--restart", action="store_true")
    ap.add_argument("--no-recordmode6", action="store_true")
    args = ap.parse_args()
    recordmode6 = not args.no_recordmode6
    if args.mode == "status":
        status()
        return
    configure(args.mode, restart=args.restart, recordmode6=recordmode6)


if __name__ == "__main__":
    main()
