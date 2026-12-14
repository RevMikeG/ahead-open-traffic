# Ahead Open Traffic

Independent, experimental traffic-data collection and normalisation backend for Ahead and other potential clients. This is a **server-side Python project**, not a Sailfish OS RPM or a replacement for a navigation engine.

The software collects open European road incidents and contains separate, restricted evaluation integrations for German motorway traffic and UK road information. Availability of source code does not grant permission to redistribute upstream data.

## Coverage and maturity

| Source | Coverage | Implementation | Access |
| --- | --- | --- | --- |
| Fintraffic / Digitraffic | Finland | Traffic announcements and roadworks | Open data |
| NDW | Netherlands | Experimental DATEX II incidents | Check dataset-specific redistribution terms |
| Bison Futé | France | Hourly national-road incident aggregate | Open data; experimental |
| Autobahn GmbH | German motorways | On-demand road queries | Private evaluation only |
| National Highways NTIS | Strategic road network, England | Push receiver, processing, events, signals and experimental reference/measurement handling | Subscriber only |
| National Highways API | Strategic road network, England | VMS, speed restrictions, closures and roadside infrastructure; compact geographic queries | Subscriber only |
| Street Manager | England | Notification receiver, processor and local roadworks API | Restricted evaluation |

Other countries in [countries.json](countries.json) are candidates, not working integrations. The registry is a historical development inventory and is not an entitlement or deployment configuration.

**Safety:** Incidents are informational. Do not treat approximate locations, unresolved links, source directions, signals or restricted diagnostic outputs as navigation-authoritative. Never invent travel direction, severity, delays or translations. DATEX II TMC/OpenLR and linear-location support remains incomplete.

## 1. Fresh installation (Linux)

Use a dedicated, unprivileged service account on a Linux host with outbound HTTPS, accurate system time and persistent storage. Python 3.13 is the reference runtime used by the Docker image. The core scripts use the Python standard library; no pip installation is needed for the basic collector.

On Debian/Ubuntu:

```sh
sudo apt update
sudo apt install git python3 curl ca-certificates
git clone https://github.com/RevMikeG/ahead-open-traffic.git
cd ahead-open-traffic
python3 --version
python3 -m unittest discover -s tests -v
```

Use Python 3.13 where available. Run all commands from the repository root unless an explicit data path is supplied. The tests are local validation, not proof of live provider access or redistribution rights. Do not run the service as root.

### Collect and inspect a first snapshot

```sh
python3 collector.py --once --country FI
python3 -m json.tool data/FI.json
gzip -t data/FI.json.gz
```

Then start continuous collection in a terminal:

```sh
python3 -u collector.py --country FI --country FR
```

In a second terminal in the same checkout:

```sh
python3 -u public_feed.py --country FI --country FR
```

In a third terminal:

```sh
curl --fail --compressed http://127.0.0.1:8768/v1/countries/FI.json
curl --fail --compressed http://127.0.0.1:8768/v1/countries/FR.json
```

Stop foreground services with Ctrl+C. France is experimental; if it is unavailable, Finland can be run independently. There is no need to configure private credentials for this installation.

## 2. Collector options and output

| Option | Meaning |
| --- | --- |
| `--once` | Run one cycle and exit; returns nonzero if any selected provider fails |
| `--country FI` | Select FI, NL or FR; repeat for multiple countries |
| `--output data` | Destination directory |
| `--interval 300` | Seconds between cycles; minimum 300 |

With no country argument, the collector selects FI, NL and FR. Germany and UK are not polled by this collector. Explicitly select the providers you intend to use.

Each successful publication writes COUNTRY.json and COUNTRY.json.gz using atomic replacement per file. Schema version 1 contains country, generated_at, expires_at and incidents, with source_published_at where supplied. Times are UTC-aware timestamps. Default snapshot validity is 900 seconds; upstream validity can shorten it. A failed fetch preserves the previous file and its original expiry, never extends stale data. Clients must reject expired snapshots even if a local file still exists.

