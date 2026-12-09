#!/usr/bin/env python3
"""Loopback-only private development API; never serves shadow records."""
import argparse, json, sqlite3, time, math
from pathlib import Path
from http.server import HTTPServer, BaseHTTPRequestHandler
from nh_worker import JOBS
from nh_api import ATTR

PREFIX='/v1/countries/GB.'
ROUTES={PREFIX+'vms.json':('dvms',), PREFIX+'speeds.json':('speed-planned','speed-unplanned'), PREFIX+'closures.json':('closures-planned','closures-unplanned'), PREFIX+'infrastructure.json':('emergency-areas','emergency-telephones','bus-stops')}
HEALTH=PREFIX+'nh.health.json'

def document(path, route, now=None):
    now=time.time() if now is None else now
    result={'private':True,'navigation_eligible':False,'redistribution_allowed':False,'attribution':ATTR,'mode':'full-authoritative-development','generated_at':now,'datasets':{}}
    names=tuple(JOBS) if route==HEALTH else ROUTES[route]
    db=sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro',uri=True,timeout=5)
    try:
        db.execute('PRAGMA query_only=ON'); db.execute('BEGIN')
        for name in names:
            ttl=JOBS[name][3]
            row=db.execute('SELECT started,finished,publication,pages,count,query FROM datasets WHERE name=?',(name,)).fetchone()
            failure=db.execute('SELECT at FROM failures WHERE name=?',(name,)).fetchone()
            entry={'status':'missing','max_age_seconds':ttl,'records':0}
            result['datasets'][name]=entry
            if row:
                started,finished,pub,pages,count,query=row
                valid=all(isinstance(x,(int,float)) and math.isfinite(x) for x in (started,finished,pub)) and started<=finished and max(finished,pub)<=now+120
                age=max(0,now-min(finished,pub)) if valid else None
                status='invalid' if not valid else 'stale' if age>ttl else 'degraded' if failure else 'fresh'
                entry.update(status=status,age_seconds=round(age,1) if age is not None else None,last_success=finished,publication=pub,pages=pages,stored_records=count,query=json.loads(query))
                if status=='fresh' and route!=HEALTH:
                    records=[json.loads(b) for (b,) in db.execute('SELECT body FROM records WHERE dataset=? ORDER BY id',(name,))]
                    if len(records)!=count: entry['status']='invalid'
                    else: entry.update(records=len(records),items=records)
            if route!=HEALTH: entry.setdefault('items',[])
        result['complete']=all(e['status']=='fresh' for e in result['datasets'].values())
        return (200 if result['complete'] else 503),result
    finally: db.close()

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path not in ROUTES and self.path!=HEALTH:
            self.send_error(404); return
        try:
            code,body=document(self.server.database,self.path)
            data=json.dumps(body,allow_nan=False,separators=(',',':')).encode()
        except (sqlite3.Error,ValueError,TypeError,OSError):
            code=503; data=b'{"error":"authoritative database unavailable","private":true,"navigation_eligible":false,"redistribution_allowed":false}'
        self.send_response(code); self.send_header('Content-Type','application/json'); self.send_header('Cache-Control','no-store'); self.send_header('Content-Length',str(len(data))); self.end_headers(); self.wfile.write(data)
    def log_message(self,fmt,*args): pass

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--database',default='data/nh-api/persistent/state.sqlite3'); p.add_argument('--port',type=int,default=8771); a=p.parse_args()
    server=HTTPServer(('127.0.0.1',a.port),Handler); server.database=a.database; server.timeout=5
    print(f'Private NH API listening on 127.0.0.1:{a.port}',flush=True); server.serve_forever()
