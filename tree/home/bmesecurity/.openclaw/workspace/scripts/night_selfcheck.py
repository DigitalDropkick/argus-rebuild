#!/usr/bin/env python3
"""night_selfcheck.py - free self check + guarded self-repair (no AI/API).
Group gets ONE plain-English line (final result only). Problem detail goes to Operator DM only.
  --dest group|dm|none   where to post (default group)
  --dry-run              print only, change nothing
  --no-repair            check/report only
Repairs (max one pass, then re-check; never when mode=taken_down or a maintenance_hold is set):
  1. alert listener / camera watchdog not running  -> systemctl restart it
  2. Agent DVR not answering                       -> restart AgentDVR, wait, re-send record=true to every live camera
  3. a camera view not writing new video           -> re-send record=true to that camera (no DVR restart)
Never changed: firewall, motion-arming mode, paging, camera power. Those are only reported.
"""
import argparse, json, os, re, subprocess, time, glob, urllib.request
from datetime import datetime

WS = os.path.expanduser('~/.openclaw/workspace')
GROUP = 'REBUILD_GROUP_CHAT_1_END'
DM = 'REBUILD_DM_CHAT_2_END'
VIDEO = '/opt/AgentDVR/Media/WebServerRoot/Media/video'
DVR = 'http://localhost:8090'
LOG = os.path.join(WS, 'logs/night_selfcheck.log')

def log(msg):
    try:
        with open(LOG, 'a') as fh: fh.write('%s %s\n' % (datetime.now().strftime('%F %T'), msg))
    except Exception: pass

def token():
    for f in ('scripts/camera_watchdog.py', 'scripts/after_hours_start.sh'):
        try:
            m = re.search(r'(\d{8,12}:[A-Za-z0-9_-]{30,})', open(os.path.join(WS, f)).read())
            if m: return m.group(1)
        except Exception: pass
    return None

def send(chat, text):
    t = token()
    if not t: return 'no token'
    body = json.dumps({'chat_id': chat, 'text': text}).encode()
    req = urllib.request.Request('https://api.telegram.org/bot%s/sendMessage' % t, data=body,
                                 headers={'Content-Type': 'application/json'}, method='POST')
    try:
        urllib.request.urlopen(req, timeout=20).read(); return 'sent'
    except Exception as e:
        return 'failed: %s' % e

def sh(cmd, timeout=40):
    try:
        return subprocess.run(cmd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout).stdout.decode(errors='replace')
    except Exception as e:
        return 'ERR %s' % e

def state():
    try: return json.load(open(os.path.join(WS, 'config/staff_mode_state.json')))
    except Exception: return {}

def gather(mode):
    """returns dict(problems=[(code,text,arg)], info...)"""
    problems = []
    svc_down = []
    for s in ('AgentDVR', 'bmess-alert-listener', 'bmess-camera-watchdog'):
        if sh('systemctl is-active %s' % s).strip() != 'active':
            svc_down.append(s)
    dvr_ok = True; rec = 0
    try:
        st = json.loads(urllib.request.urlopen(DVR + '/command.cgi?cmd=getStatus', timeout=6).read()); rec = st.get('recording', 0)
    except Exception:
        dvr_ok = False
    for s in svc_down:
        if s == 'AgentDVR': problems.append(('dvr', 'Agent DVR service not running', None))
        else: problems.append(('svc', '%s not running' % s, s))
    if dvr_ok is False and 'AgentDVR' not in svc_down: problems.append(('dvr', 'Agent DVR not answering', None))
    try:
        urllib.request.urlopen('http://127.0.0.1:5050/health', timeout=5).read()
    except Exception:
        if 'bmess-alert-listener' not in svc_down: problems.append(('svc', 'alert listener not answering', 'bmess-alert-listener'))
    out = sh('cd %s && python3 scripts/night_watch_config.py status 2>&1' % WS) if dvr_ok else ''
    m = re.search(r'CONNECTED\s+(\d+)', out); connected = int(m.group(1)) if m else 0
    flags = re.findall(r'oid=(\d+) name=([^\n]*?) recordmode=(\d+) det_enabled=(\w+) alerts_active=(\w+)', out)
    acts = re.findall(r'oid=(\d+) active=(\w+) ident=nightwatch', out)
    n_cam = len(flags)
    n_alert = sum(1 for f in flags if f[4] == 'True'); n_act = sum(1 for x in acts if x[1] == 'True')
    if dvr_ok and (connected == 0 or connected < n_cam):
        problems.append(('cams', 'only %d of %d cameras connected' % (connected, n_cam), None))
    missing = []
    if mode != 'taken_down' and dvr_ok:
        now = time.time(); fresh = set()
        for f in glob.glob(VIDEO + '/*/*.mkv') + glob.glob(VIDEO + '/*/*.mp4'):
            if now - os.path.getmtime(f) <= 90:
                mm = re.match(r'(\d+)_', os.path.basename(f))
                if mm: fresh.add(mm.group(1))
        missing = [f[0] for f in flags if f[0] not in fresh]
        for o in missing: problems.append(('rec', 'no new recording from camera view oid %s' % o, o))
    armed = (n_cam > 0 and n_alert == n_cam and len(acts) > 0 and n_act == len(acts))
    return dict(problems=problems, armed=armed, n_cam=n_cam, n_alert=n_alert, n_act=n_act, n_acts=len(acts),
                connected=connected, rec=rec, missing=missing, flags=flags)

