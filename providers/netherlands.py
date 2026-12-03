"""NDW current traffic snapshot, experimental coordinate-only adapter."""
import gzip
from urllib.request import Request, urlopen
from .datex2 import parse

URL = 'https://opendata.ndw.nu/actueel_beeld.xml.gz'

def fetch(now):
    req = Request(URL, headers={'User-Agent':'AheadOpenTraffic/0.1'})
    limit = 64 * 1024 * 1024
    with urlopen(req, timeout=60) as response:
        with gzip.GzipFile(fileobj=response) as stream:
            raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError('NDW payload too large')
    return parse(raw, now, 'NL', 'ndw', 'Source: NDW, normalised by Ahead', 'CC0-1.0', 'https://creativecommons.org/publicdomain/zero/1.0/')
