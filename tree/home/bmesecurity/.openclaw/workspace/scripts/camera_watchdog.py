#!/usr/bin/env python3
"""
Site - Camera Watchdog
Watches every slot in config/camera_numbering.json (re-read each loop, so a
swapped camera is picked up without a restart).

- Checks every 30 seconds, silent when everything is up
- Confirmed offline -> DM to Operator first
- Still offline and not acknowledged after ESCALATE_AFTER seconds -> BMESS group
- Acknowledge with: python3 scripts/watchdog_ack.py   (stops escalation)
- Recovery notice goes to the DM; also to the group if the group was alerted
"""

import urllib.request
import json
import logging
import os
import re
import time
from logging.handlers import RotatingFileHandler

AGENTDVR_URL     = "http://localhost:8090"
TELEGRAM_TOKEN   = "REBUILD_TELEGRAM_3_END"
DM_CHAT_ID       = "REBUILD_DM_CHAT_2_END"          # Operator DM - always first
GROUP_CHAT_ID    = "REBUILD_GROUP_CHAT_1_END"      # BMESS group - after ESCALATE_AFTER
ESCALATE_AFTER   = 600                   # seconds after the DM alert (10 min)
LOG_FILE         = "/tmp/argus_watchdog.log"
WORKSPACE        = os.path.expanduser("~/.openclaw/workspace")
NUMBERING_FILE   = os.path.join(WORKSPACE, "config/camera_numbering.json")
ACK_FILE         = os.path.join(WORKSPACE, "config/watchdog_ack.json")
CHECK_INTERVAL   = 30   # seconds between checks
OFFLINE_CONFIRM  = 4    # consecutive offline checks (~2 min) before alerting - rides out planned Agent DVR restarts
DVR_DOWN_CONFIRM = 4    # consecutive unreachable checks before "Agent DVR unreachable" alert

# Fallback if the numbering file cannot be read (locked 2026-10-12)
FALLBACK_CAMERAS = {
    12: "Camera 1a (Dual Cam A)",
    13: "Camera 1b (Dual Cam B)",
    14: "Camera 2 (Camera 14)",
    15: "Camera 3 (Camera 15)",
    16: "Camera 4 (Argus Cam)",
}

_rot_handler = RotatingFileHandler(LOG_FILE, maxBytes=2*1024*1024, backupCount=2)
_rot_handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
logging.basicConfig(level=logging.INFO, handlers=[
    _rot_handler,
    logging.StreamHandler()
])


def load_cameras():
    """{oid: label} from the locked slot list; retired OIDs are never watched."""
    try:
        cfg = json.load(open(NUMBERING_FILE))
        out = {}
        for s in cfg["slots"]:
            name = re.sub(r"\s*\(formerly[^)]*\)", "", str(s["name"])).replace(" 8.48", "")
            out[int(s["oid"])] = "Camera %s (%s)" % (s["slot"], name)
        for r in cfg.get("retired", []):
            out.pop(int(r["oid"]), None)
        return out or dict(FALLBACK_CAMERAS)
    except Exception as e:
        logging.warning("camera_numbering.json unreadable (%s) - using fallback list", e)
        return dict(FALLBACK_CAMERAS)


def acked_since(ts):
    """True if someone acknowledged at/after ts."""
    try:
        return float(json.load(open(ACK_FILE)).get("ack_all_at", 0)) >= ts
    except Exception:
        return False


def send_telegram(message, chat_id=None):
    chat_id = chat_id or DM_CHAT_ID
    try:
        body = json.dumps({"chat_id": chat_id, "text": message}).encode("utf-8")
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST"
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            result = json.loads(resp.read().decode())
            return result.get("ok", False)
    except Exception as e:
        logging.error(f"Telegram send failed: {e}")
        try:
            import sys as _s, os as _o
            _d = _o.path.dirname(_o.path.abspath(__file__))
            _d in _s.path or _s.path.insert(0, _d)
            import alert_spool
            alert_spool.spool_message(chat_id, message, error=str(e))
            logging.warning('[spool] watchdog message queued for retry')
        except Exception as e2:
            logging.error('[spool] queueing failed: %s', e2)
        return False


