#!/usr/bin/env python3
"""Turn several days of legs (legs.py output) into the app's timetable: a departure time per flight, inferred.

usage: build.py <airport-table.json> <out.json> legs-*.tsv.gz

A scheduled airline flight takes off at about the same time each day it runs. For each callsign out of each
airport the usual takeoff time (median of the days seen, outliers dropped) minus a taxi-out gives the departure
time; the weekdays it was seen on give the days it runs; the usual destination and airborne time give the rest.

out: { "v": 1, "gen": "<iso>", "from": "<first day>", "to": "<last day>", "taxi": 15,
       "ap": { "<dep ICAO>": [[callsign, stdUtcMin, dayMask, "<arr ICAO>", blockMin, "<type>"], ...] } }
  stdUtcMin  departure time of day, minutes after 00:00 UTC
  dayMask    bit d set = runs on that UTC weekday of the departure (bit 0 = Monday); 127 = daily
"""
import datetime as dt, gzip, json, re, statistics, sys
from collections import Counter, defaultdict

TAXI_OUT = 15      # minutes from pushback to takeoff, typical of a busy airport
TAXI_IN = 7
SPREAD = 45        # takeoffs further than this from the usual time are treated as delays/irregular and dropped
MAX_BLOCK = 20 * 60


def circ_median(mins):
    """Median of times of day that may wrap past midnight."""
    best = None
    for pivot in mins:
        shifted = [((m - pivot + 720) % 1440) - 720 for m in mins]
        med = statistics.median(shifted)
        spread = sum(abs(s - med) for s in shifted)
        if best is None or spread < best[0]:
            best = (spread, (pivot + med) % 1440)
    return best[1]


def wrap(d):
    return ((d + 720) % 1440) - 720


def main():
    table, out_path, files = sys.argv[1], sys.argv[2], sorted(sys.argv[3:])
    known = json.load(open(table))
    days = []
    seen = defaultdict(list)          # (cs, dep) -> [(takeoff_unix, arr, airborne_min, type)]
    for f in files:
        days.append(re.search(r'(\d{4}\.\d\d\.\d\d)', f).group(1))
        with gzip.open(f, 'rt') as fh:
            for line in fh:
                p = line.rstrip('\n').split('\t')
                if len(p) < 7:
                    continue
                cs, dep, t, arr, land, typ = p[0], p[1], int(p[2]), p[3], int(p[4]), p[5]
                if dep not in known:
                    continue
                air = (land - t) / 60 if land and land > t else None
                seen[(cs, dep)].append((t, arr if arr in known and arr != dep else None, air, typ))
    ndays = len(days)
    need = 2 if ndays >= 3 else 1
    ap = defaultdict(list)
    for (cs, dep), obs in seen.items():
        # one takeoff per UTC day (a second same-callsign leg the same day is a different sector; keep the first)
        byday = {}
        for o in sorted(obs, key=lambda o: o[0]):
            byday.setdefault(dt.datetime.fromtimestamp(o[0], dt.timezone.utc).date(), o)
        obs = list(byday.values())
        if len(obs) < need:
            continue
        mins = [(o[0] // 60) % 1440 for o in obs]
        med = circ_median(mins)
        keep = [o for o, m in zip(obs, mins) if abs(wrap(m - med)) <= SPREAD]
        if len(keep) < need:
            continue
        med = circ_median([(o[0] // 60) % 1440 for o in keep])
        std = int(round((med - TAXI_OUT) / 5) * 5) % 1440
        mask = 0
        for o in keep:
            d = dt.datetime.fromtimestamp(o[0] - TAXI_OUT * 60, dt.timezone.utc)
            mask |= 1 << d.weekday()
        if ndays < 7 or bin(mask).count('1') >= 5:
            mask = 127                    # under a week of data says nothing about weekdays; or seen nearly
                                          # every day: a daily flight missed once or twice
        arrs = Counter(o[1] for o in keep if o[1])
        arr = arrs.most_common(1)[0][0] if arrs else None
        if not arr:
            continue                      # nowhere to fly to
        airs = [o[2] for o in keep if o[2] and o[1] == arr and o[2] < MAX_BLOCK]
        block = int(round((statistics.median(airs) + TAXI_OUT + TAXI_IN) / 5) * 5) if airs else 0
        typ = Counter(o[3] for o in keep if o[3] != '-').most_common(1)
        ap[dep].append([cs, std, mask, arr, block, typ[0][0] if typ else ''])
    for v in ap.values():
        v.sort(key=lambda r: (r[1], r[0]))
    out = {'v': 1, 'gen': dt.datetime.now(dt.timezone.utc).replace(microsecond=0, tzinfo=None).isoformat() + 'Z',
           'from': days[0] if days else None, 'to': days[-1] if days else None, 'days': ndays,
           'taxi': TAXI_OUT, 'ap': dict(sorted(ap.items()))}
    json.dump(out, open(out_path, 'w'), separators=(',', ':'))
    n = sum(len(v) for v in ap.values())
    print(f'{ndays} days, {len(ap)} airports, {n} flights', file=sys.stderr)


if __name__ == '__main__':
    main()
