"""Private bounded receiver telemetry. No headers, IPs or payloads."""
import json
import logging
import os
import threading
import time
from collections import Counter

KINDS = frozenset(("SituationPublication", "VmsPublication", "ElaboratedDataPublication",
    "keepalive", "MeasuredDataPublication", "PredefinedLocationsPublication", "MeasurementSiteTablePublication", "VmsTablePublication"))

class Monitor:
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.started = int(time.time())
        self.counts = Counter()
        self.feeds = {}
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.loop, daemon=True)

    def record(self, status, kind="unidentified", stored=None, publication=None, full_refresh=False):
        if kind not in KINDS:
            kind = "unidentified"
        now = int(time.time())
        with self.lock:
            self.counts[str(status)] += 1
            if status == 200:
                f = self.feeds.setdefault(kind, {"accepted":0,"new":0,"duplicate":0})
                f["accepted"] += 1
                if stored is not None:
                    f["new" if stored else "duplicate"] += 1
                if full_refresh:
                    f["full_refresh"] = f.get("full_refresh", 0) + 1
                    f["last_full_refresh_receipt"] = now
                f["last_receipt"] = now
                if stored:
                    f["last_new_receipt"] = now
                if publication is not None:
                    f["latest_publication"] = max(publication, f.get("latest_publication", publication))

    def snapshot(self):
        with self.lock:
            return {"private":True,"started_at":self.started,"generated_at":int(time.time()),
                    "http_responses":dict(self.counts),
                    "feeds":{k:dict(v) for k,v in self.feeds.items()}}

    def flush(self):
        data = self.snapshot()
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data,allow_nan=False))
        os.replace(tmp,self.path)
        return data

    def loop(self):
        previous = {}
        while not self.stop.is_set():
            try:
                data = self.flush()
                counts = data["http_responses"]
                delta = {k:v-previous.get(k,0) for k,v in counts.items() if v != previous.get(k,0)}
                logging.warning("NTIS HTTP responses last interval: %s", json.dumps(delta,sort_keys=True))
                previous = counts
            except OSError:
                logging.warning("NTIS telemetry write failed")
            self.stop.wait(60)

    def start(self):
        self.thread.start()

    def close(self):
        self.stop.set()
        self.thread.join()
        try:
            self.flush()
        except OSError:
            logging.warning("NTIS final telemetry write failed")
