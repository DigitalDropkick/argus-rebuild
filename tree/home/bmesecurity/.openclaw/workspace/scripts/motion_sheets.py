#!/usr/bin/env python3
"""motion_sheets.py - free, local motion finder + contact-sheet builder for Agent DVR footage.
No AI / no API. Needs only python3 + ffmpeg/ffprobe (Agent DVR ships them).

Example (Agent DVR on Linux):
  python3 motion_sheets.py --video-root /opt/AgentDVR/Media/WebServerRoot/Media/video \
     --start "2026-10-31 08:50" --end "2026-11-02 09:30" --out ~/motion_out
  (add --scan-only first to see counts per camera/hour before building sheets)

Output: OUT/sheets/*.jpg (6x5 grids, one frame every --every s, motion only),
        OUT/index.html (open in a browser), OUT/index.csv, OUT/scan.csv, OUT/summary.txt
Notes: file times come from the Agent DVR file names (local clock). During a clock-change
       hour (names repeat) both copies are scanned.
"""
import argparse, os, re, subprocess, sys, csv, shutil, html
from datetime import datetime, timedelta
from concurrent.futures import ThreadPoolExecutor

NAME_RE = re.compile(r'^(\d+)_(\d{4}-\d{2}-\d{2})_(\d{2})-(\d{2})-(\d{2})_(\d+)\.(mkv|mp4)$')
W, H = 64, 36
N = W * H

def mkenv(ffmpeg):
    env = dict(os.environ)
    d = os.path.dirname(os.path.abspath(ffmpeg))
    lib = os.path.join(os.path.dirname(d), 'lib')
    if os.path.isdir(lib):
        env['LD_LIBRARY_PATH'] = lib + ((':' + env['LD_LIBRARY_PATH']) if env.get('LD_LIBRARY_PATH') else '')
    return env

def parse_dt(s):
    for fmt in ('%Y-%m-%d %H:%M', '%Y-%m-%d %H:%M:%S'):
        try: return datetime.strptime(s, fmt)
        except ValueError: pass
    sys.exit('bad time: ' + s)

def duration(ffprobe, env, f):
    r = subprocess.run([ffprobe, '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', f],
                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env)
    try: return float(r.stdout.decode().strip())
    except Exception: return 0.0

def frac(a, b, pix):
    return sum(1 for x, y in zip(a, b) if abs(x - y) > pix) / N

def scan_file(ffmpeg, env, f, thresh, pix):
    p = subprocess.Popen([ffmpeg, '-nostdin', '-v', 'error', '-threads', '2', '-i', f,
                          '-vf', 'fps=2,scale=%d:%d,format=gray' % (W, H), '-f', 'rawvideo', '-'],
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env)
    frames = []
    while True:
        b = p.stdout.read(N)
        if len(b) < N: break
        frames.append(b)
    p.wait()
    hits, glitches = [], 0
    for i in range(1, len(frames)):
        fr = frac(frames[i - 1], frames[i], pix)
        if fr > 0.5:
            # whole-picture change that snaps back = corrupted packet, not motion
            if i + 1 < len(frames) and frac(frames[i - 1], frames[i + 1], pix) < thresh * 3:
                glitches += 1; continue
            if i >= 2 and frac(frames[i - 2], frames[i], pix) < thresh * 3:
                continue
        if fr > thresh: hits.append(i / 2.0)
    return hits, glitches

