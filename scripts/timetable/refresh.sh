#!/bin/sh
# Rebuild public/timetable.json and public/tracks/ (one representative track per route)
# from the last 7 days of adsb.lol history (ODbL).
# Needs python3 + orjson, curl, ~3.7 GB of download per day (streamed, not stored), ~2-3 min CPU per day.
# usage: scripts/timetable/refresh.sh [days=7] [workdir=/tmp/legs]
set -e
HERE=$(cd "$(dirname "$0")" && pwd); APP=$(cd "$HERE/../.." && pwd)
N=${1:-7}; W=${2:-/tmp/legs}; mkdir -p "$W" "$APP/public"
AT="$APP/assets/geo/airport-table.json"
i=1
while [ $i -le "$N" ]; do
  D=$(date -u -d "-$i day" +%Y.%m.%d)
  { [ -s "$W/legs-$D.tsv.gz" ] && [ -s "$W/shapes-$D.tsv.gz" ]; } || sh "$HERE/day.sh" "$D" "$AT" "$W" || echo "skip $D (no release yet?)" >&2
  i=$((i + 1))
done
find "$W" \( -name 'legs-*.tsv.gz' -o -name 'shapes-*.tsv.gz' \) -mtime +10 -delete
python3 "$HERE/build.py" "$AT" "$APP/public/timetable.json" $(ls "$W"/legs-*.tsv.gz | sort | tail -n "$N")
rm -rf "$APP/public/tracks"
python3 "$HERE/tracks.py" "$APP/public/timetable.json" "$APP/public/tracks" $(ls "$W"/shapes-*.tsv.gz | sort | tail -n "$N")
