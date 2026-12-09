"""Opt-in private NH proxy. Never exposes the national diagnostic payloads."""
import http.client
import os
import re
from urllib.parse import urlsplit

PREFIX='/v1/countries/GB.'
ROUTES={PREFIX+'mobile.'+x+'.json' for x in ('vms','speeds','closures','infrastructure')}
HEALTH=PREFIX+'nh.health.json'
LIMIT=16*1024*1024

def handle(handler, parsed, *, enable_uk, trusted_tunnel, credentials, authorised):
    if parsed.path not in ROUTES and parsed.path != HEALTH:
        return False
    if not enable_uk or os.environ.get('AHEAD_ENABLE_PRIVATE_NH') != '1':
        handler.send_error(404); return True
    if not ((trusted_tunnel and os.environ.get('AHEAD_NH_OWNER_ACCESS_VERIFIED')=='1') or (not trusted_tunnel and credentials and authorised(handler.headers,credentials))):
        handler.send_error(403); return True
    if parsed.scheme or parsed.netloc or parsed.fragment or len(parsed.query)>256:
        handler.send_error(400); return True
    if parsed.path == HEALTH:
        if parsed.query:
            handler.send_error(400); return True
    else:
        from nh_compact import bbox
        try: bbox(parsed.query)
        except (ValueError, TypeError, OverflowError):
            handler.send_error(400); return True
    headers={}
    for name in ('Accept-Encoding','If-None-Match'):
        value=handler.headers.get(name)
        if value and len(value)<=1024: headers[name]=value
    conn=http.client.HTTPConnection('127.0.0.1',8771,timeout=10)
    try:
        conn.request('GET',parsed.path+('?' + parsed.query if parsed.query else ''),headers=headers)
        r=conn.getresponse()
        status=r.status
        if status not in (200,304,400,503): raise ValueError('unexpected upstream status')
        data=r.read(LIMIT+1)
        if len(data)>LIMIT: raise ValueError('oversized upstream')
        encoding=r.getheader('Content-Encoding')
        if encoding not in (None,'gzip'): raise ValueError('unexpected encoding')
        tag=r.getheader('ETag')
        if tag and not re.fullmatch(r'"[a-f0-9]{64}"',tag): raise ValueError('unexpected ETag')
    except (OSError,http.client.HTTPException,ValueError):
        handler.send_error(503,'National Highways snapshot unavailable'); return True
    finally: conn.close()
    handler.send_response(status)
    handler.send_header('Cache-Control','private, no-store')
    handler.send_header('Vary','Accept-Encoding')
    handler.send_header('Content-Type','application/json' if status!=400 else 'text/html; charset=utf-8')
    if tag and status in (200,304): handler.send_header('ETag',tag)
    if status!=304:
        if encoding: handler.send_header('Content-Encoding',encoding)
        handler.send_header('Content-Length',str(len(data)))
    handler.end_headers()
    if status!=304: handler.wfile.write(data)
    return True
