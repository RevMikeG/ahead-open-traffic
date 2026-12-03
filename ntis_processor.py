"""Private NTIS event processor. Never publishes to the public country API."""
import argparse
import gzip
import json
import logging
import math
import os
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from providers.datex2 import xml_root, local
from ntis_resolve import ReferenceResolver
import ntis_vms
import ntis_fused

XSI = '{http://www.w3.org/2001/XMLSchema-instance}type'
ATTRIBUTION = 'Powered by National Highways’ Transport Data Feeds'
SCHEMA = """
CREATE TABLE IF NOT EXISTS processed_payloads(digest TEXT PRIMARY KEY, received INTEGER NOT NULL, kind TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS situations(id TEXT PRIMARY KEY, version INTEGER NOT NULL, publication REAL NOT NULL);
CREATE TABLE IF NOT EXISTS situation_records(
 situation_id TEXT NOT NULL, id TEXT NOT NULL, version INTEGER NOT NULL,
 version_time REAL NOT NULL, publication REAL NOT NULL, cancelled INTEGER NOT NULL,
 data TEXT NOT NULL, PRIMARY KEY(situation_id,id));
CREATE TABLE IF NOT EXISTS processing_errors(digest TEXT PRIMARY KEY, reason TEXT NOT NULL);
"""

def children(e, name):
    return [x for x in e if local(x.tag)==name]

def find(e, name):
    return next((x for x in e.iter() if local(x.tag)==name), None)

def val(e, name):
    x=find(e,name)
    return (x.text or '').strip() if x is not None else ''

def stamp(s):
    if not s:
        return None
    d=datetime.fromisoformat(s.replace('Z','+00:00'))
    if d.tzinfo is None:
        raise ValueError('Timestamp lacks timezone')
    return d.timestamp()

def iso(t):
    return datetime.fromtimestamp(t,timezone.utc).isoformat() if t is not None else None

def flag(e,name):
    return val(e,name).lower() in ('true','1')

def num(s):
    try:
        n=float(s)
        return n if math.isfinite(n) else None
    except (TypeError,ValueError):
        return None

def ref(e,name):
    x=find(e,name)
    return {'id':x.get('id','').lower(),'version':x.get('version','')} if x is not None else {}

def parse_record(r):
    kind=r.get(XSI,'').split(':')[-1]
    life=find(r,'lifeCycleManagement')
    cancelled=life is not None and (flag(life,'cancel') or flag(life,'end'))
    validity=find(r,'validity')
    start=end=None
    periods=[]
    unsupported=False
    status=''
    if validity is not None:
        status=val(validity,'validityStatus')
        start=stamp(val(validity,'overallStartTime'))
        end=stamp(val(validity,'overallEndTime'))
        # Only explicit simple time intervals are interpreted. Recurring,
        # exceptional or otherwise conditional schedules are withheld.
        for p in validity.iter():
            if local(p.tag) in ('exceptionPeriod','recurringTimePeriodOfDay','recurringDayWeekMonthPeriod','recurringSpecialDay','recurringDayPeriod'):
                unsupported=True
            if local(p.tag)=='validPeriod':
                a,b=stamp(val(p,'startOfPeriod')),stamp(val(p,'endOfPeriod'))
                if a is None or b is None or b<=a or any(local(c.tag) not in ('startOfPeriod','endOfPeriod') for c in p):
                    unsupported=True
                else:
                    periods.append([a,b])
        if status not in ('active','definedByValidityTimeSpec','suspended'):
            unsupported=True
    else:
        unsupported=True
    if start is None or (end is not None and end<=start):
        unsupported=True
    locations=[]
    group=find(r,'groupOfLocations')
    if group is not None:
        for x in group.iter():
            if local(x.tag)!='locationContainedInGroup':
                continue
            location={}
            display=find(x,'locationForDisplay')
            if display is not None:
                lat,lon=num(val(display,'latitude')),num(val(display,'longitude'))
                if lat is not None and lon is not None and abs(lat)<=90 and abs(lon)<=180:
                    location['point']=[lon,lat]
            reference=ref(x,'predefinedLocationReference')
            if reference:
                location['reference']=reference
                location['start_node']=ref(x,'startNode')
                location['start_chainage']=num(val(x,'startChainage'))
                location['end_chainage']=num(val(x,'endChainage'))
            if location:
                locations.append(location)
    category={'MaintenanceWorks':'roadworks','ConstructionWorks':'roadworks',
              'Accident':'accident','AbnormalTraffic':'congestion',
              'Obstruction':'hazard','GeneralObstruction':'hazard','VehicleObstruction':'hazard',
              'EnvironmentalObstruction':'hazard','PoorEnvironmentConditions':'hazard',
              'AnimalPresenceObstruction':'hazard','PoliceIncident':'incident','PublicEvent':'incident',
              'RoadOrCarriagewayOrLaneManagement':'lane_restriction'}.get(kind,'incident')
    if val(r,'roadOrCarriagewayOrLaneManagementType') in ('roadClosed','carriagewayClosed'):
        category='closure'
    return cancelled, {'record_type':kind,'type':category,'severity':val(r,'severity'),
        'start':start,'end':end,'periods':periods,'validity_status':status,
        'unsupported_schedule':unsupported,'locations':locations,
        'lanes_restricted':num(val(r,'numberOfLanesRestricted')),
        'lanes_operational':num(val(r,'numberOfOperationalLanes')),
        'probability':val(r,'probabilityOfOccurrence')}

