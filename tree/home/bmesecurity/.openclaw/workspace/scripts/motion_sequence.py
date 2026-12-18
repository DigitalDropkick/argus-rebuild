#!/usr/bin/env python3
"""motion_sequence.py - motion "sequence review" protocol for the BMESS alert listener.

Protocol (Operator 2026-11-12):
  1. Motion fires -> listener grabs the first snap and does its quick person check.
  2. If the quick check scores >= warn_min_prob: group gets "Possible movement on Camera X."
  3. About 15 frames, one per second, 7 s before and 7 s after the trigger, are tiled into ONE
     contact sheet and sent to the vision model in ONE call.
  4. Group gets only the relevant result:
       person found      -> best 1-2 frames, caption in ALL CAPS
       possible person   -> best frame, normal case, "check this"
       nothing           -> one silent line "checked, no person"
  5. Every frame is kept on disk (evidence_frames/, 7 days).
  6. Quick-check misses (below warn_min_prob) are only counted; one silent summary line per hour.

Controls: config/seq_review.json (read live, no restart needed):
  enabled (bool, default false), dest ("group"|"dm"), warn_min_prob, daily_limit,
  quiet_summary (bool), warn_text (bool)
When disabled, or on any failure, the listener keeps its old behaviour.

This module is self-contained; alert_listener.py hands it the helpers via init_from().
"""
import os, io, json, re, time, shutil, threading, logging, math, base64, urllib.request
from collections import deque
from datetime import datetime

import numpy as np
import cv2

WS = os.path.expanduser('~/.openclaw/workspace')
CFG_FILE = os.path.join(WS, 'config', 'seq_review.json')
EVID_DIR = os.path.join(WS, 'evidence_frames')
GROUP_CHAT = 'REBUILD_GROUP_CHAT_1_END'
DM_CHAT = 'REBUILD_DM_CHAT_2_END'
SEQ_OIDS = [11, 12, 13, 14, 15, 16]
BEFORE = 7
AFTER = 7
KEEP_DAYS = 7
DEFAULTS = {'group_chat': GROUP_CHAT, 'dm_chat': DM_CHAT, 'oids': SEQ_OIDS,
            'enabled': False, 'dest': 'group', 'warn_min_prob': 0.20, 'review_min_prob': 0.0, 'daily_limit': 150,
            'quiet_summary': True, 'warn_text': True}

_ctx = {}
_lock = threading.Lock()
_buf = {}          # oid -> deque[(ts, bytes)]
_active = {}       # oid -> start time of a review in progress
_quiet = {}        # camera name -> count since last summary
_day = {'d': None, 'n': 0}
_cfg_cache = {'t': 0, 'v': dict(DEFAULTS)}
_threads_started = False
_gerr = {}
_diag = {'t': 0}


def cfg():
    now = time.time()
    if now - _cfg_cache['t'] > 3:
        v = dict(DEFAULTS)
        try:
            with open(CFG_FILE) as f:
                v.update(json.load(f))
        except Exception:
            pass
        _cfg_cache['v'] = v
        _cfg_cache['t'] = now
    return _cfg_cache['v']


def enabled():
    return bool(cfg().get('enabled')) and bool(_ctx)


def warn_min_prob():
    try:
        return float(cfg().get('warn_min_prob', 0.20))
    except Exception:
        return 0.20


def review_min_prob():
    """Quick-check score at or above which a full 15-frame review runs (0.0 = every motion event that passes Layer 0)."""
    try:
        return float(cfg().get('review_min_prob', 0.0))
    except Exception:
        return 0.0


def _chat(dest=None):
    d = dest or cfg().get('dest', 'group')
    return str(cfg().get('dm_chat', DM_CHAT)) if d == 'dm' else str(cfg().get('group_chat', GROUP_CHAT))


def pretty(cam_name):
    s = str(cam_name or 'camera')
    s = re.sub(r'(?i)camera\s*', 'Camera ', s).strip()
    return s


