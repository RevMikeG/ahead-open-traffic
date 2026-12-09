"""Private NTIS push inbox. No public incident publication."""
import argparse
import base64
import gzip
import hashlib
import hmac
import io
import os
import sqlite3
import ntis_queue
import shutil
import logging
import time
from pathlib import Path
from threading import BoundedSemaphore
from http.server import BaseHTTPRequestHandler
from xml.etree.ElementTree import ParseError
from providers.datex2 import xml_root, local, typ, value
from datetime import datetime
import re
import zlib
from ntis_monitor import Monitor, KINDS
from server import BoundedServer

SMALL_LIMIT = 8 * 1024 * 1024
LIMIT = 64 * 1024 * 1024
DECODED_LIMIT = 256 * 1024 * 1024
MAX_BYTES = 50 * 1024**3
MIN_FREE_BYTES = 30 * 1024**3
RETENTION = 2 * 86400
PATH = '/ingest/national-highways'
SOAP = {'http://schemas.xmlsoap.org/soap/envelope/', 'http://www.w3.org/2003/05/soap-envelope'}

# Successful SOAP acknowledgement; errors never acknowledge a publication.
ACK = (b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
       b'<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
       b'xmlns:d="http://datex2.eu/schema/2/2_3"><s:Body>'
       b'<d:d2LogicalModel modelBaseVersion="2"><d:exchange>'
       b'<d:supplierIdentification><d:country>gb</d:country>'
       b'<d:nationalIdentifier>NTIS</d:nationalIdentifier>'
       b'</d:supplierIdentification></d:exchange></d:d2LogicalModel>'
       b'</s:Body></s:Envelope>')

class Oversize(ValueError):
    pass

class Busy(ValueError):
    pass

def validate(raw):
    kind, publication, _ = inspect_publication(raw)
    return kind, publication

def is_full_refresh(kind, feed):
    # Exact documented feed families, accepting typographical dash variants.
    normalized = ' '.join((feed or '').replace('–','-').replace('—','-').split()).casefold()
    return normalized in {
        'SituationPublication': {'event data - full refresh'},
        'VmsPublication': {'matrix signal device data - full refresh',
                           'variable message sign device data - full refresh'},
    }.get(kind, set())

def inspect_publication(raw):
    # Decode first so UTF-16 cannot bypass declaration checks.
    text = raw.decode('utf-8-sig')
    root = xml_root(text.encode('utf-8'))
    if local(root.tag) == 'Envelope':
        ns = root.tag.split('}')[0].lstrip('{')
        if ns not in SOAP:
            raise ValueError('Unsupported SOAP envelope')
        body = root.find('{' + ns + '}Body')
        if body is None:
            raise ValueError('Missing SOAP body')
        root = body
    if not any(local(e.tag) == 'd2LogicalModel' for e in root.iter()):
        raise ValueError('Missing DATEX II model')
    pubs = [e for e in root.iter() if local(e.tag) == 'payloadPublication']
    kind = typ(pubs[0]) if len(pubs) == 1 else 'unidentified'
    if not pubs and value(root, 'nationalIdentifier') == 'NTIS' and value(root, 'country') == 'gb':
        kind = 'keepalive'
    feed = value(pubs[0], 'feedType') if len(pubs) == 1 else None
    full_refresh = is_full_refresh(kind, feed)
    publication = None
    if len(pubs) == 1:
        try:
            dt = datetime.fromisoformat((value(pubs[0], 'publicationTime') or '').replace('Z', '+00:00'))
            if dt.tzinfo is not None:
                ts = dt.timestamp()
                if 0 <= ts <= time.time() + 120:
                    publication = ts
        except (ValueError, OverflowError, OSError):
            pass
    return (kind if kind in KINDS else 'unidentified'), publication, full_refresh