def process(db, digest, received, raw):
    root=xml_root(raw)
    pubs=[x for x in root.iter() if local(x.tag)=='payloadPublication']
    kinds=[x.get(XSI,'').split(':')[-1] for x in pubs]
    if 'SituationPublication' not in kinds:
        return ','.join(kinds) or 'unidentified'
    for p in pubs:
        if p.get(XSI,'').split(':')[-1]!='SituationPublication':
            continue
        publication=stamp(val(p,'publicationTime'))
        if publication is None:
            raise ValueError('Missing publication time')
        for s in children(p,'situation'):
            sid=s.get('id','')
            if not sid:
                raise ValueError('Missing situation id')
            sv=int(s.get('version',''))
            db.execute("""INSERT INTO situations VALUES (?,?,?)
              ON CONFLICT(id) DO UPDATE SET version=excluded.version,publication=excluded.publication
              WHERE excluded.version>situations.version OR
              (excluded.version=situations.version AND excluded.publication>situations.publication)""",(sid,sv,publication))
            for r in children(s,'situationRecord'):
                rid=r.get('id','')
                if not rid:
                    raise ValueError('Missing record id')
                rv=int(r.get('version',''))
                rt=stamp(val(r,'situationRecordVersionTime'))
                if rt is None:
                    raise ValueError('Missing record version time')
                cancelled,data=parse_record(r)
                # Record versions are independent of parent versions. An equal
                # version cancellation wins; an older version cannot resurrect it.
                db.execute("""INSERT INTO situation_records VALUES (?,?,?,?,?,?,?)
                    ON CONFLICT(situation_id,id) DO UPDATE SET
                    version=excluded.version,version_time=excluded.version_time,
                    publication=excluded.publication,cancelled=excluded.cancelled,data=excluded.data
                    WHERE excluded.version>situation_records.version OR
                    (excluded.version=situation_records.version AND
                    (excluded.cancelled>situation_records.cancelled OR
                    (excluded.cancelled=situation_records.cancelled AND
                    (excluded.version_time>situation_records.version_time OR
                    (excluded.version_time=situation_records.version_time AND
                     excluded.publication>situation_records.publication AND excluded.data=situation_records.data)))) )""",
                    (sid,rid,rv,rt,publication,int(cancelled),json.dumps(data,allow_nan=False)))
    return 'SituationPublication'

def connect(path):
    db=sqlite3.connect(path,timeout=15)
    db.execute('PRAGMA journal_mode=WAL')
    db.execute('PRAGMA synchronous=FULL')
    db.executescript(SCHEMA)
    return db

