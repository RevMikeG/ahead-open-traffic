#!/usr/bin/env python3
"""Offline Yorkshire pilot: construct directed OSM graph and inspect LRP candidates.
Not a complete OpenLR path decoder. Never modifies NTIS production state.
"""
import argparse
from itertools import pairwise
import collections
import json
import math
import sqlite3
from pathlib import Path
import osmium
import openlr
from audit_openlr import distance
from audit_openlr_direction import bearing, angular

ROADS={'motorway':0,'trunk':1,'primary':2,'secondary':3,'tertiary':4,
       'unclassified':5,'residential':6,'living_street':7}
STEP=0.002
# Pilot bounding box around Leeds, Bradford, Skipton and adjacent corridors.
BOUNDS=(-2.3,53.55,-1.15,54.15)
def inside(p):
    return BOUNDS[0]<=p[0]<=BOUNDS[2] and BOUNDS[1]<=p[1]<=BOUNDS[3]
def cell(p):
    return tuple(math.floor(v/STEP) for v in p)
class Graph(osmium.SimpleHandler):
    def __init__(self):
        super().__init__()
        self.edges={}
        self.cells=collections.defaultdict(set)
        self.out=collections.defaultdict(set)
    def way(self,w):
        tags=w.tags
        highway=tags.get('highway','')
        base=highway.removesuffix('_link')
        if base not in ROADS or tags.get('area')=='yes':
            return
        if tags.get('access') in ('no','private') or tags.get('motor_vehicle') in ('no','private') or tags.get('motorcar') in ('no','private'):
            return
        if tags.get('oneway:conditional') or tags.get('access:conditional') or tags.get('motor_vehicle:conditional') or tags.get('motorcar:conditional'):
            return
        one=tags.get('oneway','')
        if one not in ('','yes','1','true','no','0','false','-1'):
            return
        forward=one!='-1'
        backward=one in ('','no','0','false') and not (one=='' and (base=='motorway' or tags.get('junction') in ('roundabout','circular')))
        backward=backward or one=='-1'
        for i,(a,b) in enumerate(pairwise(w.nodes)):
            if not a.location.valid() or not b.location.valid():
                continue
            p=(a.lon,a.lat); q=(b.lon,b.lat)
            if not (inside(p) or inside(q)) or p==q:
                continue
            if forward: self.add((w.id,i,1),a.ref,b.ref,p,q,ROADS[base],tags.get('ref',''))
            if backward: self.add((w.id,i,-1),b.ref,a.ref,q,p,ROADS[base],tags.get('ref',''))
    def add(self,key,a,b,p,q,frc,ref):
        if key in self.edges: return
        self.edges[key]=(a,b,p,q,frc,ref)
        self.out[a].add(key)
        x,y=cell(p); u,v=cell(q)
        # Index bounding cells, with bounded protection against corrupt geometry.
        if (abs(x-u)+1)*(abs(y-v)+1)>10000: return
        for i in range(min(x,u),max(x,u)+1):
            for j in range(min(y,v),max(y,v)+1):
                self.cells[i,j].add(key)
    def candidates(self,p,angle,frc):
        x,y=cell(p)
        keys=set()
        for i in range(x-1,x+2):
            for j in range(y-1,y+2): keys.update(self.cells.get((i,j),()))
        result=[]
        for key in keys:
            a,b,u,v,cls,ref=self.edges[key]
            scale=math.cos(math.radians(p[1]))
            dx=(v[0]-u[0])*scale; dy=v[1]-u[1]
            if dx==dy==0: continue
            t=max(0,min(1,(((p[0]-u[0])*scale)*dx+(p[1]-u[1])*dy)/(dx*dx+dy*dy)))
            near=(u[0]+t*(v[0]-u[0]),u[1]+t*(v[1]-u[1]))
            d=distance(p,near)
            if d>50: continue
            delta=angular(angle,bearing(u,v))
            if delta>45 or abs(frc-cls)>1: continue
            score=d+delta/2+abs(frc-cls)*15
            result.append((score,key,d,delta))
        return sorted(result)[:20]

def audit(dbpath,files,limit):
    graph=Graph()
    for file in files: graph.apply_file(str(file),locations=True,idx='flex_mem')
    counts=collections.Counter()
    db=sqlite3.connect(dbpath.resolve().as_uri()+'?mode=ro',uri=True)
    try:
        for encoded, in db.execute("""SELECT openlr FROM refs
                WHERE table_id='NTIS_Network_Links' AND openlr IS NOT NULL ORDER BY id,occurrence"""):
            try:
                loc=openlr.binary_decode(encoded)
                pts=loc.points
                if not all(inside((p.lon,p.lat)) for p in pts): continue
                if counts['pilot_links']>=limit: break
                counts['pilot_links']+=1
                sets=[]
                for i,p in enumerate(pts):
                    # Last LRP bearing looks backwards; candidates are oriented
                    # in forward travel direction, hence rotate 180 degrees.
                    angle=(p.bear+(180 if i==len(pts)-1 else 0))%360
                    candidates=graph.candidates((p.lon,p.lat),angle,int(p.frc.value))
                    sets.append(candidates)
                    counts['reference_points']+=1
                    if not candidates: counts['no_candidate']+=1
                    elif len(candidates)>1 and candidates[1][0]-candidates[0][0]<10:
                        counts['close_candidate_scores']+=1
                    else: counts['distinct_best_candidate']+=1
                if all(sets): counts['all_lrps_have_candidates']+=1
            except Exception as exc:
                counts['error_'+type(exc).__name__]+=1
    finally: db.close()
    return {'private':True,'map_matched':False,'navigation_eligible':False,
            'stage':'candidate screening only','bounds':BOUNDS,'graph_edges':len(graph.edges),
            'graph_start_nodes':len(graph.out),'counts':dict(counts),
            'attribution':'© OpenStreetMap contributors (ODbL); NTIS private diagnostics'}

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('database',type=Path)
    p.add_argument('osm',nargs='+',type=Path)
    p.add_argument('--limit',type=int,default=1000)
    a=p.parse_args()
    if not 1<=a.limit<=100000: p.error('Invalid pilot limit')
    print(json.dumps(audit(a.database,a.osm,a.limit),indent=2,sort_keys=True))
