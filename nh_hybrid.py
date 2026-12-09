#!/usr/bin/env python3
"""Private shadow delta experiment. Full snapshots remain authoritative."""
import argparse, datetime as dt, fcntl, json, logging, os, pathlib, time
from nh_api import Client, normalise, stamp, atomic, unrestricted
from nh_worker import JOBS, connect, parameters, health

LIVE={'dvms':30,'speed-unplanned':30,'closures-unplanned':60}
# Preserve full refresh targets during validation; deltas are best effort.

def setup(db):
    db.executescript('''CREATE TABLE IF NOT EXISTS shadow_records(dataset TEXT,id TEXT,body TEXT,PRIMARY KEY(dataset,id));
    CREATE TABLE IF NOT EXISTS shadow_meta(dataset TEXT PRIMARY KEY, baseline REAL, watermark REAL, last_delta REAL, comparisons INTEGER DEFAULT 0, difference TEXT, delta_count INTEGER DEFAULT 0, last_error TEXT, delta_publication REAL);''')

def encode(r): return json.dumps(r,sort_keys=True,separators=(',',':'),allow_nan=False)

def apply(db,name,rows,started,publication,pages,params,delta,finished=None):
    finished=time.time() if finished is None else finished
    if not -120<=finished-publication<=JOBS[name][3]: raise ValueError('Snapshot age')
    data={i:encode(r) for i,r in rows.items()}
    with db:
        prior=db.execute('SELECT publication FROM datasets WHERE name=?',(name,)).fetchone()
        meta=db.execute('SELECT baseline,watermark,delta_publication FROM shadow_meta WHERE dataset=?',(name,)).fetchone()
        if delta:
            if not meta or started<meta[1] or publication<max(meta[0],meta[2] or 0): raise ValueError('No baseline or regressed delta')
            # Whole sign/record replacement, including blank and suspended states.
            db.executemany('INSERT OR REPLACE INTO shadow_records VALUES(?,?,?)',((name,i,b) for i,b in data.items()))
            db.execute('UPDATE shadow_meta SET watermark=?,last_delta=?,delta_count=delta_count+1,last_error=NULL,delta_publication=? WHERE dataset=?',(started,finished,publication,name))
            return None
        if prior and publication<prior[0]: raise ValueError('Regressed full publication')
        difference=None
        if name in LIVE:
            if meta:
                shadow=dict(db.execute('SELECT id,body FROM shadow_records WHERE dataset=?',(name,)))
                difference={'missing':len(data.keys()-shadow.keys()),'extra':len(shadow.keys()-data.keys()),'changed':sum(data[i]!=shadow[i] for i in data.keys()&shadow.keys()),'possible_missed_clearances':0}
                if name=='dvms':
                    difference['possible_missed_clearances']=sum(bool(json.loads(shadow[i]).get('messages')) and not rows[i].get('messages') for i in data.keys()&shadow.keys())
                db.execute('UPDATE shadow_meta SET baseline=?,watermark=?,comparisons=comparisons+1,difference=?,delta_publication=NULL WHERE dataset=?',(publication,started,encode(difference),name))
            else: db.execute('INSERT INTO shadow_meta(dataset,baseline,watermark) VALUES(?,?,?)',(name,publication,started))
            db.execute('DELETE FROM shadow_records WHERE dataset=?',(name,))
            db.executemany('INSERT INTO shadow_records VALUES(?,?,?)',((name,i,b) for i,b in data.items()))
        db.execute('DELETE FROM records WHERE dataset=?',(name,))
        db.executemany('INSERT INTO records VALUES(?,?,?)',((name,i,b) for i,b in data.items()))
        db.execute('INSERT OR REPLACE INTO datasets VALUES(?,?,?,?,?,?,?)',(name,started,finished,publication,pages,len(rows),encode(params)))
        db.execute('DELETE FROM failures WHERE name=?',(name,))
    return difference

