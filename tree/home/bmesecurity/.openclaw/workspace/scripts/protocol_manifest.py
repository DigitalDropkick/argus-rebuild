#!/usr/bin/env python3
"""Dump this house's operating rules as a normalized, secret-free JSON manifest. No network, no LLM, zero API cost.
Usage: protocol_manifest.py [--out FILE]        Compare two: protocol_diff.py A.json B.json"""
import json, os, re, subprocess, hashlib, sys, glob, socket
W = os.path.expanduser("~/.openclaw/workspace")
def sh(c):
    try: return subprocess.run(c, shell=True, capture_output=True, text=True, timeout=20).stdout.strip()
    except Exception as ex: return "ERR:%s" % ex
def sha(p):
    try: return hashlib.sha256(open(p, "rb").read()).hexdigest()[:12]
    except Exception: return None
def consts(path, names):
    out = {}
    try: s = open(path).read()
    except Exception: return out
    for n in names:
        m = re.search(r"^%s\s*=\s*(.+?)(?:\s+#.*)?$" % re.escape(n), s, re.M)
        if m: out[n] = m.group(1).strip()[:80]
    return out
def redact(v): return re.sub(r"(\d{6,}:[A-Za-z0-9_-]{20,}|sk-[A-Za-z0-9_-]{10,}|[A-Za-z0-9]{40,})", "***", str(v))
M = {"host": socket.gethostname()}
# files whose hashes tell you "same logic or not"
files = ["scripts/staff_mode.sh", "scripts/staff_keyword_detect.py", "scripts/alert_listener.py", "scripts/camera_watchdog.py",
         "scripts/after_hours_start.sh", "scripts/after_hours_stop.sh", "scripts/ensure_recording.py", "scripts/night_watch_config.py",
         "scripts/retain_footage.sh", "docs/STAFF_KEYWORD_PLAYBOOK.md", "AGENTS.md", "SOUL.md", "MEMORY.md"]
M["file_hashes"] = {f: sha(os.path.join(W, f)) for f in files}
M["staff_modes"] = {}
try:
    s = open(os.path.join(W, "scripts/staff_mode.sh")).read()
    M["staff_modes"]["cases"] = sorted(set(re.findall(r"^\s*([a-z_|]+)\)", s, re.M)))
    M["staff_modes"]["exit_delay_s"] = re.findall(r"(?:EXIT_DELAY|exit_delay)\w*\s*=\s*(\d+)", s)
except Exception: pass
try:
    d = json.load(open(os.path.join(W, "config/staff_mode_state.json")))
    M["state_now"] = {k: d.get(k) for k in ("mode", "paging", "recording", "source")}
except Exception: pass
M["listener"] = consts(os.path.join(W, "scripts/alert_listener.py"),
    ["MIN_INTERVAL", "FRAME_INTERVAL", "FRAME_COUNT", "RESIZE_W", "RESIZE_H", "FALLBACK_MODEL", "MODEL_TRIAGE", "TELEGRAM_CHAT_ID", "MAX_ALERT_AGE_S"])
M["watchdog"] = consts(os.path.join(W, "scripts/camera_watchdog.py"), ["CHECK_INTERVAL", "OFFLINE_CONFIRM", "DVR_DOWN_CONFIRM", "ESCALATE_AFTER", "GROUP_ESCALATION_S"])
M["crontab"] = sorted(redact(l) for l in sh("crontab -l").splitlines() if l.strip() and not l.startswith("#"))
M["systemd"] = {u: sh("systemctl is-enabled %s 2>&1; systemctl is-active %s 2>&1" % (u, u)).replace("\n", "/")
                for u in ["AgentDVR", "bmess-alert-listener", "bmess-camera-watchdog", "bmess-tamper-alert", "bmess-keepalive", "bmess-net-heal"]}
# OpenClaw cron jobs live in the gateway DB, not a file; the agent fills this key via its automations tool
M["openclaw_cron"] = "FILLED_BY_AGENT"
try:
    cams = json.loads(sh("curl -s -m5 'http://localhost:8090/command.cgi?cmd=getObjects'"))["objectList"]
    M["cameras"] = sorted([{"name": o.get("name"), "oid": o["id"], "recordmode": (o.get("data") or {}).get("recordmode")} for o in cams if o.get("typeID") == 2 and (o.get("data") or {}).get("connected")], key=lambda z: z["oid"])
except Exception: M["cameras"] = "ERR"
M["retention_days"] = re.findall(r"--days\s+(\d+)|DAYS=(\d+)", open(os.path.join(W, "scripts/retain_footage.sh")).read()) if os.path.exists(os.path.join(W, "scripts/retain_footage.sh")) else None
M["standing_orders"] = sorted(set(l.strip("# ").strip()[:110] for l in open(os.path.join(W, "MEMORY.md")).read().splitlines() if "STANDING ORDER" in l)) if os.path.exists(os.path.join(W, "MEMORY.md")) else None
out = sys.argv[sys.argv.index("--out") + 1] if "--out" in sys.argv else None
txt = json.dumps(M, indent=1, sort_keys=True, default=str)
if out: open(out, "w").write(txt); print("wrote", out, len(txt), "bytes")
else: print(txt)
