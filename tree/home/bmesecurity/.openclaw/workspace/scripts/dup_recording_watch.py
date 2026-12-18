#!/usr/bin/env python3
"""Alert when any camera has more than one recording open at the same time.

Added 2026-11-01 (Operator): all six cameras were silently recorded twice for hours
(Sun 01:01-02:01, Sat 12:48, plus smaller episodes). Cause unconfirmed, so this only
DETECTS and ALERTS - it never stops or restarts recorders.

Method: list files Agent DVR holds open for writing (needs sudo -n, same as other scripts),
group by camera id (filename prefix <oid>_). >1 open file for a camera = doubled.
Confirmed twice, 15 s apart, so the normal chunk rollover is not a false alarm.
State: config/dup_recording_state.json   Log: logs/dup_recording_watch.log
Usage: dup_recording_watch.py [--status] [--selftest]
"""
import json, os, re, subprocess, sys, time, urllib.request
from datetime import datetime

WS = "/home/bmesecurity/.openclaw/workspace"
STATE = os.path.join(WS, "config", "dup_recording_state.json")
LOG = os.path.join(WS, "logs", "dup_recording_watch.log")
WATCHDOG = os.path.join(WS, "scripts", "camera_watchdog.py")
DM_CHAT_ID = "REBUILD_DM_CHAT_2_END"
GROUP_CHAT_ID = "REBUILD_GROUP_CHAT_1_END"
VIDEO_RE = re.compile(r"/Media/video/([A-Z0-9]+)/(\d+)_(\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d)_\d+\.(?:mkv|mp4|avi)$")
SLOT = {12: "1A", 13: "1B", 14: "2", 15: "3", 16: "4", 11: "5"}


def log(msg):
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "a") as f:
        f.write(datetime.now().strftime("%Y-%m-%d %H:%M:%S") + " " + msg + "\n")


def token():
    txt = open(WATCHDOG).read()
    m = re.search(r'TELEGRAM_TOKEN\s*=\s*"([^"]+)"', txt)
    return m.group(1) if m else None


def send(text, chat_id):
    try:
        body = json.dumps({"chat_id": chat_id, "text": text}).encode()
        req = urllib.request.Request("https://api.telegram.org/bot%s/sendMessage" % token(), data=body,
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode()).get("ok", False)
    except Exception as e:
        log("telegram send failed: %s" % e)
        return False


def agent_pid():
    out = subprocess.run(["pgrep", "-f", "/opt/AgentDVR/Agent"], capture_output=True, text=True).stdout.split()
    return out[0] if out else None


def open_recordings():
    """{oid: [filenames]} for files Agent DVR currently has open under the video dir."""
    pid = agent_pid()
    if not pid:
        return None
    p = subprocess.run(["sudo", "-n", "ls", "-l", "/proc/%s/fd" % pid], capture_output=True, text=True)
    if p.returncode != 0 and not p.stdout:
        return None
    res = {}
    for line in p.stdout.splitlines():
        m = VIDEO_RE.search(line.strip())
        if m:
            res.setdefault(int(m.group(2)), set()).add(os.path.basename(line.strip().split(" -> ")[-1]))
    return {k: sorted(v) for k, v in res.items()}


def doubled(rec):
    return {oid: files for oid, files in (rec or {}).items() if len(files) > 1}


def names(oids):
    return ", ".join("Camera " + SLOT.get(o, str(o)) for o in sorted(oids))


def load_state():
    try:
        return json.load(open(STATE))
    except Exception:
        return {}


def save_state(s):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    json.dump(s, open(STATE, "w"), indent=1)


def alert_text(d, since):
    return ("Heads up: %s %s being recorded twice at once (started about %s). "
            "Footage is still saved, but it uses double the disk space and puts extra load on the camera. "
            "I haven't touched the recorders. Tell me if you want me to look into it."
            % (names(d), "is" if len(d) == 1 else "are", since))


def main():
    if "--selftest" in sys.argv:
        fake = {12: ["a.mkv", "b.mkv"], 15: ["c.mkv", "d.mkv"], 14: ["e.mkv"]}
        d = doubled(fake)
        print(sorted(d))
        print(alert_text(d, "01:01 AM"))
        return
    if "--status" in sys.argv:
        rec = open_recordings()
        print(json.dumps(rec, indent=1), "DOUBLED:", sorted(doubled(rec)))
        return
    rec1 = open_recordings()
    if rec1 is None:
        log("could not read recorder handles (Agent DVR down or sudo failed) - skipping")
        return
    d1 = doubled(rec1)
    state = load_state()
    if d1:
        time.sleep(15)
        rec2 = open_recordings() or {}
        d = {o: f for o, f in doubled(rec2).items() if o in d1}
    else:
        d = {}
    if d:
        if not state.get("active"):
            since = datetime.now().strftime("%I:%M %p").lstrip("0")
            state = {"active": True, "since": since, "since_epoch": time.time(), "cams": sorted(d)}
            log("DOUBLED recording started: %s files=%s" % (names(d), d))
            send(alert_text(d, since), DM_CHAT_ID)
            send(alert_text(d, since) + " Files: " + json.dumps(d), DM_CHAT_ID)
        else:
            new = sorted(set(d) - set(state.get("cams", [])))
            if new:
                state["cams"] = sorted(set(state["cams"]) | set(new))
                log("more cameras doubled: %s" % names(new))
                send("Update: %s now also being recorded twice." % names(new), DM_CHAT_ID)
        save_state(state)
    elif state.get("active"):
        mins = int((time.time() - state.get("since_epoch", time.time())) / 60)
        log("doubled recording cleared after ~%d min" % mins)
        send("Recording is back to one copy per camera (it was doubled for about %d min, since %s)." % (mins, state.get("since")), DM_CHAT_ID)
        save_state({})


if __name__ == "__main__":
    main()
