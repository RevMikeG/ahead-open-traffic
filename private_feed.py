"""Opt-in, authenticated owner-only NTIS diagnostic API.

Never exposes raw files, credentials, inbox, or navigation-authoritative data.
Confirm subscriber terms before enabling remote UK access.
"""
import hmac
import json
import math
import re
import sqlite3
import ntis_queue
from datetime import datetime, timezone

MAX_BYTES=64*1024*1024
MAX_AGE=180
ATTRIBUTION="Powered by National Highways’ Transport Data Feeds"
ROUTES={
    '/v1/countries/GB.json':('GB.private.json','incidents'),
    '/v1/countries/GB.signals.json':('GB.signals.private.json','signals'),
    '/v1/countries/GB.fused.json':('GB.fused.private.json','links'),
}
HEALTH='/v1/countries/health.json'
ROAD=re.compile(r'[AM][0-9]{1,5}(?:\(M\))?')

def authorised(headers, credentials):
    if not credentials:
        return False
    expected_id,expected_secret=credentials
    ids=headers.get_all('CF-Access-Client-Id',[])
    secrets=headers.get_all('CF-Access-Client-Secret',[])
    if len(ids)!=1 or len(secrets)!=1:
        return False
    a=hmac.compare_digest(ids[0].encode(),expected_id.encode())
    b=hmac.compare_digest(secrets[0].encode(),expected_secret.encode())
    return a and b

def epoch(v):
    if isinstance(v,str):
        d=datetime.fromisoformat(v)
        if d.tzinfo is None: raise ValueError('Missing timezone')
        v=d.timestamp()
    if type(v) not in (int,float) or not math.isfinite(v):
        raise ValueError('Invalid timestamp')
    return v

def read_doc(path,now):
    with path.open('rb') as f:
        raw=f.read(MAX_BYTES+1)
    if len(raw)>MAX_BYTES: raise ValueError('Snapshot too large')
    d=json.loads(raw)
    generated,expiry=epoch(d['generated_at']),epoch(d['expires_at'])
    if not generated<=now<expiry or expiry<=generated:
        raise ValueError('Snapshot expired')
    if d.get('private') is not True: raise ValueError('Expected private snapshot')
    return d

def health(directory,now):
    db=sqlite3.connect((directory/'live.sqlite3').resolve().as_uri()+'?mode=ro',uri=True,timeout=2)
    try:
        feeds={}
        for name,kind,max_age in [('events','SituationPublication',900),('signals','VmsPublication',180)]:
            if name=='signals':
                latest=db.execute('SELECT MAX(p.received) FROM processed_payloads p JOIN vms_processed v ON p.digest=v.digest WHERE p.kind=? AND v.error IS NULL',(kind,)).fetchone()[0]
            else:
                latest=db.execute('SELECT MAX(received) FROM processed_payloads WHERE kind=?',(kind,)).fetchone()[0]
            feeds[name]={'last_receipt':latest,'fresh':latest is not None and 0<=now-latest<=max_age,
                         'max_age_seconds':max_age}
        latest=db.execute('SELECT MAX(measured) FROM fused_measurements WHERE profile=0 AND reading IS NOT NULL').fetchone()[0]
        feeds['fused']={'latest_measurement':latest,'fresh':latest is not None and 0<=now-latest<=MAX_AGE,
                        'max_age_seconds':MAX_AGE}
        ntis_queue.gate_health(directory,feeds,now)
        return feeds
    finally:
        db.close()

DIRECTIONS={'northBound','southBound','eastBound','westBound','clockwise','anticlockwise'}
REF_STATUS={'unresolved','link_resolved','source_direction_confirmed'}

def lane_count(value):
    if type(value) in (int,float) and math.isfinite(value) and 0<=value<=100 and int(value)==value:
        return int(value)
    return None

def clean_coordinates(value):
    if not isinstance(value,list) or len(value)!=2:
        return None
    if any(type(v) not in (int,float) or not math.isfinite(v) for v in value):
        return None
    if not -180<=value[0]<=180 or not -90<=value[1]<=90:
        return None
    return value

