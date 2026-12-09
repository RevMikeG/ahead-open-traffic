"""Private compact development API, not suitable for navigation decisions."""
import argparse, gzip, hashlib, json, math, time, sqlite3
from http.server import HTTPServer
from urllib.parse import urlsplit, parse_qs
from nh_read_api import Handler, document, PREFIX, ROUTES
from nh_api import enum

MOBILE={PREFIX+'mobile.'+r[len(PREFIX):]:r for r in ROUTES}

def bbox(query):
    p=parse_qs(query,strict_parsing=True,keep_blank_values=True)
    if set(p)!={'bbox'} or len(p['bbox'])!=1: raise ValueError('bbox required')
    b=tuple(map(float,p['bbox'][0].split(',')))
    if len(b)!=4 or not all(map(math.isfinite,b)): raise ValueError('invalid bbox')
    w,s,e,n=b
    if not (-180<=w<e<=180 and -90<=s<n<=90 and e-w<=4 and n-s<=4): raise ValueError('bbox bounds or span invalid')
    return b

def overlaps(g,b):
    xy=g.get('coordinates',[])
    if g.get('type')=='Point': xy=[xy]
    elif g.get('type')!='LineString': return False
    if not xy or any(len(p)!=2 or not all(math.isfinite(v) for v in p) for p in xy): return False
    w,s,e,n=b
    # Conservative segment bounding boxes: retain whole geometry, never clip or join roads.
    return any(min(a[0],c[0])<=e and max(a[0],c[0])>=w and min(a[1],c[1])<=n and max(a[1],c[1])>=s for a,c in zip(xy,xy[1:] or xy))

def compact(name,r,b,now):
    if name=='dvms':
        if r.get('working_status')!='working' or not r.get('messages') or not r.get('coordinates') or not overlaps({'type':'Point','coordinates':r['coordinates']},b): return None
        return {k:r.get(k) for k in ('id','coordinates','direction','roads','messages','vms_type')}
    status=r.get('status'); start=r.get('start'); end=r.get('end')
    if status not in ('active','planned') or (end is not None and end<=now): return None
    if name.startswith(('speed','closures')):
        if start is None or (status=='active' and start>now) or (status=='planned' and start>now+86400): return None
    if name.startswith('speed') and (not r.get('speed_mph') or r.get('compliance') not in ('mandatory','advisory')): return None
    locs=[]
    for loc in r.get('locations',[]):
        g=loc['geometry']
        if not overlaps(g,b): continue
        refs=[]
        for ref in loc.get('linear_references',[]):
            code=ref.get('linearElement',{}).get('locLinearElementByCode',{})
            refs.append({'road':code.get('roadName'),'direction':ref.get('directionOnLinearSection',ref.get('directionAtPoint')),'relative_direction':ref.get('directionRelativeOnLinearSection',ref.get('directionRelativeAtPoint')),'link_id':code.get('linearElementIdentifier'),'link_type':code.get('linearElementByCodeExtensionG',{}).get('linearElementType')})
        desc=loc.get('description',{})
        locs.append({'geometry':g,'references':refs,'description':desc.get('locationDescription'),'carriageways':desc.get('carriageway',[])})
    if not locs: return None
    out={k:r.get(k) for k in ('id','version','status','start','end','validity')}; out['locations']=locs
    raw=r.get('source_record',{})
    if name.startswith('speed'): out.update(speed_mph=r['speed_mph'],compliance=r['compliance'],signal=raw.get('speedManagementExtensionG'))
    elif name.startswith('closures'): out.update(management_type=enum(raw.get('roadOrCarriagewayOrLaneManagementType')),restrictions=raw.get('roadOrCarriagewayOrLaneManagementExtensionG'),comments=raw.get('generalPublicComment',[]))
    else: out.update(type=raw.get('type'),name=raw.get('name'),description=raw.get('description'))
    return out

def mobile_document(db,route,b,now=None):
    now=time.time() if now is None else now
    code,d=document(db,MOBILE[route],now)
    d.pop('generated_at',None); d['bbox']=b; d['schema_version']=1; d['mode']='compact-authoritative-development'
    for name,entry in d['datasets'].items():
        entry.pop('age_seconds',None); entry.pop('query',None)
        items=[x for r in entry.get('items',[]) if (x:=compact(name,r,b,now)) is not None] if code==200 else []
        entry.update(items=items,records=len(items))
    return code,d

def accepts_gzip(value):
    for part in value.lower().split(','):
        token,*params=part.strip().split(';')
        if token.strip()=='gzip':
            try: return all(float(p.split('=',1)[1])>0 for p in params if p.strip().startswith('q='))
            except ValueError: return False
    return False

class CompactHandler(Handler):
    def do_GET(self):
        u=urlsplit(self.path)
        if u.path not in MOBILE: return super().do_GET()
        try: b=bbox(u.query)
        except ValueError: self.send_error(400,'Expected bbox=west,south,east,north; maximum span 4 degrees'); return
        try:
            code,d=mobile_document(self.server.database,u.path,b)
            data=json.dumps(d,allow_nan=False,separators=(',',':'),sort_keys=True).encode()
        except (sqlite3.Error,ValueError,TypeError,OSError,KeyError):
            code=503; data=b'{"error":"data unavailable","private":true,"navigation_eligible":false,"redistribution_allowed":false}'
        zipped=accepts_gzip(self.headers.get('Accept-Encoding',''))
        if zipped: data=gzip.compress(data,compresslevel=5,mtime=0)
        tag='"'+hashlib.sha256(data).hexdigest()+'"'
        matches=[t.strip().removeprefix('W/') for t in self.headers.get('If-None-Match','').split(',')]
        unchanged=code==200 and (tag in matches or '*' in matches)
        self.send_response(304 if unchanged else code)
        self.send_header('Cache-Control','private, no-cache, must-revalidate' if code==200 else 'no-store')
        self.send_header('Vary','Accept-Encoding'); self.send_header('Content-Type','application/json')
        if code==200: self.send_header('ETag',tag)
        if not unchanged:
            if zipped: self.send_header('Content-Encoding','gzip')
            self.send_header('Content-Length',str(len(data)))
        self.end_headers()
        if not unchanged: self.wfile.write(data)

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--database',default='data/nh-api/persistent/state.sqlite3'); p.add_argument('--port',type=int,default=8771); a=p.parse_args()
    server=HTTPServer(('127.0.0.1',a.port),CompactHandler); server.database=a.database
    print(f'Private compact NH API on 127.0.0.1:{a.port}',flush=True); server.serve_forever()