def _log(msg):
    logging.info('  [seq] ' + msg)


# --------------------------------------------------------------- telegram
def _tg_text(text, chat, silent=False):
    body = {'chat_id': chat, 'text': text}
    if silent:
        body['disable_notification'] = True
    req = urllib.request.Request(
        'https://api.telegram.org/bot%s/sendMessage' % _ctx['token'],
        data=json.dumps(body).encode('utf-8'),
        headers={'Content-Type': 'application/json'}, method='POST')
    with urllib.request.urlopen(req, timeout=15) as r:
        res = json.loads(r.read().decode('utf-8'))
    if not res.get('ok'):
        raise ValueError('telegram text error %s' % res)


def _tg_photo(img, caption, chat, silent=False):
    b = '----BmessSeqBoundary'
    parts = ['--%s\r\nContent-Disposition: form-data; name="chat_id"\r\n\r\n%s\r\n' % (b, chat),
             '--%s\r\nContent-Disposition: form-data; name="caption"\r\n\r\n%s\r\n' % (b, caption[:1000])]
    if silent:
        parts.append('--%s\r\nContent-Disposition: form-data; name="disable_notification"\r\n\r\ntrue\r\n' % b)
    parts.append('--%s\r\nContent-Disposition: form-data; name="photo"; filename="seq.jpg"\r\nContent-Type: image/jpeg\r\n\r\n' % b)
    body = ''.join(parts).encode('utf-8') + img + ('\r\n--%s--\r\n' % b).encode('utf-8')
    req = urllib.request.Request(
        'https://api.telegram.org/bot%s/sendPhoto' % _ctx['token'], data=body,
        headers={'Content-Type': 'multipart/form-data; boundary=%s' % b}, method='POST')
    with urllib.request.urlopen(req, timeout=20) as r:
        res = json.loads(r.read().decode('utf-8'))
    if not res.get('ok'):
        raise ValueError('telegram photo error %s' % res)


# ------------------------------------------------------------ rolling buffer
def _buffer_loop():
    while True:
        try:
            if not (cfg().get('enabled') or _ctx.get('force_buffer')):
                time.sleep(3)
                continue
            t_start = time.time()
            for oid in cfg().get('oids', SEQ_OIDS):
                try:
                    img = _ctx['grab'](oid)
                    with _lock:
                        _buf.setdefault(oid, deque(maxlen=BEFORE + 3)).append((time.time(), img))
                except Exception as _ge:
                    _gerr[oid] = _gerr.get(oid, 0) + 1
                    if _gerr[oid] in (1, 10, 100) or _gerr[oid] % 1000 == 0:
                        logging.error('  [seq] buf-diag grab oid %s failed (%d so far): %s' % (oid, _gerr[oid], repr(_ge)[:120]))
            if time.time() - _diag['t'] > 120:
                _diag['t'] = time.time()
                with _lock:
                    sizes = dict((k, len(v)) for k, v in _buf.items())
                logging.info('  [seq] buf-diag buffer sizes %s' % sizes)
            time.sleep(max(0.05, 1.0 - (time.time() - t_start)))
        except Exception as e:
            logging.error('  [seq] buffer loop error: %s' % e)
            time.sleep(2)


def _summary_loop():
    last_hour = datetime.now().strftime('%Y%m%d%H')
    while True:
        time.sleep(20)
        try:
            h = datetime.now().strftime('%Y%m%d%H')
            if h == last_hour:
                continue
            last_hour = h
            with _lock:
                counts = dict(_quiet)
                _quiet.clear()
            total = sum(counts.values())
            if total and cfg().get('enabled') and cfg().get('quiet_summary', True):
                detail = ', '.join('%s: %d' % (k, v) for k, v in sorted(counts.items()))
                _tg_text('Motion check, last hour: %d movements, no person found (%s).' % (total, detail),
                         _chat(), silent=True)
        except Exception as e:
            logging.error('  [seq] summary loop error: %s' % e)


