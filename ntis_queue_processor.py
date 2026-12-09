"""Priority NTIS processor; durable live commit before inbox acknowledgement."""
import argparse
import gzip
import logging
import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from xml.etree.ElementTree import ParseError
import ntis_queue as q
from receiver import RETENTION
import ntis_processor as events
import ntis_vms as vms
from ntis_resolve import ReferenceResolver

PAYLOAD_ERRORS=(ValueError,TypeError,OverflowError,OSError,EOFError,ParseError)

def process_batch(inbox,live,rows):
    results=[]
    if not rows: return 0,0
    with live:
        live.execute('BEGIN IMMEDIATE')
        for digest,received,kind in rows:
            known=live.execute('SELECT kind FROM processed_payloads WHERE digest=?',(digest,)).fetchone()
            bad=live.execute('SELECT 1 FROM processing_errors WHERE digest=?',(digest,)).fetchone()
            prior=live.execute('SELECT error FROM vms_processed WHERE digest=?',(digest,)).fetchone()
            kind=known[0] if known else kind
            if bad or (prior is not None and prior[0] is not None):
                results.append((kind,'error',digest)); continue
            if known and (kind!='VmsPublication' or prior is not None):
                results.append((kind,'done',digest)); continue
            row=inbox.execute('SELECT payload FROM inbox WHERE digest=?',(digest,)).fetchone()
            if row is None:
                raise RuntimeError('Pending raw payload missing')
            stage='main'
            live.execute('SAVEPOINT payload')
            try:
                raw=gzip.decompress(row[0])
                if not known:
                    if kind!='VmsPublication':
                        # Legacy/other messages use the existing full parser.
                        kind=events.process(live,digest,received,raw)
                    live.execute('INSERT INTO processed_payloads VALUES (?,?,?)',(digest,received,kind))
                if kind=='VmsPublication':
                    stage='vms'
                    vms.process(live,raw,received)
                    live.execute('INSERT INTO vms_processed VALUES (?,NULL)',(digest,))
                results.append((kind,'done',digest))
            except PAYLOAD_ERRORS as exc:
                live.execute('ROLLBACK TO payload')
                if stage=='vms':
                    live.execute('INSERT OR IGNORE INTO processed_payloads VALUES (?,?,?)',(digest,received,'VmsPublication'))
                    live.execute('INSERT OR IGNORE INTO vms_processed VALUES (?,?)',(digest,type(exc).__name__))
                else:
                    live.execute('INSERT OR IGNORE INTO processing_errors VALUES (?,?)',(digest,type(exc).__name__))
                results.append((kind,'error',digest))
            finally:
                live.execute('RELEASE payload')
    # Commit above is durable before marking work terminal in the inbox.
    # Crash between commits is safe: existing digest checkpoints are checked.
    with inbox:
        inbox.executemany('UPDATE ntis_work SET kind=COALESCE(?,kind),status=? WHERE digest=?',results)
    return len(results),sum(s=='error' for _,s,_ in results)


def publish_one(path,receipt,generate):
    staging=path.with_name(path.stem+'.queue-staging.json')
    count=generate(staging)
    doc=json.loads(staging.read_text())
    doc['queue_source_receipt']=receipt
    staging.write_text(json.dumps(doc,allow_nan=False),encoding='utf-8')
    os.replace(staging,path)
    return count


def publish(data,stop,interval):
    resolver=ReferenceResolver(data/'reference')
    try:
        while not stop.is_set():
            started=time.monotonic()
            try:
                db=q.ro(data/'live.sqlite3')
                try:
                    db.execute("BEGIN")
                    event_receipt=db.execute("SELECT MAX(received) FROM processed_payloads WHERE kind='SituationPublication'").fetchone()[0]
                    vms_receipt=db.execute("SELECT MAX(p.received) FROM processed_payloads p JOIN vms_processed v ON p.digest=v.digest WHERE p.kind='VmsPublication' AND v.error IS NULL").fetchone()[0]
                    n=publish_one(data/'GB.private.json',event_receipt,lambda path: events.snapshot(db,path,resolver=resolver))
                    v=publish_one(data/'GB.signals.private.json',vms_receipt,lambda path: vms.snapshot(db,path,resolver))
                finally:
                    db.close()
                logging.info('NTIS snapshots: incidents=%d signals=%d duration=%.3fs',n,v,time.monotonic()-started)
            except Exception as exc:
                logging.error('NTIS snapshot failed: %s',type(exc).__name__)
            stop.wait(max(0.1,interval-(time.monotonic()-started)))
    finally:
        resolver.close()


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--data',type=Path,default=Path('data/ntis'))
    p.add_argument('--interval',type=int,default=15,help='Snapshot interval')
    p.add_argument('--batch',type=int,default=200)
    args=p.parse_args()
    if args.interval<5 or not 1<=args.batch<=1000: p.error('Invalid interval or batch size')
    os.umask(0o077)
    logging.basicConfig(level=logging.INFO)
    inbox=sqlite3.connect(args.data/'inbox.sqlite3',timeout=60)
    inbox.execute('PRAGMA busy_timeout=60000')
    inbox.execute('PRAGMA synchronous=FULL')

    required = {
        'ntis_work',
        'ntis_work_pending',
        'ntis_work_retention',
        'ntis_queue_meta',
        'ntis_work_insert',
        'ntis_work_delete',
        'idx_ntis_received_digest'
    }

    existing = {
        row[0] for row in inbox.execute(
            "SELECT name FROM sqlite_master"
        )
    }

    if not required.issubset(existing):
        raise RuntimeError(
            "Receiver queue schema not ready: "
            + str(sorted(required - existing))
        )

    logging.info('NTIS queue schema verified')
    live=events.connect(args.data/'live.sqlite3')
    live.executescript(vms.SCHEMA)
    (args.data/'ntis-queue.enabled').touch(mode=0o600,exist_ok=True)
    stop=threading.Event()
    thread=threading.Thread(target=publish,args=(args.data,stop,args.interval),daemon=True)
    thread.start()
    total=errors=seeded=0
    last=time.monotonic()
    last_cleanup=last
    try:
        while True:
            seeded+=q.seed_step(inbox,live)
            # One bounded batch per class; incident traffic gets first turn.
            work=0
            for kind,limit in [('SituationPublication',args.batch),('legacy',args.batch),('VmsPublication',args.batch*2),('other',32)]:
                rows=q.other_pending(inbox,limit) if kind=='other' else q.pending(inbox,kind,limit)
                n,e=process_batch(inbox,live,rows)
                total+=n; errors+=e; work+=n
            now=time.monotonic()
            if now-last_cleanup>=30:
                with inbox:
                    deleted=inbox.execute(q.RETENTION_SQL,(int(time.time())-RETENTION,)).rowcount
                if deleted: logging.info('NTIS retention: removed %d completed payloads',deleted)
                last_cleanup=now
            if now-last>=15:
                counts=inbox.execute("SELECT kind,COUNT(*) FROM ntis_work WHERE status='pending' GROUP BY kind").fetchall()
                complete=inbox.execute("SELECT value FROM ntis_queue_meta WHERE key='seed_complete'").fetchone()[0]=='1'
                logging.info('NTIS queue: processed=%d errors=%d rate=%.1f/s seeded=%d migration_complete=%s pending=%s',total,errors,total/(now-last),seeded,complete,counts)
                total=errors=seeded=0; last=now
            if not work and inbox.execute("SELECT value FROM ntis_queue_meta WHERE key='seed_complete'").fetchone()[0]=='1':
                stop.wait(.25)
    finally:
        stop.set(); thread.join(); live.close(); inbox.close()

if __name__=='__main__': main()
