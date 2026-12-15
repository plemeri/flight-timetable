# flight-timetable

Airline departure times inferred from real flights, rebuilt every day.

**Latest files:**
- https://raw.githubusercontent.com/plemeri/flight-timetable/data/timetable.json
- https://raw.githubusercontent.com/plemeri/flight-timetable/data/tracks/RKSI.json (one per departure airport, by ICAO code)
- https://raw.githubusercontent.com/plemeri/flight-timetable/data/tracks.json (all departure airports in one file)

## How it is made

A scheduled flight takes off at about the same time on each day it runs. Every day a GitHub Actions job
(`.github/workflows/daily.yml`) reads the last 7 days of [adsb.lol](https://adsb.lol) flight history
([globe_history](https://github.com/adsblol/globe_history_2026) daily releases), finds each airline
callsign's takeoffs and landings (`scripts/timetable/legs.py`), and turns them into a timetable
(`scripts/timetable/build.py`): the usual takeoff time minus a 15-minute taxi-out, the weekdays it was
seen, the usual destination and block time. Each day of history is processed once and cached, so a daily
run only reads the newest day. The result is force-pushed as a single commit to the `data` branch.

The same pass keeps the path of each flight it sees (`legs.py`, as how far left or right of the great
circle it was at each 1/64 of the way), and `scripts/timetable/tracks.py` turns those into one
representative track per timetable route: the median path, with a variant for airlines that fly it
differently (for example around closed airspace). Over oceans and other places without receivers the
path is filled in by a straight blend, so tracks there are rough.

Times are estimates: taxi-out differs by airport, airports without ground-level reception are missed,
cargo and charter flights can appear, and the flight number is the callsign's number.

## Format

```
{ "v": 1, "gen": "<iso>", "from": "<first day>", "to": "<last day>", "days": 7, "taxi": 15,
  "ap": { "<departure ICAO>": [[callsign, depUtcMinutes, dayMask, "<arrival ICAO>", blockMinutes, "<type>"], ...] } }
```

- `depUtcMinutes`: departure time of day, minutes after 00:00 UTC
- `dayMask`: bit d set = runs on that UTC weekday (bit 0 = Monday); 127 = daily

Tracks (`tracks/<departure ICAO>.json`):

```
{ "v": 1, "from": "<first day>", "to": "<last day>",
  "r": { "<arrival ICAO>": [ { "a": "<airline ICAO prefixes>", "n": <flights>, "c": <% of the way seen>,
                               "p": [[<per mille of the way>, <km left (+) / right (-) of the great circle>], ...] } ] } }
```

- `p` lists the turning points between the two airports; both ends are on the great circle. `[]` = great circle.
- Variants are ordered by flights, most first. `tracks.json` holds the same under `"ap": { "<dep>": {...} }`.

## Run it yourself

`sh scripts/timetable/refresh.sh [days=7] [workdir]` writes `public/timetable.json`,
`public/tracks/` and `public/tracks.json` (needs python3 with `orjson`, curl, and about 3.7 GB of download per day, streamed, not stored).

## Credits and licenses

- Flight history: **adsb.lol**, Open Database License (ODbL) 1.0. The timetable is a derived database
  and is shared under the same license.
- Airports and runways (`assets/geo/airport-table.json`): [OurAirports](https://ourairports.com), public domain.
- Code: MIT (see `LICENSE`).
