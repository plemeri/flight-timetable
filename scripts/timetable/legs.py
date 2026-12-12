#!/usr/bin/env python3
"""Pull airline takeoffs and landings out of one day of adsb.lol history (ODbL).

The day is a tar of readsb trace_full_*.json (gzip JSON, one aircraft per file), published daily at
github.com/adsblol/globe_history_<year> as split parts (.tar.aa, .tar.ab, ...). Pipe the joined parts in:

  (curl -sL <url>.tar.aa; curl -sL <url>.tar.ab) | python3 legs.py airport-table.json > legs-YYYY-MM-DD.tsv

Nothing is written to disk but the output. One line per leg that starts at a known airport:
  callsign  dep_icao  takeoff_unix  arr_icao_or_-  landing_unix_or_0  type  registration
"""
import gzip, math, re, sys, tarfile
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
        return []
    t0 = d.get('timestamp') or 0
    typ, reg = d.get('t') or '-', d.get('r') or '-'
    out = []
    leg = None   # [callsign, dep, takeoff, arr, landing, lastAir(lat,lon,alt,t,track,vrate), sawGround, lastT]
    cs_now = ''

    prev = None   # (airport, time) of the last landing seen

    def close(L):
        nonlocal prev
        if L and L[3]:
            prev = (L[3], L[4] or L[7])
        if L and L[1] and L[0] and AIRLINE.match(L[0]):
            out.append((L[0], L[1], int(t0 + L[2]), L[3] or '-', int(t0 + L[4]) if L[3] else 0, typ, reg))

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
                    continue
            leg[6] = True
            leg[5] = None
            leg[1], leg[2] = None, 0
            leg[8:] = [(lat, lon, t)]
            continue
        if not isinstance(alt, (int, float)):
            continue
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
    # an aircraft that next takes off from X must have landed at X
    for i in range(len(out) - 1):
        if out[i][3] == '-' and out[i + 1][1] != out[i][1] and out[i + 1][2] > out[i][2]:
            out[i] = out[i][:3] + (out[i + 1][1], 0) + out[i][5:]
    return out


def init(path):
    load_airports(path)


def main():
    path = sys.argv[1]
    load_airports(path)
    tf = tarfile.open(fileobj=sys.stdin.buffer, mode='r|')
    w = sys.stdout.write
    n = 0

    def gen():
        for m in tf:
            if m.isfile() and 'trace_full_' in m.name:
                yield tf.extractfile(m).read()

    with Pool(3, initializer=init, initargs=(path,)) as pool:
        for rows in pool.imap_unordered(legs_of, gen(), chunksize=64):
            for r in rows:
                w('\t'.join(map(str, r)) + '\n')
                n += 1
    print(f'legs {n}', file=sys.stderr)


if __name__ == '__main__':
    main()