def connect(path):
    db = sqlite3.connect(path, timeout=10)
    db.execute('PRAGMA journal_mode=WAL')
    db.execute('PRAGMA synchronous=FULL')
    db.execute('CREATE TABLE IF NOT EXISTS inbox (digest TEXT PRIMARY KEY, received INTEGER NOT NULL, payload BLOB NOT NULL)')
    ntis_queue.initialise(db)
    return db


def initialise_inbox(db):
    with db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('''
            CREATE INDEX IF NOT EXISTS inbox_received_idx
            ON inbox(received)
        ''')
        db.execute('''
            CREATE TABLE IF NOT EXISTS inbox_stats (
                id INTEGER PRIMARY KEY CHECK(id=1),
                total_bytes INTEGER NOT NULL
            )
        ''')
        db.execute('''
            INSERT OR REPLACE INTO inbox_stats
            SELECT 1, COALESCE(SUM(length(payload)),0)
            FROM inbox
        ''')
        db.execute('''
            CREATE TRIGGER IF NOT EXISTS inbox_stats_insert
            AFTER INSERT ON inbox
            BEGIN
                UPDATE inbox_stats
                SET total_bytes =
                    total_bytes + length(NEW.payload)
                WHERE id=1;
            END
        ''')
        db.execute('''
            CREATE TRIGGER IF NOT EXISTS inbox_stats_delete
            AFTER DELETE ON inbox
            BEGIN
                UPDATE inbox_stats
                SET total_bytes =
                    total_bytes - length(OLD.payload)
                WHERE id=1;
            END
        ''')
        db.execute('''
            CREATE TRIGGER IF NOT EXISTS inbox_stats_update
            AFTER UPDATE OF payload ON inbox
            BEGIN
                UPDATE inbox_stats
                SET total_bytes = total_bytes
                    - length(OLD.payload)
                    + length(NEW.payload)
                WHERE id=1;
            END
        ''')


def store(path, raw, now=None, *, kind=None, publication=None, full_refresh=False):
    now = int(time.time()) if now is None else now
    started = time.monotonic()
    digest = hashlib.sha256(raw).hexdigest()
    packed = gzip.compress(raw, mtime=0)
    compressed = time.monotonic()
    db = connect(path)
    connected = time.monotonic()
    try:
        with db:
            db.execute('BEGIN IMMEDIATE')
            locked = time.monotonic()
            db.execute(ntis_queue.RETENTION_SQL, (now - RETENTION,))
            if db.execute('SELECT 1 FROM inbox WHERE digest=?', (digest,)).fetchone():
                ntis_queue.classify(db, digest, kind, publication, full_refresh)
                return False
            stats = db.execute(
                "SELECT 1 FROM sqlite_master "
                "WHERE type='table' AND name='inbox_stats'"
            ).fetchone()
            if stats:
                size = db.execute(
                    'SELECT total_bytes FROM inbox_stats WHERE id=1'
                ).fetchone()[0]
            else:
                size = db.execute(
                    'SELECT COALESCE(SUM(length(payload)),0) FROM inbox'
                ).fetchone()[0]
            if shutil.disk_usage(Path(path).parent).free < MIN_FREE_BYTES + len(packed) + 1024**2:
                raise OSError('Minimum free disk space safeguard reached')
            if size + len(packed) > MAX_BYTES:
                raise OSError('Inbox capacity reached')
            db.execute('INSERT INTO inbox VALUES (?,?,?)', (digest, now, packed))
            ntis_queue.classify(db, digest, kind, publication, full_refresh)
        finished = time.monotonic()
        if finished - started > 0.5:
            logging.info(
                'NTIS slow storage: raw=%d packed=%d '
                'compress_ms=%.1f connect_ms=%.1f '
                'lock_ms=%.1f transaction_ms=%.1f total_ms=%.1f',
                len(raw), len(packed),
                (compressed-started)*1000,
                (connected-compressed)*1000,
                (locked-connected)*1000,
                (finished-locked)*1000,
                (finished-started)*1000
            )
        return True
    finally:
        db.close()


