# flight-timetable

Airline departure times inferred from real flights, rebuilt every day.

**Latest file:** https://raw.githubusercontent.com/plemeri/flight-timetable/data/timetable.json

## How it is made

A scheduled flight takes off at about the same time on each day it runs. Every day a GitHub Actions job
(`.github/workflows/daily.yml`) reads the last 7 days of [adsb.lol](https://adsb.lol) flight history
([globe_history](https://github.com/adsblol/globe_history_2026) daily releases), finds each airline
callsign's takeoffs and landings (`scripts/timetable/legs.py`), and turns them into a timetable
(`scripts/timetable/build.py`): the usual takeoff time minus a 15-minute taxi-out, the weekdays it was
seen, the usual destination and block time. Each day of history is processed once and cached, so a daily
run only reads the newest day. The result is force-pushed as a single commit to the `data` branch.

Times are estimates: taxi-out differs by airport, airports without ground-level reception are missed,
cargo and charter flights can appear, and the flight number is the callsign's number.

## Format

```
{ "v": 1, "gen": "<iso>", "from": "<first day>", "to": "<last day>", "days": 7, "taxi": 15,
  "ap": { "<departure ICAO>": [[callsign, depUtcMinutes, dayMask, "<arrival ICAO>", blockMinutes, "<type>"], ...] } }
```

- `depUtcMinutes`: departure time of day, minutes after 00:00 UTC
- `dayMask`: bit d set = runs on that UTC weekday (bit 0 = Monday); 127 = daily

## Run it yourself

`sh scripts/timetable/refresh.sh [days=7] [workdir]` writes `public/timetable.json`
(needs python3 with `orjson`, curl, and about 3.7 GB of download per day, streamed, not stored).

## Credits and licenses

- Flight history: **adsb.lol**, Open Database License (ODbL) 1.0. The timetable is a derived database
  and is shared under the same license.
- Airports and runways (`assets/geo/airport-table.json`): [OurAirports](https://ourairports.com), public domain.
- Code: MIT (see `LICENSE`).