class Job:
    def __init__(self,db,client,name,delta):
        self.name=name; self.delta=delta; self.started=time.time(); self.rows={}; self.pages=0; self.oldest=None
        self.params=parameters(name,dt.datetime.fromtimestamp(self.started,dt.timezone.utc)); self.kind=JOBS[name][0]
        if delta:
            mark=db.execute('SELECT watermark FROM shadow_meta WHERE dataset=?',(name,)).fetchone()
            if not mark: raise ValueError('No shadow baseline')
            self.params['modifiedSinceDateTime']=dt.datetime.fromtimestamp(mark[0]-300,dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%S')
        self.iterator=iter(client.pages(self.kind,self.params))
    def step(self,db):
        try: p=next(self.iterator)
        except StopIteration:
            if not self.pages: raise ValueError('No pages')
            result=apply(db,self.name,self.rows,self.started,self.oldest,self.pages,self.params,self.delta)
            logging.info('%s %s pages=%d records=%d comparison=%s',self.name,'shadow' if self.delta else 'full',self.pages,len(self.rows),result)
            return True
        self.pages+=1; publication=stamp(p.get('publicationTime'))
        if publication is None: raise ValueError('Missing publication')
        self.oldest=publication if self.oldest is None else min(self.oldest,publication)
        if self.kind!='dvms':
            for group in p['limitOrFeature' if self.kind=='features' else 'situation']:
                if not unrestricted(group.get('headerInformation',{})): raise ValueError('Restricted group')
        # Explicit empty arrays are allowed, absent arrays are not.
        for r in normalise(self.kind,p):
            ident=r['id']
            if ident in self.rows and self.rows[ident]!=r: raise ValueError('Conflicting duplicate')
            self.rows[ident]=r
        return False

def report(db):
    d=health(db); d['mode']='full-authoritative-shadow-delta'; d['shadow']={}
    for n,b,w,last,c,diff,count,err in db.execute('SELECT dataset,baseline,watermark,last_delta,comparisons,difference,delta_count,last_error FROM shadow_meta'):
        d['shadow'][n]={'baseline':b,'watermark':w,'last_delta':last,'comparisons':c,'difference':json.loads(diff) if diff else None,'delta_count':count,'last_error':err}
    return d

def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--data',type=pathlib.Path,default=pathlib.Path('data/nh-api/persistent')); ap.add_argument('--key-file',type=pathlib.Path,default=pathlib.Path.home()/'.config/ahead-open-traffic/nh-api-key'); a=ap.parse_args()
    os.umask(0o077); a.data.mkdir(parents=True,exist_ok=True); logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s')
    lock=open(a.data/'worker.lock','a'); fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    db=connect(a.data/'state.sqlite3'); setup(db); key=a.key_file.read_text().strip()
    if not key: raise ValueError('Empty key')
    client=Client(key); client.last=time.monotonic() # initial pacing after restart
    now=time.time(); due={}; jobs={}; blocked=0
    for name in JOBS:
        row=db.execute('SELECT finished FROM datasets WHERE name=?',(name,)).fetchone()
        due[name,False]=max(now,row[0]+JOBS[name][2]) if row else now
        if name in LIVE:
            due[name,True]=now+LIVE[name]
            baseline=db.execute(
                'SELECT baseline FROM shadow_meta WHERE dataset=?',
                (name,)
            ).fetchone()
            if not baseline:
                due[name,False]=now
    while True:
        atomic(a.data/'health.json',report(db)); now=time.time()
        if now<blocked: time.sleep(min(5,blocked-now)); continue
        eligible=[k for k,v in due.items() if v<=now and (k in jobs or (k[0],not k[1]) not in jobs)]
        # Reserve live full refreshes ahead of shadow and static work; never mix same-dataset transactions.
        def priority(k):
            name,delta=k
            if not delta and name in LIVE: return (0,due[k])
            if not delta: return (1,due[k])
            return (2,due[k])
        eligible = [
            k for k in eligible
            if not k[1] or db.execute(
                'SELECT 1 FROM shadow_meta WHERE dataset=?',
                (k[0],)
            ).fetchone() is not None
        ]
        if not eligible: time.sleep(1); continue
        k=min(eligible,key=priority); name,delta=k
        try:
            if k not in jobs: jobs[k]=Job(db,client,name,delta)
            if jobs[k].step(db):
                del jobs[k]; due[k]=time.time()+(LIVE[name] if delta else JOBS[name][2])
        except Exception as exc:
            jobs.pop(k,None); code=getattr(exc,'code',None); reason=type(exc).__name__+(f' HTTP {code}' if isinstance(code,int) else '')
            safe_errors = {
                'Conflicting duplicate',
                'Conflicting duplicate record',
                'Empty key',
                'Missing publication',
                'Missing publication time',
                'No baseline or regressed delta',
                'No pages',
                'No pages received',
                'No shadow baseline',
                'Non-real or restricted VMS publication',
                'Pagination cycle',
                'Pagination limit exceeded',
                'Publication regressed',
                'Redirect refused',
                'Regressed full publication',
                'Response too large',
                'Restricted group',
                'Restricted or test group',
                'Snapshot age',
                'Snapshot too old at completion',
                'Stale or invalid publication timestamp',
                'Unexpected pagination destination',
            }

            detail = str(exc)

            if isinstance(exc, ValueError) and detail in safe_errors:
                reason += ': ' + detail

            logging.warning('%s %s failed: %s',name,'shadow' if delta else 'full',reason)
            with db:
                if delta: db.execute('UPDATE shadow_meta SET last_error=? WHERE dataset=?',(reason,name))
                else: db.execute('INSERT OR REPLACE INTO failures VALUES(?,?,?)',(name,time.time(),reason))
            due[k]=time.time()+max(60,LIVE[name] if delta else JOBS[name][2])
            if code in (429,401,403):
                retry=exc.headers.get('Retry-After','') if getattr(exc,'headers',None) else ''
                blocked=time.time()+max(120 if code==429 else 300,int(retry) if retry.isdigit() else 0)
                for pending in jobs: due[pending]=blocked
                jobs.clear()

if __name__=='__main__': main()
