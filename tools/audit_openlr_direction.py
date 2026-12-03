#!/usr/bin/env python3
"""Private, read-only OpenLR reference diagnostics, not road matching."""
import argparse
import base64
import importlib.metadata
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
    distance_examples=[]
    offset_examples=[]
    separated=Counter()
    bearing_units=Counter()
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
        for version,ident,encoded,src,dst,start,orientation in db.execute("""SELECT version,id,openlr,from_node,to_node,start_node,in_link_direction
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
                # Compare decoded attributes directly with the raw 5-bit field.
                # The library version's public documentation is ambiguous.
                raw=base64.b64decode(encoded,validate=True)
                bins=[raw[8+7*i]&31 for i in range(len(points))]
                angles=[]
                for p,k in zip(points,bins):
                    if abs(p.bear-(k+0.5)*11.25)<=1:
                        bearing_units['degrees_bin_centre']+=1
                    elif abs(p.bear-k*11.25)<=1:
                        bearing_units['degrees_bin_start']+=1
                    elif p.bear==k:
                        bearing_units['raw_bin']+=1
                    else:
                        bearing_units['other']+=1
                    angles.append((k+0.5)*11.25)
                if any(not math.isfinite(p.bear) or not 0<=p.bear<360 for p in points):
                    counts['invalid_decoded_bearing']+=1
                if any(p.dnp<=0 for p in points[:-1]):
                    counts['nonpositive_dnp']+=1
                for i,(p,a,b) in enumerate(zip(points,coords,coords[1:])):
                    # DNP is quantized; chord length is only a lower bound.
                    if distance(a,b)>p.dnp+60:
                        counts['chord_exceeds_dnp_plus_60m']+=1
                        if len(distance_examples)<30:
                            distance_examples.append({'link_id':ident,'interval':i,'chord_m':round(distance(a,b),2),'decoded_dnp_m':p.dnp,'raw_dnp_byte':raw[9+7*i],'excess_m':round(distance(a,b)-p.dnp,2)})
                pos,neg=loc.poffs,loc.noffs
                if not (0<=pos<=1 and 0<=neg<=1):
                    offsets['invalid_fraction']+=1
                else:
                    offsets['both_zero' if not pos and not neg else 'nonzero']+=1
                    if len(points)==2 and pos+neg>=1:
                        offsets['overlapping_single_interval']+=1
                        # Allow one full 1/256 bin of uncertainty per offset.
                        lower=max(0,pos-1/256)+max(0,neg-1/256)
                        offsets['overlap_beyond_quantisation' if lower>=1 else 'overlap_possible_quantisation']+=1
                        if len(offset_examples)<12:
                            offset_examples.append({'link_id':ident,'positive':pos,'negative':neg,'sum':pos+neg,'dnp_m':points[0].dnp})
                # Compute angles independently from the physical-format bins.
                # The last bearing points backwards. Chord agreement is
                # diagnostic only: curved roads can differ substantially.
                if distance(coords[0],coords[1])>10:
                    d=angular(angles[0],bearing(coords[0],coords[1]))
                    bearings['first_within_45deg' if d<=45 else 'first_over_45deg']+=1
                if distance(coords[-1],coords[-2])>10:
                    d=angular(angles[-1],bearing(coords[-1],coords[-2]))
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
                group='zero_offset' if not pos and not neg else 'nonzero_offset'
                separated[group+'_forward_'+bucket(forward)]+=1
                separated[group+'_reverse_'+bucket(reverse)]+=1
                if not pos and not neg:
                    endpoints['zero_offset_forward_'+bucket(forward)]+=1
            except Exception as exc:
                errors[type(exc).__name__]+=1
    finally:
        db.close()
    return dict(private=True,map_matched=False,navigation_eligible=False,
        counts=dict(counts),frc=dict(frc),fow=dict(fow),offsets=dict(offsets),
        endpoint_distances=dict(endpoints),bearing_diagnostics=dict(bearings),errors=dict(errors),
        decoder_version=importlib.metadata.version('openlr'),bearing_units=dict(bearing_units),
        endpoint_by_offset=dict(separated),distance_examples=distance_examples,offset_examples=offset_examples)

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('database',type=Path)
    print(json.dumps(audit(p.parse_args().database),indent=2,sort_keys=True))
