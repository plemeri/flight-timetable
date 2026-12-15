#!/usr/bin/env python3
"""Pull airline takeoffs and landings out of one day of adsb.lol history (ODbL).

The day is a tar of readsb trace_full_*.json (gzip JSON, one aircraft per file), published daily at
github.com/adsblol/globe_history_<year> as split parts (.tar.aa, .tar.ab, ...). Pipe the joined parts in:

  (curl -sL <url>.tar.aa; curl -sL <url>.tar.ab) | python3 legs.py airport-table.json > legs-YYYY-MM-DD.tsv

Nothing is written to disk but the output. One line per leg that starts at a known airport:
  callsign  dep_icao  takeoff_unix  arr_icao_or_-  landing_unix_or_0  type  registration

With a second argument (a path), each leg flown between two different known airports also gets its shape written
there (gzip), for tracks.py: where the aircraft was, sideways of the great circle, at fixed fractions of the way.
  callsign  dep_icao  arr_icao  takeoff_unix  x_1,...,x_63
  x_k  km left (+) or right (-) of the great circle dep -> arr where the aircraft passed k/64 of the way along it;
       empty where it wasn't seen (no receiver over the ocean, the trace cut at midnight)
"""
import gzip, math, os, re, sys, tarfile
from multiprocessing import Pool

import orjson

AIRLINE = re.compile(r'^[A-Z]{3}[0-9][0-9A-Z]{0,3}$')
NEAR_KM = 9.0          # an airport counts if a point at or below LOW_FT is within this distance of its reference point
LOW_FT = 2500
SEEN_FT = 10000        # where receivers don't see the ground, the first/last point of a leg up to this altitude
KM_PER_KFT = 5.0       # may be this far out per 1000 ft (a 3° path is ~5.6 km per 1000 ft)
FAR_FT = 20000         # past that, a leg that starts or ends climbing/descending straight at an airport
FAR_DEG = 25           # (track within this many degrees of the airport, distance fitting the altitude) counts too
AFTER_S = 6 * 3600     # a leg first seen high within this long of a landing may start at that airport
GAP_S = 1800           # a gap this long (or readsb's new-leg flag) starts a new leg
CLIMB_FPM = 1800       # used to back out the takeoff time when the first point is already airborne
REACH_KM = 60          # a leg's landing taken from the aircraft's next takeoff at X: X within this of where it was
TURN_MIN = 20          # last seen, plus this far per minute (KM_PER_MIN) of the time before that takeoff,
KM_PER_MIN = 15        # less a turnaround of TURN_MIN
NEAR_PAIR_KM = 120     # two airports this close can't be told apart by a descent seen from far off
BINS = 64              # a leg's shape: cross-track at k/BINS of the way, k = 1..BINS-1
BIN_GAP_KM = 350       # a bin between two points further apart than this along the way is left empty
MIN_SHAPE_KM = 150     # shorter legs fly the great circle closely enough: no shape
SHAPE_STEP_S = 60

AP = {}
GRID = {}


def load_airports(path):
    for icao, a in orjson.loads(open(path, 'rb').read()).items():
        lat, lon = a[4], a[5]
        AP[icao] = (lat, lon)
        GRID.setdefault((int(math.floor(lat)), int(math.floor(lon))), []).append(icao)


def reach(alt):
    """How far from an airport a point at `alt` ft can be and still be that airport's takeoff or landing."""
    if not isinstance(alt, (int, float)) or alt > SEEN_FT:
        return 0
    return NEAR_KM if alt <= LOW_FT else min(55.0, alt / 1000 * KM_PER_KFT)


def km(lat, lon, alat, alon):
    x = math.radians(alon - lon) * math.cos(math.radians((alat + lat) / 2))
    return 6371 * math.hypot(x, math.radians(alat - lat))


def nearest(lat, lon, km=NEAR_KM):
    best, bd = None, km
    gy, gx = int(math.floor(lat)), int(math.floor(lon))
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            for icao in GRID.get((gy + dy, gx + dx), ()):
                alat, alon = AP[icao]
                x = math.radians(alon - lon) * math.cos(math.radians((alat + lat) / 2))
                y = math.radians(alat - lat)
                d = 6371 * math.hypot(x, y)
                if d < bd:
                    best, bd = icao, d
    return best


