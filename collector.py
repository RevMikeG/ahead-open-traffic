import argparse
import gzip
import json
import logging
import os
from pathlib import Path
from datetime import datetime, timezone, timedelta
import time
from providers import finland

TTL = 900

def atomic(path, data):
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_bytes(data)
    os.replace(tmp, path)

def publish(directory, country, incidents, now):
    doc = {'schema_version': 1, 'country': country, 'generated_at': now.isoformat(), 'expires_at': (now + timedelta(seconds=TTL)).isoformat(), 'incidents': incidents}
    raw = json.dumps(doc, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()
    atomic(directory / (country + '.json.gz'), gzip.compress(raw, mtime=0))
    atomic(directory / (country + '.json'), raw)

def cycle(directory):
    now = datetime.now(timezone.utc)
    try:
        incidents = finland.fetch(now)
        publish(directory, 'FI', incidents, now)
        logging.info('FI: %d incidents published locally', len(incidents))
        return True
    except Exception:
        logging.exception('FI fetch failed; previous snapshot retains original expiry')
        return False

def main():
    p = argparse.ArgumentParser()
    p.add_argument('--once', action='store_true')
    p.add_argument('--output', default='data')
    p.add_argument('--interval', type=int, default=300)
    args = p.parse_args()
    if args.interval < 300:
        p.error('Minimum interval is 300 seconds')
    logging.basicConfig(level=logging.INFO)
    directory = Path(args.output)
    directory.mkdir(parents=True, exist_ok=True)
    while True:
        success = cycle(directory)
        if args.once:
            return 0 if success else 1
        time.sleep(args.interval)

if __name__ == '__main__':
    raise SystemExit(main())
