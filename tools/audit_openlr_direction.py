#!/usr/bin/env python3
"""Private, read-only OpenLR reference diagnostics, not road matching."""
import argparse
import json
import math
import sqlite3
from collections import Counter
from pathlib import Path
import openlr
from audit_openlr import distance

def bucket(m):
    return '0-10m' if m<=10 else '10-50m' if m<=50 else '50-200m' if m<=200 else 'over-200m'

def bearing(a,b):
    x,y,u,v=map(math.radians,(*a,*b))
    return math.degrees(math.atan2(math.sin(u-x)*math.cos(v),
        math.cos(y)*math.sin(v)-math.sin(y)*math.cos(v)*math.cos(u-x)))%360

def angular(a,b):
    return abs((a-b+180)%360-180)

def enum_label(v):
    return getattr(v,'name',str(v))

def audit(path):
    counts=Counter()
    frc=Counter()
    fow=Counter()
    offsets=Counter()
    endpoints=Counter()
    bearings=Counter()
    errors=Counter()
    db=sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)
    try:
        nodes={}
        for version,ident,lon,lat in db.execute("""SELECT version,id,lon,lat FROM refs
            WHERE table_id='NTIS_Network_Nodes' AND lon IS NOT NULL AND lat IS NOT NULL"""):
            key=(version,ident)
            point=(lon,lat)
            if key in nodes and nodes[key]!=point:
                nodes[key]=None
            else:
                nodes[key]=point
        for version,encoded,src,dst,start,orientation in db.execute("""SELECT version,openlr,from_node,to_node,start_node,in_link_direction
            FROM refs WHERE table_id='NTIS_Network_Links'"""):
            counts['links']+=1
            try:
                loc=openlr.binary_decode(encoded)
                if not isinstance(loc,openlr.LineLocationReference):
                    counts['wrong_type']+=1
                    continue
                points=loc.points
                if len(points)<2:
                    counts['invalid_point_count']+=1
                    continue
                coords=[(p.lon,p.lat) for p in points]
                if any(not math.isfinite(x) or not math.isfinite(y) or abs(x)>180 or abs(y)>90 for x,y in coords):
                    counts['invalid_coordinate']+=1
                    continue
                counts['decoded']+=1
                for p in points:
                    frc[enum_label(p.frc)]+=1
                    fow[enum_label(p.fow)]+=1
                if any(not 0<=p.bear<=31 for p in points):
                    counts['invalid_bearing_bin']+=1
                if any(p.dnp<=0 for p in points[:-1]):
                    counts['nonpositive_dnp']+=1
                for p,a,b in zip(points,coords,coords[1:]):
                    # DNP is quantized; chord length is only a lower bound.
                    if distance(a,b)>p.dnp+60:
                        counts['chord_exceeds_dnp_plus_60m']+=1
                pos,neg=loc.poffs,loc.noffs
                if not (0<=pos<=1 and 0<=neg<=1):
                    offsets['invalid_fraction']+=1
                else:
                    offsets['both_zero' if not pos and not neg else 'nonzero']+=1
                    if len(points)==2 and pos+neg>=1:
                        offsets['overlapping_single_interval']+=1
                # Reference bearings are quantized bins, not degree values.
                # The last bearing points backwards. Chord agreement is
                # diagnostic only: curved roads can differ substantially.
                if distance(coords[0],coords[1])>10:
                    d=angular((points[0].bear+0.5)*11.25,bearing(coords[0],coords[1]))
                    bearings['first_within_45deg' if d<=45 else 'first_over_45deg']+=1
                if distance(coords[-1],coords[-2])>10:
                    d=angular((points[-1].bear+0.5)*11.25,bearing(coords[-1],coords[-2]))
                    bearings['last_within_45deg' if d<=45 else 'last_over_45deg']+=1
                a,b=nodes.get((version,src)),nodes.get((version,dst))
                if a is None or b is None:
                    counts['missing_or_ambiguous_endpoint']+=1
                    continue
                if start==src and str(orientation).lower()=='true':
                    counts['source_direction_agrees']+=1
                else:
                    counts['source_direction_other']+=1
                forward=max(distance(coords[0],a),distance(coords[-1],b))
                reverse=max(distance(coords[0],b),distance(coords[-1],a))
                endpoints['forward_'+bucket(forward)]+=1
                endpoints['reverse_'+bucket(reverse)]+=1
                if abs(forward-reverse)<=10:
                    counts['endpoint_orientation_ambiguous']+=1
                elif forward<reverse:
                    counts['endpoint_forward_closer']+=1
                else:
                    counts['endpoint_reverse_closer']+=1
                if not pos and not neg:
                    endpoints['zero_offset_forward_'+bucket(forward)]+=1
            except Exception as exc:
                errors[type(exc).__name__]+=1
    finally:
        db.close()
    return dict(private=True,map_matched=False,navigation_eligible=False,
        counts=dict(counts),frc=dict(frc),fow=dict(fow),offsets=dict(offsets),
        endpoint_distances=dict(endpoints),bearing_diagnostics=dict(bearings),errors=dict(errors))

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('database',type=Path)
    print(json.dumps(audit(p.parse_args().database),indent=2,sort_keys=True))
