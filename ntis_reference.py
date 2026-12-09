"""Private, versioned NTIS reference importer. Never publishes raw reference data."""
import argparse
import os
import math
import zlib
import sqlite3
import tarfile
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from collections import Counter

TABLES = {
    'NTIS_Network_Nodes': 'predefinedLocation',
    'NTIS_Network_Links': 'predefinedLocation',
    'NTIS_MIDAS_Measurement_Sites': 'measurementSiteRecord',
    'NTIS_TMU_Measurement_Sites': 'measurementSiteRecord',
    'NTIS_Matrix_Units': 'vmsUnitRecord',
    'NTIS_VMS_Units': 'vmsUnitRecord',
}

def local(tag): return tag.rsplit('}', 1)[-1]
def find(e, name): return next((x for x in e.iter() if local(x.tag)==name), None)
def val(e, name):
    x=find(e,name)
    return (x.text or '').strip() if x is not None else ''
def nested(e, name, child):
    x=find(e,name)
    return val(x,child) if x is not None else ''
def number(s):
    try:
        n=float(s)
        return n if math.isfinite(n) else None
    except (ValueError, TypeError): return None

def records(stream):
    stack=[]
    for event,e in ET.iterparse(stream,events=('start','end')):
        if event=='start':
            stack.append(e)
            continue
        if len(stack)>1:
            parent=stack[-2]
            table=parent.get('id','')
            if TABLES.get(table)==local(e.tag):
                version=parent.get('version','')
                if not version or e.get('version')!=version or not e.get('id'):
                    raise ValueError('Missing or inconsistent record version')
                yield table,version,e
                parent.remove(e)
        stack.pop()

def row(table,version,e):
    lat,lon=number(val(e,'latitude')),number(val(e,'longitude'))
    if lat is None or lon is None or abs(lat)>90 or abs(lon)>180: lat=lon=None
    name=nested(e,'predefinedLocationName','value') or val(e,'vmsUnitIdentifier') or val(e,'measurementSiteIdentification')
    start=find(e,'startNode')
    return (version,table,e.get('id').lower(),name,lat,lon,val(e,'roadNumber'),val(e,'directionBoundOnLinearSection'),
            nested(e,'fromPoint','referentIdentifier').lower(),nested(e,'toPoint','referentIdentifier').lower(),
            start.get('id','').lower() if start is not None else '',val(e,'isInLinkDirection'),val(e,'openLrBinary'),
            val(e,'linearElementIdentifier').lower(),val(e,'linearElementReferenceModelVersion'),
            nested(e,'fromReferent','referentIdentifier').lower(),number(val(e,'distanceAlong')),
            zlib.compress(ET.tostring(e,encoding='utf-8'),1))

SCHEMA='''CREATE TABLE refs(version TEXT NOT NULL, table_id TEXT NOT NULL, id TEXT NOT NULL, occurrence INTEGER NOT NULL,
 name TEXT, lat REAL, lon REAL, road TEXT, direction TEXT, from_node TEXT, to_node TEXT,
 start_node TEXT, in_link_direction TEXT, openlr TEXT, link_id TEXT, link_version TEXT,
 referent_node TEXT, chainage REAL, xml_zlib BLOB NOT NULL, PRIMARY KEY(version,table_id,id,occurrence));
 CREATE INDEX refs_link ON refs(link_version,link_id);
 CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL);'''

REFERENCE_PROFILES = {
    'full': set(TABLES),
    'road-signs': {
        'NTIS_Network_Nodes',
        'NTIS_Network_Links',
        'NTIS_Matrix_Units',
        'NTIS_VMS_Units',
    },
}

def import_archives(paths,destination,profile='full'):
    required = REFERENCE_PROFILES[profile]
    destination=Path(destination)
    destination.parent.mkdir(parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(prefix='.reference-',suffix='.sqlite3',dir=destination.parent)
    os.close(fd)
    counts=Counter(); occurrences=Counter(); versions=set(); db=None
    try:
        db=sqlite3.connect(tmp)
        db.executescript(SCHEMA)
        with db:
            for path in paths:
                with tarfile.open(path,'r:gz') as archive:
                    for member in archive:
                        if not member.isfile() or not member.name.lower().endswith('.xml'): continue
                        if member.size>1024**3: raise ValueError('Oversized reference XML')
                        with archive.extractfile(member) as stream:
                            for table,version,e in records(stream):
                                r=row(table,version,e)
                                key=r[:3]; occurrence=occurrences[key]; occurrences[key]+=1
                                db.execute('INSERT INTO refs VALUES ('+','.join('?'*19)+')',r[:3]+(occurrence,)+r[3:])
                                counts[table]+=1;versions.add(version)
            missing = required - set(counts)
            if missing:
                raise ValueError(
                    'Missing required reference tables: '
                    + ', '.join(sorted(missing))
                )
            if len(versions)!=1:
                raise ValueError('Mixed-version reference set')
            version=next(iter(versions))
            db.execute('INSERT INTO metadata VALUES (?,?)',('version',version))
            db.execute('INSERT INTO metadata VALUES (?,?)',('profile',profile))
            for table,count in sorted(counts.items()):
                db.execute('INSERT INTO metadata VALUES (?,?)',('count:'+table,str(count)))
        if db.execute('PRAGMA quick_check').fetchone()[0]!='ok': raise ValueError('Database integrity check failed')
        db.close();db=None
        # Refuse to replace an existing versioned reference database. The
        # caller can select a new destination for a subsequent model release.
        os.link(tmp,destination)
        print('Model version:',version)
        for table,count in sorted(counts.items()): print(table,count)
        return counts
    finally:
        if db is not None: db.close()
        os.unlink(tmp)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('archives',nargs='+',type=Path)
    p.add_argument('--output',required=True,type=Path)
    p.add_argument('--profile',
                   choices=sorted(REFERENCE_PROFILES),
                   default='full')
    a=p.parse_args()
    import_archives(a.archives,a.output,a.profile)

if __name__=='__main__': main()
