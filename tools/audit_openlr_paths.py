#!/usr/bin/env python3
"""Private bounded two-LRP path reconstruction pilot; no navigation eligibility."""
import argparse
import collections
import heapq
import json
import math
import sqlite3
import time
from pathlib import Path
import openlr
from audit_openlr_osm import Graph, inside
from audit_openlr import distance

MAX_VISITS=12000
MAX_CANDIDATES=8
MAX_PATH_M=20000

def projection(p,u,v):
    scale=math.cos(math.radians(p[1]))
    dx=(v[0]-u[0])*scale
    dy=v[1]-u[1]
    den=dx*dx+dy*dy
    return max(0,min(1,((p[0]-u[0])*scale*dx+(p[1]-u[1])*dy)/den)) if den else 0

def candidates(graph,p,last):
    coord=(p.lon,p.lat)
    angle=(p.bear+(180 if last else 0))%360
    rows=graph.nearby(coord,angle,int(p.frc.value),p.fow.name,last)
    out=[]
    for d,b,c,f,e,key in rows:
        delta=min(b,e+10) if e is not None else b
        if delta>90: continue
        edge=graph.edges[key]
        fraction=projection(coord,edge[2],edge[3])
        score=d+delta*0.5+c*15+(0 if f else 10)
        out.append((score,key,fraction))
    return sorted(out)[:MAX_CANDIDATES]

def length(graph,key):
    edge=graph.edges[key]
    return distance(edge[2],edge[3])

def reverse_key(key):
    return key[0],key[1],-key[2]

def paths_from(graph,source,targets,cap,visits=MAX_VISITS):
    """Shortest directed paths to projected target locations.
    State includes incoming edge to exclude immediate U-turns.
    No OSM turn restriction relations are applied yet.
    """
    _,key,t=source
    start=graph.edges[key]
    first=(1-t)*length(graph,key)
    results={}
    goals=collections.defaultdict(list)
    for j,(_,k,f) in enumerate(targets):
        if k==key and f>=t:
            d=(f-t)*length(graph,key)
            if d<=cap: results[j]=(d,(key,))
        goals[graph.edges[k][0]].append((j,k,f))
    if first>cap: return results,False,0
    queue=[(first,key)]
    best={key:first}
    parent={key:None}
    settled=0
    def reconstruct(k):
        path=[]
        while k is not None:
            path.append(k)
            k=parent[k]
        return tuple(reversed(path))
    while queue:
        d,prev=heapq.heappop(queue)
        if d!=best.get(prev): continue
        if settled>=visits: return results,True,settled
        settled+=1
        node=graph.edges[prev][1]
        for j,k,f in goals.get(node,()):
            if k==reverse_key(prev): continue
            total=d+f*length(graph,k)
            if total<=cap and (j not in results or total<results[j][0]):
                results[j]=(total,reconstruct(prev)+(k,))
        if len(results)==len(targets) and d>=max(v[0] for v in results.values()):
            break
        for k in graph.out.get(node,()):
            if k==reverse_key(prev): continue
            nd=d+length(graph,k)
            if nd>cap or nd>=best.get(k,float('inf')): continue
            best[k]=nd
            parent[k]=prev
            heapq.heappush(queue,(nd,k))
    return results,False,settled

def match(graph,pts):
    if len(pts)!=2: return 'multi_lrp_deferred',None,0
    starts=candidates(graph,pts[0],False)
    ends=candidates(graph,pts[1],True)
    if not starts or not ends: return 'missing_candidate',None,0
    expected=pts[0].dnp
    if not math.isfinite(expected) or expected<=0: return 'invalid_dnp',None,0
    tolerance=max(60,expected*0.2)
    cap=min(MAX_PATH_M,expected+tolerance)
    if expected-tolerance>cap: return 'distance_outside_pilot',None,0
    choices=[]
    exhausted=False
    visits=0
    for start in starts:
        found,bounded,n=paths_from(graph,start,ends,cap)
        exhausted|=bounded
        visits+=n
        for j,(d,path) in found.items():
            if abs(d-expected)>tolerance: continue
            if d<=0: continue
            score=start[0]+ends[j][0]+abs(d-expected)*0.5
            choices.append((score,d,path,start[2],ends[j][2]))
    if not choices: return ('search_bounded' if exhausted else 'no_distance_compatible_path'),None,visits
    choices.sort()
    best=choices[0]
    # Collapse variants of the same ordered way sequence for this rough
    # diagnostic only; different projections may still be ambiguous.
    def signature(choice):
        out=[]
        for way,_,direction in choice[2]:
            item=(way,direction)
            if not out or item!=out[-1]: out.append(item)
        return tuple(out)
    rivals=[c for c in choices[1:] if signature(c)!=signature(best)]
    gap=rivals[0][0]-best[0] if rivals else None
    status='bounded_candidate' if exhausted else 'ambiguous_candidate' if gap is not None and gap<25 else 'distinct_candidate'
    return status,{'distance_m':round(best[1],1),'encoded_m':expected,
        'absolute_error_m':round(abs(best[1]-expected),1),
        'score_gap':round(gap,1) if gap is not None else None,
        'edge_count':len(best[2])},visits

def audit(dbpath,files,limit):
    clock=time.monotonic()
    graph=Graph()
    for f in files: graph.apply_file(str(f),locations=True,idx='flex_mem')
    graph_seconds=round(time.monotonic()-clock,2)
    clock=time.monotonic()
    counts=collections.Counter()
    examples=[]
    visits=0
    db=sqlite3.connect(dbpath.resolve().as_uri()+'?mode=ro',uri=True)
    try:
        for encoded, in db.execute("""SELECT openlr FROM refs WHERE table_id='NTIS_Network_Links'
             AND openlr IS NOT NULL ORDER BY id,occurrence"""):
            if counts['pilot_links']>=limit: break
            try:
                pts=openlr.binary_decode(encoded).points
                if not all(inside((p.lon,p.lat)) for p in pts): continue
                counts['pilot_links']+=1
                status,result,n=match(graph,pts)
                counts[status]+=1
                visits+=n
                if result:
                    counts['distance_compatible_paths']+=1
                    if len(examples)<10: examples.append(dict(status=status,**result))
            except Exception as exc:
                counts['error_'+type(exc).__name__]+=1
    finally: db.close()
    return dict(private=True,map_matched=False,navigation_eligible=False,
        stage='two-LRP untrimmed path candidates only',counts=dict(counts),examples=examples,
        graph_edges=len(graph.edges),graph_seconds=graph_seconds,search_seconds=round(time.monotonic()-clock,2),
        settled_states=visits,max_states_per_start=MAX_VISITS,max_candidates_per_lrp=MAX_CANDIDATES,
        attribution='© OpenStreetMap contributors (ODbL); NTIS private diagnostics')

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('database',type=Path)
    p.add_argument('osm',nargs='+',type=Path)
    p.add_argument('--limit',type=int,default=100)
    a=p.parse_args()
    if not 1<=a.limit<=1000: p.error('Pilot limit must be 1–1000')
    print(json.dumps(audit(a.database,a.osm,a.limit),indent=2,sort_keys=True))
