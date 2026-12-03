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

def candidates(graph,p,last,diagnostics=None):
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
    if diagnostics is not None:
        diagnostics['eligible_candidates']+=len(out)
        diagnostics['truncated_lrps']+=int(len(out)>MAX_CANDIDATES)
        diagnostics['no_nearby_road_lrps']+=int(not rows)
        diagnostics['bearing_filtered_lrps']+=int(bool(rows) and not out)
    return sorted(out)[:MAX_CANDIDATES]

def length(graph,key):
    edge=graph.edges[key]
    return distance(edge[2],edge[3])

def reverse_key(key):
    return key[0],key[1],-key[2]

def paths_from(graph,source,targets,cap,visits=MAX_VISITS,blocked=frozenset()):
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
            if k==reverse_key(prev) or (prev,k) in blocked or not graph.turn_allowed(prev,k): continue
            total=d+f*length(graph,k)
            if total<=cap and (j not in results or total<results[j][0]):
                results[j]=(total,reconstruct(prev)+(k,))
        if len(results)==len(targets) and d>=max(v[0] for v in results.values()):
            break
        for k in graph.out.get(node,()):
            if k==reverse_key(prev) or (prev,k) in blocked or not graph.turn_allowed(prev,k): continue
            nd=d+length(graph,k)
            if nd>cap or nd>=best.get(k,float('inf')): continue
            best[k]=nd
            parent[k]=prev
            heapq.heappush(queue,(nd,k))
    return results,False,settled

def interpolate(a,b,t):
    return tuple(x+t*(y-x) for x,y in zip(a,b))

def geometry(graph,path,start,end):
    if not path or not 0<=start<=1 or not 0<=end<=1:
        raise ValueError('Invalid projected path')
    if len(path)==1 and end<start:
        raise ValueError('Reversed projection')
    result=[]
    for i,key in enumerate(path):
        edge=graph.edges[key]
        if i and graph.edges[path[i-1]][1]!=edge[0]:
            raise ValueError('Disconnected path')
        a,b=edge[2:4]
        p=interpolate(a,b,start if i==0 else 0)
        q=interpolate(a,b,end if i==len(path)-1 else 1)
        if not result: result.append(p)
        elif distance(result[-1],p)>0.1: raise ValueError('Discontinuous geometry')
        if q!=result[-1]: result.append(q)
    return result

def trim(points,positive,negative):
    if not all(math.isfinite(x) and 0<=x<=1 for x in (positive,negative)):
        raise ValueError('Invalid offset')
    if positive+negative>=1:
        raise ValueError('Offsets leave no positive length')
    lengths=[distance(a,b) for a,b in zip(points,points[1:])]
    total=sum(lengths)
    if total<=0: raise ValueError('Zero path length')
    lo,hi=positive*total,(1-negative)*total
    result=[]
    walked=0
    for a,b,m in zip(points,points[1:],lengths):
        if m>0 and walked+m>lo and walked<hi:
            p=interpolate(a,b,max(0,(lo-walked)/m))
            q=interpolate(a,b,min(1,(hi-walked)/m))
            if not result or distance(result[-1],p)>0.001: result.append(p)
            if distance(result[-1],q)>0.001: result.append(q)
        walked+=m
    if len(result)<2: raise ValueError('Degenerate trimmed geometry')
    return result,total,hi-lo

def trimmed_edges(graph,path,start,end,positive,negative):
    spans=[]
    total=0.0
    for i,key in enumerate(path):
        a=start if i==0 else 0.0
        b=end if i==len(path)-1 else 1.0
        m=length(graph,key)
        span=(b-a)*m
        if span>0:
            spans.append((key,a,b,m,total,span))
            total+=span
    lo,hi=positive*total,(1-negative)*total
    out=[]
    for key,a,b,m,walked,span in spans:
        left=max(lo,walked)
        right=min(hi,walked+span)
        if right>left:
            out.append((key,a+(left-walked)/m,a+(right-walked)/m,m))
    return tuple(out)

def equivalent(a,b):
    """Conservative equivalence: identical ordered directed edges and
    at least 90% length overlap in both candidates, endpoints within 5m.
    Never merge distinct carriageway edge IDs or reversed directions.
    """
    x,y=a['_edges'],b['_edges']
    if not x or tuple(v[0] for v in x)!=tuple(v[0] for v in y):
        return False
    overlap=sum(max(0,min(u[2],v[2])-max(u[1],v[1]))*u[3] for u,v in zip(x,y))
    lengths=[sum((v[2]-v[1])*v[3] for v in z) for z in (x,y)]
    if overlap<0.9*max(lengths): return False
    return max(distance(a['_geometry'][0],b['_geometry'][0]),
               distance(a['_geometry'][-1],b['_geometry'][-1]))<=5

