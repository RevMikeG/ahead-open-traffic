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
        self.no_turns=collections.defaultdict(set)
        self.only_turns=collections.defaultdict(set)
        self.unsupported_ways=set()
        self.restrictions_seen=set()
        self.restriction_counts=collections.Counter()
    def relation(self,r):
        tags=r.tags
        if tags.get('type')!='restriction' or r.id in self.restrictions_seen:
            return
        self.restrictions_seen.add(r.id)
        members=[(m.type,m.ref,m.role) for m in r.members]
        ways={ref for typ,ref,role in members if typ=='w'}
        f=[ref for typ,ref,role in members if typ=='w' and role=='from']
        t=[ref for typ,ref,role in members if typ=='w' and role=='to']
        v=[ref for typ,ref,role in members if typ=='n' and role=='via']
        kind=tags.get('restriction:motorcar') or tags.get('restriction:motor_vehicle') or tags.get('restriction','')
        exceptions={x.strip() for x in tags.get('except','').split(';')}
        if exceptions & {'motorcar','motor_vehicle','vehicle'}:
            self.restriction_counts['excepted']+=1
            return
        if (len(f)!=1 or len(t)!=1 or len(v)!=1 or len(members)!=3
            or any('conditional' in tag.k for tag in tags)
            or not kind.startswith(('no_','only_'))
            or f==t):
            self.unsupported_ways.update(ways)
            self.restriction_counts['unsupported']+=1
            return
        table=self.no_turns if kind.startswith('no_') else self.only_turns
        table[(v[0],f[0])].add(t[0])
        self.restriction_counts['node_based']+=1

    def turn_allowed(self,previous,next_edge):
        node=self.edges[previous][1]
        key=(node,previous[0])
        if next_edge[0] in self.no_turns.get(key,()):
            return False
        only=self.only_turns.get(key)
        return not only or next_edge[0] in only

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
        fow = ('ROUNDABOUT' if tags.get('junction') in ('roundabout','circular') else
               'SLIPROAD' if highway.endswith('_link') else
               'MOTORWAY' if base=='motorway' else
               'MULTIPLE_CARRIAGEWAY' if forward != backward else 'SINGLE_CARRIAGEWAY')
        for i,(a,b) in enumerate(pairwise(w.nodes)):
            if not a.location.valid() or not b.location.valid():
                continue
            p=(a.lon,a.lat); q=(b.lon,b.lat)
            if not (inside(p) or inside(q)) or p==q:
                continue
            if forward: self.add((w.id,i,1),a.ref,b.ref,p,q,ROADS[base],tags.get('ref',''),fow)
            if backward: self.add((w.id,i,-1),b.ref,a.ref,q,p,ROADS[base],tags.get('ref',''),fow)
    def add(self,key,a,b,p,q,frc,ref,fow='OTHER'):
        if key in self.edges: return
        self.edges[key]=(a,b,p,q,frc,ref,fow)
        self.out[a].add(key)
        x,y=cell(p); u,v=cell(q)
        # Index bounding cells, with bounded protection against corrupt geometry.
        if (abs(x-u)+1)*(abs(y-v)+1)>10000: return
        for i in range(min(x,u),max(x,u)+1):
            for j in range(min(y,v),max(y,v)+1):
                self.cells[i,j].add(key)
    def extended_bearing(self,key,near,last,target=20):
        # Follow the same OSM way, backwards for the final LRP. Do not
        # arbitrarily choose a continuation at an intersection.
        way,i,direction=key
        edge=self.edges[key]
        tip=edge[2] if last else edge[3]
        node=edge[0] if last else edge[1]
        covered=distance(near,tip)
        origin=near
        previous=near
        for _ in range(64):
            if covered>=target:
                length=distance(previous,tip)
                if length>0:
                    fraction=max(0,min(1,(target-(covered-length))/length))
                    tip=tuple(a+fraction*(b-a) for a,b in zip(previous,tip))
                return bearing(tip,origin) if last else bearing(origin,tip)
            step=-direction if last else direction
            i+=step
            nxt=self.edges.get((way,i,direction))
            if nxt is None or (nxt[1] if last else nxt[0])!=node:
                break
            previous=tip
            tip=nxt[2] if last else nxt[3]
            node=nxt[0] if last else nxt[1]
            covered+=distance(previous,tip)
        return None

    def nearby(self,p,angle,frc,fow,last,radius=150):
        x,y=cell(p)
        scale=max(0.01,math.cos(math.radians(p[1])))
        nx=math.ceil(radius/(111000*STEP*scale))+1
        ny=math.ceil(radius/(111000*STEP))+1
        keys=set()
        for i in range(x-nx,x+nx+1):
            for j in range(y-ny,y+ny+1): keys.update(self.cells.get((i,j),()))
        result=[]
        for key in keys:
            a,b,u,v,cls,ref,form=self.edges[key]
            dx=(v[0]-u[0])*scale; dy=v[1]-u[1]
            if dx==dy==0: continue
            t=max(0,min(1,(((p[0]-u[0])*scale)*dx+(p[1]-u[1])*dy)/(dx*dx+dy*dy)))
            near=(u[0]+t*(v[0]-u[0]),u[1]+t*(v[1]-u[1]))
            d=distance(p,near)
            if d>radius: continue
            delta=angular(angle,bearing(u,v))
            extended=self.extended_bearing(key,near,last)
            ext_delta=angular(angle,extended) if extended is not None else None
            result.append((d,delta,abs(frc-cls),form==fow,ext_delta,key))
        return result

