#!/usr/bin/env python3
"""
Camera snapshot proxy for SOC dashboard over Tailscale.
Config values in cam-proxy-config.json may be:
  - agentdvr:<oid>  -> Agent DVR grab.jpg
  - http(s)://...   -> direct JPEG URL
  - rtsp://...      -> ffmpeg single-frame grab
"""
from __future__ import annotations

import http.server
import json
import logging
import os
import subprocess
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from urllib.parse import parse_qs, urlparse

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("cam-proxy")

CONFIG_FILE = Path("/home/bmesecurity/.openclaw/workspace/cam-proxy-config.json")
AGENT_DVR = os.environ.get("AGENT_DVR", "http://127.0.0.1:8090").rstrip("/")

_cache = {}
CACHE_TTL = 5.0
_lock = threading.Lock()


def load_cameras():
    if CONFIG_FILE.exists():
        with open(CONFIG_FILE) as f:
            return json.load(f)
    return {}


def resolve_source(source: str) -> str:
    source = (source or "").strip()
    if source.startswith("agentdvr:"):
        oid = source.split(":", 1)[1].strip()
        return f"{AGENT_DVR}/grab.jpg?oid={oid}&ot=2&size=1280x720"
    return source


def grab_http(url: str, timeout: float = 6.0):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "bmess-cam-proxy/2.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read()
        if data and len(data) > 1000:
            return data
        log.warning("HTTP grab too small (%s bytes) for %s", len(data or b""), url)
        return None
    except Exception as e:
        log.warning("HTTP grab failed for %s: %s", url, e)
        return None


def grab_rtsp(rtsp_url: str, timeout: float = 8.0):
    ffmpeg = os.environ.get("FFMPEG_BIN", "ffmpeg")
    env = os.environ.copy()
    advr_ff = "/opt/AgentDVR/ffmpeg7/bin/ffmpeg"
    if os.path.isfile(advr_ff):
        ffmpeg = advr_ff
        env["LD_LIBRARY_PATH"] = "/opt/AgentDVR/ffmpeg7/lib:" + env.get("LD_LIBRARY_PATH", "")
    with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as f:
        tmp = f.name
    try:
        subprocess.run(
            [ffmpeg, '-hide_banner', '-loglevel', 'error', '-rtsp_transport', 'tcp', '-i', rtsp_url,
             '-frames:v', '1', '-q:v', '3', '-f', 'image2', '-y', tmp],
            timeout=timeout, capture_output=True, env=env,
        )
        p = Path(tmp)
        if p.exists() and p.stat().st_size > 1000:
            return p.read_bytes()
        return None
    except subprocess.TimeoutExpired:
        log.warning("ffmpeg timeout for %s", rtsp_url.split("@")[-1])
        return None
    except Exception as e:
        log.error("ffmpeg error: %s", e)
        return None
    finally:
        try:
            os.unlink(tmp)
        except Exception:
            pass


def grab_frame(source: str):
    resolved = resolve_source(source)
    if resolved.startswith("rtsp://"):
        return grab_rtsp(resolved)
    if resolved.startswith("http://") or resolved.startswith("https://"):
        return grab_http(resolved)
    log.error("Unsupported camera source: %s", source)
    return None


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        log.info(fmt % args)

    def do_GET(self):
        parsed = urlparse(self.path)
        params = parse_qs(parsed.query)

        if parsed.path == "/health":
            cams = load_cameras()
            body = json.dumps({
                "status": "ok",
                "service": "cam-proxy",
                "cameras": sorted(cams.keys(), key=lambda x: str(x)),
                "host": os.uname().nodename,
            }).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if parsed.path == "/config":
            cams = load_cameras()
            redacted = {}
            for cid, src in cams.items():
                if isinstance(src, str) and src.startswith("rtsp://") and "@" in src:
                    redacted[cid] = "rtsp://***@" + src.split("@", 1)[1]
                else:
                    redacted[cid] = src
            body = json.dumps(redacted, indent=2).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if parsed.path == "/snap":
            cam_id = params.get("id", [None])[0]
            cameras = load_cameras()
            if not cam_id or cam_id not in cameras:
                msg = f"Unknown camera: {cam_id}".encode()
                self.send_response(404)
                self.send_header("Content-Length", str(len(msg)))
                self.end_headers()
                self.wfile.write(msg)
                return

            source = cameras[cam_id]
            now = time.monotonic()
            with _lock:
                if cam_id in _cache:
                    ts, data = _cache[cam_id]
                    if now - ts < CACHE_TTL:
                        self._send_jpeg(data)
                        return

            data = grab_frame(source)
            if data:
                with _lock:
                    _cache[cam_id] = (now, data)
                self._send_jpeg(data)
            else:
                msg = b'Camera unavailable'
                self.send_response(503)
                self.send_header("Content-Length", str(len(msg)))
                self.end_headers()
                self.wfile.write(msg)
            return

        self.send_response(404)
        self.end_headers()

    def _send_jpeg(self, data: bytes):
        self.send_response(200)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "max-age=3")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    port = int(os.environ.get("CAM_PROXY_PORT", "8788"))
    cameras = load_cameras()
    log.info("Camera proxy starting on port %d with %d cameras", port, len(cameras))
    for cid, url in cameras.items():
        shown = url
        if isinstance(url, str) and url.startswith("rtsp://") and "@" in url:
            shown = "rtsp://***@" + url.split("@", 1)[1]
        log.info("  cam %s -> %s", cid, shown)
    server = http.server.ThreadingHTTPServer(("0.0.0.0", port), Handler)
    server.serve_forever()
