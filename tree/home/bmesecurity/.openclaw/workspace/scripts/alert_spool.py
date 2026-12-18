#!/usr/bin/env python3
"""BMESS weak-signal protocol: store-and-forward Telegram spool.
Senders spool on failure; cron drains every minute. Delayed, never lost."""
import json, os, re, sys, time, glob, fcntl, urllib.request

SPOOL = os.path.expanduser("~/.openclaw/workspace/alert_spool")
EXPIRED = os.path.join(SPOOL, "expired")
LOCK = "/tmp/alert_spool.lock"
MAX_AGE = 48 * 3600
SCRIPTS = os.path.dirname(os.path.abspath(__file__))
ADMIN_CHAT = "REBUILD_DM_CHAT_2_END"

def _token():
    src = open(os.path.join(SCRIPTS, "alert_listener.py")).read()
    return re.search(r'TELEGRAM_TOKEN\s*=\s*["\']([^"\']+)["\']', src).group(1)

def _ensure():
    os.makedirs(SPOOL, exist_ok=True)
    os.makedirs(EXPIRED, exist_ok=True)

def _write(entry):
    path = os.path.join(SPOOL, "%.6f.json" % entry["ts"])
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(entry, f)
    os.rename(tmp, path)
    return path

def spool_message(chat_id, text, error=""):
    _ensure()
    return _write({"ts": time.time(), "kind": "message", "chat_id": str(chat_id),
                   "text": text, "error": str(error)})

def spool_photo(chat_id, caption, image_bytes, silent=False, error=""):
    _ensure()
    ts = time.time()
    jpg = os.path.join(SPOOL, "%.6f.jpg" % ts)
    with open(jpg, "wb") as f:
        f.write(image_bytes)
    return _write({"ts": ts, "kind": "photo", "chat_id": str(chat_id), "caption": caption,
                   "photo": jpg, "silent": bool(silent), "error": str(error)})

def _send_message(token, chat_id, text):
    body = json.dumps({"chat_id": chat_id, "text": text}).encode()
    req = urllib.request.Request("https://api.telegram.org/bot%s/sendMessage" % token,
        data=body, headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode()).get("ok", False)

def _send_photo(token, chat_id, caption, jpg, silent):
    b = "----BmessSpoolBoundary"
    sf = ("--%s\r\nContent-Disposition: form-data; name=\"disable_notification\"\r\n\r\ntrue\r\n" % b) if silent else ""
    img = open(jpg, "rb").read()
    body = (("--%s\r\nContent-Disposition: form-data; name=\"chat_id\"\r\n\r\n%s\r\n"
             "--%s\r\nContent-Disposition: form-data; name=\"caption\"\r\n\r\n%s\r\n"
             "%s--%s\r\nContent-Disposition: form-data; name=\"photo\"; filename=\"alert.jpg\"\r\n"
             "Content-Type: image/jpeg\r\n\r\n") % (b, chat_id, b, caption, sf, b)).encode() + img + ("\r\n--%s--\r\n" % b).encode()
    req = urllib.request.Request("https://api.telegram.org/bot%s/sendPhoto" % token,
        data=body, headers={"Content-Type": "multipart/form-data; boundary=%s" % b}, method="POST")
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode()).get("ok", False)

def drain():
    _ensure()
    lk = open(LOCK, "w")
    try:
        fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return
    token = _token()
    sent = 0
    for path in sorted(glob.glob(os.path.join(SPOOL, "*.json"))):
        try:
            entry = json.load(open(path))
        except Exception:
            os.rename(path, os.path.join(EXPIRED, os.path.basename(path)))
            continue
        if time.time() - entry.get("ts", 0) > MAX_AGE:
            os.rename(path, os.path.join(EXPIRED, os.path.basename(path)))
            continue
        stamp = time.strftime("%H:%M", time.localtime(entry.get("ts", 0)))
        prefix = "[DELAYED - event %s, delivered late: weak signal]\n" % stamp
        try:
            if entry["kind"] == "message":
                ok = _send_message(token, entry["chat_id"], prefix + entry.get("text", ""))
            else:
                ok = _send_photo(token, entry["chat_id"], prefix + entry.get("caption", ""),
                                 entry["photo"], entry.get("silent", False))
            if not ok:
                break
            if entry.get("photo") and os.path.exists(entry["photo"]):
                os.remove(entry["photo"])
            os.remove(path)
            sent += 1
        except Exception:
            break
    if sent:
        try:
            _send_message(token, ADMIN_CHAT, "\U0001F4E8 Argus spool: %d delayed alert(s) delivered after link recovery." % sent)
        except Exception:
            pass

if __name__ == "__main__":
    if "--drain" in sys.argv:
        drain()
    elif "--test" in sys.argv:
        print("spooled:", spool_message(ADMIN_CHAT,
            "\U0001F9EA Weak-signal protocol test: this message was spooled to disk on Argus and delivered by the drainer. Store-and-forward is live."))
    else:
        print("%d queued" % len(glob.glob(os.path.join(SPOOL, "*.json"))))
