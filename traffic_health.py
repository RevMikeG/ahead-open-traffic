"""Aggregate operational health only. No traffic payloads, credentials or identifiers."""
import argparse
from contextlib import closing
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import sqlite3
import subprocess
import time
from urllib.request import urlopen
from zoneinfo import ZoneInfo
import private_feed

def ro(path):
    db=sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=2)
    db.execute("PRAGMA query_only=ON")
    return db

def active(unit):
    try:
        return subprocess.run(["systemctl","is-active","--quiet",unit+".service"],
                              timeout=3,check=False).returncode==0
    except (OSError,subprocess.TimeoutExpired):
        return False

def age(now,stamp):
    return max(0,int(now-stamp)) if stamp is not None else None

def label(value):
    return "Unknown" if value is None else f"{value} s" if value<120 else f"{value//60} min"

def status(checks,warnings):
    return "UNHEALTHY" if not all(checks) else "DEGRADED" if any(warnings) else "HEALTHY"

def ntis(data,now):
    directory=data/"ntis"
    receiver=active("ahead-ntis")
    processor=active("ahead-ntis-processor")
    result={"status":"UNHEALTHY","receiver":"Running" if receiver else "Stopped",
            "processor":"Running" if processor else "Stopped"}
    try:
        feeds=private_feed.health(directory,now)
        with closing(ro(directory/"inbox.sqlite3")) as db:
            pending,oldest=db.execute("SELECT COUNT(*),MIN(received) FROM ntis_work WHERE status='pending'").fetchone()
            errors=db.execute("SELECT COUNT(*) FROM ntis_work WHERE status='error' AND received>=?",(now-3600,)).fetchone()[0]
            latest=db.execute("SELECT MAX(received) FROM inbox").fetchone()[0]
            refresh=dict(db.execute("SELECT kind,MAX(received) FROM ntis_work WHERE full_refresh=1 AND status='done' GROUP BY kind"))
        snapshots={}
        for key,name,field in [("events","GB.private.json","incidents"),("signals","GB.signals.private.json","signals")]:
            try:
                doc=private_feed.read_doc(directory/name,now)
                snapshots[key]=isinstance(doc.get(field),list)
                result[field]=len(doc[field]) if snapshots[key] else None
            except (OSError,ValueError,KeyError,TypeError):
                snapshots[key]=False
                result[field]=None
        events=feeds["events"]
        signals=feeds["signals"]
        result.update(events="Fresh" if events["fresh"] else "Stale",
                      vss="Fresh" if signals["fresh"] else "Stale",
                      events_age=label(age(now,events["last_receipt"])),
                      vss_age=label(age(now,signals["last_receipt"])),
                      last_received=label(age(now,latest)),pending=pending,
                      oldest_pending=label(age(now,oldest)),recent_errors=errors,
                      event_refresh_age=label(age(now,refresh.get("SituationPublication"))),
                      vss_refresh_age=label(age(now,refresh.get("VmsPublication"))),
                      snapshots="Fresh" if all(snapshots.values()) else "Unavailable",
                      status=status([receiver,processor],[not events["fresh"],not signals["fresh"],
                           not all(snapshots.values()),errors>0,oldest is not None and now-oldest>180]))
    except (OSError,sqlite3.Error,ValueError,KeyError,TypeError):
        result["detail"]="Monitoring data unavailable"
    return result

def street(data,now):
    directory=data/"streetmanager"
    receiver=active("ahead-streetmanager")
    processor=active("ahead-streetmanager-live")
    api=active("ahead-streetmanager-api")
    result={"status":"UNHEALTHY","receiver":"Running" if receiver else "Stopped",
            "processor":"Running" if processor else "Stopped","api":"Unavailable"}
    try:
        with urlopen("http://127.0.0.1:8770/health",timeout=3) as response:
            health=json.loads(response.read(65537))
        f=health["freshness"]
        api_ok=health.get("status")=="ok" and health.get("database_available") is True
        result["api"]="Online" if api_ok else "Unavailable"
        with closing(ro(directory/"inbox.sqlite3")) as db:
            pending,oldest=db.execute("SELECT COUNT(*),MIN(received) FROM inbox WHERE processed=0 AND message_type='Notification'").fetchone()
            errors=db.execute("SELECT COUNT(*) FROM inbox WHERE processed=2 AND received>=?",(now-3600,)).fetchone()[0]
            latest=db.execute("SELECT MAX(received) FROM inbox WHERE message_type='Notification'").fetchone()[0]
        confirmed={s["topic"] for s in f["subscriptions"] if s["status"]=="confirmed"}
        count=len(confirmed & {"prod-permit-topic","prod-activity-topic"})
        with closing(ro(directory/"production.sqlite3")) as db:
            meta=dict(db.execute("SELECT key,value FROM operational_metadata"))
        today=datetime.fromtimestamp(now,ZoneInfo("Europe/London")).date()
        index_ok=meta.get("index_mode")=="daily_default_v1" and datetime.fromisoformat(meta["last_refresh"]).astimezone(ZoneInfo("Europe/London")).date()==today
        result.update(subscriptions=f"{count}/2",last_received=label(age(now,latest)),
                      last_processed=label(f["notification_age_seconds"]),
                      pending=pending,oldest_pending=label(age(now,oldest)),recent_errors=errors,
                      spatial_index="Current" if index_ok else "Stale",
                      status=status([receiver,processor,api,api_ok],[count!=2,f["mode"]!="live_receiving",
                          not index_ok,errors>0,oldest is not None and now-oldest>120]))
    except (OSError,sqlite3.Error,ValueError,KeyError,TypeError):
        result["detail"]="Monitoring data unavailable"
    return result

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--bind",default="127.0.0.1")
    p.add_argument("--port",type=int,default=8772)
    p.add_argument("--data",type=Path,default=Path("data"))
    args=p.parse_args()
    cache={}
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path not in ("/ntis","/streetmanager","/ntis/check","/streetmanager/check"):
                self.send_error(404)
                return
            name=self.path.split("/")[1]
            now=time.time()
            stamp,doc=cache.get(name,(0,None))
            if doc is None or now-stamp>=30:
                doc=(ntis if name=="ntis" else street)(args.data,now)
                cache[name]=(now,doc)
            code=503 if self.path.endswith("/check") and doc["status"]!="HEALTHY" else 200
            raw=json.dumps(doc).encode()
            self.send_response(code)
            self.send_header("Content-Type","application/json")
            self.send_header("Cache-Control","no-store")
            self.send_header("Content-Length",str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        def log_message(self,*args):
            pass
    with HTTPServer((args.bind,args.port),Handler) as server:
        server.serve_forever()

if __name__=="__main__":
    main()