def endpoint_score(graph,choice,positive,negative,nodes):
    score,d,path,start,end=choice
    points=geometry(graph,path,start,end)
    clipped,total,remaining=trim(points,positive,negative)
    a,b=nodes
    errors=(distance(clipped[0],a),distance(clipped[-1],b))
    reverse=(distance(clipped[0],b),distance(clipped[-1],a))
    allowance=min(50,15+total/512)
    return score+2*sum(errors),dict(
        positive_offset=positive,negative_offset=negative,
        trimmed_distance_m=round(remaining,2),
        start_error_m=round(errors[0],2),end_error_m=round(errors[1],2),
        reverse_error_m=round(sum(reverse),2),
        endpoint_allowance_m=round(allowance,2),
        endpoints_within_allowance=max(errors)<=allowance,
        direction_ambiguous=abs(sum(errors)-sum(reverse))<=10,
        reverse_closer=sum(reverse)+10<sum(errors),
        _geometry=clipped,_edges=trimmed_edges(graph,path,start,end,positive,negative))

def match(graph,pts,offsets=None,nodes=None,source_confirmed=False,diagnostics=None):
    if len(pts)!=2: return 'multi_lrp_deferred',None,0
    local=collections.Counter()
    starts=candidates(graph,pts[0],False,local)
    ends=candidates(graph,pts[1],True,local)
    if diagnostics is not None: diagnostics.update(local)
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
    # Limited alternative search for the best preliminary endpoint pair.
    if choices:
        seed=min(choices)
        path=seed[2]
        source=next(x for x in starts if x[1]==path[0] and x[2]==seed[3])
        target=next(x for x in ends if x[1]==path[-1] and x[2]==seed[4])
        transitions=list(zip(path,path[1:]))
        indices=sorted(set([0,len(transitions)//2,len(transitions)-1])) if transitions else []
        for i in indices:
            found,bounded,n=paths_from(graph,source,[target],cap,blocked=frozenset([transitions[i]]))
            visits+=n
            exhausted|=bounded
            if diagnostics is not None: diagnostics['alternative_searches']+=1
            for d,alternative in found.values():
                if d>0 and abs(d-expected)<=tolerance:
                    item=(source[0]+target[0]+abs(d-expected)*0.5,d,alternative,source[2],target[2])
                    if item not in choices:
                        choices.append(item)
                        if diagnostics is not None: diagnostics['additional_paths']+=1
    if not choices: return ('search_bounded' if exhausted else 'no_distance_compatible_path'),None,visits
    choices.sort()
    baseline_best=choices[0]
    if offsets is not None:
        positive,negative=offsets
        if positive+negative>=1:
            return 'offset_quantisation_deferred',None,visits
        if nodes is None:
            return 'missing_ntis_endpoints',None,visits
        ranked=[]
        for choice in choices:
            try:
                rank,details=endpoint_score(graph,choice,positive,negative,nodes)
                ranked.append((rank,choice,details))
            except ValueError:
                continue
        if not ranked:
            return 'invalid_trimmed_geometry',None,visits
        ranked.sort(key=lambda x:(x[0],x[1]))
        viable=[r for r in ranked if r[2]['endpoints_within_allowance'] and not r[2]['reverse_closer']]
        pool=viable or ranked
        best=pool[0][1]
        endpoint_details=pool[0][2]
        endpoint_details['rescored_winner_changed']=best!=baseline_best
        endpoint_details['endpoint_compatible_candidates']=len(viable)
        rivals=[]
        equivalent_count=1
        for rank,choice,details in pool[1:]:
            if equivalent(endpoint_details,details):
                equivalent_count+=1
            else:
                rivals.append(rank)
        gap=rivals[0]-pool[0][0] if rivals else None
        status=('endpoint_mismatch' if not viable else
                'bounded_trimmed_candidate' if exhausted else
                'ambiguous_trimmed_candidate' if endpoint_details['direction_ambiguous'] or (gap is not None and gap<25) else
                'distinct_trimmed_candidate')
        # DNP bins have a width of about 58.6m. This is a diagnostic
        # approximation around the decoded centre, not a validity rule.
        dnp_error=abs(best[1]-expected)
        within_bin=dnp_error<=30
        endpoint_details['dnp_within_approx_bin']=within_bin
        endpoint_details['equivalent_trimmed_candidates']=equivalent_count
        endpoint_details['non_equivalent_candidates']=len(rivals)
        endpoint_details['source_direction_confirmed']=source_confirmed
        endpoint_details['candidate_search_truncated']=bool(local['truncated_lrps'])
        endpoint_details['unsupported_restriction_way']=any(k[0] in graph.unsupported_ways for k in best[2])
        endpoint_details['confidence_tier']=(
            'rejected' if not viable else
            'uncertain' if status!='distinct_trimmed_candidate' or not source_confirmed or endpoint_details['candidate_search_truncated'] or endpoint_details['unsupported_restriction_way'] else
            'strong_diagnostic' if within_bin and max(endpoint_details['start_error_m'],endpoint_details['end_error_m'])<=5 else
            'probable_diagnostic')
        endpoint_details.pop('_geometry')
        endpoint_details.pop('_edges')
        return status,dict(endpoint_details,distance_m=round(best[1],1),
            encoded_m=expected,absolute_error_m=round(abs(best[1]-expected),1),
            score_gap=round(gap,1) if gap is not None else None,edge_count=len(best[2])),visits
    best=baseline_best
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

def audit(dbpath,files,limit,trim_offsets=False):
    clock=time.monotonic()
    graph=Graph()
    for f in files: graph.apply_file(str(f),locations=True,idx='flex_mem')
    graph_seconds=round(time.monotonic()-clock,2)
    clock=time.monotonic()
    counts=collections.Counter()
    examples=[]
    diagnostics=collections.Counter()
    direction_patterns=collections.Counter()
    visits=0
    db=sqlite3.connect(dbpath.resolve().as_uri()+'?mode=ro',uri=True)
    try:
        nodes={}
        if trim_offsets:
            for version,ident,lon,lat in db.execute("SELECT version,id,lon,lat FROM refs WHERE table_id='NTIS_Network_Nodes' AND lon IS NOT NULL AND lat IS NOT NULL"):
                key=(version,ident.lower())
                point=(lon,lat)
                nodes[key]=point if key not in nodes or nodes[key]==point else None
        for encoded,version,src,dst,start_node,in_link_direction,direction in db.execute("""SELECT openlr,version,from_node,to_node,start_node,in_link_direction,direction FROM refs WHERE table_id='NTIS_Network_Links'
             AND openlr IS NOT NULL ORDER BY id,occurrence"""):
            if counts['pilot_links']>=limit: break
            try:
                loc=openlr.binary_decode(encoded)
                pts=loc.points
                if not all(inside((p.lon,p.lat)) for p in pts): continue
                counts['pilot_links']+=1
                a,b=nodes.get((version,(src or '').lower())),nodes.get((version,(dst or '').lower()))
                start_position=('from' if src and start_node and src.lower()==start_node.lower() else 'to' if dst and start_node and dst.lower()==start_node.lower() else 'other_or_missing')
                flag=str(in_link_direction).lower()
                flag=flag if flag in ('true','false') else 'other_or_missing'
                direction_patterns[start_position+'_'+flag]+=1
                confirmed=bool(start_position=='from' and flag=='true' and direction)
                status,result,n=match(graph,pts,(loc.poffs,loc.noffs) if trim_offsets else None,(a,b) if a is not None and b is not None else None,confirmed,diagnostics)
                counts[status]+=1
                visits+=n
                if result:
                    counts['distance_compatible_paths']+=1
                    if trim_offsets:
                        if result.get('endpoints_within_allowance') and not result.get('reverse_closer'): counts['endpoint_compatible_paths']+=1
                        if result.get('rescored_winner_changed'): counts['rescored_winner_changed']+=1
                        counts['tier_'+result['confidence_tier']]+=1
                        if result['unsupported_restriction_way']: counts['unsupported_restriction_candidate']+=1
                        if result['candidate_search_truncated']: counts['truncated_candidate_result']+=1
                        if result['equivalent_trimmed_candidates']>1: counts['links_with_equivalent_candidates']+=1
                        if result['dnp_within_approx_bin']: counts['within_dnp_approx_bin']+=1
                        if not result['source_direction_confirmed']: counts['source_direction_unconfirmed']+=1
                        if result['direction_ambiguous']: counts['direction_ambiguous']+=1
                        if result['reverse_closer']: counts['reverse_closer']+=1
                    if len(examples)<10: examples.append(dict(status=status,**result))
            except Exception as exc:
                counts['error_'+type(exc).__name__]+=1
    finally: db.close()
    return dict(private=True,map_matched=False,navigation_eligible=False,
        stage='two-LRP trimmed endpoint diagnostics' if trim_offsets else 'two-LRP untrimmed path candidates only',counts=dict(counts),examples=examples,
        graph_edges=len(graph.edges),graph_seconds=graph_seconds,search_seconds=round(time.monotonic()-clock,2),
        restriction_counts=dict(graph.restriction_counts),candidate_diagnostics=dict(diagnostics),
        direction_patterns=dict(direction_patterns),unsupported_restriction_ways=len(graph.unsupported_ways),
        settled_states=visits,max_states_per_start=MAX_VISITS,max_candidates_per_lrp=MAX_CANDIDATES,
        attribution='© OpenStreetMap contributors (ODbL); NTIS private diagnostics')

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('database',type=Path)
    p.add_argument('osm',nargs='+',type=Path)
    p.add_argument('--limit',type=int,default=100)
    p.add_argument('--trim-offsets',action='store_true')
    a=p.parse_args()
    if not 1<=a.limit<=1000: p.error('Pilot limit must be 1–1000')
    print(json.dumps(audit(a.database,a.osm,a.limit,a.trim_offsets),indent=2,sort_keys=True))
