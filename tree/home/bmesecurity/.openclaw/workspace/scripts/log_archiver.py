#!/usr/bin/env python3
"""Keep a durable, de-duplicated archive of the logs that explain camera incidents.

Why (Operator 2026-11-01): Agent DVR keeps only 5 rolling files x 1000 entries; a single
reconnect storm (hundreds of SetManualOptions lines per camera) can overwrite them in ~25 min,
and the router's log is a ~3 h RAM buffer. That is how the evidence for the 03:00 and 06:48
outages vanished. This copies new lines out every minute, so we keep far more than 48 h.

Streams (all under logs/archive/, one file per UTC day, UTC timestamps so the DST repeated
hour can never be ambiguous):
  dvr/YYYY-MM-DD.jsonl      Agent DVR event log (every camera; filter with --query)
  router/YYYY-MM-DD.log     GL.iNet router syslog (+ router/uptime.log with reboot detection)
  journal/YYYY-MM-DD.log    host journal: AgentDVR, NetworkManager, wpa_supplicant, kernel,
                            timesyncd, bmess-* services
Retention: 14 days (files older than 1 UTC day are gzipped).

Usage:
  log_archiver.py               cron entry (every minute): DVR always; router+journal every 5th minute
  log_archiver.py --all         run every stream now
  log_archiver.py --status      coverage per stream
  log_archiver.py --query N [H] Agent DVR entries for 'Camera N' in the last H hours (default 48)
Read-only toward cameras/router/DVR; never restarts anything.
"""
import fcntl, glob, gzip, json, os, re, shutil, subprocess, sys, time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

WS = "/home/bmesecurity/.openclaw/workspace"
ARC = os.path.join(WS, "logs", "archive")
STATE = os.path.join(ARC, "state.json")
KEEP_DAYS = 14
NY = ZoneInfo("America/New_York")
DVR_LOGS = "/opt/AgentDVR/Media/log_*.json"
SSH_OPAL = "/usr/local/bin/ssh-opal"
UNITS = ["AgentDVR", "NetworkManager", "wpa_supplicant", "systemd-timesyncd",
         "bmess-alert-listener", "bmess-camera-watchdog", "bmess-tamper-alert"]


def utc_now():
    return datetime.now(timezone.utc)


def load_state():
    try:
        return json.load(open(STATE))
    except Exception:
        return {}


def save_state(s):
    os.makedirs(ARC, exist_ok=True)
    tmp = STATE + ".tmp"
    json.dump(s, open(tmp, "w"))
    os.replace(tmp, STATE)


def day_file(stream, utc_dt, ext):
    d = os.path.join(ARC, stream)
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, utc_dt.strftime("%Y-%m-%d") + ext)


def parse_dvr_ts(s):
    m = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?([+-])(\d\d):(\d\d)$", s)
    base = datetime.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S")
    frac = float("0" + m.group(2)) if m.group(2) else 0.0
    off = timedelta(hours=int(m.group(4)), minutes=int(m.group(5)))
    if m.group(3) == "-":
        off = -off
    return (base - off).replace(tzinfo=timezone.utc) + timedelta(seconds=frac)


def archive_dvr(state):
    seen = state.setdefault("dvr_seen", [])
    seen_set = set(seen)
    new = []
    for f in glob.glob(DVR_LOGS):
        try:
            data = json.load(open(f, encoding="utf-8-sig"))
        except Exception:
            continue  # file being rewritten; next minute
        for it in data:
            try:
                key = "%s|%s" % (it["Created"], it["ID"])
                if key in seen_set:
                    continue
                ts = parse_dvr_ts(it["Created"])
                cam = re.search(r"Camera (\w+)", it.get("Entry", ""))
                new.append((ts, key, {"utc": ts.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z",
                                      "id": it["ID"], "type": it.get("Type"),
                                      "cam": cam.group(1) if cam else None,
                                      "entry": it.get("Entry", "")}))
                seen_set.add(key)
            except Exception:
                continue
    new.sort(key=lambda x: x[0])
    for ts, key, rec in new:
        with open(day_file("dvr", ts, ".jsonl"), "a") as fh:
            fh.write(json.dumps(rec) + "\n")
        seen.append(key)
    state["dvr_seen"] = seen[-20000:]
    return len(new)


SKIP_ROUTER = re.compile(r"dropbear.*(Child connection|Password auth succeeded|Exit \(root\))")


def archive_router(state):
    try:
        p = subprocess.run([SSH_OPAL, "cat /proc/uptime; logread"], capture_output=True, text=True, timeout=30)
    except Exception as e:
        state["router_last_error"] = "%s %s" % (utc_now().isoformat(), e)
        return -1
    lines = p.stdout.splitlines()
    if not lines:
        state["router_last_error"] = "%s empty (rc=%s) %s" % (utc_now().isoformat(), p.returncode, p.stderr[:120])
        return -1
    now = utc_now()
    try:
        up = float(lines[0].split()[0])
        prev = state.get("router_uptime")
        os.makedirs(os.path.join(ARC, "router"), exist_ok=True)
        with open(os.path.join(ARC, "router", "uptime.log"), "a") as fh:
            note = ""
            if prev is not None and up < prev:
                note = "  <-- ROUTER REBOOTED (boot about %s UTC)" % (now - timedelta(seconds=up)).strftime("%H:%M:%S")
            fh.write("%s uptime_s=%d%s\n" % (now.strftime("%Y-%m-%dT%H:%M:%SZ"), up, note))
        state["router_uptime"] = up
    except Exception:
        pass
    seen = state.setdefault("router_seen", [])
    seen_set = set(seen)
    n = 0
    for ln in lines[1:]:
        if ln in seen_set or SKIP_ROUTER.search(ln):
            continue
        m = re.match(r"^(\w{3} \w{3}\s+\d+ \d\d:\d\d:\d\d \d{4}) (.*)$", ln)
        if not m:
            continue
        try:
            ts = datetime.strptime(re.sub(r"\s+", " ", m.group(1)), "%a %b %d %H:%M:%S %Y").replace(tzinfo=NY).astimezone(timezone.utc)
        except Exception:
            continue
        with open(day_file("router", ts, ".log"), "a") as fh:
            fh.write("%s | %s\n" % (ts.strftime("%Y-%m-%dT%H:%M:%SZ"), m.group(2)))
        seen.append(ln)
        seen_set.add(ln)
        n += 1
    state["router_seen"] = seen[-6000:]
    return n


