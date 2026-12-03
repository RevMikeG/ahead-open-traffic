"""Bison Futé / DIR hourly incident snapshot, non-concession national road network."""
from urllib.request import Request, urlopen
from .datex2 import parse, first, value, timestamp, xml_root
from datetime import timedelta
import gzip
from io import BytesIO

URL = 'https://tipi.bison-fute.gouv.fr/bison-fute-ouvert/publicationsDIR/Evenementiel-DIR/grt/RRN/content.xml'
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

def fetch_snapshot(now):
    req = Request(URL, headers={'User-Agent': 'AheadOpenTraffic/0.1', 'Accept': 'application/xml, text/xml, */*', 'Accept-Encoding': 'gzip'})
    with urlopen(req, timeout=60) as response:
        raw = read_xml(response)
    root = xml_root(raw)
    publication = first(root, 'payloadPublication')
    if publication is None:
        raise ValueError('Missing French payload publication')
    published = timestamp(value(publication, 'publicationTime'))
    if published is None or published > now + timedelta(minutes=5) or now - published >= timedelta(minutes=75):
        raise ValueError('French snapshot missing valid recent publication time')
    items = parse(raw, now, 'FR', 'bison-fute', ATTRIBUTION, 'Etalab-2.0', LICENSE_URL)
    return items, published, published + timedelta(minutes=75)

def fetch(now):
    return fetch_snapshot(now)[0]
