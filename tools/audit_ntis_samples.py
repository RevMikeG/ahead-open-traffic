#!/usr/bin/env python3
"""Audit locally supplied NTIS samples in an isolated in-memory database.
No network access, no production database, no copies of supplied XML written.
Optional XSD validation uses lxml when installed.
"""
import argparse
import hashlib
import sqlite3
import sys
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import receiver
import ntis_processor as events
import ntis_vms as vms
import ntis_fused as fused
from providers.datex2 import local, typ, value

def audit(archive):
    with zipfile.ZipFile(archive) as z:
        schema = None
        try:
            from lxml import etree
            xsds = [n for n in z.namelist() if n.lower().endswith('.xsd')]
            if len(xsds) == 1:
                parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
                schema = etree.XMLSchema(etree.fromstring(z.read(xsds[0]), parser))
        except ImportError:
            pass
        print('XSD validation:', 'enabled' if schema is not None else 'not available')
        total = 0
        for info in z.infolist():
            if not info.filename.lower().endswith('.xml'):
                continue
            if info.file_size > receiver.LIMIT:
                print('SKIP oversized sample')
                continue
            total += 1
            raw = z.read(info)
            name = Path(info.filename).name
            db = sqlite3.connect(':memory:')
            db.executescript(events.SCHEMA + vms.SCHEMA + fused.SCHEMA)
            try:
                kind, publication = receiver.validate(raw)
                root = ET.fromstring(raw)
                p = next((x for x in root.iter() if local(x.tag)=='payloadPublication'), None)
                feed = value(p,'feedType') if p is not None else None
                schema_ok = schema.validate(etree.fromstring(raw, parser)) if schema is not None else None
                received = int(publication or 0) + 1
                notes = []
                if kind == 'SituationPublication':
                    records = [x for x in root.iter() if local(x.tag)=='situationRecord']
                    if any(not x.get('version','').isdigit() for x in records):
                        notes.append('blank/non-numeric record version; production parser must reject')
                    try:
                        with db:
                            events.process(db,hashlib.sha256(raw).hexdigest(),received,raw)
                    except (ValueError, TypeError):
                        if not notes:
                            raise
                    count = db.execute('SELECT COUNT(*) FROM situation_records').fetchone()[0]
                    # Separate synthetic repair of placeholder versions to
                    # exercise field parsing; never use these versions in production.
                    if notes:
                        for x in records:
                            if not x.get('version','').isdigit():
                                x.set('version','1')
                        with db:
                            events.process(db,'synthetic',received,ET.tostring(root))
                        notes.append('synthetic version-only test records='+str(db.execute('SELECT COUNT(*) FROM situation_records').fetchone()[0]))
                elif kind == 'VmsPublication':
                    with db:
                        vms.process(db,raw,received)
                    count = db.execute('SELECT COUNT(*) FROM signals').fetchone()[0]
                    for unit in (x for x in root.iter() if local(x.tag)=='vmsUnit'):
                        table=vms.first(unit,'vmsUnitTableReference')
                        ref=vms.first(unit,'vmsUnitReference')
                        if table is not None and ref is not None and table.get('version')!=ref.get('version'):
                            notes.append('reference versions differ; withheld')
                    if count:
                        import json
                        for (data,) in db.execute('SELECT data FROM signals'):
                            state=json.loads(data)
                            notes.append('message pages='+str(sum(len(m['pages']) for m in state.get('messages',[]))))
                    if any('reference versions differ' in note for note in notes):
                        for unit in (x for x in root.iter() if local(x.tag)=='vmsUnit'):
                            table=vms.first(unit,'vmsUnitTableReference')
                            ref=vms.first(unit,'vmsUnitReference')
                            if table is not None and ref is not None:
                                ref.set('version',table.get('version',''))
                        with db:
                            vms.process(db,ET.tostring(root),received)
                        import json
                        states=[vms.classify(json.loads(r[0])) for r in db.execute('SELECT data FROM signals')]
                        notes.append('synthetic reference-only states='+str(states))
                elif kind == 'ElaboratedDataPublication':
                    with db:
                        result=fused.process(db,raw,received)
                    count=db.execute('SELECT COUNT(*) FROM fused_measurements').fetchone()[0]
                    notes.append('fused processor classification='+result)
                    notes.append('actual/profile='+str(db.execute('SELECT profile,COUNT(*) FROM fused_measurements GROUP BY profile').fetchall()))
                else:
                    count=None
                    notes.append('receiver classification only; no live processor for this feed')
                print(f'{name}: kind={kind}; XSD={schema_ok}; rows={count}; '+ '; '.join(notes))
            except Exception as exc:
                print(f'{name}: ERROR {type(exc).__name__}')
            finally:
                db.close()
        print('XML samples examined:',total)

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('archive',type=Path)
    audit(p.parse_args().archive)
