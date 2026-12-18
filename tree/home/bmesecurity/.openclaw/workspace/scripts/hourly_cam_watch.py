#!/usr/bin/env python3
"""Hourly 12h watch (Operator 2026-11-22): verify motion stays armed, compare camera
framing against baseline, post one grid pic + short status to BMESS group.
Runs from user cron; removes its own cron line after RUNS_TOTAL runs."""
import os, re, subprocess, time

WS = "/home/bmesecurity/.openclaw/workspace"
SNAPS = "/tmp/snaps/hourly"
BASE = os.path.join(WS, "config", "hourly_watch_baseline")
COUNT = os.path.join(WS, "config", "hourly_watch.count")
RUNS_TOTAL = 12
CAMS = [(14, "Camera 2"), (15, "Camera 3"), (16, "Camera 4"), (11, "Camera 5")]
FF = "/opt/AgentDVR/ffmpeg7/bin/ffmpeg"
ENV = dict(os.environ, LD_LIBRARY_PATH="/opt/AgentDVR/ffmpeg7/lib")
CHAT = "REBUILD_GROUP_CHAT_1_END"


def sh(cmd, timeout=120):
    return subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout, env=ENV)


def token():
    t = open(os.path.join(WS, "scripts", "morning_check.sh")).read()
    return re.search(r'TELEGRAM_TOKEN="([^"]+)"', t).group(1)


def armed_state():
    out = sh("cd %s && python3 scripts/night_watch_config.py status 2>&1" % WS).stdout
    flags = {int(m.group(1)): m.group(2) == "True" for m in re.finditer(r"oid=(\d+) name=[^\n]*alerts_active=(\w+)", out)}
    acts = {int(m.group(1)): m.group(2) == "True" for m in re.finditer(r"oid=(\d+) active=(\w+)", out)}
    return flags, acts


def listener_up():
    return sh("ss -ltn | grep -q ':5050'").returncode == 0


def all_ok():
    flags, acts = armed_state()
    live = [o for o, _n in CAMS]
    return listener_up() and all(flags.get(o) for o in live) and all(acts.get(o) for o in live)


def main():
    os.makedirs(SNAPS, exist_ok=True)
    n = int(open(COUNT).read()) + 1 if os.path.exists(COUNT) else 1
    open(COUNT, "w").write(str(n))
    ok = all_ok()
    rearmed = False
    if not ok:
        rearmed = True
        sh("for s in bmess-alert-listener bmess-camera-watchdog bmess-tamper-alert; do sudo -n systemctl start $s; done")
        sh("cd %s && scripts/after_hours_start.sh > /tmp/hourly_rearm.log 2>&1" % WS, timeout=200)
        time.sleep(5)
        ok = all_ok()
    ts = time.strftime("%Y%m%d_%H%M")
    paths, moved = [], []
    for oid, name in CAMS:
        p = "%s/%d_%s.jpg" % (SNAPS, oid, ts)
        sh("curl -s -m10 'http://localhost:8090/grab.jpg?oid=%d&size=1280x720' -o %s" % (oid, p))
        paths.append(p)
        good = os.path.exists(p) and os.path.getsize(p) > 5000
        b = "%s_%d.jpg" % (BASE, oid)
        if good and os.path.exists(b):
            r = sh("%s -hide_banner -i %s -i %s -lavfi '[0]scale=320:180[a];[1]scale=320:180[b];[a][b]ssim' -f null - 2>&1 | grep -o 'All:[0-9.]*' | tail -1" % (FF, p, b))
            try:
                if float(r.stdout.strip().split(":")[1]) < 0.55:
                    moved.append(name)
            except Exception:
                pass
        elif good:
            sh("cp %s %s" % (p, b))
    grid = "%s/grid_%s.jpg" % (SNAPS, ts)
    ins = " ".join("-i %s" % p for p in paths)
    sh("%s -y -loglevel error %s -filter_complex '[0]scale=640:360[a];[1]scale=640:360[b];[2]scale=640:360[c];[3]scale=640:360[d];[a][b]hstack[t];[c][d]hstack[u];[t][u]vstack' %s" % (FF, ins, grid))
    pos = "Positions: unchanged" if not moved else "Positions: CHECK " + ", ".join(moved)
    mot = "Motion: ON" if ok else "Motion: NEEDS ATTENTION"
    cap = "%s. %s. Hourly check %d/%d." % (mot, pos, n, RUNS_TOTAL)
    if rearmed and ok:
        cap += " (motion had dropped, re-armed)"
    r = sh("curl -s -m30 -X POST 'https://api.telegram.org/bot%s/sendPhoto' -F chat_id=%s -F photo=@%s -F caption='%s'" % (token(), CHAT, grid, cap), timeout=60)
    sent = '"ok":true' in r.stdout
    open(os.path.join(WS, "logs", "hourly_cam_watch.log"), "a").write("%s n=%d ok=%s moved=%s sent=%s\n" % (time.ctime(), n, ok, moved, sent))
    if n >= RUNS_TOTAL:
        sh("crontab -l | grep -v hourly_cam_watch.py | crontab -")
        os.remove(COUNT)


main()
