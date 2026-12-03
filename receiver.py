"""Private NTIS push inbox. No public incident publication."""
import argparse
import base64
import gzip
import hashlib
import hmac
import io
import os
import sqlite3
import shutil
import logging
import time
from pathlib import Path
from threading import BoundedSemaphore
from http.server import BaseHTTPRequestHandler
from xml.etree.ElementTree import ParseError
from providers.datex2 import xml_root, local, typ, value
from datetime import datetime
from ntis_monitor import Monitor, KINDS
from server import BoundedServer

SMALL_LIMIT = 8 * 1024 * 1024
LIMIT = 64 * 1024 * 1024
MAX_BYTES = 10 * 1024**3
MIN_FREE_BYTES = 30 * 1024**3
RETENTION = 7 * 86400
PATH = '/ingest/national-highways'
SOAP = {'http://schemas.xmlsoap.org/soap/envelope/', 'http://www.w3.org/2003/05/soap-envelope'}

def validate(raw):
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
    return (kind if kind in KINDS else 'unidentified'), publication

def connect(path):
    db = sqlite3.connect(path, timeout=10)
    db.execute('PRAGMA journal_mode=WAL')
    db.execute('PRAGMA synchronous=FULL')
    db.execute('CREATE TABLE IF NOT EXISTS inbox (digest TEXT PRIMARY KEY, received INTEGER NOT NULL, payload BLOB NOT NULL)')
    return db

def store(path, raw, now=None):
    now = int(time.time()) if now is None else now
    digest = hashlib.sha256(raw).hexdigest()
    packed = gzip.compress(raw, mtime=0)
    db = connect(path)
    try:
        with db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('DELETE FROM inbox WHERE received < ?', (now - RETENTION,))
            if db.execute('SELECT 1 FROM inbox WHERE digest=?', (digest,)).fetchone():
                return False
            size = db.execute('SELECT COALESCE(SUM(length(payload)),0) FROM inbox').fetchone()[0]
            if shutil.disk_usage(Path(path).parent).free < MIN_FREE_BYTES + len(packed) + 1024**2:
                raise OSError('Minimum free disk space safeguard reached')
            if size + len(packed) > MAX_BYTES:
                raise OSError('Inbox capacity reached')
            db.execute('INSERT INTO inbox VALUES (?,?,?)', (digest, now, packed))
        return True
    finally:
        db.close()

def handler(path, username, password, monitor=None):
    expected = 'Basic ' + base64.b64encode((username + ':' + password).encode()).decode()
    # Reserve one slot only for actually large wire or decoded bodies.
    large_slot = BoundedSemaphore(1)
    class Receiver(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def respond(self, status, kind='unidentified', stored=None, publication=None):
            if monitor is not None:
                monitor.record(status, kind, stored, publication)
            self.send_response(status)
            if status == 401:
                self.send_header('WWW-Authenticate', 'Basic realm="NTIS"')
            self.send_header('Content-Length', '0')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Connection', 'close')
            self.end_headers()
            self.close_connection = True

        def do_POST(self):
            if self.path != PATH:
                return self.respond(404)
            if not hmac.compare_digest(self.headers.get('Authorization', '').encode(), expected.encode()):
                return self.respond(401)
            if self.headers.get('Transfer-Encoding'):
                return self.respond(411)
            try:
                n = int(self.headers.get('Content-Length', '0'))
            except ValueError:
                return self.respond(400)
            if n <= 0:
                return self.respond(411)
            if n > LIMIT:
                logging.warning('NTIS oversized payload: stage=wire declared_bytes=%d limit=%d', n, LIMIT)
                return self.respond(413)
            encoding = self.headers.get('Content-Encoding', '').lower().strip()
            if encoding not in ('', 'identity', 'gzip'):
                return self.respond(415)
            # Small gzip messages may run concurrently. Read a bounded decoded
            # prefix before deciding whether to reserve the large-body slot.
            large = n > SMALL_LIMIT
            if large and not large_slot.acquire(timeout=10):
                logging.warning('NTIS large slot timeout: stage=wire declared_bytes=%d', n)
                return self.respond(503)
            try:
                raw = self.rfile.read(n)
                if len(raw) != n:
                    return self.respond(400)
                if encoding == 'gzip':
                    with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
                        if large:
                            raw = stream.read(LIMIT + 1)
                        else:
                            prefix = stream.read(SMALL_LIMIT + 1)
                            if len(prefix) > SMALL_LIMIT:
                                if not large_slot.acquire(timeout=10):
                                    logging.warning('NTIS large slot timeout: stage=decoded declared_bytes=%d', n)
                                    return self.respond(503)
                                large = True
                                raw = prefix + stream.read(LIMIT + 1 - len(prefix))
                            else:
                                raw = prefix
                if len(raw) > LIMIT:
                    logging.warning('NTIS oversized payload: stage=decoded declared_bytes=%d decoded_at_least=%d limit=%d', n, len(raw), LIMIT)
                    return self.respond(413)
                return self.store_validated(raw)
            except (ValueError, UnicodeError, ParseError, OSError, EOFError):
                return self.respond(400)
            finally:
                if large:
                    large_slot.release()

        def store_validated(self, raw):
            try:
                kind, publication = validate(raw)
            except (ValueError, UnicodeError, ParseError, OSError, EOFError):
                return self.respond(400)
            try:
                stored = store(path, raw)
            except (sqlite3.Error, OSError) as exc:
                logging.warning('NTIS storage unavailable: %s', type(exc).__name__ if isinstance(exc, sqlite3.Error) else str(exc))
                return self.respond(503)
            return self.respond(200, kind, stored, publication)
    return Receiver

def main():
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
    db.close()
    monitor = Monitor(directory / 'receiver.health.private.json')
    with BoundedServer(('127.0.0.1', args.port), handler(path, username, password, monitor)) as server:
        print(f'NTIS storage: {MAX_BYTES / 1024**3:g} GiB payload cap, {RETENTION / 86400:g} days retention, {MIN_FREE_BYTES / 1024**3:g} GiB minimum free disk', flush=True)
        print(f'NTIS request limits: {LIMIT // 1024**2} MiB wire and decoded; {SMALL_LIMIT // 1024**2} MiB small identity threshold; one large-body slot; small gzip concurrent', flush=True)
        print(f'NTIS receiver listening on 127.0.0.1:{args.port}{PATH}', flush=True)
        monitor.start()
        try:
            server.serve_forever()
        finally:
            monitor.close()

if __name__ == '__main__':
    main()