class InboxWriter:
    """Single durable SQLite writer with bounded batching."""

    def __init__(self, path):
        import queue
        import threading

        self.path = path
        self.queue = queue.Queue(maxsize=32)
        self.thread = threading.Thread(
            target=self.run,
            name="ntis-inbox-writer",
            daemon=True
        )
        self.thread.start()

    def submit(self, raw, kind=None, publication=None, full_refresh=False):
        import queue
        from concurrent.futures import Future

        digest = hashlib.sha256(raw).hexdigest()
        packed = gzip.compress(
            raw, compresslevel=3, mtime=0
        )

        future = Future()

        try:
            self.queue.put(
                (digest, int(time.time()), packed, future, kind, publication, full_refresh),
                timeout=2
            )
        except queue.Full:
            raise OSError("Inbox writer queue full")

        # Never acknowledge before the transaction commits.
        return future.result(timeout=30)

    def run(self):
        import queue

        db = None
        last_cleanup = 0
        pending = None

        while True:
            first = pending if pending is not None else self.queue.get()
            pending = None

            batch = [first]
            batch_bytes = len(first[2])
            deadline = time.monotonic() + 0.025

            while len(batch) < 16:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break

                try:
                    item = self.queue.get(timeout=remaining)
                except queue.Empty:
                    break

                if batch_bytes + len(item[2]) > 16 * 1024**2:
                    pending = item
                    break

                batch.append(item)
                batch_bytes += len(item[2])

            results = []

            try:
                if db is None:
                    db = connect(self.path)

                cleanup = time.monotonic() - last_cleanup >= 60

                with db:
                    db.execute("BEGIN IMMEDIATE")

                    if cleanup:
                        db.execute(
                            ntis_queue.RETENTION_SQL,
                            (int(time.time()) - RETENTION,)
                        )

                    size = db.execute(
                        "SELECT total_bytes FROM inbox_stats WHERE id=1"
                    ).fetchone()[0]

                    free = shutil.disk_usage(
                        Path(self.path).parent
                    ).free

                    for digest, received, packed, future, kind, publication, full_refresh in batch:

                        duplicate = db.execute(
                            "SELECT 1 FROM inbox WHERE digest=?",
                            (digest,)
                        ).fetchone()

                        if duplicate:
                            ntis_queue.classify(db, digest, kind, publication, full_refresh)
                            results.append(False)
                            continue

                        if free < MIN_FREE_BYTES + len(packed) + 1024**2:
                            results.append(
                                OSError("Minimum free disk safeguard")
                            )
                            continue

                        if size + len(packed) > MAX_BYTES:
                            results.append(
                                OSError("Inbox capacity reached")
                            )
                            continue

                        db.execute(
                            "INSERT INTO inbox VALUES (?,?,?)",
                            (digest, received, packed)
                        )

                        ntis_queue.classify(db, digest, kind, publication, full_refresh)
                        size += len(packed)
                        free -= len(packed)
                        results.append(True)

                # The transaction has committed at this point.
                if cleanup:
                    last_cleanup = time.monotonic()

                for item, result in zip(batch, results):
                    future = item[3]

                    if isinstance(result, Exception):
                        future.set_exception(result)
                    else:
                        future.set_result(result)

            except Exception as exc:
                logging.warning(
                    "NTIS writer transaction failed: %s",
                    type(exc).__name__
                )

                for item in batch:
                    if not item[3].done():
                        item[3].set_exception(
                            OSError("Inbox transaction failed")
                        )

                if db is not None:
                    db.close()
                    db = None

            finally:
                for item in batch:
                    self.queue.task_done()

