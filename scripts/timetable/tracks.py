#!/usr/bin/env python3
"""The shape real flights fly between two airports, per route of the timetable, from the legs' shapes (legs.py).

usage: tracks.py <timetable.json> <outdir> shapes-*.tsv.gz

Every flight seen between two airports left a cross-track profile: how far left or right of the great circle it was
at each 1/64 of the way. A route's representative track is the median of those, bin by bin (gaps where nobody was
seen, mostly over the oceans, are filled by a straight blend between the bins either side), simplified to the few
points that carry its shape. Airlines that fly a route differently (say, one that must stay out of an airspace another
may cross) get a variant of their own.

out: <outdir>/<dep ICAO>.json, one per departure airport with any route:
  { "v": 1, "from": "<first day>", "to": "<last day>",
    "r": { "<arr ICAO>": [ { "a": "<airline ICAO prefixes, space separated>", "n": <flights>, "c": <% of the way seen>,
                             "p": [[<per mille of the way>, <km left (+) / right (-) of the great circle>], ...] }, ... ] } }
  <outdir>.json holds all of them in one file: { "v": 1, "from", "to", "ap": { "<dep ICAO>": { <the "r" above> } } }
  "p" holds the turning points between the two airports (both ends sit on the great circle, so they are left out);
  [] means the flights keep to the great circle. Variants are ordered by flights, most first.
"""
import gzip, json, math, os, re, statistics, sys
from collections import defaultdict

BINS = 64
MIN_FLIGHTS = 2        # a route seen fewer times keeps the app's own route
SAME_KM = 100          # airlines whose medians stay within this (mean) of each other share a variant
MAX_VARIANTS = 3
TOL_KM = 8             # simplification tolerance
MODE_KM = 120          # flights further than this (mean) from the usual way flew another way
MODE_SAMPLE = 60
BIN_SHARE = 0.2       # a bin needs this share of the route's flights seen in it
STRAIGHT_KM = 20       # a track never further than this from the great circle is the great circle
EARTH = 6371


def med(vals):
    return statistics.median(vals) if vals else None


def median_of(shapes):
    """Bin by bin median. A bin only a few of the flights were seen in (coverage islands far out at sea, often a
    flight that went another way) is left as a gap, so it can't bend the whole route towards it."""
    need = max(2, math.ceil(BIN_SHARE * len(shapes))) if len(shapes) > 2 else 1
    out = []
    for k in range(BINS - 1):
        v = [s[k] for s in shapes if s[k] is not None]
        out.append(med(v) if len(v) >= need else None)
    return out


def apart(a, b):
    """Mean distance (km) between two flights where both were seen; None if they share too little."""
    d = [abs(x - y) for x, y in zip(a, b) if x is not None and y is not None]
    return sum(d) / len(d) if len(d) >= 5 else None


def main_mode(shapes):
    """The flights that flew the usual way. A route flown two ways (round a storm, a different airway) would
    otherwise blend into a zigzag between them, bin by bin. The flight closest to the others marks the usual way;
    the flights near it are kept."""
    if len(shapes) < 3:
        return shapes
    pool = sorted(shapes, key=lambda s: -sum(v is not None for v in s))[:MODE_SAMPLE]
    best, centre = None, None
    for s in pool:
        ds = [d for o in pool if o is not s for d in [apart(s, o)] if d is not None]
        if not ds:
            continue
        score = statistics.median(ds)
        if best is None or score < best:
            best, centre = score, s
    if centre is None:
        return shapes
    keep = [s for s in shapes if (lambda d: d is None or d <= MODE_KM)(apart(s, centre))]
    return keep if len(keep) >= 2 else shapes


def smooth(m):
    """A light running mean over the seen bins (3 wide), so single noisy bins don't become corners."""
    out = list(m)
    for k, v in enumerate(m):
        if v is None:
            continue
        w = [m[j] for j in (k - 1, k, k + 1) if 0 <= j < len(m) and m[j] is not None]
        out[k] = sum(w) / len(w)
    return out


def dist(a, b):
    """How differently two airlines fly a route: the mean distance where both were seen."""
    d = apart(a, b)
    return float('inf') if d is None else d


def filled(m):
    """Bins nobody saw, blended between the nearest seen ones (the ends sit on the great circle)."""
    pts = [(0, 0.0)] + [(k + 1, v) for k, v in enumerate(m) if v is not None] + [(BINS, 0.0)]
    out = []
    j = 0
    for k in range(1, BINS):
        while pts[j + 1][0] < k:
            j += 1
        (k0, v0), (k1, v1) = pts[j], pts[j + 1]
        out.append(v0 if k1 == k0 else v0 + (v1 - v0) * (k - k0) / (k1 - k0))
    return out


