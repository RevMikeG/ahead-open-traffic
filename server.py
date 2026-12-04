"""Loopback-only experimental service. No public redistribution enabled."""
import argparse
import logging
import gzip
import hashlib
import json
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import BoundedSemaphore
from urllib.parse import urlsplit, parse_qs
from providers import germany
from roadcache import RoadCache, Unavailable

def make_handler(cache, enable_de):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            # Do not retain requested road identifiers or client addresses.
            pass

        def reply(self, status, payload, retry=None):
            data = json.dumps(payload, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()
            encoding = self.headers.get('Accept-Encoding', '')
            compressed = any(part.strip().lower() == 'gzip' for part in encoding.split(','))
            if compressed:
                data = gzip.compress(data, mtime=0)
            tag = '"' + hashlib.sha256(data).hexdigest() + '"'
            if status == 200 and self.headers.get('If-None-Match') == tag:
                self.send_response(304)
                self.send_header('ETag', tag)
                self.send_header('Vary', 'Accept-Encoding')
                self.send_header('Cache-Control', 'private, no-cache')
                self.end_headers()
                return
            self.send_response(status)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'private, no-cache')
            self.send_header('Vary', 'Accept-Encoding')
            self.send_header('ETag', tag)
            if compressed:
                self.send_header('Content-Encoding', 'gzip')
            if retry:
                self.send_header('Retry-After', str(retry))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            parsed = urlsplit(self.path)
            if parsed.path == '/health':
                return self.reply(200, {'status': 'ok', 'private_de_enabled': enable_de})
            if parsed.path != '/v1/roads/DE':
                return self.reply(404, {'error': 'unknown endpoint'})
            if not enable_de:
                return self.reply(403, {'error': 'German provider restricted to private evaluation'})
            try:
                params = parse_qs(parsed.query, strict_parsing=True, max_num_fields=2)
                if set(params) != {'road'} or len(params['road']) != 1:
                    raise ValueError('One road required')
                road = germany.validate_road(params['road'][0])
            except ValueError:
                return self.reply(400, {'error': 'Use one motorway number, e.g. ?road=A7'})
            try:
                snap = cache.get(road)
            except Unavailable:
                return self.reply(503, {'error': 'provider temporarily unavailable'}, retry=60)
            now = datetime.now(timezone.utc)
            if now >= snap.expires:
                return self.reply(503, {'error': 'snapshot expired'}, retry=60)
            items = [i for i in snap.items if not i.get('end') or datetime.fromisoformat(i['end']) > now]
            return self.reply(200, {'schema_version': 1, 'country': 'DE', 'road_ref': road,
                'generated_at': snap.collected.isoformat(), 'expires_at': snap.expires.isoformat(),
                'redistribution_allowed': False, 'incidents': items})
    return Handler

class BoundedServer(ThreadingHTTPServer):
    daemon_threads = True
    def __init__(self, *args, workers=8, backlog=5, slot_wait=0):
        self.slot_wait = slot_wait
        self.request_queue_size = backlog
        self.slots = BoundedSemaphore(workers)
        super().__init__(*args)
    def get_request(self):
        sock, address = super().get_request()
        sock.settimeout(15)
        return sock, address
    def process_request(self, request, address):
        if not self.slots.acquire(timeout=self.slot_wait):
            logging.warning(
                "HTTP connection rejected: worker capacity reached"
            )
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise
    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()

def main():
    p = argparse.ArgumentParser()
    p.add_argument('--port', type=int, default=8766)
    p.add_argument('--enable-private-de', action='store_true')
    args = p.parse_args()
    cache = RoadCache(germany.fetch_road)
    with BoundedServer(('127.0.0.1', args.port), make_handler(cache, args.enable_private_de)) as server:
        print(f'Private traffic test endpoint: http://127.0.0.1:{args.port}', flush=True)
        server.serve_forever()

if __name__ == '__main__':
    main()
