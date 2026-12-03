"""Read-only country snapshots; never serves the filesystem or private inbox."""
import argparse
import gzip
import json
from datetime import datetime, timezone
from pathlib import Path
from http.server import BaseHTTPRequestHandler
from server import BoundedServer

COUNTRIES = ('FI', 'NL', 'FR')
LIMIT = 8 * 1024 * 1024

def load_snapshot(directory, country, now):
    if country not in COUNTRIES:
        raise ValueError('Unknown country')
    with (directory / (country + '.json')).open('rb') as f:
        raw = f.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError('Oversized snapshot')
    doc = json.loads(raw)
    if doc.get('schema_version') != 1 or doc.get('country') != country or not isinstance(doc.get('incidents'), list):
        raise ValueError('Invalid snapshot')
    expiry = datetime.fromisoformat(doc['expires_at'])
    generated = datetime.fromisoformat(doc['generated_at'])
    if expiry <= now or generated > now or expiry <= generated:
        raise ValueError('Stale snapshot')
    if any(i.get('country') != country or i.get('redistribution_allowed') is False for i in doc['incidents']):
        raise ValueError('Restricted snapshot')
    return raw

def handler(directory, enabled):
    class Feed(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            country = next((c for c in enabled if self.path == '/v1/countries/' + c + '.json'), None)
            if country is None:
                self.send_error(404)
                return
            try:
                raw = load_snapshot(directory, country, datetime.now(timezone.utc))
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                self.send_error(503, 'Snapshot unavailable')
                return
            compressed = 'gzip' in [v.strip() for v in self.headers.get('Accept-Encoding','').split(',')]
            if compressed:
                raw = gzip.compress(raw, mtime=0)
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Vary', 'Accept-Encoding')
            if compressed:
                self.send_header('Content-Encoding', 'gzip')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
    return Feed

def main():
    p = argparse.ArgumentParser()
    p.add_argument('--data', default='data')
    p.add_argument('--port', type=int, default=8768)
    p.add_argument('--country', choices=COUNTRIES, action='append', required=True)
    args = p.parse_args()
    with BoundedServer(('127.0.0.1',args.port),handler(Path(args.data),args.country)) as http:
        http.serve_forever()

if __name__ == '__main__':
    main()