def get_camera_states():
    """Returns dict of {cam_id: online_bool} from Agent DVR API."""
    try:
        url = f"{AGENTDVR_URL}/command.cgi?cmd=getObjects"
        with urllib.request.urlopen(url, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8-sig"))

        states = {}
        for obj in data.get("objectList", []):
            if obj.get("typeID") == 2:
                cam_id = obj.get("id")
                d = obj.get("data", {}) or {}
                # "online" stays True for a dead ONVIF cam; "connected" is the real stream state
                states[cam_id] = bool(d.get("connected", False))
        return states
    except Exception as e:
        logging.warning(f"Could not reach Agent DVR: {e}")
        return None  # None = Agent DVR itself is unreachable


class Tracker:
    """Per-key alert state: DM first, then group after ESCALATE_AFTER unless acked/cleared."""
    def __init__(self):
        self.alert_at = {}    # key -> time DM alert was sent
        self.escalated = {}   # key -> True once group was told

    def alert(self, key, dm_text, now=None):
        now = now or time.time()
        send_telegram(dm_text, DM_CHAT_ID)
        self.alert_at[key] = now
        self.escalated[key] = False

    def check_escalation(self, key, group_text, now=None):
        now = now or time.time()
        t = self.alert_at.get(key)
        if t is None or self.escalated.get(key):
            return False
        if now - t < ESCALATE_AFTER:
            return False
        if acked_since(t):
            logging.info("%s acknowledged - no group escalation", key)
            self.escalated[key] = True   # stop re-checking; quiet
            return False
        logging.warning("%s unacknowledged after %ss - alerting group", key, ESCALATE_AFTER)
        send_telegram(group_text, GROUP_CHAT_ID)
        self.escalated[key] = True
        return True

    def clear(self, key, dm_text, group_text=None):
        was_escalated = self.escalated.get(key) and not acked_since(self.alert_at.get(key, 0))
        send_telegram(dm_text, DM_CHAT_ID)
        if was_escalated and group_text:
            send_telegram(group_text, GROUP_CHAT_ID)
        self.alert_at.pop(key, None)
        self.escalated.pop(key, None)


def main():
    logging.info("Camera watchdog starting (DM first, group after %ss)", ESCALATE_AFTER)
    tr = Tracker()
    offline_count = {}
    agentdvr_was_down = False
    dvr_down_count = 0

    while True:
        cameras = load_cameras()
        states = get_camera_states()

        if states is None:
            dvr_down_count += 1
            if not agentdvr_was_down and dvr_down_count >= DVR_DOWN_CONFIRM:
                logging.warning("Agent DVR unreachable")
                tr.alert("dvr", "WARNING BMESS: Agent DVR is unreachable. Camera monitoring paused.")
                agentdvr_was_down = True
            if agentdvr_was_down:
                tr.check_escalation("dvr", "BMESS: Agent DVR has been unreachable for 10+ minutes and nobody has acknowledged. Camera monitoring is paused. Needs attention on site.")
        else:
            dvr_down_count = 0
            if agentdvr_was_down:
                logging.info("Agent DVR back online")
                tr.clear("dvr", "OK BMESS: Agent DVR is back online. Resuming camera monitoring.",
                         "BMESS: Agent DVR is back online. Camera monitoring resumed.")
                agentdvr_was_down = False

            for cam_id, label in cameras.items():
                current = states.get(cam_id)
                if current is False:
                    offline_count[cam_id] = offline_count.get(cam_id, 0) + 1
                    n = offline_count[cam_id]
                    if n == OFFLINE_CONFIRM and cam_id not in tr.alert_at:
                        logging.warning(f"Camera {cam_id} offline (confirmed {n} checks)")
                        tr.alert(cam_id, f"CAMERA OFFLINE: {label} has lost connection.\nCheck the camera and network.")
                    elif n == 1:
                        logging.info(f"Camera {cam_id} offline - waiting to confirm (restart grace)")
                    if cam_id in tr.alert_at:
                        tr.check_escalation(cam_id, f"CAMERA OFFLINE: {label} has been offline for 10+ minutes and the alert was not acknowledged. Needs someone on site to check power and cable.")
                elif current is True:
                    if cam_id in tr.alert_at:
                        logging.info(f"Camera {cam_id} restored")
                        tr.clear(cam_id, f"Camera restored: {label} is back online.",
                                 f"Camera restored: {label} is back online.")
                    elif offline_count.get(cam_id):
                        logging.info(f"Camera {cam_id} blip cleared after {offline_count[cam_id]} check(s) - no alert")
                    offline_count[cam_id] = 0
                elif current is None and offline_count.get(cam_id) is not None:
                    logging.warning(f"Camera {cam_id} not found in Agent DVR response")

        time.sleep(CHECK_INTERVAL)


if __name__ == "__main__":
    main()
