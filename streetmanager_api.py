"""Geographic API for Ahead Street Manager roadworks."""

import json
import gzip
import ipaddress
import time

from collections import OrderedDict
from threading import Lock, BoundedSemaphore
import math
import sqlite3
import logging

from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit, parse_qs

from streetmanager_dates import restriction_status, UK

DATA = Path("data/streetmanager").resolve()
DATABASE = DATA / "production.sqlite3"
INBOX = DATA / "inbox.sqlite3"

HOST = "127.0.0.1"
PORT = 8770

MAX_RESULTS = 2000
MAX_CANDIDATES = 50000
MAX_SPAN = 2.0

VISIBLE = {
    "reported_in_progress",
    "planned_today",
    "scheduled_today"
}


def connect(path):

    db = sqlite3.connect(
        path.as_uri() + "?mode=ro",
        uri=True,
        timeout=5
    )

    db.execute("PRAGMA query_only=ON")
    db.execute("PRAGMA busy_timeout=5000")

    return db


def iso_time(value):

    if value is None:
        return None

    return datetime.fromtimestamp(
        value, timezone.utc
    ).isoformat()


def freshness():

    with closing(connect(INBOX)) as db:

        latest, count = db.execute("""
            SELECT MAX(received), COUNT(*)
            FROM inbox
            WHERE message_type='Notification'
              AND processed=1
        """).fetchone()

        subscriptions = [
            {
                "topic": row[0].split(":")[-1],
                "status": row[1]
            }
            for row in db.execute("""
                SELECT topic_arn, status
                FROM subscriptions
            """)
        ]

    age = (
        datetime.now(timezone.utc).timestamp() - latest
        if latest is not None else None
    )

    if latest is None:
        mode = "historical_only"
    elif age > 1800:
        mode = "live_stale"
    else:
        mode = "live_receiving"

    return {
        "mode": mode,
        "last_processed_notification": iso_time(latest),
        "notification_age_seconds": (
            round(age) if age is not None else None
        ),
        "retained_processed_notifications": count,
        "subscriptions": subscriptions,
        "coverage_complete": False
    }


def query_value(params, name, default=None):

    values = params.get(name)

    if values is None:
        return default

    if len(values) != 1:
        raise ValueError("Duplicate parameter: " + name)

    return values[0]


def query_flag(params, name):

    value = query_value(params, name, "0")

    if value not in {"0", "1"}:
        raise ValueError("Invalid flag: " + name)

    return value == "1"


CACHE_TTL = 30
CACHE_MAX_ENTRIES = 32
CACHE_MAX_BYTES = 32 * 1024**2

CACHE = OrderedDict()
CACHE_LOCK = Lock()
CACHE_BYTES = 0


def cached_roadworks(params):

    global CACHE_BYTES

    key = tuple(
        (name, tuple(values))
        for name, values in sorted(params.items())
    )

    now = time.monotonic()

    with CACHE_LOCK:

        entry = CACHE.get(key)

        if entry:

            expires, body = entry

            if expires > now:

                CACHE.move_to_end(key)

                result = json.loads(body)
                result["cache_hit"] = True
                result["freshness"] = freshness()

                return result

            CACHE_BYTES -= len(body)
            del CACHE[key]

    result = roadworks(params)

    body = json.dumps(
        result,
        separators=(",", ":"),
        allow_nan=False
    ).encode("utf-8")

    if len(body) <= CACHE_MAX_BYTES:

        with CACHE_LOCK:

            previous = CACHE.pop(key, None)

            if previous:
                CACHE_BYTES -= len(previous[1])

            CACHE[key] = (
                time.monotonic() + CACHE_TTL,
                body
            )

            CACHE_BYTES += len(body)

            while (
                len(CACHE) > CACHE_MAX_ENTRIES
                or CACHE_BYTES > CACHE_MAX_BYTES
            ):
                _, (_, removed) = CACHE.popitem(
                    last=False
                )

                CACHE_BYTES -= len(removed)

    result["cache_hit"] = False

    return result


