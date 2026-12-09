"""Private, durable NTIS work queue. Raw payloads stay in inbox."""
import sqlite3
import json
from contextlib import closing

SCHEMA = """
CREATE TABLE IF NOT EXISTS ntis_work (
 digest TEXT PRIMARY KEY, received INTEGER NOT NULL,
 kind TEXT, publication REAL, full_refresh INTEGER NOT NULL DEFAULT 0,
 status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','done','error'))
);
CREATE INDEX IF NOT EXISTS ntis_work_pending ON ntis_work(status,kind,received,digest);
CREATE INDEX IF NOT EXISTS ntis_work_retention ON ntis_work(status,received,digest);
CREATE INDEX IF NOT EXISTS idx_ntis_received_digest ON inbox(received,digest);
CREATE TABLE IF NOT EXISTS ntis_queue_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
INSERT OR IGNORE INTO ntis_queue_meta VALUES ('seed_cursor','[-1,""]'),('seed_complete','0');
CREATE TRIGGER IF NOT EXISTS ntis_work_insert AFTER INSERT ON inbox BEGIN
 INSERT OR IGNORE INTO ntis_work(digest,received) VALUES (NEW.digest,NEW.received);
END;
CREATE TRIGGER IF NOT EXISTS ntis_work_delete AFTER DELETE ON inbox BEGIN
 DELETE FROM ntis_work WHERE digest=OLD.digest;
END;
"""

RETENTION_SQL = "DELETE FROM inbox WHERE digest IN (SELECT digest FROM ntis_work WHERE status='done' AND received < ? ORDER BY received,digest LIMIT 5000)"

def initialise(db):
    db.executescript(SCHEMA)


def classify(db, digest, kind, publication=None, full_refresh=False):
    if kind is not None:
        db.execute("UPDATE ntis_work SET kind=?,publication=?,full_refresh=? WHERE digest=? AND status='pending' AND kind IS NULL", (kind,publication,int(full_refresh),digest))


def ro(path):
    return sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=15)


def seed_step(inbox, live, limit=500):
    """Backfill old rows in bounded chunks; new inserts are covered by trigger."""
    meta=dict(inbox.execute('SELECT key,value FROM ntis_queue_meta'))
    if meta['seed_complete']=='1': return 0
    received,digest=json.loads(meta['seed_cursor'])
    rows=inbox.execute('SELECT digest,received FROM inbox WHERE (received,digest)>(?,?) ORDER BY received,digest LIMIT ?', (received,digest,limit)).fetchall()
    if not rows:
        with inbox:
            inbox.execute("UPDATE ntis_queue_meta SET value='1' WHERE key='seed_complete'")
        return 0
    marks=','.join('?' for _ in rows)
    ids=[r[0] for r in rows]
    known={d:(k,v,e,ve) for d,k,v,e,ve in live.execute(f"""SELECT p.digest,p.kind,v.digest,e.digest,v.error
       FROM processed_payloads p LEFT JOIN vms_processed v ON v.digest=p.digest
       LEFT JOIN processing_errors e ON e.digest=p.digest WHERE p.digest IN ({marks})""", ids)}
    bad={r[0] for r in live.execute(f'SELECT digest FROM processing_errors WHERE digest IN ({marks})',ids)}
    entries=[]
    for d,r in rows:
        k,v,e,ve=known.get(d,(None,None,None,None))
        status='error' if d in bad or (v and ve is not None) else ('done' if k is not None and (k!='VmsPublication' or v) else 'pending')
        entries.append((d,r,k,status))
    with inbox:
        inbox.executemany('INSERT OR IGNORE INTO ntis_work(digest,received,kind,status) VALUES (?,?,?,?)',entries)
        inbox.execute("UPDATE ntis_queue_meta SET value=? WHERE key='seed_cursor'",(json.dumps([rows[-1][1],rows[-1][0]]),))
    return len(rows)


def pending(inbox, kind, limit):
    if kind=='legacy':
        return inbox.execute("SELECT digest,received,kind FROM ntis_work WHERE status='pending' AND kind IS NULL ORDER BY received,digest LIMIT ?",(limit,)).fetchall()
    return inbox.execute("SELECT digest,received,kind FROM ntis_work WHERE status='pending' AND kind=? ORDER BY received,digest LIMIT ?",(kind,limit)).fetchall()


def other_pending(inbox,limit):
    # Indexed disjoint ranges avoid scanning the high-volume VMS queue.
    rows=[]
    for predicate,params in [("kind<?",('SituationPublication',)),
                             ("kind>? AND kind<?",('SituationPublication','VmsPublication')),
                             ("kind>?",('VmsPublication',))]:
        rows.extend(inbox.execute("SELECT digest,received,kind FROM ntis_work WHERE status='pending' AND "+predicate+" ORDER BY kind,received,digest LIMIT ?",(*params,limit)).fetchall())
    return sorted(rows,key=lambda r:(r[1],r[0]))[:limit]


def gate_health(directory,feeds,now):
    """Fail closed during migration and when oldest queued work is stale."""
    if not (directory/'ntis-queue.enabled').exists():
        return
    feeds['fused']['fresh']=False
    try:
        with closing(ro(directory/'inbox.sqlite3')) as db:
            complete=db.execute("SELECT value FROM ntis_queue_meta WHERE key='seed_complete'").fetchone()[0]=='1'
            def oldest(kind):
                row=db.execute("SELECT received FROM ntis_work WHERE status='pending' AND kind IS ? ORDER BY received,digest LIMIT 1",(kind,)).fetchone()
                return row[0] if row else None
            unknown=[v for v in (oldest(None),oldest('unidentified')) if v is not None]
            for name,kind in [('events','SituationPublication'),('signals','VmsPublication')]:
                values=unknown+[v for v in (oldest(kind),) if v is not None]
                age=max(0,now-min(values)) if values else 0
                feeds[name]['queue_seed_complete']=complete
                feeds[name]['oldest_pending_age_seconds']=round(age,1)
                feeds[name]['fresh']=bool(feeds[name]['fresh'] and complete and age<=feeds[name]['max_age_seconds'])
    except (sqlite3.Error,OSError,TypeError,KeyError,IndexError):
        for name in ('events','signals'):
            feeds[name]['fresh']=False
            feeds[name]['queue_available']=False
