"""Private VMS last-observed state with conservative freshness and direction gates."""
import gzip
import sqlite3
import json
import math
import os
import time
from datetime import datetime, timezone
from xml.etree.ElementTree import ParseError
from providers.datex2 import xml_root, local, typ, value

SCHEMA = """
CREATE TABLE IF NOT EXISTS vms_processed(digest TEXT PRIMARY KEY, error TEXT);
CREATE TABLE IF NOT EXISTS signals(
 table_id TEXT NOT NULL, version TEXT NOT NULL, unit_id TEXT NOT NULL,
 signal_index TEXT NOT NULL, publication REAL NOT NULL, received INTEGER NOT NULL,
 data TEXT NOT NULL, PRIMARY KEY(table_id,version,unit_id,signal_index));
"""
MAX_AGE = 180

def stamp(s):
    d=datetime.fromisoformat(s.replace('Z','+00:00'))
    if d.tzinfo is None: raise ValueError('Missing timezone')
    return d.timestamp()

def children(e,n):
    return [x for x in e if local(x.tag)==n]

def first(e,n):
    return next(iter(children(e,n)),None)

def message_details(inner):
    messages=[]
    for outer in children(inner,'vmsMessage'):
        msg=first(outer,'vmsMessage')
        if msg is None: continue
        pages=[]
        for page in children(msg,'textPage'):
            lines=[]
            for element in page.iter():
                if local(element.tag)!='vmsTextLine' or element.get('lineIndex') is None:
                    continue
                text=' '.join((x.text or '').strip() for x in element.iter()
                              if len(x)==0 and local(x.tag)=='vmsTextLine').strip()
                if text: lines.append({'index':element.get('lineIndex'),'text':text[:256]})
            if lines: pages.append({'index':page.get('pageNumber'),'lines':lines[:32]})
        messages.append({'index':outer.get('messageIndex'),'pages':pages[:16],
                         'type':value(msg,'vmsMessageInformationType'),
                         'time_last_set':value(msg,'timeLastSet'),
                         'dual_signing':value(msg,'isDualSigning') in ('true','1')})
    return messages[:32]

def process(db,raw,received):
    root=xml_root(raw)
    for p in root.iter():
        if local(p.tag)!='payloadPublication' or typ(p)!='VmsPublication': continue
        published=stamp(value(p,'publicationTime') or '')
        if published>received+120: raise ValueError('Future publication')
        for unit in children(p,'vmsUnit'):
            table=first(unit,'vmsUnitTableReference')
            ref=first(unit,'vmsUnitReference')
            if table is None or ref is None: continue
            table_id=table.get('id','')
            version=table.get('version','')
            ident=ref.get('id','').lower()
            if table_id not in ('NTIS_Matrix_Units','NTIS_VMS_Units') or not version or not ident or ref.get('version')!=version: continue
            for outer in children(unit,'vms'):
                idx=outer.get('vmsIndex')
                inner=first(outer,'vms')
                if idx is None or inner is None: continue
                working=value(inner,'vmsWorking') in ('true','1')
                pictograms=[]
                messages=message_details(inner)
                for pic in inner.iter():
                    if local(pic.tag)!='vmsPictogram' or first(pic,'pictogramDescription') is None: continue
                    desc=value(pic,'pictogramDescription') or ''
                    speed=None
                    try:
                        kph=float(value(pic,'speedAttribute') or '')
                        mph=kph/1.609344
                        rounded=round(mph)
                        if math.isfinite(mph) and 5<=rounded<=70 and abs(mph-rounded)<0.1: speed=rounded
                    except (ValueError,OverflowError): pass
                    code=value(pic,'pictogramCode') or value(pic,'additionalPictogramDescription')
                    if speed is not None and code and code.isdecimal() and int(code)!=speed:
                        speed=None
                    pictograms.append({'description':desc,'code':code,
                        'speed_mph':speed,'advisory_mph':speed if desc=='advisorySpeed' else None})
                data={'working':working,'pictograms':pictograms,'messages':messages,
                      'state':'unavailable' if not working else ('reported' if pictograms else 'no_pictogram_reported')}
                db.execute("""INSERT INTO signals VALUES (?,?,?,?,?,?,?)
                   ON CONFLICT(table_id,version,unit_id,signal_index) DO UPDATE SET
                   publication=excluded.publication,received=excluded.received,data=excluded.data
                   WHERE excluded.publication>signals.publication OR
                   (excluded.publication=signals.publication AND excluded.data=signals.data)""",
                   (table_id,version,ident,idx,published,received,json.dumps(data)))

