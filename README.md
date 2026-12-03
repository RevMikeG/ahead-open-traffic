# Ahead Open Traffic — experimental 0.1

Independent public road incident collector. This prototype fetches Finland's Digitraffic v2 traffic announcements and roadworks, plus experimental Netherlands NDW and France Bison Futé DATEX II adapters. All other countries are candidates. No commercial API keys required. No public HTTP server is exposed yet. DATEX II coordinate-only parsing is experimental; TMC/OpenLR and linear locations require further work.

## Local validation

    python3 -m unittest discover -s tests -v
    python3 collector.py --once

Check `data/FI.json` and `data/FI.json.gz`. An expired snapshot must not be shown by the future app. Unknown geometry, future incidents and ended incidents are excluded. Finnish text is preserved; no invented translations, delay, severity or travel bearing. Partial provider failures keep the previous snapshot with its original 15-minute expiry. Point incidents are not yet road-matched and must not trigger navigation warnings.

## Container

    docker compose build
    docker compose run --rm collector python collector.py --once --output /data
    docker compose up -d
    docker compose logs collector

The named volume holds the country snapshots; there is deliberately no published port. Polling defaults to five minutes.

## Source and licence

Fintraffic / Digitraffic, CC BY 4.0, normalised by Ahead. https://www.digitraffic.fi/en/road-traffic/ and https://www.fintraffic.fi/en/fintraffic/terms-use. Retain attribution in the eventual application. Provider data licences are distinct from the software's licence, which the repository owner should select before public distribution.

## Netherlands

Run `python3 collector.py --once --country NL`. Current traffic feed: https://opendata.ndw.nu/actueel_beeld.xml.gz. Default open data terms: https://docs.ndw.nu/algemeen/data-gebruiksvoorwaarden/. The parser skips unresolved locations, recurring schedules and unsupported types. Live payload compatibility and dataset-specific terms need confirmation before public distribution. No map matching or route warnings yet.

## France

Run `python3 collector.py --once --country FR`. Source: https://tipi.bison-fute.gouv.fr/bison-fute-ouvert/publicationsDIR/Evenementiel-DIR/grt/RRN/content.xml (hourly aggregate). Source publication timestamp is exposed and snapshots older than 75 minutes are rejected. Incremental real-time ingestion remains future work. Licence Ouverte 2.0. Coverage is the non-concession national road network only. The current adapter accepts explicit point locations; unresolved linear or coded locations are omitted. Live compatibility still requires validation. No credentials needed for the published open dataset.

## Germany (private evaluation only)

Run `python3 collector.py --once --country DE`. The pilot queries A1, A2, A3, A7 and A9 only, using 15 sequential requests with a one-second pause. Germany is excluded from default collection. Do not publish DE snapshots: no explicit reuse licence or acceptable request frequency has yet been established. The API documentation is at https://github.com/bundesAPI/autobahn-api. Point locations are not road-matched. Vehicle-specific restrictions are omitted. Nationwide coverage needs a suitable bulk feed or provider agreement.