def count_quiet(oid, cam_name):
    with _lock:
        k = pretty(cam_name)
        _quiet[k] = _quiet.get(k, 0) + 1


def init_from(mod, force_buffer=False):
    """Called once from alert_listener main with the listener module."""
    global _threads_started
    _ctx.update({
        'token': mod.TELEGRAM_TOKEN,
        'grab': mod.grab_snapshot,
        'vision': mod.vision_request,
        'img_block': mod.img_block,
        'model': mod.MODEL_TRIAGE,
        'fallback': getattr(mod, '_seq_fallback', None),
        'on_person': getattr(mod, '_seq_on_person', None),
        'force_buffer': force_buffer,
    })
    if not _threads_started:
        _threads_started = True
        threading.Thread(target=_buffer_loop, daemon=True).start()
        threading.Thread(target=_summary_loop, daemon=True).start()
        threading.Thread(target=_cleanup_evidence, daemon=True).start()
    logging.info('  [seq] sequence review %s (config/seq_review.json)' % ('ENABLED' if cfg().get('enabled') else 'disabled'))


def _cleanup_evidence():
    try:
        if not os.path.isdir(EVID_DIR):
            return
        cut = time.time() - KEEP_DAYS * 86400
        for d in os.listdir(EVID_DIR):
            p = os.path.join(EVID_DIR, d)
            if os.path.isdir(p) and os.path.getmtime(p) < cut:
                shutil.rmtree(p, ignore_errors=True)
    except Exception as e:
        logging.error('  [seq] evidence cleanup error: %s' % e)


# ------------------------------------------------------------------ review
def _decode(img):
    try:
        arr = np.frombuffer(img, dtype=np.uint8)
        return cv2.imdecode(arr, cv2.IMREAD_COLOR)
    except Exception:
        return None


def make_sheet(frames, cols=5, tw=384, th=216):
    n = len(frames)
    rows = int(math.ceil(n / float(cols)))
    sheet = np.zeros((rows * th, cols * tw, 3), dtype=np.uint8)
    for i, fr in enumerate(frames):
        im = _decode(fr['img'])
        r, c = divmod(i, cols)
        if im is not None:
            tile = cv2.resize(im, (tw, th), interpolation=cv2.INTER_AREA)
            sheet[r * th:(r + 1) * th, c * tw:(c + 1) * tw] = tile
        label = '%d (%+ds)' % (i + 1, fr['off'])
        cv2.putText(sheet, label, (c * tw + 6, r * th + 22), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 0), 4, cv2.LINE_AA)
        cv2.putText(sheet, label, (c * tw + 6, r * th + 22), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 255), 2, cv2.LINE_AA)
    ok, buf = cv2.imencode('.jpg', sheet, [cv2.IMWRITE_JPEG_QUALITY, 85])
    return buf.tobytes()


def _parse_json(raw):
    t = (raw or '').strip()
    if t.startswith('```'):
        t = t.split('```')[1]
        if t.startswith('json'):
            t = t[4:]
        t = t.strip()
    try:
        return json.loads(t)
    except Exception:
        m = re.search(r'\{.*\}', t, re.S)
        if m:
            try:
                return json.loads(m.group(0))
            except Exception:
                return None
    return None


