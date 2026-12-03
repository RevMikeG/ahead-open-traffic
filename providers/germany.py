"""Private, explicitly requested Autobahn API pilot. Redistribution unverified."""
import json
import gzip
import math
from io import BytesIO
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from urllib.request import Request, urlopen
from urllib.error import HTTPError
import time
import re
from .finland import timestamp

BASE = 'https://verkehr.autobahn.de/o/autobahn'
ROADS = ('A1', 'A2', 'A3', 'A7', 'A9')
LIMIT = 16 * 1024 * 1024
ATTRIBUTION = 'Source: Die Autobahn GmbH des Bundes; normalised by Ahead (private evaluation only)'

def get_json(url):
    req = Request(url, headers={'User-Agent': 'AheadOpenTraffic/0.1', 'Accept': 'application/json', 'Accept-Encoding': 'gzip'})
    with urlopen(req, timeout=45) as response:
        if response.status == 204:
            return None
        raw = response.read(LIMIT + 1)
        if len(raw) > LIMIT:
            raise ValueError('German response too large')
        if response.headers.get('Content-Encoding', '').lower() == 'gzip' or raw.startswith(b'\x1f\x8b'):
            with gzip.GzipFile(fileobj=BytesIO(raw)) as stream:
                raw = stream.read(LIMIT + 1)
        if len(raw) > LIMIT:
            raise ValueError('Decompressed German response too large')
    return json.loads(raw)

def normalise(payload, road, service, now):
    if payload is None:
        return []
    if not isinstance(payload, dict) or not isinstance(payload.get(service), list):
        raise ValueError('Unexpected Autobahn response for ' + service)
    items = []
    for r in payload[service]:
        if not isinstance(r, dict) or not r.get('identifier') or r.get('future') is not False:
            continue
        try:
            c = r.get('coordinate') or {}
            lon, lat = float(c['long']), float(c['lat'])
            start = timestamp(r.get('startTimestamp'))
            if not start or start > now or not math.isfinite(lat) or not math.isfinite(lon) or not (47 <= lat <= 56 and 5 <= lon <= 16):
                continue
        except (ValueError, TypeError, KeyError):
            continue
        lines = r.get('description') or []
        if not isinstance(lines, list) or not all(isinstance(s, str) for s in lines):
            continue
        end = None
        end_lines = [s.partition(':')[2].strip() for s in lines if s.startswith('Ende:')]
        if end_lines:
            try:
                end = datetime.strptime(end_lines[0], '%d.%m.%Y %H:%M').replace(tzinfo=ZoneInfo('Europe/Berlin')).astimezone(timezone.utc)
            except ValueError:
                continue
        if end and end <= now:
            continue
        display = r.get('display_type')
        if display in ('ROADWORKS', 'SHORT_TERM_ROADWORKS'):
            kind = 'roadworks'
        elif display == 'CLOSURE' and str(r.get('isBlocked')).lower() == 'true':
            kind = 'closure'
        elif display == 'CLOSURE_ENTRY_EXIT':
            kind = 'lane_restriction'
        elif display == 'WARNING':
            kind = 'incident'
        else:
            continue
        items.append({'id': 'DE:autobahn:' + str(r['identifier']), 'country':'DE', 'source':'autobahn', 'type':kind, 'severity':None, 'geometry':{'type':'Point','coordinates':[lon,lat]}, 'road_ref':road, 'road_name':None, 'direction':None, 'source_direction':r.get('subtitle'), 'start':start.isoformat(), 'end':end.isoformat() if end else None, 'title':r.get('title') or '', 'description':'\n'.join(lines), 'language':'de', 'attribution':ATTRIBUTION, 'license':None, 'license_url':None, 'redistribution_allowed':False})
    return items

def validate_road(road):
    road = road.strip().upper().replace(' ', '')
    if not re.fullmatch(r'A[1-9][0-9]{0,2}', road):
        raise ValueError('Expected a German motorway number, e.g. A7')
    return road

def fetch_road(road, now):
    road = validate_road(road)
    result = {}
    for service in ('warning','closure','roadworks'):
        payload = get_json(f'{BASE}/{road}/services/{service}')
        for item in normalise(payload, road, service, now):
            result[item['id']] = item
        time.sleep(1)
    return sorted(result.values(), key=lambda i:i['id'])

def fetch(now):
    raise ValueError('Germany is on-demand only; use server.py --enable-private-de')