def rdp(pts, tol):
    if len(pts) < 3:
        return pts
    (x0, y0), (x1, y1) = pts[0], pts[-1]
    L = math.hypot(x1 - x0, y1 - y0) or 1e-9
    best, bi = -1, 0
    for i in range(1, len(pts) - 1):
        x, y = pts[i]
        d = abs((x1 - x0) * (y0 - y) - (x0 - x) * (y1 - y0)) / L
        if d > best:
            best, bi = d, i
    if best <= tol:
        return [pts[0], pts[-1]]
    return rdp(pts[:bi + 1], tol)[:-1] + rdp(pts[bi:], tol)


def gc_km(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * EARTH * math.asin(min(1, math.sqrt(h)))


def main():
    tt_path, outdir, files = sys.argv[1], sys.argv[2], sorted(sys.argv[3:])
    tt = json.load(open(tt_path))
    want = {(dep, r[3]) for dep, rows in tt['ap'].items() for r in rows}
    days = [re.search(r'(\d{4}\.\d\d\.\d\d)', f).group(1) for f in files]
    got = defaultdict(list)          # (dep, arr) -> [(airline, [x | None] * 63)]
    seen = set()
    for f in files:
        with gzip.open(f, 'rt') as fh:
            for line in fh:
                p = line.rstrip('\n').split('\t')
                if len(p) < 5 or (p[1], p[2]) not in want:
                    continue
                key = (p[0], p[1], p[2], int(p[3]) // 3600)   # the same flight read twice (two days' files)
                if key in seen:
                    continue
                seen.add(key)
                xs = [int(x) if x else None for x in p[4].split(',')]
                if len(xs) == BINS - 1:
                    got[(p[1], p[2])].append((p[0][:3], xs))
    ap = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), '../../assets/geo/airport-table.json')))
    by_dep = defaultdict(dict)
    nroutes = nshaped = 0
    for (dep, arr), fl in got.items():
        if len(fl) < MIN_FLIGHTS or dep not in ap or arr not in ap:
            continue
        D = gc_km(ap[dep][4:6], ap[arr][4:6])
        by_air = defaultdict(list)
        for a, xs in fl:
            by_air[a].append(xs)
        groups = []                   # [airlines, shapes, median]
        for a, shapes in sorted(by_air.items(), key=lambda kv: -len(kv[1])):
            m = median_of(main_mode(shapes))
            near = min(groups, key=lambda g: dist(g[2], m), default=None)
            if near and (dist(near[2], m) <= SAME_KM or len(shapes) < 2 or len(groups) >= MAX_VARIANTS):
                near[0].append(a)
                near[1].extend(shapes)
                near[2] = median_of(main_mode(near[1]))
            else:
                groups.append([[a], list(shapes), m])
        out = []
        for airlines, shapes, m in sorted(groups, key=lambda g: -len(g[1])):
            seen_bins = sum(v is not None for v in m)
            f = filled(smooth(m))
            pts = [(0.0, 0.0)] + [((k + 1) / BINS * D, v) for k, v in enumerate(f)] + [(D, 0.0)]
            if max(abs(v) for v in f) < STRAIGHT_KM:
                p = []
            else:
                p = [[int(round(s / D * 1000)), int(round(x))] for s, x in rdp(pts, TOL_KM)[1:-1]]
                nshaped += 1
            out.append({'a': ' '.join(sorted(airlines)), 'n': len(shapes), 'c': round(100 * seen_bins / (BINS - 1)), 'p': p})
        by_dep[dep][arr] = out
        nroutes += 1
    os.makedirs(outdir, exist_ok=True)
    for f in os.listdir(outdir):
        if f.endswith('.json'):
            os.remove(os.path.join(outdir, f))
    total = 0
    for dep, r in by_dep.items():
        path = os.path.join(outdir, dep + '.json')
        json.dump({'v': 1, 'from': days[0], 'to': days[-1], 'r': dict(sorted(r.items()))}, open(path, 'w'), separators=(',', ':'))
        total += os.path.getsize(path)
    allp = outdir.rstrip('/') + '.json'
    json.dump({'v': 1, 'from': days[0], 'to': days[-1], 'ap': {d: dict(sorted(r.items())) for d, r in sorted(by_dep.items())}},
              open(allp, 'w'), separators=(',', ':'))
    print(f'{len(days)} days, {nroutes} routes ({nshaped} variants off the great circle), '
          f'{len(by_dep)} airports, {total / 1e6:.2f} MB in shards, {os.path.getsize(allp) / 1e6:.2f} MB in one file', file=sys.stderr)


if __name__ == '__main__':
    main()