def vision_review(cam_name, frames):
    n = len(frames)
    sheet = make_sheet(frames)
    prompt = (
        'Security camera sequence from %s: %d frames about one second apart, tiled left to right then top to bottom, '
        'numbered 1 to %d (each label also shows seconds relative to the motion trigger).\n'
        'Decide whether a PERSON (full body, partial body, silhouette, or a clearly human-shaped figure) appears in ANY frame.\n'
        'Ignore pets, reflections, headlights, curtains, statues, plant stands, coat racks, and corrupted or streaked frames '
        '(a frame that is mostly colored stripes or blocks is a camera glitch, not motion).\n'
        'Reply with ONLY compact JSON (no markdown):\n'
        '{"frames":[{"n":1,"person":0.0}, ...one entry per frame...],"best_frame":<n or 0>,'
        '"description":"<one sentence: what a person is doing and where, or what the room shows if empty>",'
        '"glitch_frames":[<n>...]}\n'
        'person is a probability 0.0-1.0 for that frame. Be conservative: use 0.0 when nothing human-shaped is visible.'
    ) % (pretty(cam_name), n, n)
    content = [_ctx['img_block'](sheet, resize=False), {'type': 'text', 'text': prompt}]
    raw = _ctx['vision'](_ctx['model'], content, max_tokens=1200)
    data = _parse_json(raw)
    if not isinstance(data, dict):
        raise ValueError('sequence vision JSON parse failed: %s' % (raw or '')[:200])
    probs = {}
    for e in data.get('frames') or []:
        try:
            probs[int(e.get('n'))] = max(0.0, min(1.0, float(e.get('person', 0))))
        except Exception:
            pass
    try:
        best = int(data.get('best_frame') or 0)
    except Exception:
        best = 0
    return {'probs': probs, 'best': best,
            'desc': str(data.get('description') or '').strip(), 'sheet': sheet,
            'glitch': data.get('glitch_frames') or []}


def _save_evidence(oid, cam_name, t_event, frames, sheet):
    try:
        day = datetime.fromtimestamp(t_event).strftime('%Y-%m-%d')
        d = os.path.join(EVID_DIR, day, '%s_%s' % (re.sub(r'\W+', '', pretty(cam_name)),
                                                  datetime.fromtimestamp(t_event).strftime('%H%M%S')))
        os.makedirs(d, exist_ok=True)
        for i, fr in enumerate(frames):
            with open(os.path.join(d, 'f%02d_%+03ds.jpg' % (i + 1, fr['off'])), 'wb') as fh:
                fh.write(fr['img'])
        if sheet:
            with open(os.path.join(d, 'sheet.jpg'), 'wb') as fh:
                fh.write(sheet)
        return d
    except Exception as e:
        logging.error('  [seq] evidence save failed: %s' % e)
        return None


def collect_frames(oid, t0_img, t_event, before=BEFORE, after=AFTER):
    # oid-int-fix: the listener passes oid as a string from the URL; the buffer is keyed by int
    try:
        oid = int(oid)
    except Exception:
        pass
    frames = []
    with _lock:
        items = [x for x in list(_buf.get(oid, [])) if x[0] <= t_event - 0.4]
    _log('buf-diag oid %s: %d buffered frames available before trigger' % (oid, len(items)))
    for ts, img in items[-before:]:
        frames.append({'off': int(round(ts - t_event)), 'img': img})
    frames.append({'off': 0, 'img': t0_img})
    for i in range(1, after + 1):
        wait = (t_event + i) - time.time()
        if wait > 0:
            time.sleep(wait)
        try:
            frames.append({'off': i, 'img': _ctx['grab'](oid)})
        except Exception:
            pass
    return frames


def _decide(res, frames):
    probs = res['probs']
    if not probs:
        return 'none', 0.0, []
    ranked = sorted(probs.items(), key=lambda kv: -kv[1])
    top = ranked[0][1]
    if top >= 0.50:
        kind = 'person'
    elif top >= 0.25:
        kind = 'maybe'
    else:
        kind = 'none'
    picks = []
    if kind != 'none':
        best = res['best'] if (res['best'] in probs and probs[res['best']] >= top - 0.15) else ranked[0][0]
        picks.append(best)
        if kind == 'person':
            for n, p in ranked[1:]:
                if p >= 0.50 and abs(n - best) >= 4 and 1 <= n <= len(frames):
                    picks.append(n)
                    break
    return kind, top, picks