def bearing(lat, lon, alat, alon):
    y = math.sin(math.radians(alon - lon)) * math.cos(math.radians(alat))
    x = math.cos(math.radians(lat)) * math.sin(math.radians(alat)) - \
        math.sin(math.radians(lat)) * math.cos(math.radians(alat)) * math.cos(math.radians(alon - lon))
    return math.degrees(math.atan2(y, x)) % 360


def along(pt, landing):
    """An airport the aircraft is descending toward (landing) or climbing away from (takeoff), for airports
    whose surroundings no receiver sees low (e.g. Jeju). pt = (lat, lon, alt, t, track, vrate)."""
    lat, lon, alt, _, trk, vr = pt
    if not isinstance(alt, (int, float)) or alt > FAR_FT or trk is None or vr is None:
        return None
    if (vr > -300) if landing else (vr < 300):
        return None
    km = min(160.0, 15 + alt / 1000 * 7)
    head = trk if landing else (trk + 180) % 360
    best, bd = None, km
    gy, gx = int(math.floor(lat)), int(math.floor(lon))
    for dy in (-2, -1, 0, 1, 2):
        for dx in (-2, -1, 0, 1, 2):
            for icao in GRID.get((gy + dy, gx + dx), ()):
                alat, alon = AP[icao]
                x = math.radians(alon - lon) * math.cos(math.radians((alat + lat) / 2))
                d = 6371 * math.hypot(x, math.radians(alat - lat))
                if d < bd and abs((bearing(lat, lon, alat, alon) - head + 180) % 360 - 180) <= FAR_DEG:
                    best, bd = icao, d
    return best