def repair(res, notes):
    codes = [p[0] for p in res['problems']]
    if 'dvr' in codes:
        notes.append('restarted Agent DVR'); log('repair: restart AgentDVR')
        sh('sudo -n systemctl restart AgentDVR', 60)
        for _ in range(12):
            time.sleep(5)
            try:
                urllib.request.urlopen(DVR + '/command.cgi?cmd=getStatus', timeout=4).read(); break
            except Exception: pass
        time.sleep(25)
        oids = [f[0] for f in res['flags']] or ['11', '12', '13', '14', '15', '16']
        for o in oids:
            sh('curl -s -m 8 "%s/command.cgi?cmd=record&oid=%s&ot=2&on=true"' % (DVR, o), 15)
        log('repair: record=true sent to %s' % oids)
    for c, t, arg in res['problems']:
        if c == 'svc':
            notes.append('restarted %s' % arg); log('repair: restart %s' % arg)
            sh('sudo -n systemctl restart %s' % arg, 40)
        elif c == 'rec' and 'dvr' not in codes:
            notes.append('re-sent record to camera view %s' % arg); log('repair: record=true oid %s' % arg)
            sh('curl -s -m 8 "%s/command.cgi?cmd=record&oid=%s&ot=2&on=true"' % (DVR, arg), 15)
    time.sleep(35)

def main():
    ap = argparse.ArgumentParser(); ap.add_argument('--dest', default='group'); ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--no-repair', action='store_true')
    a = ap.parse_args()
    sm = state(); mode = sm.get('mode', '?'); paging = sm.get('paging', '?')
    stamp = datetime.now().strftime('%-I:%M %p')
    if sm.get('maintenance_hold'):
        msg = 'Night check %s skipped: maintenance hold is set.' % stamp
        print(msg); log(msg)
        if not a.dry_run and a.dest != 'none': print('dm:', send(DM, msg))
        return
    res = gather(mode); first = [p[1] for p in res['problems']]; notes = []
    can_fix = (not a.no_repair) and (not a.dry_run) and mode != 'taken_down'
    if res['problems'] and can_fix:
        repair(res, notes); sm = state(); mode = sm.get('mode', mode); paging = sm.get('paging', paging)
        res = gather(mode)
    problems = [p[1] for p in res['problems']]
    if res['armed'] and paging != 'on' and mode not in ('taken_down',): pass
    if mode == 'taken_down':
        grp = 'ℹ️ Night check %s: site is in Taken down mode, recording and motion alerts are off.' % stamp
    elif problems:
        grp = '⚠️ Night check %s: needs attention. I am looking into it.' % stamp
    elif res['armed'] and notes:
        grp = '✅ Night check %s: all %d cameras recording, motion alerts armed. (A problem was found and fixed automatically.)' % (stamp, res['n_cam'])
    elif res['armed']:
        grp = '✅ Night check %s: all %d cameras recording, motion alerts armed.' % (stamp, res['n_cam'])
    else:
        grp = 'ℹ️ Night check %s: all %d cameras recording. Motion alerts are OFF (site is in %s mode).' % (stamp, res['n_cam'], mode.replace('_', ' ').title())
        if notes: grp += ' (A problem was found and fixed automatically.)'
    detail = 'mode=%s paging=%s connected=%s cams=%d alerts_active=%d actions=%d/%d dvr_recording=%s' % (
        mode, paging, res['connected'], res['n_cam'], res['n_alert'], res['n_act'], res['n_acts'], res['rec'])
    dm = grp + '\n'
    if first: dm += 'Found: ' + '; '.join(first) + '\n'
    if notes: dm += 'Did: ' + '; '.join(notes) + '\n'
    if problems: dm += 'Still wrong: ' + '; '.join(problems) + '\n'
    dm += detail
    print(grp); print(dm); log(dm.replace('\n', ' | '))
    if a.dry_run or a.dest == 'none': return
    if a.dest == 'dm':
        print('dm:', send(DM, dm))
    else:
        print('group:', send(GROUP, grp))
        if problems or notes: print('dm:', send(DM, dm))

if __name__ == '__main__':
    main()