# One-factor comparisons plus a deliberately permissive diagnostic ceiling.
# Extended bearing falls back to segment bearing only when unavailable.
PROFILES={
    'baseline':(50,45,1,False,False),
    'radius_25':(25,45,1,False,False),
    'radius_100':(100,45,1,False,False),
    'radius_150':(150,45,1,False,False),
    'bearing_30':(50,30,1,False,False),
    'bearing_60':(50,60,1,False,False),
    'bearing_90':(50,90,1,False,False),
    'class_2':(50,45,2,False,False),
    'class_any':(50,45,7,False,False),
    'form_exact':(50,45,1,True,False),
    'extended_20m':(50,45,1,False,True),
    'combined_diagnostic':(150,90,7,False,True),
}
def select(rows,profile):
    radius,angle,cls,form,extended=profile
    selected=[]
    for d,b,c,f,e,key in rows:
        delta=e if extended and e is not None else b
        if d<=radius and delta<=angle and c<=cls and (f or not form):
            selected.append((d+delta/2+c*15,key))
    return sorted(selected)[:20]


def audit(dbpath,files,limit):
    graph=Graph()
    for file in files: graph.apply_file(str(file),locations=True,idx='flex_mem')
    counts=collections.Counter()
    comparisons={name:collections.Counter() for name in PROFILES}
    rejects=collections.Counter()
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
                sets={name:[] for name in PROFILES}
                for i,p in enumerate(pts):
                    last=i==len(pts)-1
                    angle=(p.bear+(180 if last else 0))%360
                    fow=getattr(p.fow,'name',str(p.fow))
                    rows=graph.nearby((p.lon,p.lat),angle,int(p.frc.value),fow,last)
                    counts['reference_points']+=1
                    if not rows:
                        rejects['no_indexed_road_within_150m']+=1
                    if any(r[4] is not None for r in rows):
                        counts['lrps_with_extended_bearing']+=1
                    close=[r for r in rows if r[0]<=50]
                    angled=[r for r in close if r[1]<=45]
                    classified=[r for r in angled if r[2]<=1]
                    if not close: rejects['distance_first']+=1
                    elif not angled: rejects['bearing_after_distance']+=1
                    elif not classified: rejects['class_after_distance_bearing']+=1
                    else: rejects['baseline_pass']+=1
                    if close and not any(r[2]<=1 for r in close):
                        rejects['no_class_compatible_road_within_50m']+=1
                    if classified and not any(r[3] for r in classified):
                        rejects['baseline_pass_but_no_exact_form']+=1
                    for name,profile in PROFILES.items():
                        candidates=select(rows,profile)
                        sets[name].append(bool(candidates))
                        stats=comparisons[name]
                        if not candidates: stats['no_candidate']+=1
                        elif len(candidates)>1 and candidates[1][0]-candidates[0][0]<10:
                            stats['close_candidate_scores']+=1
                        else: stats['distinct_best_candidate']+=1
                for name,found in sets.items():
                    if all(found): comparisons[name]['all_lrps_have_candidates']+=1
            except Exception as exc:
                counts['error_'+type(exc).__name__]+=1
    finally: db.close()
    return {'private':True,'map_matched':False,'navigation_eligible':False,
            'stage':'comparative candidate screening only','bounds':BOUNDS,'graph_edges':len(graph.edges),
            'graph_start_nodes':len(graph.out),'counts':dict(counts),
            'profiles':{name:dict(stats) for name,stats in comparisons.items()},
            'rejections':dict(rejects),
            'coverage_note':'No indexed road nearby is a coverage proxy, not proof of missing county coverage.',
            'attribution':'© OpenStreetMap contributors (ODbL); NTIS private diagnostics'}

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('database',type=Path)
    p.add_argument('osm',nargs='+',type=Path)
    p.add_argument('--limit',type=int,default=1000)
    a=p.parse_args()
    if not 1<=a.limit<=100000: p.error('Invalid pilot limit')
    print(json.dumps(audit(a.database,a.osm,a.limit),indent=2,sort_keys=True))
