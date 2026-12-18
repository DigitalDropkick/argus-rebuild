#!/usr/bin/env python3
"""
tamper_alert.py - Simple HTTP server on port 5051
Receives tamper events from Agent DVR and sends Telegram alert with snapshot.
"""
from http.server import HTTPServer, BaseHTTPRequestHandler
import urllib.request, urllib.parse, json, logging, time, os

BOT = "REBUILD_TELEGRAM_3_END"
CHAT = "REBUILD_DM_CHAT_2_END"
AGENTDVR = "http://localhost:8090"
MIN_INTERVAL = 120  # seconds between alerts per camera
last_alert = {}

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')

def send_telegram(text, photo_path=None):
    if photo_path and os.path.exists(photo_path):
        import subprocess
        subprocess.run([
            "curl", "-s", "-X", "POST",
            f"https://api.telegram.org/bot{BOT}/sendPhoto",
            "-F", f"chat_id={CHAT}",
            "-F", f"photo=@{photo_path}",
            "-F", f"caption={text}"
        ], capture_output=True)
    else:
        data = json.dumps({"chat_id": CHAT, "text": text}).encode()
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{BOT}/sendMessage",
            data=data, headers={"Content-Type": "application/json"}
        )
        urllib.request.urlopen(req, timeout=10)

def grab_snap(oid):
    snap_path = f"/tmp/tamper_snap_{oid}.jpg"
    try:
        urllib.request.urlretrieve(f"{AGENTDVR}/grab.jpg?oid={oid}&ot=2", snap_path)
        if os.path.getsize(snap_path) > 1000:
            return snap_path
    except:
        pass
    return None

class TamperHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get('Content-Length', 0))
        body = self.rfile.read(length).decode('utf-8', errors='replace') if length else ""
        logging.info(f"Tamper event: {body}")

        # Parse OID from body
        oid = None
        for token in body.split():
            if token.startswith("OID") or token.isdigit():
                try:
                    oid = int(''.join(filter(str.isdigit, token)))
                    if 4 <= oid <= 7:
                        break
                except:
                    pass

        now = time.time()
        key = oid or "unknown"
        if now - last_alert.get(key, 0) < MIN_INTERVAL:
            self.send_response(200)
            self.end_headers()
            return

        last_alert[key] = now
        cam_names = {4: "Cam 4 (Kitchen)", 5: "Cam 1", 6: "Cam 2", 7: "Cam 3"}
        name = cam_names.get(oid, f"Camera OID {oid}")
        msg = f"⚠️ CAMERA TAMPER DETECTED\n{name}\n{time.strftime('%H:%M:%S')}\nCamera may have been moved or covered!"

        snap = grab_snap(oid) if oid else None
        try:
            send_telegram(msg, snap)
            logging.info(f"Alert sent for {name}")
        except Exception as e:
            logging.error(f"Alert failed: {e}")

        self.send_response(200)
        self.end_headers()

    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"tamper_alert running")

    def log_message(self, *args):
        pass

if __name__ == "__main__":
    server = HTTPServer(("127.0.0.1", 5051), TamperHandler)
    logging.info("Tamper alert server running on port 5051")
    server.serve_forever()
