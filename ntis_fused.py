"""Private NTIS fused measurements, independent replay checkpoint."""
import gzip
import sqlite3
import json
import math
import os
import time
from xml.etree.ElementTree import ParseError
from providers.datex2 import xml_root, local, typ, value
from ntis_vms import stamp, first, children

SCHEMA = """
CREATE TABLE IF NOT EXISTS fused_processed(digest TEXT PRIMARY KEY, error TEXT, feed TEXT);
CREATE TABLE IF NOT EXISTS fused_measurements(
 version TEXT NOT NULL, link_id TEXT NOT NULL, start_node TEXT NOT NULL,
 kind TEXT NOT NULL, profile INTEGER NOT NULL, measured REAL NOT NULL,
 publication REAL NOT NULL, reading REAL, confidence REAL,
 PRIMARY KEY(version,link_id,start_node,kind,profile));
"""
FIELDS={'TrafficFlow':('vehicleFlow','vehicleFlowRate',0,100000),
        'TrafficSpeed':('averageVehicleSpeed','speed',0,250),
        'TravelTimeData':('travelTime','duration',0,86400)}
MAX_AGE=180

def number(s,lo,hi):
    try:
        n=float(s)
        return n if math.isfinite(n) and lo<=n<=hi else None
    except (TypeError,ValueError):
        return None

def process(db, raw, received):
    feed='unidentified'
    for p in xml_root(raw).iter():
        if local(p.tag)!='payloadPublication' or typ(p)!='ElaboratedDataPublication':
            continue
        if value(p,'feedType')!='Fused Traffic Data':
            return 'other'
        feed='fused'
        published=stamp(value(p,'publicationTime') or '')
        default=stamp(value(p,'timeDefault') or '')
        if published>received+120 or default>published+120:
            raise ValueError('Invalid timestamps')
        for e in children(p,'elaboratedData'):
            b=first(e,'basicData')
            if b is None: continue
            kind=typ(b)
            if kind not in FIELDS: continue
            loc=first(b,'pertinentLocation')
            ext=first(b,'basicDataExtension')
            if loc is None or ext is None: continue
            ref=first(loc,'predefinedLocationReference')
            ext=first(ext,'extendedBasicData')
            if ref is None or ext is None: continue
            start=first(ext,'startNode')
            if start is None: continue
            version=ref.get('version','')
            link=ref.get('id','').lower()
            node=start.get('id','').lower()
            if not version or not link or not node or start.get('version')!=version: continue
            profile=value(ext,'isProfile')
            if profile not in ('true','false','1','0'): continue
            profile=int(profile in ('true','1'))
            field,sub,lo,hi=FIELDS[kind]
            measurement=first(b,field)
            if measurement is None: continue
            reading=number(value(measurement,sub),lo,hi)
            if (value(measurement,'dataError') or '').lower() in ('true','1'):
                reading=None
            confidence=number(value(ext,'confidence'),0,100)
            # Only use the observed publication default or explicit measurement time.
            specific=value(b,'measurementOrCalculationTime') or value(e,'time')
            measured=stamp(specific) if specific else default
            if measured>published+120: continue
            db.execute("""INSERT INTO fused_measurements VALUES (?,?,?,?,?,?,?,?,?)
                ON CONFLICT(version,link_id,start_node,kind,profile) DO UPDATE SET
                measured=excluded.measured,publication=excluded.publication,
                reading=excluded.reading,confidence=excluded.confidence
                WHERE excluded.measured>fused_measurements.measured OR
                (excluded.measured=fused_measurements.measured AND
                 excluded.publication>fused_measurements.publication)""",
                (version,link,node,kind,profile,measured,published,reading,confidence))
    return feed

def catchup(db,inbox,batch=50):
    db.executescript(SCHEMA)
    db.execute('ATTACH DATABASE ? AS fused_raw',(inbox.resolve().as_uri()+'?mode=ro',))
    try:
        rows=db.execute("""SELECT i.digest,i.received FROM fused_raw.inbox i
          JOIN processed_payloads p ON p.digest=i.digest
          WHERE p.kind='ElaboratedDataPublication' AND NOT EXISTS
          (SELECT 1 FROM fused_processed f WHERE f.digest=i.digest)
          ORDER BY i.received,i.digest LIMIT ?""",(batch,)).fetchall()
    finally:
        db.execute('DETACH DATABASE fused_raw')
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
                feed=process(db,gzip.decompress(packed),received)
                db.execute('INSERT INTO fused_processed VALUES (?,NULL,?)',(digest,feed))
        except (ValueError,TypeError,OverflowError,OSError,EOFError,ParseError) as exc:
            with db:
                db.execute('INSERT INTO fused_processed VALUES (?,?,NULL)',(digest,type(exc).__name__))
            errors+=1
        finally:
            del packed
    return len(rows),errors

def snapshot(db,path,resolver,now=None):
    now=time.time() if now is None else now
    groups={}
    for version,link,node,kind,profile,measured,published,reading,confidence in db.execute(
        'SELECT * FROM fused_measurements WHERE measured BETWEEN ? AND ?',(now-MAX_AGE,now)):
        if reading is None: continue
        groups.setdefault((version,link,node),{})[(kind,profile)]=(reading,confidence,measured)
    items=[]
    for (version,link,node),g in groups.items():
        ref=resolver.resolve({'reference':{'id':link,'version':version},
                              'start_node':{'id':node,'version':version}})
        if ref['status']!='source_direction_confirmed': continue
        item={'reference':ref,'navigation_eligible':False}
        for kind,label in [('TrafficFlow','vehicles_per_hour'),('TrafficSpeed','speed_kph'),('TravelTimeData','travel_time_seconds')]:
            for profile in (0,1):
                v=g.get((kind,profile))
                if v:
                    item[('profile_' if profile else '')+label]={'value':v[0],'confidence':v[1],'measured':v[2]}
        actual=g.get(('TravelTimeData',0)); normal=g.get(('TravelTimeData',1))
        if actual and normal and normal[0]>0 and abs(actual[2]-normal[2])<=60:
            item['observed_delay_seconds']=max(0,actual[0]-normal[0])
        if any(k in item for k in ('vehicles_per_hour','speed_kph','travel_time_seconds')):
            items.append(item)
    counts={kind+('_profile' if profile else '_actual'):count for kind,profile,count in db.execute(
        'SELECT kind,profile,COUNT(*) FROM fused_measurements GROUP BY kind,profile')}
    latest=db.execute('SELECT MAX(measured) FROM fused_measurements WHERE profile=0 AND reading IS NOT NULL').fetchone()[0]
    tmp=path.with_suffix('.tmp')
    tmp.write_text(json.dumps({'private':True,'redistribution_allowed':False,'navigation_eligible':False,
        'generated_at':now,'expires_at':now+60,'latest_measurement':latest,
        'last_observed_counts':counts,'links':items,'attribution':'Powered by National Highways’ Transport Data Feeds'},allow_nan=False))
    os.replace(tmp,path)
    return len(items)