def catchup(db,inbox,batch=200):
    db.executescript(SCHEMA)
    db.execute('ATTACH DATABASE ? AS vms_raw',(inbox.resolve().as_uri()+'?mode=ro',))
    try:
        rows=db.execute("""SELECT i.digest,i.received FROM vms_raw.inbox i
           JOIN processed_payloads p ON p.digest=i.digest
           WHERE p.kind='VmsPublication' AND NOT EXISTS
           (SELECT 1 FROM vms_processed v WHERE v.digest=i.digest)
           ORDER BY i.received,i.digest LIMIT ?""",(batch,)).fetchall()
    finally:
        db.execute('DETACH DATABASE vms_raw')
    errors=0
    for digest,received in rows:
        # Fetch one compressed body, closing the read-only connection before
        # parsing/writing. Retention may have removed a queued digest.
        with __import__('contextlib').closing(sqlite3.connect(inbox.resolve().as_uri()+'?mode=ro',uri=True,timeout=15)) as source:
            row=source.execute('SELECT payload FROM inbox WHERE digest=?',(digest,)).fetchone()
        if row is None:
            continue
        packed=row[0]
        del row
        try:
            with db:
                process(db,gzip.decompress(packed),received)
                db.execute('INSERT INTO vms_processed VALUES (?,NULL)',(digest,))
        except (ValueError,TypeError,OverflowError,OSError,EOFError,ParseError) as exc:
            with db:
                db.execute('INSERT INTO vms_processed VALUES (?,?)',(digest,type(exc).__name__))
            errors+=1
        finally:
            del packed
    return len(rows),errors

def classify(data):
    """Interpret the last observed state, not an assertion of current legal limits."""
    result={'mandatory_mph':None,'advisory_mph':None,'lane_closed_reported':False,
            'lane_open_reported':False,'closed_lanes':[], 'lane_count':None,
            'state':'unavailable'}
    if not data.get('working'):
        return result
    pics=data.get('pictograms',[])
    if not pics:
        result['state']='reported' if any(m.get('pages') for m in data.get('messages',[])) else 'unknown'
        return result
    descriptions={p.get('description') for p in pics}
    if descriptions == {'blankVoid'}:
        result['state']='blank'
        return result
    result['state']='reported'
    # Mixed clearance and restriction indications cannot establish a single
    # current speed for this unit. Do not infer a lane from the sign index.
    for kind,key in [('maximumSpeedLimitedToTheFigureIndicated','mandatory_mph'),
                     ('advisorySpeed','advisory_mph')]:
        relevant=[p for p in pics if p.get('description')==kind]
        speeds={p.get('speed_mph') for p in relevant}
        if len(speeds)==1 and not ({'blankVoid','other'} & descriptions) and not (
            key=='advisory_mph' and 'endOfAdvisorySpeed' in descriptions):
            v=next(iter(speeds))
            if type(v) is int and 5<=v<=70 and v%5==0:
                result[key]=v
    result['lane_closed_reported']='laneClosed' in descriptions
    result['lane_open_reported']='laneOpen' in descriptions
    lanes={'lane1ClosedOf3':(3,[1]),'lane1ClosedOf4':(4,[1]),
           'lanes3And4ClosedOf4':(4,[3,4])}
    explicit=[lanes[d] for d in descriptions if d in lanes]
    if len(explicit)==1 and not ({'blankVoid','other','laneOpen'} & descriptions):
        result['lane_count'],result['closed_lanes']=explicit[0]
    if 'endOfAdvisorySpeed' in descriptions:
        result['advisory_end_reported']=True
    return result

def snapshot(db,path,resolver,now=None):
    now=time.time() if now is None else now
    items=[]
    latest=db.execute("SELECT MAX(p.received) FROM processed_payloads p JOIN vms_processed v ON p.digest=v.digest WHERE p.kind='VmsPublication' AND v.error IS NULL").fetchone()[0]
    feed_fresh=latest is not None and 0<=now-latest<=MAX_AGE
    observed={}
    for (raw,) in db.execute('SELECT data FROM signals'):
        state=classify(json.loads(raw))
        for key in ('mandatory_mph','advisory_mph','lane_closed_reported','lane_open_reported','closed_lanes'):
            if state[key]:
                observed[key]=observed.get(key,0)+1
        key=state['state']
        observed[key]=observed.get(key,0)+1
    for table,version,ident,idx,published,raw in db.execute(
        'SELECT table_id,version,unit_id,signal_index,publication,data FROM signals WHERE publication>=? AND publication<=?',
        (now-MAX_AGE,now)):
        data=json.loads(raw)
        if not feed_fresh: continue
        state=classify(data)
        if state['state']!='reported': continue
        asset=resolver.lookup(version,table,ident)
        if not asset or asset['lat'] is None or asset['lon'] is None: continue
        link=resolver.lookup(asset['link_version'] or version,'NTIS_Network_Links',asset['link_id'] or '')
        items.append({'unit_id':ident,'index':idx,'model_version':version,
            'name':asset['name'],'coordinates':[asset['lon'],asset['lat']],
            'road':link['road'] if link else None,'source_direction':link['direction'] if link else None,
            'directionVerified':False,'publication':published,'expires_at':published+MAX_AGE,
            'pictograms':data['pictograms'],'last_observed':state,
            'navigation_eligible':False,'redistribution_allowed':False})
    tmp=path.with_suffix('.tmp')
    tmp.write_text(json.dumps({'private':True,'generated_at':now,'expires_at':now+60,'signals':items,
        'feed':{'last_new_receipt':latest,'fresh':feed_fresh,'max_age_seconds':MAX_AGE},
        'last_observed_counts':observed,'navigation_eligible':False,
        'attribution':'Powered by National Highways’ Transport Data Feeds'},allow_nan=False))
    os.replace(tmp,path)
    return len(items)
