#!/usr/bin/env python3
"""Private incident proximity audit against an already calculated route.
No routing, OSM graph, direction assertion or navigation eligibility.
"""
import argparse
import json
import math
import sys
import time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from private_feed import load

R=6371008.8

def point(value):
    if not isinstance(value,(list,tuple)) or len(value)!=2:
        raise ValueError('Expected lon/lat pair')
    lon,lat=value
    if any(type(v) not in (int,float) or not math.isfinite(v) for v in value) or not -180<=lon<=180 or not -90<=lat<=90:
        raise ValueError('Invalid coordinate')
    return lon,lat

def route_coordinates(doc):
    if doc.get('type')=='Feature':
        doc=doc['geometry']
    if doc.get('type')!='LineString':
        raise ValueError('Expected GeoJSON LineString or LineString Feature')
    coords=doc['coordinates']
    if not 2<=len(coords)<=30000:
        raise ValueError('Expected 2–30000 route coordinates')
    return [point(p) for p in coords]

def distance(a,b):
    lon,lat=map(math.radians,a)
    x,y=map(math.radians,b)
    v=math.sin((y-lat)/2)**2+math.cos(lat)*math.cos(y)*math.sin((x-lon)/2)**2
    return 2*R*math.asin(math.sqrt(min(1,max(0,v))))

def nearest(p,route,radius):
    """Local projection for UK road geometry; preserve multiple passages."""
    scale=math.cos(math.radians(p[1]))
    hits=[]
    along=0.
    for a,b in zip(route,route[1:]):
        length=distance(a,b)
        dx=(b[0]-a[0])*scale
        dy=b[1]-a[1]
        norm=dx*dx+dy*dy
        if norm:
            t=max(0,min(1,((p[0]-a[0])*scale*dx+(p[1]-a[1])*dy)/norm))
            q=(a[0]+t*(b[0]-a[0]),a[1]+t*(b[1]-a[1]))
            d=distance(p,q)
            if d<=radius: hits.append((d,along+t*length))
        along+=length
    if not hits: return None
    d,s=min(hits)
    multiple=any(abs(v-s)>max(100,2*radius) for _,v in hits)
    return dict(distance_to_route_m=round(d,1),distance_from_route_start_m=round(s,1),
                multiple_route_passages=multiple)

def audit(doc,route,radius=100):
    if not 10<=radius<=250: raise ValueError('Radius must be 10–250m')
    items=doc['incidents']
    if len(items)*len(route)>20000000: raise ValueError('Audit exceeds work budget')
    results=[]
    invalid=0
    for item in items:
        g=item.get('geometry',{})
        if g.get('type')!='Point': continue
        try: p=point(g['coordinates'])
        except (KeyError,ValueError): invalid+=1; continue
        hit=nearest(p,route,radius)
        if hit is None: continue
        results.append(dict(id=item['id'],type=item.get('type'),severity=item.get('severity'),
            **hit,relevance='proximity_only',direction_verified=False,
            navigation_eligible=False))
    results.sort(key=lambda x:x['distance_from_route_start_m'])
    return dict(private=True,redistribution_allowed=False,navigation_eligible=False,
        attribution=doc.get('attribution'),incident_count=len(items),invalid_points=invalid,
        nearby_count=len(results),radius_m=radius,results=results)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('data',type=Path,help='NTIS live data directory')
    p.add_argument('route',type=Path,help='Existing route as GeoJSON LineString')
    p.add_argument('--radius',type=float,default=100)
    a=p.parse_args()
    if a.route.stat().st_size>8*1024*1024: p.error('Route file too large')
    route=route_coordinates(json.loads(a.route.read_text()))
    doc=load(a.data,'/v1/countries/GB.json',None,time.time())
    print(json.dumps(audit(doc,route,a.radius),indent=2,allow_nan=False))
if __name__=='__main__': main()