def handler(path, username, password, monitor=None, writer=None):

    expected = 'Basic ' + base64.b64encode((username + ':' + password).encode()).decode()
    # Reserve one slot only for actually large wire or decoded bodies.
    large_slot = BoundedSemaphore(1)
    class Receiver(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def respond(self, status, kind='unidentified', stored=None, publication=None, full_refresh=False):
            if monitor is not None:
                monitor.record(status, kind, stored, publication, full_refresh)
            self.send_response(status)
            if status == 401:
                self.send_header('WWW-Authenticate', 'Basic realm="NTIS"')
            body = ACK if status == 200 else b''
            if body:
                self.send_header('Content-Type', 'application/soap+xml; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Connection', 'close')
            self.end_headers()
            self.close_connection = True
            if body:
                self.wfile.write(body)

        def do_GET(self):
            status = 200 if self.path == PATH else 404

            self.send_response(status)
            self.send_header('Content-Length', '0')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Connection', 'close')
            self.end_headers()
            self.close_connection = True

            logging.info(
                'NTIS GET connection test: HTTP %d',
                status
            )

        def do_POST(self):
            self.request_started = time.monotonic()
            if self.path != PATH:
                return self.respond(404)
            if not hmac.compare_digest(self.headers.get('Authorization', '').encode(), expected.encode()):
                return self.respond(401)
            transfers = self.headers.get_all('Transfer-Encoding') or []
            lengths = self.headers.get_all('Content-Length') or []
            chunked = len(transfers) == 1 and transfers[0].strip().lower() == 'chunked'
            if transfers and (not chunked or lengths):
                return self.respond(400)
            n = None
            if not chunked:
                if not lengths:
                    return self.respond(411)
                if len(lengths) != 1 or not re.fullmatch(r'[0-9]{1,12}', lengths[0].strip()):
                    return self.respond(400)
                n = int(lengths[0])
                if n <= 0:
                    return self.respond(411)
                if n > LIMIT:
                    logging.warning('NTIS oversized payload: stage=wire declared_bytes=%d limit=%d', n, LIMIT)
                    return self.respond(413)
            encoding = self.headers.get('Content-Encoding', '').lower().strip()
            if encoding not in ('', 'identity', 'gzip'):
                return self.respond(415)
            large = False
            def reserve():
                nonlocal large
                if not large:
                    if not large_slot.acquire(timeout=10):
                        raise Busy('Large body slot unavailable')
                    large = True
            # Bound wire bytes, decoded bytes, framing overhead and elapsed
            # read time. Small chunked and gzip bodies remain concurrent.
            deadline = time.monotonic() + 60
            def read_exact(size):
                out = bytearray()
                while len(out) < size:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError()
                    self.connection.settimeout(min(15, remaining))
                    part = self.rfile.read1(min(size-len(out), 65536))
                    if not part:
                        raise ValueError('Truncated body')
                    out.extend(part)
                return bytes(out)
            def line():
                out = bytearray()
                while len(out) < 8192:
                    out.extend(read_exact(1))
                    if out.endswith(b'\r\n'):
                        return bytes(out[:-2])
                raise ValueError('Chunk line too long')
            try:
                if chunked:
                    data = bytearray()
                    for _ in range(65536):
                        token = line().split(b';', 1)[0]
                        if not re.fullmatch(rb'[0-9a-fA-F]{1,16}', token):
                            raise ValueError('Invalid chunk size')
                        size = int(token,16)
                        if size == 0:
                            # Consume bounded trailers; ignore their contents.
                            for _ in range(64):
                                if not line():
                                    break
                            else:
                                raise ValueError('Too many trailers')
                            break
                        if len(data)+size > LIMIT:
                            raise Oversize('wire')
                        if len(data)+size > SMALL_LIMIT:
                            reserve()
                        data.extend(read_exact(size))
                        if read_exact(2) != b'\r\n':
                            raise ValueError('Invalid chunk terminator')
                    else:
                        raise ValueError('Too many chunks')
                    raw = bytes(data)
                    del data
                else:
                    if n > SMALL_LIMIT:
                        reserve()
                    raw = read_exact(n)
                if encoding == 'gzip':
                    with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
                        if large:
                            raw = stream.read(DECODED_LIMIT + 1)
                        else:
                            prefix = stream.read(SMALL_LIMIT + 1)
                            if len(prefix) > SMALL_LIMIT:
                                reserve()
                                raw = prefix + stream.read(DECODED_LIMIT + 1 - len(prefix))
                            else:
                                raw = prefix
                if len(raw) > DECODED_LIMIT:
                    raise Oversize('decoded')
                self.body_received = time.monotonic()
                return self.store_validated(raw)
            except Oversize as exc:
                logging.warning('NTIS oversized payload: stage=%s limit=%d', str(exc), DECODED_LIMIT if str(exc) == 'decoded' else LIMIT)
                return self.respond(413)
            except Busy:
                logging.warning('NTIS large slot timeout')
                return self.respond(503)
            except (ValueError, UnicodeError, ParseError, OSError, EOFError, zlib.error):
                return self.respond(400)
            finally:
                if large:
                    large_slot.release()

        def store_validated(self, raw):
            try:
                kind, publication, full_refresh = inspect_publication(raw)
            except (ValueError, UnicodeError, ParseError, OSError, EOFError):
                return self.respond(400)
            validated = time.monotonic()
            read_time = validated - getattr(
                self, 'request_started', validated
            )
            if read_time > 1:
                logging.info(
                    'NTIS slow ingestion: kind=%s bytes=%d '
                    'receive_ms=%.1f validate_ms=%.1f',
                    kind, len(raw),
                    (self.body_received-self.request_started)*1000,
                    (validated-self.body_received)*1000
                )
            if kind == 'keepalive':
                return self.respond(200, kind)
            try:
                stored = (
                    writer.submit(raw, kind, publication, full_refresh)
                    if writer is not None
                    else store(path, raw, kind=kind, publication=publication, full_refresh=full_refresh)
                )
            except (sqlite3.Error, OSError, TimeoutError) as exc:
                logging.warning('NTIS storage unavailable: %s', type(exc).__name__ if isinstance(exc, sqlite3.Error) else str(exc))
                return self.respond(503)
            return self.respond(200, kind, stored, publication, full_refresh)
    return Receiver

def main():
    logging.basicConfig(
        level=logging.INFO,
        format='%(levelname)s:%(name)s:%(message)s'
    )
    p = argparse.ArgumentParser()
    p.add_argument('--port', type=int, default=8767)
    p.add_argument('--data', default='data/ntis')
    args = p.parse_args()
    username = os.environ.get('NTIS_USERNAME', 'national-highways')
    password = os.environ.get('NTIS_PASSWORD', '')
    if len(password) < 24:
        p.error('Set NTIS_PASSWORD to a random secret of at least 24 characters')
    os.umask(0o077)
    directory = Path(args.data)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / 'inbox.sqlite3'
    db = connect(path)
    initialise_inbox(db)
    db.close()
    writer = InboxWriter(path)
    monitor = Monitor(directory / 'receiver.health.private.json')
    with BoundedServer(('127.0.0.1', args.port), handler(path, username, password, monitor, writer),
                       workers=32, backlog=512, slot_wait=2) as server:
        print(f'NTIS storage: {MAX_BYTES / 1024**3:g} GiB payload cap, {RETENTION / 86400:g} days retention, {MIN_FREE_BYTES / 1024**3:g} GiB minimum free disk', flush=True)
        print(f'NTIS request limits: {LIMIT // 1024**2} MiB wire, {DECODED_LIMIT // 1024**2} MiB decoded; {SMALL_LIMIT // 1024**2} MiB small identity threshold; one large-body slot; small gzip concurrent', flush=True)
        print(f'NTIS receiver listening on 127.0.0.1:{args.port}{PATH}', flush=True)
        monitor.start()
        try:
            server.serve_forever()
        finally:
            monitor.close()

if __name__ == '__main__':
    main()
