"""Fintraffic Digitraffic v2 adapter; transformed data CC BY 4.0."""
from datetime import datetime, timezone
import json
import gzip
from urllib.request import Request, urlopen
import math

BASE = 'https://tie.digitraffic.fi/api/traffic-message/v2/'
ATTRIBUTION = 'Source: Fintraffic / digitraffic.fi, CC BY 4.0; normalised by Ahead'

def timestamp(s):
    if not s:
        return None
    d = datetime.fromisoformat(s.replace('Z', '+00:00'))
    if d.tzinfo is None:
        raise ValueError('Missing timezone')
    return d.astimezone(timezone.utc)

def valid_point(p):
    return (isinstance(p, list) and len(p) >= 2 and all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in p[:2]) and -180 <= p[0] <= 180 and -90 <= p[1] <= 90)

def geometry(g):
    if not isinstance(g, dict):
        return None
    t, c = g.get('type'), g.get('coordinates')
    if t == 'Point' and valid_point(c):
        return {'type': t, 'coordinates': c[:2]}
    if t == 'LineString' and isinstance(c, list) and len(c) >= 2 and all(valid_point(p) for p in c):
        return {'type': t, 'coordinates': [p[:2] for p in c]}
    if t == 'MultiLineString' and isinstance(c, list) and c and all(isinstance(line, list) and len(line) >= 2 and all(valid_point(p) for p in line) for line in c):
        return {'type': t, 'coordinates': [[p[:2] for p in line] for line in c]}
    return None

def normalise(payload, kind, now):
    if payload.get('type') != 'FeatureCollection' or not isinstance(payload.get('features'), list):
        raise ValueError('Invalid FeatureCollection')
    out = []
    for f in payload['features']:
        p = f.get('properties') or {}
        g = geometry(f.get('geometry'))
        if not g or not p.get('situationId'):
            continue
        anns = p.get('announcements') or []
        if not anns:
            continue
        a = next((a for a in anns if a.get('language') == 'en'), anns[0])
        times = a.get('timeAndDuration') or {}
        try:
            start, end = timestamp(times.get('startTime')), timestamp(times.get('endTime'))
        except (ValueError, TypeError):
            continue
        if not start or start > now or (end and end <= now):
            continue
        address = (a.get('locationDetails') or {}).get('roadAddressLocation') or {}
        primary = address.get('primaryPoint') or {}
        road = (primary.get('roadAddress') or {}).get('road')
        out.append({'id': 'FI:digitraffic:' + str(p['situationId']), 'country': 'FI', 'source': 'digitraffic', 'type': kind, 'severity': None, 'geometry': g, 'road_ref': str(road) if road is not None else None, 'road_name': primary.get('roadName'), 'direction': None, 'start': start.isoformat(), 'end': end.isoformat() if end else None, 'title': a.get('title') or '', 'description': a.get('comment') or '', 'language': a.get('language'), 'attribution': ATTRIBUTION, 'license': 'CC-BY-4.0', 'license_url': 'https://creativecommons.org/licenses/by/4.0/'})
    return out

def read_payload(response):
    limit = 32 * 1024 * 1024
    encoding = response.headers.get('Content-Encoding', '').strip().lower()
    if encoding == 'gzip':
        with gzip.GzipFile(fileobj=response) as stream:
            raw = stream.read(limit + 1)
    elif encoding in ('', 'identity'):
        raw = response.read(limit + 1)
    else:
        raise ValueError('Unsupported content encoding: ' + encoding)
    if len(raw) > limit:
        raise ValueError('Provider response too large')
    return raw

def fetch(now):
    result = {}
    for endpoint, kind in [('traffic-announcements','incident'), ('roadworks','roadworks')]:
        req = Request(BASE + endpoint, headers={'Digitraffic-User': 'AheadOpenTraffic/0.1', 'User-Agent': 'AheadOpenTraffic/0.1', 'Accept': 'application/json, application/geo+json', 'Accept-Encoding': 'gzip'})
        with urlopen(req, timeout=45) as response:
            raw = read_payload(response)
        for item in normalise(json.loads(raw), kind, now):
            result[item['id']] = item
    return sorted(result.values(), key=lambda i: i['id'])
