#!/usr/bin/env python3
"""Offline route relevance classifier. Provider route sections only.
A candidate is not a verified navigation warning.
"""
import argparse
import collections
import json
import math
import sys
import time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from private_feed import load, ROAD, DIRECTIONS, epoch
from audit_ntis_route import point, distance, nearest

OPPOSITE={'northBound':'southBound','southBound':'northBound',
          'eastBound':'westBound','westBound':'eastBound',
          'clockwise':'anticlockwise','anticlockwise':'clockwise'}

def road_number(value):
    return value.upper() if isinstance(value,str) and ROAD.fullmatch(value.upper()) else None

def sections(doc):
    if doc.get('provider') not in ('tomtom','here'):
        raise ValueError('Expected existing TomTom or HERE route')
    out=[]
    along=0.
    count=0
    previous=None
    for section in doc['sections']:
        coords=[point(p) for p in section['coordinates']]
        count+=len(coords)
        if len(coords)<2 or count>30000 or len(out)>=3000:
            raise ValueError('Invalid route section size')
        if previous is not None and distance(previous,coords[0])>5:
            raise ValueError('Discontinuous route sections')
        previous=coords[-1]
        length=sum(distance(a,b) for a,b in zip(coords,coords[1:]))
        if length<=0: raise ValueError('Zero-length route section')
        direction=section.get('source_direction')
        out.append(dict(coordinates=coords,road=road_number(section.get('road')),
                        direction=direction if direction in DIRECTIONS else None,
                        start=along,end=along+length))
        along+=length
    if not out: raise ValueError('No route sections')
    return out

def classify(item,route,progress,radius=100,now=None):
    now=time.time() if now is None else now
    if item.get('end') and epoch(item['end'])<=now: return 'expired',None
    if item.get('start') and epoch(item['start'])>now: return 'not_started',None
    geom=item.get('geometry',{})
    if geom.get('type')!='Point': return 'unsupported_geometry',None
    try: p=point(geom['coordinates'])
    except (ValueError,KeyError): return 'invalid_point',None
    hits=[]
    for sec in route:
        hit=nearest(p,sec['coordinates'],radius)
        if hit is not None:
            along=sec['start']+hit['distance_from_route_start_m']
            hits.append((hit['distance_to_route_m'],along,sec,hit['multiple_route_passages']))
    if not hits: return 'not_near_route',None
    hits.sort(key=lambda x:x[:2])
    d,along,sec,multiple=hits[0]
    detail=dict(distance_to_route_m=d,distance_along_route_m=round(along,1),
                distance_ahead_m=round(along-progress,1),route_road=sec['road'],
                route_direction=sec['direction'])
    # Never choose one of widely separated encounters based on proximity alone.
    if multiple or any(h[3] or abs(h[1]-along)>max(100,2*radius) for h in hits[1:]):
        return 'ambiguous_route_passage',detail
    if along<progress-50: return 'behind_vehicle',detail
    if along<=progress+50: return 'near_vehicle',detail
    # Adjacent road sections at a junction can be indistinguishable.
    if any(h[0]<=d+20 and (h[2]['road'],h[2]['direction'])!=(sec['road'],sec['direction']) for h in hits[1:]):
        return 'ambiguous_road_section',detail
    if not sec['road']: return 'route_road_unknown',detail
    refs=item.get('network_references',[])
    confirmed=[r for r in refs if r.get('source_direction_confirmed') is True and road_number(r.get('road')) and r.get('source_direction') in DIRECTIONS]
    matching=[r for r in confirmed if road_number(r['road'])==sec['road']]
    if not matching:
        # Unresolved references prevent proving that an incident is off-road.
        if confirmed and all(r.get('source_direction_confirmed') is True for r in refs):
            return 'different_road_candidate',detail
        return 'incident_road_unknown',detail
    if not sec['direction']: return 'route_direction_unknown',detail
    # Use only references with endpoints near the incident display point.
    # Endpoints are evidence of location, never a reconstructed road line.
    local=[]
    for ref in matching:
        try:
            a=point(ref['from_node']['coordinates'])
            b=point(ref['to_node']['coordinates'])
        except (KeyError,TypeError,ValueError):
            continue
        if min(distance(p,a),distance(p,b))<=radius:
            local.append(ref)
    if not local: return 'reference_location_uncertain',detail
    dirs={r['source_direction'] for r in local}
    detail['local_source_directions']=sorted(dirs)
    if dirs=={sec['direction']}:
        return 'same_road_direction_candidate',detail
    if dirs=={OPPOSITE[sec['direction']]}:
        return 'opposite_direction_candidate',detail
    return 'incident_direction_uncertain',detail

def audit(doc,route,progress,radius=100,now=None):
    now=time.time() if now is None else now
    if not 10<=radius<=250 or not math.isfinite(progress) or not 0<=progress<=route[-1]['end']:
        raise ValueError('Invalid radius or route progress')
    if not doc.get('private') is True or not epoch(doc['generated_at'])<=now<epoch(doc['expires_at']):
        raise ValueError('Stale or non-private feed')
    if len(doc['incidents'])*sum(len(s['coordinates']) for s in route)>20000000:
        raise ValueError('Audit exceeds work budget')
    counts=collections.Counter()
    results=[]
    for item in doc['incidents']:
        status,detail=classify(item,route,progress,radius,now)
        counts[status]+=1
        if detail is not None:
            results.append(dict(id=item['id'],type=item.get('type'),severity=item.get('severity'),
                relevance=status,**detail,navigation_eligible=False,direction_verified=False))
    results.sort(key=lambda x:x['distance_along_route_m'])
    return dict(private=True,redistribution_allowed=False,navigation_eligible=False,
        attribution=doc.get('attribution'),counts=dict(counts),results=results)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('data',type=Path)
    p.add_argument('route',type=Path,help='Normalised provider route sections JSON')
    p.add_argument('--progress-m',type=float,required=True)
    p.add_argument('--radius',type=float,default=100)
    a=p.parse_args()
    if a.route.stat().st_size>8*1024*1024: p.error('Route too large')
    route=sections(json.loads(a.route.read_text()))
    now=time.time()
    doc=load(a.data,'/v1/countries/GB.json',None,now)
    print(json.dumps(audit(doc,route,a.progress_m,a.radius,now),indent=2,allow_nan=False))
if __name__=='__main__': main()
