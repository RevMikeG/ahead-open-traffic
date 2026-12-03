"""Conservative DATEX II v2/v3 coordinate-based situation parser.
Location references without explicit coordinates are not resolved here.
"""
import logging
import math
import xml.etree.ElementTree as ET
from .finland import timestamp

def local(tag):
    return tag.rsplit('}', 1)[-1]

def nodes(root, name):
    return (e for e in root.iter() if local(e.tag) == name)

def first(root, name):
    return next(nodes(root, name), None)

def value(root, name):
    e = first(root, name)
    return e.text.strip() if e is not None and e.text else None

def typ(e):
    return e.get('{http://www.w3.org/2001/XMLSchema-instance}type', '').split(':')[-1]

def point(e):
    try:
        lat, lon = float(value(e, 'latitude')), float(value(e, 'longitude'))
    except (ValueError, TypeError):
        return None
    if math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180:
        return [lon, lat]
    return None

def geometry(record):
    # Do not join unrelated coordinates into a fictitious road segment.
    # Only explicit point locations are accepted in this first adapter.
    for e in record.iter():
        if local(e.tag) in ('pointByCoordinates', 'pointLocation', 'locationReference', 'groupOfLocations'):
            if typ(e) not in ('Point', 'PointLocation') and local(e.tag) not in ('pointByCoordinates', 'pointLocation'):
                continue
            points = [p for n in nodes(e, 'pointCoordinates') if (p := point(n))]
            if len(points) == 1:
                return {'type': 'Point', 'coordinates': points[0]}
    return None

def road_ref(r):
    direct = value(r, 'roadNumber')
    if direct:
        return direct
    for n in nodes(r, 'name'):
        if value(n, 'tpegOtherPointDescriptorType') == 'linkName':
            return value(n, 'value')
    return None

def public_description(r):
    for n in nodes(r, 'generalPublicComment'):
        if value(n, 'commentType') == 'description':
            return value(n, 'value') or ''
    return ''

def classify(r):
    t = typ(r)
    if t == 'Accident': return 'accident'
    if t in ('MaintenanceWorks', 'ConstructionWorks', 'Roadworks'): return 'roadworks'
    if t == 'VehicleObstruction': return 'incident'
    if t in ('GeneralObstruction', 'EnvironmentalObstruction', 'AnimalPresenceObstruction', 'PoorEnvironmentConditions', 'WeatherRelatedRoadConditions', 'NonWeatherRelatedRoadConditions'): return 'hazard'
    if t == 'AbnormalTraffic': return 'congestion'
    if t in ('RoadOrCarriagewayOrLaneManagement', 'RoadOrCarriagewayOrLaneManagementType'):
        v = value(r, 'roadOrCarriagewayOrLaneManagementType')
        if v in ('roadClosed', 'carriagewayClosed'): return 'closure'
        if v in ('laneClosures', 'laneClosed'): return 'lane_restriction'
    return None

def xml_root(raw):
    if b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper():
        raise ValueError('XML declarations not supported')
    return ET.fromstring(raw)

def parse(raw, now, country, source, attribution, license_id, license_url):
    root = xml_root(raw)
    publication = any(local(e.tag) in ('SituationPublication', 'situationPublication') or typ(e) == 'SituationPublication' for e in root.iter())
    if not publication:
        raise ValueError('Not a DATEX II SituationPublication')
    out = {}
    stats = {'records': 0, 'unsupported_type': 0, 'inactive': 0, 'unlocated': 0, 'invalid': 0}
    for s in nodes(root, 'situation'):
        for r in nodes(s, 'situationRecord'):
            stats['records'] += 1
            kind = classify(r)
            if not kind:
                stats['unsupported_type'] += 1
                continue
            # Recurring periods require separate schedule evaluation.
            status = value(r, 'validityStatus')
            if status not in ('active', 'definedByValidityTimeSpec') or first(r, 'validPeriod') is not None or first(r, 'exceptionPeriod') is not None:
                stats['inactive'] += 1
                continue
            try:
                start = timestamp(value(r, 'overallStartTime'))
                end = timestamp(value(r, 'overallEndTime'))
            except (ValueError, TypeError):
                stats['invalid'] += 1
                continue
            if not start or start > now or (end and end <= now):
                stats['inactive'] += 1
                continue
            g = geometry(r)
            if not g:
                stats['unlocated'] += 1
                continue
            if not s.get('id') or not r.get('id'):
                stats['invalid'] += 1
                continue
            ident = f"{country}:{source}:{s.get('id')}:{r.get('id')}"
            out[ident] = {'id': ident, 'country': country, 'source': source, 'type': kind, 'severity': value(r,'severity') or value(s,'overallSeverity'), 'geometry': g, 'road_ref': road_ref(r), 'road_name': None, 'direction': None, 'source_direction': value(r, 'tpegDirection'), 'start': start.isoformat(), 'end': end.isoformat() if end else None, 'title': '', 'description': public_description(r), 'language': 'fr' if country == 'FR' else None, 'attribution': attribution, 'license': license_id, 'license_url': license_url}
    logging.info('%s DATEX II diagnostics: %s; accepted=%d', country, stats, len(out))
    if stats['records'] and not out and stats['unlocated']:
        raise ValueError('No supported geographical incidents; location decoder needed')
    return sorted(out.values(), key=lambda i: i['id'])
