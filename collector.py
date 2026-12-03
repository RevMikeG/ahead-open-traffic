import argparse
import gzip
import json
import logging
import os
from pathlib import Path
from datetime import datetime, timezone, timedelta
import time
from providers import finland, netherlands, france, germany

PROVIDERS = {'FI': finland, 'NL': netherlands, 'FR': france, 'DE': germany}
DEFAULT_PROVIDERS = ('FI', 'NL', 'FR')

TTL = 900

def atomic(path, data):
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_bytes(data)
    os.replace(tmp, path)

def publish(directory, country, incidents, now, source_time=None, source_expiry=None):
    expiry = now + timedelta(seconds=TTL)
    if source_expiry is not None:
        expiry = min(expiry, source_expiry)
    doc = {'schema_version': 1, 'country': country, 'generated_at': now.isoformat(), 'expires_at': expiry.isoformat(), 'incidents': incidents}
    if source_time is not None:
        doc['source_published_at'] = source_time.isoformat()
    raw = json.dumps(doc, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()
    atomic(directory / (country + '.json.gz'), gzip.compress(raw, mtime=0))
    atomic(directory / (country + '.json'), raw)

def cycle(directory, countries=None):
    success = True
    for country in countries or DEFAULT_PROVIDERS:
        now = datetime.now(timezone.utc)
        try:
            provider = PROVIDERS[country]
            if hasattr(provider, 'fetch_snapshot'):
                incidents, source_time, source_expiry = provider.fetch_snapshot(now)
                publish(directory, country, incidents, now, source_time, source_expiry)
            else:
                incidents = provider.fetch(now)
                publish(directory, country, incidents, now)
            logging.info('%s: %d incidents published locally', country, len(incidents))
        except Exception:
            logging.exception('%s fetch failed; previous snapshot retains original expiry', country)
            success = False
    return success

def main():
    p = argparse.ArgumentParser()
    p.add_argument('--once', action='store_true')
    p.add_argument('--country', choices=sorted(DEFAULT_PROVIDERS), action='append')
    p.add_argument('--output', default='data')
    p.add_argument('--interval', type=int, default=300)
    args = p.parse_args()
    if args.interval < 300:
        p.error('Minimum interval is 300 seconds')
    logging.basicConfig(level=logging.INFO)
    directory = Path(args.output)
    directory.mkdir(parents=True, exist_ok=True)
    while True:
        success = cycle(directory, args.country)
        if args.once:
            return 0 if success else 1
        time.sleep(args.interval)

if __name__ == '__main__':
    raise SystemExit(main())