def segments(hits, gap, pad, dur):
    segs = []
    for t in hits:
        if segs and t - segs[-1][1] <= gap: segs[-1][1] = t
        else: segs.append([t, t])
    return [(max(0.0, a - pad), min(dur, b + pad)) for a, b in segs]

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--video-root', required=True)
    ap.add_argument('--start', required=True); ap.add_argument('--end', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--ffmpeg', default='/opt/AgentDVR/ffmpeg7/bin/ffmpeg')
    ap.add_argument('--ffprobe', default=None)
    ap.add_argument('--every', type=float, default=4.0)
    ap.add_argument('--cols', type=int, default=6); ap.add_argument('--rows', type=int, default=5)
    ap.add_argument('--thresh', type=float, default=0.01, help='fraction of tiny-picture pixels that must change')
    ap.add_argument('--pix', type=int, default=25, help='per-pixel brightness change that counts (0-255)')
    ap.add_argument('--gap', type=float, default=8.0); ap.add_argument('--pad', type=float, default=3.0)
    ap.add_argument('--jobs', type=int, default=2)
    ap.add_argument('--skip-oids', default='', help='comma list of oids to skip (e.g. duplicate substream)')
    ap.add_argument('--label', action='append', default=[], help='OID=Name, e.g. 12=Front')
    ap.add_argument('--scan-only', action='store_true')
    a = ap.parse_args()
    ffprobe = a.ffprobe or os.path.join(os.path.dirname(a.ffmpeg), 'ffprobe')
    env = mkenv(a.ffmpeg)
    t0, t1 = parse_dt(a.start), parse_dt(a.end)
    skip = set(x.strip() for x in a.skip_oids.split(',') if x.strip())
    labels = dict(x.split('=', 1) for x in a.label)
    out = os.path.expanduser(a.out)
    os.makedirs(os.path.join(out, 'sheets'), exist_ok=True)

    files = []
    for dp, dn, fn in os.walk(a.video_root):
        dn[:] = [d for d in dn if d not in ('archive', 'thumbs', 'grabs', 'evidence')]
        for n in fn:
            m = NAME_RE.match(n)
            if not m: continue
            oid = m.group(1)
            if oid in skip: continue
            st = datetime.strptime(m.group(2) + ' ' + m.group(3) + ':' + m.group(4) + ':' + m.group(5), '%Y-%m-%d %H:%M:%S')
            if st > t1 or st < t0 - timedelta(minutes=20): continue
            files.append((oid, st, os.path.join(dp, n)))
    files.sort(key=lambda x: (x[0], x[1], x[2]))
    print('files to scan:', len(files), flush=True)

    def work(item):
        oid, st, f = item
        d = duration(ffprobe, env, f)
        hits, gl = scan_file(a.ffmpeg, env, f, a.thresh, a.pix)
        return oid, st, f, d, hits, gl

    results = []
    with ThreadPoolExecutor(max_workers=a.jobs) as ex:
        for i, r in enumerate(ex.map(work, files), 1):
            results.append(r)
            if i % 10 == 0 or i == len(files): print('scanned %d/%d' % (i, len(files)), flush=True)

    per = {}   # (cam, hour) -> [segments, motion seconds]
    segl = []  # (cam, start_dt, f, off0, off1)
    for oid, st, f, d, hits, gl in results:
        cam = labels.get(oid, 'oid' + oid)
        for (o0, o1) in segments(hits, a.gap, a.pad, d):
            s = st + timedelta(seconds=o0)
            if s < t0 or s > t1: continue
            segl.append((cam, s, f, o0, o1))
            k = (cam, s.strftime('%Y-%m-%d %H:00'))
            v = per.setdefault(k, [0, 0.0]); v[0] += 1; v[1] += (o1 - o0)
    with open(os.path.join(out, 'scan.csv'), 'w', newline='') as fh:
        w = csv.writer(fh); w.writerow(['camera', 'hour', 'segments', 'motion_seconds'])
        for (cam, hr), (n, s) in sorted(per.items()): w.writerow([cam, hr, n, round(s)])
    tot = {}
    for cam, s, f, o0, o1 in segl:
        tot.setdefault(cam, [0, 0.0]); tot[cam][0] += 1; tot[cam][1] += (o1 - o0)
    lines = ['window %s -> %s' % (t0, t1), 'thresh=%s pix=%s every=%ss' % (a.thresh, a.pix, a.every)]
    est_total = 0
    for cam, (n, s) in sorted(tot.items()):
        fr = int(s / a.every) + n
        est_total += fr
        lines.append('%s: %d motion segments, %d s of motion, ~%d frames, ~%d sheets' % (cam, n, s, fr, -(-fr // (a.cols * a.rows))))
    lines.append('TOTAL ~%d frames, ~%d sheets' % (est_total, -(-est_total // (a.cols * a.rows))))
    open(os.path.join(out, 'summary.txt'), 'w').write('\n'.join(lines) + '\n')
    print('\n'.join(lines), flush=True)
    if a.scan_only: return

    # extract frames for motion segments
    fdir = os.path.join(out, 'frames'); os.makedirs(fdir, exist_ok=True)
    framelist = {}
    for idx, (cam, s, f, o0, o1) in enumerate(sorted(segl, key=lambda x: (x[0], x[1]))):
        tmp = os.path.join(fdir, 'tmp_%06d_%%03d.jpg' % idx)
        dur = max(a.every, o1 - o0)
        subprocess.run([a.ffmpeg, '-nostdin', '-v', 'error', '-y', '-ss', '%.2f' % o0, '-i', f, '-t', '%.2f' % dur,
                        '-vf', 'fps=1/%s,scale=320:180' % a.every, '-q:v', '5', tmp],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
        k = 1
        while True:
            p = tmp % k
            if not os.path.exists(p): break
            ft = s + timedelta(seconds=(k - 1) * a.every)
            framelist.setdefault(cam, []).append((ft, p)); k += 1
    per_sheet = a.cols * a.rows
    idx_rows = []; sheets_by_cam = {}
    for cam, fl in sorted(framelist.items()):
        fl.sort(); seen = set(); uniq = []
        for ft, p in fl:
            key = ft.strftime('%Y%m%d%H%M%S')
            if key in seen: continue
            seen.add(key); uniq.append((ft, p))
        for si in range(0, len(uniq), per_sheet):
            chunk = uniq[si:si + per_sheet]
            name = '%s_%s_%04d.jpg' % (cam, chunk[0][0].strftime('%m%d_%H%M%S'), si // per_sheet + 1)
            lst = os.path.join(fdir, 'list.txt')
            with open(lst, 'w') as fh:
                for ft, p in chunk: fh.write("file '%s'\nduration 1\n" % p)
                fh.write("file '%s'\n" % chunk[-1][1])
            subprocess.run([a.ffmpeg, '-nostdin', '-v', 'error', '-y', '-f', 'concat', '-safe', '0', '-i', lst,
                            '-vf', 'tile=%dx%d:padding=2:margin=2' % (a.cols, a.rows), '-frames:v', '1', '-q:v', '4',
                            os.path.join(out, 'sheets', name)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
            sheets_by_cam.setdefault(cam, []).append((name, chunk))
            for pos, (ft, p) in enumerate(chunk): idx_rows.append([name, pos + 1, cam, ft.strftime('%Y-%m-%d %H:%M:%S')])
    with open(os.path.join(out, 'index.csv'), 'w', newline='') as fh:
        w = csv.writer(fh); w.writerow(['sheet', 'position(row-major)', 'camera', 'frame_time']); w.writerows(idx_rows)
    h = ['<html><meta name=viewport content="width=device-width"><body style="background:#111;color:#ddd;font-family:sans-serif">',
         '<h2>Motion sheets %s to %s</h2><pre>%s</pre>' % (t0, t1, html.escape('\n'.join(lines)))]
    for cam, lst2 in sorted(sheets_by_cam.items()):
        h.append('<h3>%s (%d sheets)</h3>' % (html.escape(cam), len(lst2)))
        for name, chunk in lst2:
            h.append('<p>%s &ndash; %s &nbsp; (%d frames, left-to-right, top-to-bottom)<br><a href="sheets/%s"><img src="sheets/%s" style="width:100%%;max-width:1400px"></a></p>' % (
                chunk[0][0].strftime('%a %m-%d %H:%M:%S'), chunk[-1][0].strftime('%H:%M:%S'), len(chunk), name, name))
    h.append('</body></html>')
    open(os.path.join(out, 'index.html'), 'w').write('\n'.join(h))
    shutil.rmtree(fdir, ignore_errors=True)
    print('done. open %s/index.html' % out, flush=True)

if __name__ == '__main__':
    main()
