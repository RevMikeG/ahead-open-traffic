#!/usr/bin/env python3
"""Read-only physical OpenLR audit. No map matching or network requests."""
import argparse
import base64
import json
import math
import sqlite3
from collections import Counter
from pathlib import Path
import openlr

def decode(encoded):
    if not isinstance(encoded, (str, bytes)) or len(encoded)>16384:
        raise ValueError('Invalid reference')
    raw=base64.b64decode(encoded,validate=True)
    if not raw or raw[0] not in (0x0b,0x23):
        raise ValueError('Unsupported reference type')
    loc=openlr.binary_decode(raw,is_base64=False)
    points=openlr.get_lonlat_list(loc)
    if len(points)<(2 if raw[0]==0x0b else 1):
        raise ValueError('Missing reference points')
    if any(not math.isfinite(x) or not math.isfinite(y) or abs(x)>180 or abs(y)>90 for x,y in points):
        raise ValueError('Invalid coordinates')
    return ('line' if raw[0]==0x0b else 'point'),points

def distance(a,b):
    lon1,lat1,lon2,lat2=map(math.radians,(*a,*b))
    h=math.sin((lat2-lat1)/2)**2+math.cos(lat1)*math.cos(lat2)*math.sin((lon2-lon1)/2)**2
    return 12742000*math.asin(min(1,math.sqrt(h)))

def audit(path):
    counts=Counter()
    errors=Counter()
    db=sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)
    try:
        for table,encoded,lon,lat in db.execute("""SELECT table_id,openlr,lon,lat FROM refs
             WHERE table_id IN ('NTIS_Network_Links','NTIS_Network_Nodes')"""):
            counts['rows']+=1
            if not encoded:
                counts['missing']+=1
                continue
            try:
                kind,points=decode(encoded)
                expected='line' if table=='NTIS_Network_Links' else 'point'
                if kind!=expected:
                    counts['unexpected_type']+=1
                    continue
                counts[kind+'_decoded']+=1
                if kind=='line':
                    counts['line_reference_points']+=len(points)
                    if len(points)>2: counts['multi_point_lines']+=1
                elif lon is not None and lat is not None:
                    d=distance(points[0],(lon,lat))
                    counts['node_compared']+=1
                    counts['node_within_10m' if d<=10 else 'node_over_10m']+=1
            except Exception as exc:
                counts['decode_errors']+=1
                errors[type(exc).__name__]+=1
    finally:
        db.close()
    return {'private':True,'navigation_eligible':False,'map_matched':False,
            'counts':dict(counts),'errors':dict(errors)}

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('database',type=Path)
    args=p.parse_args()
    print(json.dumps(audit(args.database),indent=2,sort_keys=True))