Finland preserves original Finnish text. France rejects source publications older than 75 minutes. Netherlands and France currently omit unsupported types and unresolved locations; absence of an incident does not imply that a road is clear.

## 3. Docker installation (open collector only)

Install Docker Engine and the Docker Compose plugin using the [official instructions](https://docs.docker.com/engine/install/), then run from the checkout:

```sh
docker compose build
docker compose run --rm collector python collector.py --once --output /data --country FI
docker compose up -d
docker compose logs -f collector
docker compose exec collector python -m json.tool /data/FI.json
```

The included [compose.yaml](compose.yaml) starts the collector only, using a named traffic-data volume mounted at /data, a read-only container filesystem, non-root UID 65532, dropped capabilities and no published port. Its default command collects FI/NL/FR. To restrict coverage, add a command override under the collector service, for example:

```yaml
command: ["python", "-u", "collector.py", "--output", "/data", "--country", "FI", "--country", "FR"]
```

The current image does **not** package the full snapshot gateway or UK services. Use the native installation for those. The Docker volume is not automatically shared with a host-side gateway.

```sh
docker compose stop
docker compose down
```

Do not use down -v unless you intend to delete the snapshot volume.

## 4. Read-only HTTP gateway

[public_feed.py](public_feed.py) listens only on 127.0.0.1, port 8768 by default. It does not serve arbitrary files. It requires at least one repeatable --country argument (FI, NL, FR). Use --data to select the same directory as collector --output, and --port to change the local port.

| Route | Purpose |
| --- | --- |
| /v1/countries/FI.json | Finland |
| /v1/countries/FR.json | France |
| /v1/countries/NL.json | Netherlands (enable only after confirming terms for redistribution) |

HTTP 200 returns JSON, optionally gzip with Accept-Encoding: gzip. 404 means a route is unknown or disabled; 503 means a snapshot is missing, expired, invalid, restricted or oversized. The public country snapshot limit is 8 MiB. Responses are not intended for intermediary caching.

For a permitted public deployment, expose only the explicitly authorised open-country routes through an HTTPS reverse proxy. Do not expose the whole gateway indiscriminately, any private service, the data directory or SQLite files. Keep private and public ingress separate.

### Authentication for private evaluation

There are two mutually exclusive modes:

* Set both AHEAD_ACCESS_ID and AHEAD_ACCESS_PASSWORD in a protected environment. The gateway checks the CF-Access-Client-Id and CF-Access-Client-Secret request headers (including on enabled open routes).
* Use --trusted-access-tunnel to delegate authentication to a correctly configured local cloudflared connector with Protect with Access, the correct audience and a service-token-only policy covering every route to port 8768. The Python gateway does not validate JWTs in this mode; local processes are trusted. Do not set the two credential variables in this mode.

Keep all services loopback-only and verify external requests without credentials are denied. Use separate ingress for provider push notifications. Private flags do not grant provider permissions. Never embed owner service tokens or provider API keys in distributed application binaries or public repositories.

## 5. German motorway evaluation

Start the local source service:

```sh
python3 -u server.py --enable-private-de
curl --compressed http://127.0.0.1:8766/health
curl --compressed 'http://127.0.0.1:8766/v1/roads/DE?road=A7'
```

The service is disabled by default; --port defaults to 8766. It accepts one motorway identifier, not a GPS location. The shared in-memory cache lasts five minutes, coalesces concurrent requests for the same road, refreshes distinct uncached roads sequentially and backs off on failures. It supports gzip and ETag validation. Restarting clears the cache.

For an authorised private gateway deployment, also start public_feed.py with --enable-private-de and one of the authentication modes described above. The gateway route is /v1/countries/DE.json?road=A7 and expects the German backend on port 8766. German outputs are approximate, not navigation-eligible, and marked redistribution_allowed=false. Do not expose the source service directly or allow public redistribution.

## 6. National Highways NTIS (restricted push feed)

Requires your own National Highways subscriber agreement and delivery configuration. No credentials are included. Confirm the permitted datasets, HTTPS, authentication, payload and acknowledgement requirements with the provider before configuring remote ingestion.

### Receiver and processor

Allow at least 30 GiB free on the runtime filesystem, plus space for payloads, SQLite overhead, reference models and backups. Create a protected credential environment outside the checkout; use NTIS_USERNAME (default national-highways) and a nonempty NTIS_PASSWORD. For a temporary interactive local test:

```sh
export NTIS_USERNAME=national-highways
read -r -s -p 'NTIS password: ' NTIS_PASSWORD; echo
export NTIS_PASSWORD
python3 -u receiver.py
```

The receiver accepts authenticated POST requests at http://127.0.0.1:8767/ingest/national-highways. It validates DATEX II XML, deduplicates and durably stores gzip payloads in data/ntis/inbox.sqlite3 before acknowledging successful delivery. Do not send production data until authentication and provider delivery requirements are verified. --port and --data override the defaults.

In another terminal:

```sh
python3 -u ntis_processor.py --once
python3 -u ntis_processor.py
```

Run the second command only after the first exits. --once drains pending batches; --interval defaults to 15 seconds; --data defaults to data/ntis. The processor maintains live.sqlite3, GB.private.json and GB.signals.private.json. It tracks record versions and cancellation tombstones and does not infer cancellation from an omitted record. Experimental reference resolution and fused measurements require compatible reference data; unresolved or ambiguous locations remain non-authoritative.

### Current receiver limits

| Limit | Value |
| --- | --- |
| Wire payload | 64 MiB |
| Decoded payload | 256 MiB |
| Small identity-body threshold | 8 MiB |
| Compressed payload storage cap | 50 GiB |
| Minimum free space safeguard | 30 GiB |
| Retention threshold | 2 days |

These are implementation limits, not recommended disk sizes. Queue-enabled retention protects pending work and removes eligible completed records in batches; storage may not immediately shrink because SQLite reuses pages. Do not delete the inbox to resolve a backlog. Monitor disk, WAL size, receiver.health.private.json and processor logs. A 503 may indicate storage pressure or temporary capacity failure. The optional queue migration gates freshness until seeding and pending work are safe; do not enable it manually without understanding the migration.

### Private NTIS gateway

Start public_feed.py with --enable-private-uk and a configured authentication mode. The following routes remain owner-only:

| Route | Output |
| --- | --- |
| /v1/countries/GB.json | Filtered incident snapshot |
| /v1/countries/GB.signals.json | Signals; optional ?road=A1 |
| /v1/countries/GB.fused.json?road=A1 | Filtered fused measurements |
| /v1/countries/health.json | Private feed freshness diagnostics |

Events require receipts within 900 seconds; signals and fused measurements use 180-second freshness thresholds. Queue migration/backlog can additionally disable feeds. A generated snapshot is not evidence that its source is fresh. Fused data may be unavailable, particularly in queue mode. All private outputs remain non-navigation-authoritative. Raw descriptions and inbox contents are not exposed.

## 7. National Highways pull API (restricted)

The separate [nh_api.py](nh_api.py) development collector requires an independently authorised API key. Save it in a protected file (default ~/.config/ahead-open-traffic/nh-api-key), not the repository:

```sh
install -d -m 700 ~/.config/ahead-open-traffic
umask 077
read -r -s -p 'National Highways API key: ' NH_KEY; echo
printf '%s' "$NH_KEY" > ~/.config/ahead-open-traffic/nh-api-key
unset NH_KEY
python3 nh_api.py
```

Options: --key-file PATH, --data PATH (default data/nh-api/development), --samples PATH for offline sample evaluation. Sample mode does not fetch live data. The development collector produces dataset JSON, not the persistent API database. Data includes VMS, planned/unplanned speed restrictions and closures, emergency areas/telephones and bus stops. Do not collect unapproved or test datasets for live use.

The read services consume an already populated compatible persistent database (default data/nh-api/persistent/state.sqlite3). A development JSON collection alone is **not** sufficient to initialise that database. Use the repository's persistent ingestion implementation and approved subscriber configuration before starting either read service.

```sh
python3 -u nh_compact.py --database data/nh-api/persistent/state.sqlite3
```

For local diagnostics only, nh_read_api.py provides the larger read API on the same default port 8771; run one or the other, not both. The gateway expects the compact service on 8771. Enable --enable-private-uk and set AHEAD_ENABLE_PRIVATE_NH=1 for the private proxy. In trusted-tunnel mode it also requires AHEAD_NH_OWNER_ACCESS_VERIFIED=1, which must only be set after independently verifying the owner Access policy.

| Compact route | Contents |
| --- | --- |
| /v1/countries/GB.mobile.vms.json | VMS |
| /v1/countries/GB.mobile.speeds.json | Speed restrictions |
| /v1/countries/GB.mobile.closures.json | Closures |
| /v1/countries/GB.mobile.infrastructure.json | Infrastructure |
| /v1/countries/GB.nh.health.json | Feed health |

Mobile queries require bbox=west,south,east,north in decimal degrees, maximum four degrees on each axis. Health accepts no query. Example directly on the local compact service:

```sh
curl --compressed 'http://127.0.0.1:8771/v1/countries/GB.mobile.closures.json?bbox=-2.1,53.7,-1.7,54.1'
curl --compressed 'http://127.0.0.1:8771/v1/countries/GB.nh.health.json'
```

Keep diagnostic endpoints private. Respect dataset freshness and failure status, attribution, provider limits and subscriber restrictions.

## 8. Street Manager (restricted)

Street Manager is separate from NTIS and requires an approved provider subscription and notification setup. The implementation uses SNS notifications; review receiver validation and provider subscription requirements before exposing an ingress. Never publish a raw receiver or database.

Run each service in its own terminal, in order:

```sh
python3 -u streetmanager_receiver.py
python3 -u streetmanager_processor.py
python3 -u streetmanager_api.py
```

The receiver uses port 8769 and /ingest/streetmanager; the processor uses data/streetmanager and supports --once or --interval (default 15 seconds). The API uses the production.sqlite3 database and port 8770. Actual notifications must arrive and be processed before useful live results are available.

The private gateway can proxy /v1/countries/GB.streetmanager.json?bbox=-2.1,53.7,-1.7,54.1 with --enable-private-uk and the required authentication. Trusted-tunnel mode requires AHEAD_NH_OWNER_ACCESS_VERIFIED=1 after verification. Bounding boxes are limited to two degrees on each axis; the proxy requests at most 2,000 results. Responses remain non-navigation-eligible.

## 9. Running continuously with systemd

For a native open-feed installation, the following are example user services. These are suggested deployment units, not shipped configuration. Adjust paths if the checkout is elsewhere; no personal server paths are required.

```sh
mkdir -p ~/.config/systemd/user
```

Save as ~/.config/systemd/user/ahead-collector.service:

```ini
[Unit]
Description=Ahead open traffic collector

[Service]
WorkingDirectory=%h/ahead-open-traffic
ExecStart=/usr/bin/python3 -u collector.py --country FI --country FR
Restart=on-failure
RestartSec=15
UMask=0077
NoNewPrivileges=true

[Install]
WantedBy=default.target
```

Save as ~/.config/systemd/user/ahead-feed.service:

```ini
[Unit]
Description=Ahead local traffic snapshot API
After=ahead-collector.service

[Service]
WorkingDirectory=%h/ahead-open-traffic
ExecStart=/usr/bin/python3 -u public_feed.py --country FI --country FR
Restart=on-failure
RestartSec=15
UMask=0077
NoNewPrivileges=true

[Install]
WantedBy=default.target
```

```sh
systemctl --user daemon-reload
systemctl --user enable --now ahead-collector.service ahead-feed.service
systemctl --user status ahead-collector.service ahead-feed.service
journalctl --user -u ahead-collector.service -u ahead-feed.service -f
```

If required, enable lingering for the dedicated account with administrator approval so user services start at boot. Private services should have separate units, protected environment files, least-privilege access and appropriately configured ingress. Do not copy credentials into unit files.

## 10. Maintenance and troubleshooting

```sh
git status
git pull --ff-only
python3 -m unittest discover -s tests -v
systemctl --user restart ahead-collector.service ahead-feed.service
du -sh data
df -h data
```

Back up private databases consistently using SQLite backup facilities or a stopped-service backup; include reference models and protected configuration separately. Never copy an active SQLite database alone and assume its WAL contents are preserved. Keep backups private. Avoid running multiple writers against the same data directory.

| Symptom | Check |
| --- | --- |
| No country snapshot | Collector logs, DNS/HTTPS, selected country and output path |
| HTTP 503 | Expiry, upstream failures, size limits, processor backlog, database availability or disk safeguards |
| HTTP 404 | Route enabled and exact path |
| HTTP 403 | Private flag and authentication configuration |
| HTTP 400 | Query format, motorway identifier or bounding box |
| Connection refused | Correct service running on the expected loopback port |
| Stale UK feed | Receiver health, provider subscription, processor and queue lag |
| Docker file missing on host | Snapshot resides in the named Docker volume |

Clients must distinguish a fresh empty result from an unavailable or expired feed. Retry with backoff; do not repeatedly hammer an upstream provider. Never turn stale or unverified data into navigation warnings.

## 11. Sources, attribution and licensing

* Finland: [Digitraffic road traffic](https://www.digitraffic.fi/en/road-traffic/), [Fintraffic terms](https://www.fintraffic.fi/en/fintraffic/terms-use), CC BY 4.0; attribute Fintraffic / Digitraffic, normalised by Ahead.
* Netherlands: [NDW feed](https://opendata.ndw.nu/actueel_beeld.xml.gz), [data terms](https://docs.ndw.nu/algemeen/data-gebruiksvoorwaarden/). Verify dataset-specific redistribution terms and live compatibility.
* France: [Bison Futé hourly aggregate](https://tipi.bison-fute.gouv.fr/bison-fute-ouvert/publicationsDIR/Evenementiel-DIR/grt/RRN/content.xml), Licence Ouverte 2.0. Non-concession national-road network only; incremental ingestion remains future work.
* Germany: Die Autobahn GmbH des Bundes; normalised by Ahead, private evaluation only.
* National Highways: Powered by National Highways’ Transport Data Feeds. Subscriber conditions govern use and redistribution.
* Street Manager: applicable Department for Transport access and data terms; verify your own subscription permissions.

Retain source attribution and licence metadata in downstream clients. The upstream data licences are distinct from the software licence.

Copyright © 2026 Mike Green.

Ahead Open Traffic is licensed under the [GNU Affero General Public License, version 3 only (AGPL-3.0-only)](LICENSE). You may use, modify and redistribute the software subject to the licence. If you modify the software and allow users to interact with it remotely over a network, section 13 requires that you prominently offer those users access to the corresponding source of your modified version, at no charge.

The software licence does not grant access to or redistribution rights for third-party traffic data, provider credentials or restricted feeds. The corresponding source for this repository is available at https://github.com/RevMikeG/ahead-open-traffic.

## Development and contributions

Run the local unit suite before proposing changes. Use synthetic or explicitly permitted fixtures; never commit raw restricted payloads, credentials, runtime databases, downloaded reference models or private service configuration. See [.gitignore](.gitignore). Report bugs with sanitised logs, the commit tested and the relevant provider, route and HTTP status.

This README describes implemented interfaces, not a guarantee of live provider compatibility, production readiness or subscriber entitlement.