def legs_of(raw):
    try:
        d = orjson.loads(gzip.decompress(raw) if raw[:2] == b'\x1f\x8b' else raw)
    except Exception:
        return [], []
    t0 = d.get('timestamp') or 0
    typ, reg = d.get('t') or '-', d.get('r') or '-'
    out = []
    leg = None   # [callsign, dep, takeoff, arr, landing, lastAir(lat,lon,alt,t,track,vrate), sawGround, lastT]
    cs_now = ''
    pts = []      # (t, lat, lon) of every airborne point, for the shapes

    prev = None   # (airport, time) of the last landing seen

    segcs = ''    # the callsign the aircraft sent during the current stretch (cs_now can be left over from the one before)
    seq = []      # every flown stretch in order: (row or None, callsign, arr, landing_unix, last point seen (lat, lon, unix))

    def close(L):
        nonlocal prev, segcs
        if L and L[3]:
            prev = (L[3], L[4] or L[7])
        if not L:
            return
        last = (L[5][0], L[5][1], t0 + L[5][3]) if L[5] else None
        if L[1] and L[0] and AIRLINE.match(L[0]):
            row = (L[0], L[1], int(t0 + L[2]), L[3] or '-', int(t0 + L[4]) if L[3] else 0, typ, reg)
            out.append(row)
            seq.append((row, L[0], L[3], int(t0 + L[4]) if L[3] else 0, last))
        elif L[5]:
            # flown, but its takeoff wasn't seen (first seen high, often after a stretch with no receiver): kept so
            # the leg before it is not taken to have flown on to wherever this aircraft next took off from
            seq.append((None, segcs, L[3], int(t0 + L[4]) if L[3] else 0, last))

    for p in d.get('trace', ()):
        t, lat, lon, alt, flags, det = p[0], p[1], p[2], p[3], p[6], p[8]
        if lat is None:
            continue
        if det and det.get('flight'):
            cs_now = det['flight'].strip()
        newleg = leg is None or (flags & 2) or (t - leg[7] > GAP_S)
        if newleg:
            # a landing seen as the last low airborne point of the old leg
            if leg and not leg[3] and leg[5]:
                la, lo, al, tt = leg[5][:4]
                ap = (nearest(la, lo, reach(al)) if reach(al) else None) or along(leg[5], True)
                if ap and ap != leg[1]:
                    leg[3], leg[4] = ap, tt + max(al, 0) / CLIMB_FPM * 60
            close(leg)
            leg = [cs_now, None, 0, None, 0, None, False, t]
            segcs = ''
            r = reach(alt) if alt != 'ground' else 0
            ap = None
            if r and (p[7] is None or p[7] >= 0):     # climbing (or no rate): a takeoff seen late
                ap = nearest(lat, lon, r)
            if not ap and alt != 'ground':
                ap = along((lat, lon, alt, t, p[5], p[7]), False)
            if ap:
                leg[1], leg[2] = ap, t - max(alt, 0) / CLIMB_FPM * 60
            elif prev and isinstance(alt, (int, float)) and t - prev[1] < AFTER_S and (p[7] is None or p[7] >= 0) \
                    and km(lat, lon, *AP[prev[0]]) < 30 + min(alt, 30000) / 1000 * 8:
                # first seen high, but this aircraft last landed there: it took off from there
                leg[1], leg[2] = prev[0], t - min(max(alt, 0), 30000) / CLIMB_FPM * 60
        leg[7] = t
        if det and det.get('flight'):
            segcs = cs_now
        if not leg[0] and cs_now:
            leg[0] = cs_now
        if det and det.get('flight') and leg[1] and t - leg[2] <= 1200:
            leg[0] = cs_now          # crews often set the new flight's callsign only around takeoff
        if alt == 'ground':
            if leg[5] and leg[1] and not leg[3]:
                # touchdown after flying: landing
                ap = nearest(lat, lon)
                if ap and ap != leg[1]:
                    leg[3], leg[4] = ap, t
                    close(leg)
                    leg = [cs_now, None, 0, None, 0, None, True, t]
                    segcs = ''
                    continue
            if leg[5] and not leg[1]:
                # down on the ground after flying a stretch whose takeoff wasn't seen
                seq.append((None, segcs, nearest(lat, lon), int(t0 + t), (leg[5][0], leg[5][1], t0 + leg[5][3])))
            leg[6] = True
            leg[5] = None
            leg[1], leg[2] = None, 0
            leg[8:] = [(lat, lon, t)]
            continue
        if not isinstance(alt, (int, float)):
            continue
        pts.append((t, lat, lon))
        if leg[6] and not leg[1]:
            # first airborne point after being on the ground: takeoff where the ground roll was
            g = leg[8] if len(leg) > 8 else (lat, lon, t)
            ap = nearest(g[0], g[1]) or (nearest(lat, lon) if alt <= LOW_FT else None)
            if ap:
                leg[1], leg[2] = ap, (g[2] + t) / 2
            leg[0] = cs_now or leg[0]
        leg[5] = (lat, lon, alt, t, p[5], p[7])
    if leg and not leg[3] and leg[5]:
        la, lo, al, tt = leg[5][:4]
        ap = (nearest(la, lo, reach(al)) if reach(al) else None) or along(leg[5], True)
        if ap and ap != leg[1]:
            leg[3], leg[4] = ap, tt + max(al, 0) / CLIMB_FPM * 60
    close(leg)
    # A leg whose landing wasn't seen. The same flight seen again later (same callsign, after a stretch out of
    # receiver range) ends where that stretch ends. Otherwise an aircraft that next takes off from X landed at X,
    # but only if that takeoff is the very next thing seen of it (no other flight in between: a flight whose
    # takeoff and landing both went unseen, ICN -> Jeju -> Busan, would merge into ICN -> Busan) and it could
    # have got there from where it was last seen.
    fixed = {}
    for i, (row, cs, arr, landing, last) in enumerate(seq):
        if row is None or arr:
            continue
        same = lambda e: e[0] is None and e[1] in (cs, '')     # a stretch that sent no callsign counts as the same flight
        j = i + 1
        while j < len(seq) and same(seq[j]) and not seq[j][2]:
            last = seq[j][4] or last
            j += 1
        if j >= len(seq):
            continue
        nxt = seq[j]
        if nxt[0] is None:
            if not same(nxt) or not nxt[2] or nxt[2] == row[1]:
                continue
            arr, landing = nxt[2], nxt[3]
            # landed at Y as far as the stretch shows; taking off next from X nearby, it was X (Beijing Capital
            # and Daxing, Dubai and Fujairah: the descent alone can't tell them apart)
            if j + 1 < len(seq) and seq[j + 1][0] and seq[j + 1][0][1] in AP and seq[j + 1][0][1] != arr \
                    and arr in AP and km(*AP[arr], *AP[seq[j + 1][0][1]]) < NEAR_PAIR_KM:
                arr = seq[j + 1][0][1]
            fixed[id(row)] = row[:3] + (arr, landing) + row[5:]
            continue
        x = nxt[0][1]
        if x == row[1] or nxt[0][2] <= row[2] or x not in AP:
            continue
        if last and km(last[0], last[1], *AP[x]) > REACH_KM + max(0.0, (nxt[0][2] - last[2]) / 60 - TURN_MIN) * KM_PER_MIN:
            continue
        fixed[id(row)] = row[:3] + (x, 0) + row[5:]
    out = [fixed.get(id(r), r) for r in out]
    if not SHAPES:
        return out, []
    shapes = []
    for i, r in enumerate(out):
        if r[3] == '-' or r[3] not in AP or r[1] == r[3]:
            continue
        end = r[4] if r[4] else (out[i + 1][2] if i + 1 < len(out) else float('inf'))
        tr, last = [], -1e9
        for t, lat, lon in pts:           # thinned to a point a minute or more apart (~15 km)
            if r[2] <= t0 + t <= end and t - last >= SHAPE_STEP_S:
                tr.append((lat, lon))
                last = t
        sh = shape(AP[r[1]], AP[r[3]], tr)
        if sh:
            shapes.append((r[0], r[1], r[3], r[2], sh))
    return out, shapes


