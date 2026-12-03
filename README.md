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

Germany now uses on-demand motorway queries instead of nationwide polling. Run `python3 server.py --enable-private-de` and from another terminal `curl --compressed 'http://127.0.0.1:8766/v1/roads/DE?road=A7'`. The server binds loopback only. Germany is disabled unless explicitly enabled and is not part of the background collector. Each requested motorway has a shared five-minute in-memory cache; concurrent requests for the same road share the refresh, different uncached roads are refreshed sequentially, and upstream failures cause a cooldown. The endpoint accepts a motorway number only, not GPS coordinates. Do not expose this server via Cloudflare or another public proxy: source redistribution rights and request limits remain unverified. No map matching or navigation warnings yet.

## National Highways NTIS receiver (local test)

Run `receiver.py` with NTIS_USERNAME and NTIS_PASSWORD in the environment. It binds 127.0.0.1:8767, accepts authenticated POSTs at /ingest/national-highways, checks UTF-8 XML and DATEX II envelopes, and durably stores deduplicated gzip payloads in data/ntis/inbox.sqlite3 before responding HTTP 200. Retains up to seven days on subsequent ingestion, with a 10 GiB compressed payload cap and a 30 GiB minimum free filesystem space safeguard. New unique payloads are rejected with HTTP 503 when either safeguard is reached; unexpired messages are not evicted. SQLite database and WAL overhead are additional; deleted pages may be reused without shrinking the file. Monitor disk usage. Reference-table preservation requires a separate processor and is not implemented yet. No public read endpoint. Do not expose until local authentication checks pass and NTIS confirms HTTPS, Basic authentication, payload sizes and HTTP response requirements. Event lifecycle and network-model decoding are not implemented. Credentials and raw data must never be committed.

## Read-only snapshot API

Run `python3 public_feed.py --country FI --country FR` for local validation on port 8768. Enable NL separately only after dataset-specific redistribution terms are confirmed. Only explicitly enabled FI/NL/FR country paths `/v1/countries/FI.json` etc. are served; expired snapshots return 503. Never proxy the raw data directory, NTIS inbox or German evaluation service. Use a separate HTTPS hostname or path route for this read-only API. Run the collector continuously to keep snapshots fresh. Source attribution and licence metadata remain in each incident.

## Private UK event processor

Run `python3 -u ntis_processor.py --once` to catch up with the private inbox. `--once` drains pending batches; omit it for continuous processing. Writes `data/ntis/live.sqlite3` and `data/ntis/GB.private.json` only. Non-event payloads are classified but not decoded. Unsupported schedules and unresolved or ambiguous points are excluded. Raw descriptions are not included in the snapshot. Record versions and cancellation tombstones are retained; no inference of cancellation from an omitted record. This is experimental and does not resolve network direction or validate full NTIS lifecycle semantics. The public API must not expose UK snapshots.

## Owner-only tunnel deployment

The API binds only to loopback. `--trusted-access-tunnel` delegates remote authentication to local cloudflared with Protect with Access enabled, the correct application audience, and a service-token-only policy on every route to port 8768. Do not expose the port on the LAN or add any alternative ingress. Local processes are trusted in this mode; the flag does not independently validate JWTs. Keep `/ingest/national-highways` separate. Do not set AHEAD_ACCESS_ID or AHEAD_ACCESS_PASSWORD in this mode. UK endpoints remain disabled unless `--enable-private-uk` is explicitly added after verifying subscriber permissions. UK data is not navigation-authoritative. Verify unauthenticated external access is denied after configuration changes.
