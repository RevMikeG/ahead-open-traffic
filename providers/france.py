"""Bison Futé / DIR real-time events, non-concession national road network."""
from urllib.request import Request, urlopen
from .datex2 import parse
import gzip
from io import BytesIO

URL = 'https://transport.data.gouv.fr/resources/79173/download'
LIMIT = 64 * 1024 * 1024
ATTRIBUTION = 'Source: Bison Futé / Directions Interdépartementales des Routes, transport.data.gouv.fr, Licence Ouverte 2.0; normalised by Ahead'
LICENSE_URL = 'https://www.etalab.gouv.fr/licence-ouverte-open-licence/'

def read_xml(response):
    encoding = response.headers.get('Content-Encoding', '').strip().lower()
    if encoding not in ('', 'identity', 'gzip'):
        raise ValueError('Unsupported content encoding: ' + encoding)
    raw = response.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError('French response too large')
    if encoding == 'gzip' or raw.startswith(b'\x1f\x8b'):
        with gzip.GzipFile(fileobj=BytesIO(raw)) as stream:
            raw = stream.read(LIMIT + 1)
        if len(raw) > LIMIT:
            raise ValueError('Decompressed French response too large')
    return raw

def fetch(now):
    req = Request(URL, headers={'User-Agent': 'AheadOpenTraffic/0.1', 'Accept': 'application/xml, text/xml, */*', 'Accept-Encoding': 'gzip'})
    with urlopen(req, timeout=60) as response:
        raw = read_xml(response)
    return parse(raw, now, 'FR', 'bison-fute', ATTRIBUTION, 'Etalab-2.0', LICENSE_URL)