def _v(lat, lon):
    a, o = math.radians(lat), math.radians(lon)
    return (math.cos(a) * math.cos(o), math.cos(a) * math.sin(o), math.sin(a))


def shape(dep, arr, track):
    """Cross-track (km, + = left) at k/BINS of the great circle dep -> arr, from the points seen; '' where unseen."""
    A, B = _v(*dep), _v(*arr)
    dot = sum(a * b for a, b in zip(A, B))
    D = math.acos(max(-1.0, min(1.0, dot)))
    if D * 6371 < MIN_SHAPE_KM or len(track) < 4:
        return None
    N = (A[1] * B[2] - A[2] * B[1], A[2] * B[0] - A[0] * B[2], A[0] * B[1] - A[1] * B[0])
    n = math.sqrt(sum(c * c for c in N))
    N = tuple(c / n for c in N)
    C = (N[1] * A[2] - N[2] * A[1], N[2] * A[0] - N[0] * A[2], N[0] * A[1] - N[1] * A[0])   # towards B, at A
    sx = []
    for lat, lon in track:
        P = _v(lat, lon)
        pa, pc, pn = sum(p * q for p, q in zip(P, A)), sum(p * q for p, q in zip(P, C)), sum(p * q for p, q in zip(P, N))
        sx.append((math.atan2(pc, pa) / D, math.asin(max(-1.0, min(1.0, pn))) * 6371))
    gap = BIN_GAP_KM / (D * 6371)
    xs = [''] * (BINS - 1)
    got = 0
    for (s0, x0), (s1, x1) in zip(sx, sx[1:]):
        if s1 == s0 or abs(s1 - s0) > gap:
            continue
        lo, hi = min(s0, s1), max(s0, s1)
        for k in range(max(1, math.ceil(lo * BINS)), min(BINS - 1, math.ceil(hi * BINS) - 1) + 1):
            if not xs[k - 1]:
                f = k / BINS
                xs[k - 1] = str(int(round(x0 + (x1 - x0) * (f - s0) / (s1 - s0))))
                got += 1
    # a leg that went somewhere else entirely (a wrong arrival guess) is no shape of this route
    if got < (BINS - 1) // 5 or any(x and abs(int(x)) > 0.4 * D * 6371 + 300 for x in xs):
        return None
    return ','.join(xs)


SHAPES = False


def init(path, shapes=False):
    global SHAPES
    SHAPES = shapes
    load_airports(path)


def main():
    path = sys.argv[1]
    spath = sys.argv[2] if len(sys.argv) > 2 else None
    init(path, bool(spath))
    sf = gzip.open(spath + '.tmp', 'wt') if spath else None
    tf = tarfile.open(fileobj=sys.stdin.buffer, mode='r|')
    w = sys.stdout.write
    n = 0

    def gen():
        for m in tf:
            if m.isfile() and 'trace_full_' in m.name:
                yield tf.extractfile(m).read()

    ns = 0
    with Pool(3, initializer=init, initargs=(path, bool(spath))) as pool:
        for rows, shapes in pool.imap_unordered(legs_of, gen(), chunksize=64):
            for r in rows:
                w('\t'.join(map(str, r)) + '\n')
                n += 1
            for r in shapes:
                sf.write('\t'.join(map(str, r)) + '\n')
                ns += 1
    if sf:
        sf.close()
        os.replace(spath + '.tmp', spath)
    print(f'legs {n}, shapes {ns}', file=sys.stderr)


if __name__ == '__main__':
    main()
