#!/usr/bin/env python3
"""Private persistent National Highways collector. Full queries only until delta semantics are validated."""
import argparse, datetime as dt, fcntl, json, logging, os, pathlib, sqlite3, time
from urllib.error import HTTPError
from nh_api import Client, normalise, stamp, atomic, ATTR

# Conservative initial intervals, measured from completion, not start.
JOBS = {
 'dvms': ('dvms', {}, 60, 180),
 'speed-unplanned': ('speed', {'speedRestrictionType':'unplanned'}, 60, 180),
 'closures-unplanned': ('closures', {'closureType':'unplanned'}, 90, 300),
 'speed-planned': ('speed', {'speedRestrictionType':'planned'}, 600, 1200),
 'closures-planned': ('closures', {'closureType':'planned'}, 600, 1200),
 'emergency-areas': ('features', {'limitOrFeatureType':'emergencyArea'}, 86400, 172800),
 'emergency-telephones': ('features', {'limitOrFeatureType':'emergencyTelephone'}, 86400, 172800),
 'bus-stops': ('features', {'limitOrFeatureType':'busStop'}, 86400, 172800),
}

def connect(path):
    db=sqlite3.connect(path,timeout=30)
    db.execute('PRAGMA journal_mode=WAL')
    db.execute('PRAGMA synchronous=FULL')
    db.executescript('''CREATE TABLE IF NOT EXISTS records(dataset TEXT NOT NULL,id TEXT NOT NULL,body TEXT NOT NULL,PRIMARY KEY(dataset,id));
    CREATE TABLE IF NOT EXISTS datasets(name TEXT PRIMARY KEY,started REAL,finished REAL,publication REAL,pages INTEGER,count INTEGER,query TEXT);
    CREATE TABLE IF NOT EXISTS failures(name TEXT PRIMARY KEY,at REAL,reason TEXT);''')
    return db

def parameters(name, now):
    kind, params, _, _=JOBS[name]
    params=dict(params)
    if kind in ('closures','speed'):
        fmt=lambda t: t.strftime('%Y-%m-%dT%H:%M:%S')
        start=now-dt.timedelta(hours=24)
        end=now if name.endswith('unplanned') else now+dt.timedelta(hours=24)
        params.update(startDateTime=fmt(start),endDateTime=fmt(end))
    return params

def collect(db, client, name):
    kind=JOBS[name][0]; started=time.time(); params=parameters(name,dt.datetime.now(dt.timezone.utc))
    rows={}; pages=0; oldest=None
    for p in client.pages(kind,params):
        pages+=1; publication=stamp(p.get('publicationTime'))
        if publication is None: raise ValueError('Missing publication time')
        oldest=publication if oldest is None else min(oldest,publication)
        # Reject mixed restricted/test publications rather than silently changing coverage.
        if kind!='dvms':
            from nh_api import unrestricted
            for group in p['limitOrFeature' if kind=='features' else 'situation']:
                if not unrestricted(group.get('headerInformation',{})):
                    raise ValueError('Restricted or test group')
        for r in normalise(kind,p):
            ident=r['id']
            if ident in rows and rows[ident]!=r: raise ValueError('Conflicting duplicate')
            rows[ident]=r
    if not pages: raise ValueError('No pages received')
    finished=time.time()
    if not -120 <= finished-oldest <= JOBS[name][3]: raise ValueError('Snapshot too old at completion')
    with db:
        prior=db.execute('SELECT publication FROM datasets WHERE name=?',(name,)).fetchone()
        if prior and oldest<prior[0]: raise ValueError('Publication regressed')
        db.execute('DELETE FROM records WHERE dataset=?',(name,))
        db.executemany('INSERT INTO records VALUES(?,?,?)',((name,i,json.dumps(r,allow_nan=False,separators=(',',':'))) for i,r in rows.items()))
        db.execute('INSERT OR REPLACE INTO datasets VALUES(?,?,?,?,?,?,?)',(name,started,finished,oldest,pages,len(rows),json.dumps(params)))
        db.execute('DELETE FROM failures WHERE name=?',(name,))
    return pages,len(rows)

def health(db, now=None):
    now=time.time() if now is None else now
    data={}
    for name, (_,_,interval,ttl) in JOBS.items():
        r=db.execute('SELECT started,finished,publication,pages,count FROM datasets WHERE name=?',(name,)).fetchone()
        f=db.execute('SELECT at,reason FROM failures WHERE name=?',(name,)).fetchone()
        entry={'status':'missing','interval_seconds':interval,'max_age_seconds':ttl}
        if r:
            age=max(0,now-min(r[1],r[2])); entry.update(status='fresh' if age<=ttl and not f else 'degraded' if age<=ttl else 'stale',age_seconds=round(age,1),pages=r[3],records=r[4],last_success=r[1])
        if f: entry.update(last_failure=f[0],error=f[1])
        data[name]=entry
    return {'private':True,'navigation_eligible':False,'redistribution_allowed':False,'attribution':ATTR,'mode':'full-query-development','generated_at':now,'datasets':data}

def run():
    ap=argparse.ArgumentParser(description=__doc__); ap.add_argument('--data',type=pathlib.Path,default=pathlib.Path('data/nh-api/persistent')); ap.add_argument('--key-file',type=pathlib.Path,default=pathlib.Path.home()/'.config/ahead-open-traffic/nh-api-key'); ap.add_argument('--once',action='store_true'); a=ap.parse_args()
    os.umask(0o077); a.data.mkdir(parents=True,exist_ok=True); logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s')
    lock=open(a.data/'worker.lock','a'); fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    key=a.key_file.read_text().strip()
    if not key: raise ValueError('Empty key')
    db=connect(a.data/'state.sqlite3'); client=Client(key); due={n:0.0 for n in JOBS}; failures=0; blocked_until=0.0
    try:
        while True:
            atomic(a.data/'health.json',health(db))
            name=min(due,key=due.get); now=time.monotonic()
            if due[name]>now or blocked_until>now:
                time.sleep(min(10,max(due[name],blocked_until)-now)); continue
            delay=JOBS[name][2]
            try:
                pages,count=collect(db,client,name); logging.info('%s pages=%s records=%s',name,pages,count)
            except Exception as exc:
                failures+=1; code=getattr(exc,'code',None); reason=type(exc).__name__+(f' HTTP {code}' if isinstance(code,int) else '')
                logging.warning('%s failed: %s',name,reason)
                with db: db.execute('INSERT OR REPLACE INTO failures VALUES(?,?,?)',(name,time.time(),reason))
                delay=max(delay,60)
                if code==429:
                    retry=exc.headers.get('Retry-After','') if isinstance(exc,HTTPError) else ''
                    blocked_until=time.monotonic()+max(60,int(retry) if retry.isdigit() else 120)
                elif code in (401,403): blocked_until=time.monotonic()+300
            atomic(a.data/'health.json',health(db))
            if a.once:
                del due[name]
                if not due or blocked_until>time.monotonic(): return int(bool(failures))
            else: due[name]=time.monotonic()+delay
    finally: db.close(); lock.close()

if __name__=='__main__': raise SystemExit(run())