def incident_metadata(item):
    refs=item.get('network_references',[])
    if not isinstance(refs,list): refs=[]
    clean=[]
    for ref in refs:
        if not isinstance(ref,dict): continue
        status=ref.get('status')
        if status not in REF_STATUS: continue
        entry={'status':status}
        for key in ('model_version','link_id'):
            value=ref.get(key)
            if isinstance(value,str) and 0<len(value)<=128:
                entry[key]=value
        if status!='unresolved':
            road=ref.get('road')
            if isinstance(road,str) and ROAD.fullmatch(road.upper()):
                entry['road']=road.upper()
            direction=ref.get('direction')
            if direction in DIRECTIONS:
                entry['source_direction']=direction
            for key in ('from_node','to_node'):
                node=ref.get(key)
                coords=clean_coordinates(node.get('coordinates')) if isinstance(node,dict) else None
                if coords is not None: entry[key]={'coordinates':coords}
            a,b=ref.get('start_chainage'),ref.get('end_chainage')
            if all(type(v) in (int,float) and math.isfinite(v) for v in (a,b)) and 0<=a<=b:
                entry['start_chainage']=a
                entry['end_chainage']=b
        entry['source_direction_confirmed']=bool(status=='source_direction_confirmed' and entry.get('source_direction') and entry.get('road'))
        clean.append(entry)
    result={'network_references':clean,
            'reference_counts':{'total':len(clean),'source_direction_confirmed':sum(r['source_direction_confirmed'] for r in clean),
                                'unresolved':sum(r['status']=='unresolved' for r in clean)}}
    # Private incident freshness diagnostics.
    for key in ('source_updated_at','source_published_at'):
        value=item.get(key)
        if isinstance(value,str):
            try:
                timestamp=epoch(value)
                if timestamp>0:
                    result[key]=datetime.fromtimestamp(
                        timestamp,timezone.utc
                    ).isoformat()
            except (ValueError,TypeError,OverflowError,OSError):
                pass

    version=item.get('record_version')
    if type(version) is int and version>=0:
        result['record_version']=version

    status=item.get('validity_status')
    if status in ('active','definedByValidityTimeSpec','suspended'):
        result['validity_status']=status

    for key in ('lanes_restricted','lanes_operational'):
        value=lane_count(item.get(key))
        if value is not None: result[key]=value
    return result

def load(directory,path,road,now):
    feeds=health(directory,now)
    if path==HEALTH:
        return {'schema_version':1,'private':True,'generated_at':now,'expires_at':now+30,
                'feeds':feeds,'navigation_eligible':False}
    filename,key=ROUTES[path]
    feed={'incidents':'events','signals':'signals','links':'fused'}[key]
    if not feeds[feed]['fresh']: raise ValueError('Feed stale')
    d=read_doc(directory/filename,now)
    if (directory/'ntis-queue.enabled').exists() and feed in ('events','signals'):
        receipt=epoch(d.get('queue_source_receipt'))
        if not 0<=now-receipt<=feeds[feed]['max_age_seconds']:
            raise ValueError('Snapshot source receipt stale')
    items=d[key]
    if not isinstance(items,list): raise ValueError('Invalid items')
    result=[]
    for item in items:
        if key=='incidents':
            if item.get('country')!='GB' or item.get('redistribution_allowed') is not False: continue
            if item.get('end') and epoch(item['end'])<=now: continue
            clean={k:item[k] for k in ('id','country','source','type','severity','geometry','start','end','attribution') if k in item}
            clean.update(incident_metadata(item))
            clean['directionVerified']=False
        elif key=='signals':
            if item.get('redistribution_allowed') is not False or not epoch(item['publication'])<=now<epoch(item['expires_at']): continue
            if road and item.get('road')!=road: continue
            clean={k:item[k] for k in ('unit_id','index','road','coordinates','source_direction','publication','expires_at','last_observed') if k in item}
            clean['directionVerified']=False
        else:
            ref=item.get('reference',{})
            if ref.get('road')!=road or ref.get('status')!='source_direction_confirmed': continue
            clean={'reference':{k:ref[k] for k in ('model_version','link_id','road','direction','status') if k in ref}}
            for label in ('vehicles_per_hour','speed_kph','travel_time_seconds','profile_vehicles_per_hour','profile_speed_kph','profile_travel_time_seconds'):
                m=item.get(label)
                if isinstance(m,dict) and 0<=now-epoch(m['measured'])<=MAX_AGE:
                    clean[label]=m
            if not any(k in clean for k in ('vehicles_per_hour','speed_kph','travel_time_seconds')): continue
        clean.update(navigation_eligible=False,redistribution_allowed=False)
        result.append(clean)
    return {'schema_version':1,'country':'GB','private':True,'redistribution_allowed':False,
            'navigation_eligible':False,'generated_at':d['generated_at'],'expires_at':d['expires_at'],
            'attribution':ATTRIBUTION,key:result}