def catchup(db,inbox,batch=200):
    # Attach read-only inbox; never retain a read transaction while parsing.
    db.execute('ATTACH DATABASE ? AS raw',(inbox.resolve().as_uri()+'?mode=ro',))
    try:
        rows=db.execute("""SELECT i.digest,i.received FROM raw.inbox i
            WHERE NOT EXISTS(SELECT 1 FROM processed_payloads p WHERE p.digest=i.digest)
            AND NOT EXISTS(SELECT 1 FROM processing_errors e WHERE e.digest=i.digest)
            ORDER BY i.received,i.digest LIMIT ?""",(batch,)).fetchall()
    finally:
        db.execute('DETACH DATABASE raw')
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
                kind=process(db,digest,received,gzip.decompress(packed))
                db.execute('INSERT INTO processed_payloads VALUES (?,?,?)',(digest,received,kind))
        except (ValueError,TypeError,OverflowError,OSError,EOFError) as exc:
            with db:
                db.execute('INSERT OR IGNORE INTO processing_errors VALUES (?,?)',(digest,type(exc).__name__))
            errors+=1
        except Exception as exc:
            from xml.etree.ElementTree import ParseError
            if not isinstance(exc,ParseError):
                raise
            with db:
                db.execute('INSERT OR IGNORE INTO processing_errors VALUES (?,?)',(digest,'ParseError'))
            errors+=1
        finally:
            del packed
    return len(rows),errors

def active(data,now):
    if data['unsupported_schedule'] or data['validity_status']=='suspended':
        return False
    if data['start'] is None or data['start']>now or (data['end'] is not None and data['end']<=now):
        return False
    return not data['periods'] or any(a<=now<b for a,b in data['periods'])

def snapshot(db,path,now=None,resolver=None):
    now=time.time() if now is None else now
    items=[]
    if resolver:
        resolver.lookup.cache_clear()
    for sid,rid,version,version_time,publication,raw in db.execute('SELECT situation_id,id,version,version_time,publication,data FROM situation_records WHERE cancelled=0'):
        d=json.loads(raw)
        if not active(d,now):
            continue
        # Withhold old unbounded records until source refresh semantics are
        # confirmed. Never imply that a point is directional geometry.
        if d['end'] is None and now-publication>3600:
            continue
        points=[x['point'] for x in d['locations'] if 'point' in x]
        if len(points)!=1:
            continue
        resolved=[resolver.resolve(x) for x in d['locations'] if 'reference' in x] if resolver else []
        items.append({'network_references':resolved,'id':'ntis:'+sid+':'+rid,'country':'GB','source':'ntis',
            'type':d['type'],'severity':d['severity'],'geometry':{'type':'Point','coordinates':points[0]},
            'start':iso(d['start']),'end':iso(d['end']),'locations':d['locations'],
            'source_updated_at':iso(version_time),
            'source_published_at':iso(publication),
            'record_version':version,
            'validity_status':d['validity_status'],
            'lanes_restricted':d.get('lanes_restricted'),'lanes_operational':d.get('lanes_operational'),
            'directionVerified':False,'attribution':ATTRIBUTION,'redistribution_allowed':False})
    doc={'schema_version':1,'country':'GB','generated_at':iso(now),'expires_at':iso(now+120),
         'private':True,'incidents':items}
    tmp=path.with_suffix('.tmp')
    tmp.write_text(json.dumps(doc,allow_nan=False),encoding='utf-8')
    os.replace(tmp,path)
    return len(items)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--data',type=Path,default=Path('data/ntis'))
    p.add_argument('--once',action='store_true')
    p.add_argument('--interval',type=int,default=15)
    args=p.parse_args()
    if args.interval<5:
        p.error('Minimum interval is five seconds')
    os.umask(0o077)
    logging.basicConfig(level=logging.INFO)
    args.data.mkdir(parents=True,exist_ok=True)
    db=connect(args.data/'live.sqlite3')
    resolver=ReferenceResolver(args.data/'reference')
    try:
        while True:
            count,errors=catchup(db,args.data/'inbox.sqlite3')
            vc,ve=ntis_vms.catchup(db,args.data/'inbox.sqlite3')
            n=snapshot(db,args.data/'GB.private.json',resolver=resolver)
            vs=ntis_vms.snapshot(db,args.data/'GB.signals.private.json',resolver)
            fc,fe=ntis_fused.catchup(db,args.data/'inbox.sqlite3')
            fs=ntis_fused.snapshot(db,args.data/'GB.fused.private.json',resolver)
            if fc:
                logging.info('NTIS fused processed %d payloads, %d errors, %d fresh directional links',fc,fe,fs)
            if vc:
                logging.info('NTIS VMS processed %d payloads, %d errors, %d fresh located signals',vc,ve,vs)
            if count:
                logging.info('NTIS processed %d payloads, %d errors, %d private active incidents',count,errors,n)
            if count==200 or vc==200 or fc==50:
                continue
            if args.once:
                break
            time.sleep(args.interval)
    finally:
        resolver.close()
        db.close()

if __name__=='__main__':
    main()
