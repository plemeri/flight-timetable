#!/bin/sh
# One day of adsb.lol history -> legs-<date>.tsv.gz and the legs' shapes shapes-<date>.tsv.gz
# (streams ~3.7 GB, keeps nothing else).
# usage: day.sh 2026.12.11 <airport-table.json> <outdir>
set -e
D=$1; AT=$2; OUT=$3
Y=${D%%.*}
B="https://github.com/adsblol/globe_history_$Y/releases/download/v$D-planes-readsb-prod-0/v$D-planes-readsb-prod-0.tar"
parts() { for s in aa ab ac ad ae; do
  code=$(curl -sIL -o /dev/null -w '%{http_code}' "$B.$s"); [ "$code" = 200 ] || break
  curl -sfL --retry 3 "$B.$s"; done; }
parts | python3 "$(dirname "$0")/legs.py" "$AT" "$OUT/shapes-$D.tsv.gz" | gzip > "$OUT/legs-$D.tsv.gz.tmp"
mv "$OUT/legs-$D.tsv.gz.tmp" "$OUT/legs-$D.tsv.gz"
