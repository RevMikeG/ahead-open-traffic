"""Compare installed legacy and proposed queue processors on identical retained data."""
import argparse
import os
import sqlite3
import tempfile
import time
from pathlib import Path
from collections import Counter
from itertools import zip_longest
import ntis_queue as q
import ntis_queue_processor as worker
import ntis_processor as events
import ntis_vms as vms


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--samples',type=int,default=5000)
    p.add_argument('--data',type=Path,default=Path('data/ntis'))
    args=p.parse_args()
    if not 1<=args.samples<=50000: p.error('samples must be 1–50000')
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix='ntis-queue-bench-',dir='.') as tmp:
        tmp=Path(tmp)
        inbox=sqlite3.connect(tmp/'inbox.sqlite3')
        inbox.execute('PRAGMA journal_mode=WAL')
        inbox.execute('PRAGMA synchronous=FULL')
        inbox.execute('CREATE TABLE inbox(digest TEXT PRIMARY KEY,received INTEGER NOT NULL,payload BLOB NOT NULL)')
        q.initialise(inbox)
        source=q.ro(args.data/'inbox.sqlite3')
        counts=Counter()
        try:
            source.execute('ATTACH DATABASE ? AS live',((args.data/'live.sqlite3').resolve().as_uri()+'?mode=ro',))
            cutoff=source.execute("SELECT MAX(received) FROM live.processed_payloads WHERE kind='VmsPublication'").fetchone()[0]
            if cutoff is None: raise RuntimeError('No processed VMS sample available')
            print('Copying a recent, identical processed sample into a private temporary database...',flush=True)
            with inbox:
                for d,r,raw,k in source.execute("""SELECT i.digest,i.received,i.payload,p.kind
                      FROM inbox i INDEXED BY idx_ntis_received_digest CROSS JOIN live.processed_payloads p
                      WHERE i.received<=? AND p.digest=i.digest AND p.kind IN ('SituationPublication','VmsPublication')
                      ORDER BY i.received DESC,i.digest DESC LIMIT ?""",(cutoff,args.samples)):
                    inbox.execute('INSERT INTO inbox VALUES (?,?,?)',(d,r,raw)); q.classify(inbox,d,k); counts[k]+=1
        finally: source.close()
        count=sum(counts.values())
        if not count: raise RuntimeError('No retained sample available')
        print('Sample:',count,dict(counts),flush=True)
        old=events.connect(tmp/'old.sqlite3'); old.executescript(vms.SCHEMA)
        new=events.connect(tmp/'new.sqlite3'); new.executescript(vms.SCHEMA)
        try:
            t=time.monotonic(); old_errors=0
            for fn in (events.catchup,vms.catchup):
                while True:
                    n,e=fn(old,tmp/'inbox.sqlite3',batch=200); old_errors+=e
                    if n<200: break
            old_time=time.monotonic()-t
            print(f'Legacy: {count/old_time:.2f} payloads/sec, {old_errors} errors, {old_time:.2f}s',flush=True)
            t=time.monotonic(); new_errors=0
            while True:
                work=0
                for k,b in [('SituationPublication',200),('VmsPublication',400)]:
                    n,e=worker.process_batch(inbox,new,q.pending(inbox,k,b)); work+=n; new_errors+=e
                if not work: break
            new_time=time.monotonic()-t
            print(f'Queue: {count/new_time:.2f} payloads/sec, {new_errors} errors, {new_time:.2f}s',flush=True)
            for table in ('processed_payloads','processing_errors','vms_processed','situations','situation_records','signals'):
                cols=len(old.execute('PRAGMA table_info('+table+')').fetchall())
                sql='SELECT * FROM '+table+' ORDER BY '+','.join(str(i) for i in range(1,cols+1))
                if any(a!=b for a,b in zip_longest(old.execute(sql),new.execute(sql))):
                    raise AssertionError('State differs: '+table)
                print('PASS: identical '+table,flush=True)
            assert old_errors==new_errors
            pending=inbox.execute("SELECT COUNT(*) FROM ntis_work WHERE status='pending'").fetchone()[0]
            assert pending==0
            print(f'Speedup: {old_time/new_time:.2f}x. State equivalence passed. Pending: {pending}.')
            if not counts['SituationPublication']:
                print('WARNING: sample contained no incidents; incident-state comparison was vacuous.')
            if count/new_time<150:
                print('WARNING: queue throughput below 150/s engineering target.')
        finally: old.close(); new.close(); inbox.close()

if __name__=='__main__': main()