def _journal_pull(state, key, extra):
    cmd = ["journalctl", "--no-pager", "--utc", "-o", "short-iso-precise", "--show-cursor"] + extra
    cur = state.get(key)
    cmd += ["--after-cursor", cur] if cur else ["--since", os.environ.get("LOG_ARCHIVER_BACKFILL", "-15min")]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    n = 0
    for ln in p.stdout.splitlines():
        if ln.startswith("-- cursor: "):
            state[key] = ln[len("-- cursor: "):].strip()
            continue
        if not re.match(r"^\d{4}-\d\d-\d\dT", ln):
            continue
        if "audit:" in ln and "apparmor" in ln:
            continue
        d = os.path.join(ARC, "journal")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, ln[:10] + ".log"), "a") as fh:
            fh.write(ln + "\n")
        n += 1
    return n


def archive_journal(state):
    try:
        units = []
        for u in UNITS:
            units += ["-u", u]
        return _journal_pull(state, "journal_cursor_units", units) + _journal_pull(state, "journal_cursor_kernel", ["-k"])
    except Exception as e:
        state["journal_last_error"] = "%s %s" % (utc_now().isoformat(), e)
        return -1


def retention():
    cutoff = time.time() - KEEP_DAYS * 86400
    gz_before = (utc_now() - timedelta(days=1)).strftime("%Y-%m-%d")
    for stream in ("dvr", "router", "journal"):
        for f in glob.glob(os.path.join(ARC, stream, "*")):
            base = os.path.basename(f)
            if base == "uptime.log":
                continue
            if os.path.getmtime(f) < cutoff:
                os.remove(f)
            elif re.match(r"\d{4}-\d\d-\d\d\.(jsonl|log)$", base) and base[:10] < gz_before:
                with open(f, "rb") as fi, gzip.open(f + ".gz", "wb") as fo:
                    shutil.copyfileobj(fi, fo)
                os.remove(f)


def read_stream(stream, since_utc):
    out = []
    for f in sorted(glob.glob(os.path.join(ARC, stream, "[0-9]*"))):
        base = os.path.basename(f)
        if base[:10] < since_utc.strftime("%Y-%m-%d"):
            continue
        op = gzip.open if f.endswith(".gz") else open
        with op(f, "rt") as fh:
            out.extend(fh.read().splitlines())
    return out


def local(utc_iso):
    d = datetime.strptime(utc_iso[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).astimezone(NY)
    return d.strftime("%m-%d %H:%M:%S %Z")


def query(cam, hours):
    since = utc_now() - timedelta(hours=hours)
    n = 0
    for ln in read_stream("dvr", since):
        try:
            r = json.loads(ln)
        except Exception:
            continue
        if r.get("cam") != str(cam):
            continue
        t = datetime.strptime(r["utc"][:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
        if t < since:
            continue
        n += 1
        print("%s  %s" % (local(r["utc"]), r["entry"]))
    print("-- %d entries for Camera %s in the last %sh" % (n, cam, hours))


def status():
    for stream in ("dvr", "router", "journal"):
        files = sorted(glob.glob(os.path.join(ARC, stream, "[0-9]*")))
        total = sum(os.path.getsize(f) for f in files)
        first = last = None
        for f in files[:1]:
            op = gzip.open if f.endswith(".gz") else open
            with op(f, "rt") as fh:
                ls = fh.read().splitlines()
            if ls:
                first = json.loads(ls[0])["utc"] if stream == "dvr" else ls[0][:19] + "Z"
        for f in files[-1:]:
            op = gzip.open if f.endswith(".gz") else open
            with op(f, "rt") as fh:
                ls = fh.read().splitlines()
            if ls:
                last = json.loads(ls[-1])["utc"] if stream == "dvr" else ls[-1][:19] + "Z"
        hrs = None
        if first and last:
            a = datetime.strptime(first[:19], "%Y-%m-%dT%H:%M:%S")
            b = datetime.strptime(last[:19], "%Y-%m-%dT%H:%M:%S")
            hrs = round((b - a).total_seconds() / 3600, 1)
        print("%-8s files=%d size=%.1f MB oldest=%s newest=%s span_h=%s" % (stream, len(files), total / 1e6, first, last, hrs))
    st = load_state()
    for k in ("router_last_error", "journal_last_error"):
        if st.get(k):
            print(k, st[k])


def main():
    if "--status" in sys.argv:
        return status()
    if "--query" in sys.argv:
        i = sys.argv.index("--query")
        return query(sys.argv[i + 1], float(sys.argv[i + 2]) if len(sys.argv) > i + 2 else 48)
    os.makedirs(ARC, exist_ok=True)
    lock = open("/tmp/log_archiver.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return  # previous run still going
    state = load_state()
    res = {"dvr": archive_dvr(state)}
    if "--all" in sys.argv or datetime.now().minute % 5 == 0:
        res["router"] = archive_router(state)
        res["journal"] = archive_journal(state)
        retention()
    save_state(state)
    if "--all" in sys.argv:
        print(res)


if __name__ == "__main__":
    main()
