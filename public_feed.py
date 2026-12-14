"""Read-only country snapshots; never serves the filesystem or private inbox."""
import argparse
import http.client
import math
import gzip
import json
import os
import sqlite3
import time
from urllib.parse import urlsplit, parse_qs
import private_feed
import nh_gateway
import transport_gateway
import private_germany
from threading import BoundedSemaphore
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

def handler(directory, enabled, credentials=None, enable_uk=False, trusted_tunnel=False, enable_de=False, enable_transport=False):
    german_slot = BoundedSemaphore(1)
    class Feed(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def end_headers(self):
            if getattr(self,'_headers_buffer',None) and not any(h.lower().startswith(b'cache-control:') for h in self._headers_buffer):
                self.send_header('Cache-Control','private, no-store')
            super().end_headers()

        def do_GET(self):
            parsed=urlsplit(self.path)
            if transport_gateway.handle(self, parsed, enabled=enable_transport,
                                        trusted_tunnel=trusted_tunnel, credentials=credentials,
                                        authorised=private_feed.authorised):
                return
            if nh_gateway.handle(self, parsed, enable_uk=enable_uk,
                                 trusted_tunnel=trusted_tunnel, credentials=credentials,
                                 authorised=private_feed.authorised):
                return

            if parsed.path == '/v1/countries/GB.streetmanager.json':
                # Reuse the existing owner-only UK authentication boundary.
                if not enable_uk:
                    return self.send_error(404)
                if not ((trusted_tunnel and os.environ.get('AHEAD_NH_OWNER_ACCESS_VERIFIED')=='1') or
                        (not trusted_tunnel and credentials and private_feed.authorised(self.headers, credentials))):
                    return self.send_error(403)
                try:
                    if parsed.scheme or parsed.netloc or parsed.fragment or len(parsed.query)>256:
                        raise ValueError('Invalid query')
                    params=parse_qs(parsed.query,strict_parsing=True,max_num_fields=1)
                    if set(params)!={'bbox'} or len(params['bbox'])!=1:
                        raise ValueError('Bounding box required')
                    w,s,e,n=map(float,params['bbox'][0].split(','))
                    if not all(map(math.isfinite,(w,s,e,n))) or not (
                        -180<=w<e<=180 and -90<=s<n<=90 and e-w<=2 and n-s<=2):
                        raise ValueError('Invalid bounding box')
                except (ValueError, OverflowError):
                    return self.send_error(400,'Invalid bounding box')
                conn=http.client.HTTPConnection('127.0.0.1',8770,timeout=10)
                try:
                    box=','.join(format(v,'.8f') for v in (w,s,e,n))
                    conn.request('GET','/v1/roadworks?bbox='+box+'&limit=2000')
                    response=conn.getresponse()
                    if response.status!=200 or response.getheader('Content-Encoding') not in (None,'identity'):
                        raise ValueError('Upstream unavailable')
                    raw=response.read(LIMIT+1)
                    if len(raw)>LIMIT:
                        raise ValueError('Oversized response')
                    doc=json.loads(raw)
                    if doc.get('source')!='street_manager' or doc.get('navigation_eligible') is not False:
                        raise ValueError('Unexpected response')
                except (OSError,http.client.HTTPException,ValueError,TypeError,AttributeError):
                    return self.send_error(503,'Street Manager unavailable')
                finally:
                    conn.close()
                return self.reply(raw)

            if parsed.path == '/v1/countries/DE.json':
                if not enable_de:
                    return self.send_error(404)

                if not trusted_tunnel and not private_feed.authorised(self.headers, credentials):
                    return self.send_error(403)

                try:
                    params = parse_qs(
                        parsed.query,
                        strict_parsing=True,
                        max_num_fields=1
                    )
                    if set(params) != {'road'} or len(params['road']) != 1:
                        raise ValueError('One motorway required')

                    road = params['road'][0]

                    if not private_germany.ROAD.fullmatch(road):
                        raise ValueError('Invalid motorway')

                except ValueError:
                    return self.send_error(400, 'Invalid motorway')

                if not german_slot.acquire(blocking=False):
                    self.send_response(503)
                    self.send_header('Retry-After', '60')
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return

                try:
                    doc = private_germany.load(road)
                    raw = json.dumps(
                        doc,
                        allow_nan=False,
                        separators=(',', ':')
                    ).encode()

                    if len(raw) > LIMIT:
                        raise ValueError('Response too large')

                except (OSError, ValueError, TypeError, KeyError, AttributeError):
                    return self.send_error(503, 'German snapshot unavailable')

                finally:
                    german_slot.release()

                return self.reply(raw)

            if parsed.path in private_feed.ROUTES or parsed.path==private_feed.HEALTH:
                if not enable_uk:
                    return self.send_error(404)
                if not trusted_tunnel and not private_feed.authorised(self.headers,credentials):
                    return self.send_error(403)
                try:
                    params=parse_qs(parsed.query,strict_parsing=True,max_num_fields=1)
                    if params and (set(params)!={'road'} or len(params['road'])!=1 or not private_feed.ROAD.fullmatch(params['road'][0])):
                        raise ValueError('Invalid road')
                    road=params.get('road',[None])[0]
                    if parsed.path.endswith('GB.fused.json') and not road:
                        return self.send_error(400,'Road required')
                    if road and parsed.path not in ('/v1/countries/GB.signals.json','/v1/countries/GB.fused.json'):
                        return self.send_error(400,'Road filter unsupported')
                except ValueError:
                    return self.send_error(400,'Invalid query')
                try:
                    doc=private_feed.load(directory/'ntis',parsed.path,road,time.time())
                    raw=json.dumps(doc,allow_nan=False,separators=(',',':')).encode()
                    if len(raw)>LIMIT: raise ValueError('Response too large')
                except (OSError,ValueError,TypeError,KeyError,AttributeError,sqlite3.Error):
                    return self.send_error(503,'Snapshot unavailable')
                return self.reply(raw)
            if credentials and not trusted_tunnel and not private_feed.authorised(self.headers,credentials):
                return self.send_error(403)
            country = next((c for c in enabled if self.path == '/v1/countries/' + c + '.json'), None)
            if country is None:
                self.send_error(404)
                return
            try:
                raw = load_snapshot(directory, country, datetime.now(timezone.utc))
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                self.send_error(503, 'Snapshot unavailable')
                return
            self.reply(raw)

        def reply(self,raw):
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
    p.add_argument('--enable-private-uk',action='store_true',help='Owner-only evaluation; verify subscriber terms first')
    p.add_argument('--trusted-access-tunnel',action='store_true',help='Trust local cloudflared JWT validation; all external routes must enforce the owner Access policy')
    p.add_argument(
        '--enable-private-de',
        action='store_true',
        help='Owner-only German motorway evaluation'
    )
    p.add_argument('--enable-private-transport', action='store_true',
                   help='Enable owner-only transport capability discovery')
    args = p.parse_args()
    cid=os.environ.get('AHEAD_ACCESS_ID','')
    secret=os.environ.get('AHEAD_ACCESS_PASSWORD','')
    if bool(cid)!=bool(secret): p.error('Set both AHEAD_ACCESS_ID and AHEAD_ACCESS_PASSWORD')
    credentials=(cid,secret) if cid and secret else None
    if args.trusted_access_tunnel and credentials: p.error('Select one authentication mode')
    if args.enable_private_uk and not (credentials or args.trusted_access_tunnel): p.error('Private UK requires authentication configuration')
    if args.enable_private_de and not (credentials or args.trusted_access_tunnel):
        p.error('Private Germany requires authentication configuration')

    if args.enable_private_transport and not (credentials or args.trusted_access_tunnel):
        p.error('Private transport requires authentication configuration')
    if args.enable_private_transport and args.trusted_access_tunnel and os.environ.get('AHEAD_TRANSPORT_OWNER_ACCESS_VERIFIED') != '1':
        p.error('Verify the owner-only Access policy covers /v1/transport/ before enabling transport')

    with BoundedServer(('127.0.0.1',args.port),handler(Path(args.data),args.country,credentials,args.enable_private_uk,args.trusted_access_tunnel,args.enable_private_de,args.enable_private_transport)) as http:
        http.serve_forever()

if __name__ == '__main__':
    main()