def roadworks(params):

    raw_bbox = query_value(params, "bbox", "")

    west, south, east, north = map(
        float, raw_bbox.split(",")
    )

    if not all(map(math.isfinite, (
        west, south, east, north
    ))):
        raise ValueError("Invalid coordinates")

    if not (
        -180 <= west < east <= 180
        and -90 <= south < north <= 90
    ):
        raise ValueError("Invalid bounding box")

    if (
        east-west > MAX_SPAN
        or north-south > MAX_SPAN
    ):
        raise ValueError("Bounding box too large")

    limit = int(query_value(params, "limit", "1000"))

    priority = int(query_value(
        params, "min_priority", "1"
    ))

    if not 1 <= limit <= MAX_RESULTS:
        raise ValueError("Invalid limit")

    if priority not in {1, 2, 3}:
        raise ValueError("Invalid priority")

    allowed = set(VISIBLE)

    if query_flag(params, "include_upcoming"):
        allowed.add("upcoming")

    if query_flag(params, "include_overdue"):
        allowed.add("overdue_unconfirmed")

    now = datetime.now(timezone.utc)

    features = []
    examined = 0
    truncated = False

    with closing(connect(DATABASE)) as db:

        index = "spatial_index"

        if allowed == VISIBLE:

            try:

                metadata = dict(db.execute("""
                    SELECT key, value
                    FROM operational_metadata
                """))

                refreshed = datetime.fromisoformat(
                    metadata["last_refresh"]
                )

                if (
                    metadata.get("index_mode")
                        == "daily_default_v1"
                    and refreshed.astimezone(UK).date()
                        == now.astimezone(UK).date()
                ):
                    index = "operational_spatial"

            except (
                sqlite3.OperationalError,
                KeyError,
                ValueError
            ):
                pass

        rows = db.execute(f"""
            SELECT o.payload
            FROM {index} s
            CROSS JOIN objects o ON o.id=s.id
            WHERE s.min_lon <= ?
              AND s.max_lon >= ?
              AND s.min_lat <= ?
              AND s.max_lat >= ?
              AND o.priority >= ?
              AND o.state IN (
                  'planned',
                  'in_progress',
                  'scheduled'
              )
            ORDER BY o.priority DESC, o.id ASC
            LIMIT ?
        """, (
            east, west, north, south,
            priority, MAX_CANDIDATES + 1
        ))

        for raw, in rows:

            examined += 1

            if examined > MAX_CANDIDATES:
                truncated = True
                break

            payload = json.loads(raw)

            status = restriction_status(
                payload, now
            )

            if status not in allowed:
                continue

            geometry = payload.pop("geometry", None)

            if not geometry:
                continue

            if len(features) >= limit:
                truncated = True
                break

            payload["restriction_status"] = status
            payload["navigation_eligible"] = False

            features.append({
                "type": "Feature",
                "id": (
                    payload["object_type"]
                    + ":" + payload["reference"]
                ),
                "geometry": geometry,
                "properties": payload
            })

    features.sort(
        key=lambda feature:
            feature["properties"]["priority"],
        reverse=True
    )

    return {
        "type": "FeatureCollection",
        "source": "street_manager",
        "country": "GB",
        "coverage": "England",
        "generated_at": now.isoformat(),
        "freshness": freshness(),
        "navigation_eligible": False,
        "bbox": [west, south, east, north],
        "count": len(features),
        "query_index": index,
        "truncated": truncated,
        "features": features
    }


RATE_LOCK = Lock()
RATE_CLIENTS = OrderedDict()

CLIENT_RATE = 2.0
CLIENT_BURST = 20.0

GLOBAL_RATE = 10.0
GLOBAL_BURST = 40.0

MAX_TRACKED_CLIENTS = 10000

GLOBAL_BUCKET = (
    GLOBAL_BURST,
    time.monotonic()
)


def client_identity(handler):

    peer = handler.client_address[0]

    if peer in {"127.0.0.1", "::1"}:

        forwarded = handler.headers.get(
            "CF-Connecting-IP", ""
        )

        try:
            return str(ipaddress.ip_address(forwarded))
        except ValueError:
            pass

    return peer