def _deliver(oid, cam_name, t_event, frames, res, dest=None):
    chat = _chat(dest)
    kind, top, picks = _decide(res, frames)
    cam = pretty(cam_name)
    when = datetime.fromtimestamp(t_event).strftime('%H:%M:%S')
    span = frames[-1]['off'] - frames[0]['off']
    desc = res['desc'] or ''
    if kind == 'person':
        for n in picks:
            cap = ('PERSON ON %s - %s\n%s\nCHECKED %d FRAMES OVER %d S - FRAME %d SHOWN (%d%%)' %
                   (cam.upper(), when, desc.upper(), len(frames), span, n, int(res['probs'][n] * 100)))
            _tg_photo(frames[n - 1]['img'], cap, chat, silent=False)
        return kind, top, picks
    if kind == 'maybe':
        n = picks[0]
        cap = ('Possible person on %s - %s - check this frame.\n%s\nChecked %d frames over %d s, frame %d shown (%d%%).' %
               (cam, when, desc, len(frames), span, n, int(res['probs'][n] * 100)))
        _tg_photo(frames[n - 1]['img'], cap, chat, silent=False)
        return kind, top, picks
    # 2026-12-07 (Operator/Anne/Nick): no-person results are not posted to the group; log only.
    logging.info('  [seq] checked %s at %s: no person in %d frames over %d s (not posted)' % (cam, when, len(frames), span))
    return kind, top, picks


def review_now(oid, cam_name, t0_img, triage=None, ts_str='', dest=None, send_warning=False):
    """Blocking: collect frames, one vision call, deliver. Returns summary dict. Raises on failure."""
    t_event = time.time()
    chat = _chat(dest)
    if send_warning:
        _tg_text('Possible movement on %s.' % pretty(cam_name), chat, silent=False)
    frames = collect_frames(oid, t0_img, t_event)
    res = vision_review(cam_name, frames)
    folder = _save_evidence(oid, cam_name, t_event, frames, res['sheet'])
    kind, top, picks = _deliver(oid, cam_name, t_event, frames, res, dest)
    _log('%s %s: %s top=%.0f%% picks=%s frames=%d evidence=%s' % (pretty(cam_name), ts_str, kind, top * 100, picks, len(frames), folder))
    return {'kind': kind, 'top': top, 'picks': picks, 'frames': len(frames), 'evidence': folder, 'desc': res['desc']}


def _run(oid, cam_name, t0_img, triage, ts_str):
    try:
        try:
            _p = float((triage or {}).get('human_probability', 0) or 0)
        except Exception:
            _p = 0.0
        out = review_now(oid, cam_name, t0_img, triage, ts_str,
                         send_warning=bool(cfg().get('warn_text', True)) and _p >= warn_min_prob())
        if out['kind'] in ('person', 'maybe') and _ctx.get('on_person'):
            try:
                _ctx['on_person'](oid, t0_img, out['desc'], out['top'], ts_str)
            except Exception as e:
                logging.error('  [seq] on_person callback failed: %s' % e)
    except Exception as e:
        logging.error('  [seq] review failed (%s) - falling back to single-frame alert' % e)
        fb = _ctx.get('fallback')
        if fb:
            try:
                fb(oid, cam_name, t0_img, triage, ts_str)
            except Exception as e2:
                logging.error('  [seq] fallback failed: %s' % e2)
    finally:
        with _lock:
            _active.pop(oid, None)


def begin_review(oid, cam_name, t0_img, triage, ts_str):
    """Non-blocking entry from handle_alert. Returns True if the sequence path took the event."""
    try:
        oid = int(oid)
    except Exception:
        pass
    now = datetime.now()
    day = now.strftime('%Y-%m-%d')
    with _lock:
        if _day['d'] != day:
            _day['d'] = day
            _day['n'] = 0
        if oid in _active and time.time() - _active[oid] < 40:
            _log('%s: review already running - merged' % pretty(cam_name))
            return True
        if _day['n'] >= int(cfg().get('daily_limit', 150)):
            _log('daily review limit reached - using single-frame path')
            return False
        _day['n'] += 1
        _active[oid] = time.time()
    threading.Thread(target=_run, args=(oid, cam_name, t0_img, triage, ts_str), daemon=True).start()
    return True