def rate_allowed(client):

    global GLOBAL_BUCKET

    now = time.monotonic()

    with RATE_LOCK:

        tokens, last = GLOBAL_BUCKET

        tokens = min(
            GLOBAL_BURST,
            tokens + (now-last)*GLOBAL_RATE
        )

        if tokens < 1:

            GLOBAL_BUCKET = (tokens, now)
            return False

        available, previous = RATE_CLIENTS.get(
            client, (CLIENT_BURST, now)
        )

        available = min(
            CLIENT_BURST,
            available + (now-previous)*CLIENT_RATE
        )

        allowed = available >= 1

        if allowed:
            available -= 1
            tokens -= 1

        GLOBAL_BUCKET = (tokens, now)

        RATE_CLIENTS[client] = (available, now)
        RATE_CLIENTS.move_to_end(client)

        while len(RATE_CLIENTS) > MAX_TRACKED_CLIENTS:
            RATE_CLIENTS.popitem(last=False)

        return allowed


class BoundedHTTPServer(ThreadingHTTPServer):

    request_queue_size = 64
    daemon_threads = True

    def __init__(self, address, handler):

        self.slots = BoundedSemaphore(8)

        super().__init__(address, handler)

    def process_request(self, request, client_address):

        if not self.slots.acquire(blocking=False):

            try:

                request.settimeout(1)

                request.sendall(
                    b"HTTP/1.0 503 Service Unavailable\r\n"
                    b"Retry-After: 2\r\n"
                    b"Content-Length: 0\r\n"
                    b"Connection: close\r\n"
                    b"\r\n"
                )

            except OSError:
                pass

            finally:
                self.shutdown_request(request)

            return

        try:

            super().process_request(
                request, client_address
            )

        except BaseException:

            self.slots.release()
            raise

    def process_request_thread(
        self, request, client_address
    ):

        try:

            super().process_request_thread(
                request, client_address
            )

        finally:

            self.slots.release()


class Handler(BaseHTTPRequestHandler):

    def setup(self):

        super().setup()
        self.connection.settimeout(10)

    def send_json(self, status, data):

        body = json.dumps(
            data,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False
        ).encode("utf-8")

        compressed = False

        accepted = {}

        for item in self.headers.get(
            "Accept-Encoding", ""
        ).split(","):

            parts = item.strip().lower().split(";")
            coding = parts[0].strip()
            quality = 1.0

            for parameter in parts[1:]:
                key, sep, value = parameter.strip().partition("=")

                if key == "q" and sep:
                    try:
                        quality = float(value)
                    except ValueError:
                        quality = 0.0

            accepted[coding] = quality

        if (
            len(body) >= 1024
            and accepted.get(
                "gzip", accepted.get("*", 0)
            ) > 0
        ):

            body = gzip.compress(
                body, compresslevel=3, mtime=0
            )

            compressed = True

        self.send_response(status)

        self.send_header("Vary", "Accept-Encoding")

        if compressed:
            self.send_header(
                "Content-Encoding", "gzip"
            )

        self.send_header(
            "Content-Type",
            "application/json; charset=utf-8"
        )

        self.send_header(
            "Content-Length", str(len(body))
        )

        self.send_header(
            "Cache-Control", "no-store"
        )

        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):

        if not rate_allowed(client_identity(self)):

            self.send_response(429)
            self.send_header("Retry-After", "2")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", "0")
            self.end_headers()

            return

        try:

            if len(self.path) > 2048:
                raise ValueError("Request too long")

            url = urlsplit(self.path)

            params = parse_qs(
                url.query,
                max_num_fields=12
            )

            if url.path == "/health":

                result = {
                    "status": "ok",
                    "database_available":
                        DATABASE.is_file(),
                    "freshness": freshness()
                }

            elif url.path == "/v1/roadworks":

                result = cached_roadworks(params)

            else:

                self.send_json(
                    404, {"error": "Not found"}
                )

                return

            self.send_json(200, result)

        except (ValueError, OverflowError) as exc:

            self.send_json(
                400, {"error": str(exc)}
            )

        except Exception:

            logging.exception("Street Manager API error")

            self.send_json(
                503, {"error": "Service unavailable"}
            )


def main():

    logging.basicConfig(level=logging.INFO)

    if not DATABASE.is_file():
        raise RuntimeError("Production database missing")

    with BoundedHTTPServer((HOST, PORT), Handler) as server:

        logging.info(
            "Street Manager API listening on %s:%s",
            HOST, PORT
        )

        server.serve_forever()


if __name__ == "__main__":
    main()
