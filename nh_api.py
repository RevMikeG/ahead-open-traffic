#!/usr/bin/env python3
"""Private National Highways development collector; no navigation/public output."""
import argparse, datetime as dt, json, math, os, pathlib, tempfile, time
import urllib.request as ur
from urllib.parse import urlsplit, urljoin, urlencode, parse_qsl

HOST='api.data.nationalhighways.co.uk'
ATTR='Powered by National Highways’ Transport Data Feeds'
ROUTES={'dvms':'/dvms/v1.0/vms','closures':'/roads/v2.0/closures','speed':'/sma/v1.0/speedManagedAreas','features':'/rlf/v1.0/roadLimitsAndFeatures'}
class NoRedirect(ur.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs): raise ValueError('Redirect refused')

def enum(v):
    if isinstance(v,dict): v=v.get('extendedValueG') or v.get('value')
    return v.strip() if isinstance(v,str) else None

def stamp(v):
    try:
        t=dt.datetime.fromisoformat(v.replace('Z','+00:00'))
        return t.timestamp() if t.tzinfo else None
    except (ValueError,TypeError,AttributeError,OverflowError): return None

def unrestricted(h): return h.get('informationStatus')=='real' and h.get('confidentiality')=='noRestriction'

def coords(lat,lon):
    if any(type(x) not in (int,float) or not math.isfinite(x) for x in (lat,lon)): return None
    return [lon,lat] if 49<=lat<=56.5 and -7<=lon<=2.5 else None

def locations(loc):
    group=loc.get('locLocationGroupByList')
    if group:
        for part in group.get('locationContainedInGroup',[]): yield from locations(part)
        return
    linear=loc.get('locLinearLocation',{})
    point=loc.get('locPointLocation',{})
    g=linear.get('gmlLineString',{}).get('locGmlLineString',{})
    geometry=None
    if g.get('srsName') in ('EPSG::4326','ESPG::4326') and g.get('srsDimension')==2:
        try:
            nums=list(map(float,g['posList'].split()))
            pairs=[coords(a,b) for a,b in zip(nums[::2],nums[1::2])]
            if len(nums)%2==0 and len(pairs)>=2 and all(pairs): geometry={'type':'LineString','coordinates':pairs}
        except (ValueError,KeyError,TypeError): pass
    elif point:
        c=point.get('pointByCoordinates',{}).get('pointCoordinates',{})
        xy=coords(c.get('latitude'),c.get('longitude'))
        if xy: geometry={'type':'Point','coordinates':xy}
    if geometry:
        yield {'geometry':geometry,'linear_references':loc.get('locSingleRoadLinearLocation',{}).get('linearWithinLinearElement',point.get('pointAlongLinearElement',[])), 'description':(linear or point).get('supplementaryPositionalDescription',{})}

def normalise(kind,p):
    if kind=='dvms':
        if not unrestricted(p.get('headerInformation',{})): raise ValueError('Non-real or restricted VMS publication')
        for c in p['vmsControllerStatus']:
            ref=c['vmsControllerReference']['idG']
            for entry in c['vmsStatus']:
                s=entry['vmsStatus']; ext=s.get('vmsStatusExtensionG',{}); loc=ext.get('vmsLocation',{}).get('locPointLocation',{})
                co=loc.get('pointByCoordinates',{}).get('pointCoordinates',{}); desc=loc.get('supplementaryPositionalDescription',{})
                messages=[]
                if enum(s.get('workingStatus'))=='working':
                    for m in sorted(s.get('vmsMessage',[]),key=lambda x:x['messageIndex']):
                        msg=m['vmsMessage']; pages=[]
                        for a in sorted(msg.get('displayAreaSettings',[]),key=lambda x:x['displayAreaIndex']):
                            lines=a['displayAreaSettings'].get('vmsTextDisplay',{}).get('textLine',[])
                            lines=[l['textLine']['textLine'] for l in sorted(lines,key=lambda x:x['lineIndex'])]
                            if any(t.strip() for t in lines): pages.append(lines)
                        if pages: messages.append({'pages':pages,'time_last_set':stamp(msg.get('timeLastSet')),'types':msg.get('messageInformationType',[])})
                yield {'id':f'{ref}:{entry["vmsIndex"]}','working_status':enum(s.get('workingStatus')),'coordinates':coords(co.get('latitude'),co.get('longitude')),'direction':enum(desc.get('supplementaryPositionalDescriptionExtensionG',{}).get('direction')),'roads':[r.get('roadName') for r in desc.get('roadInformation',[])],'messages':messages,'vms_type':enum(ext.get('vmsType'))}
    else:
        for group in p['limitOrFeature' if kind=='features' else 'situation']:
            if not unrestricted(group.get('headerInformation',{})): continue
            records=group['limitOrFeatureRecord'] if kind=='features' else [w['sitSpeedManagement' if kind=='speed' else 'sitRoadOrCarriagewayOrLaneManagement'] for w in group['situationRecord']]
            for r in records:
                v=r.get('validity',{}); times=v.get('validityTimeSpecification',{})
                item={'id':r['idG'],'version':r.get('versionG'),'status':enum(v.get('validityStatus')),'start':stamp(times.get('overallStartTime')),'end':stamp(times.get('overallEndTime')),'validity':v,'locations':list(locations(r.get('locationReference',{}))), 'source_record':r}
                if kind=='speed':
                    kph=r.get('temporarySpeedLimit'); mph=kph/1.609344 if type(kph) in (int,float) and math.isfinite(kph) else None
                    item.update(speed_mph=round(mph,2) if mph is not None and mph>0 else None,compliance=enum(r.get('complianceOption')))
                yield item

class Client:
    def __init__(self,key): self.key=key; self.opener=ur.build_opener(NoRedirect()); self.last=None
    def pages(self,kind,params):
        path=ROUTES[kind]; url='https://'+HOST+path+('?' + urlencode(params) if params else ''); seen=set()
        for _ in range(500):
            u=urlsplit(url)
            if u.scheme!='https' or u.netloc!=HOST or u.path!=path or u.fragment: raise ValueError('Unexpected pagination destination')
            if url in seen: raise ValueError('Pagination cycle')
            seen.add(url)
            if self.last is not None: time.sleep(max(0,7-(time.monotonic()-self.last)))
            self.last=time.monotonic()
            req=ur.Request(url,headers={'Ocp-Apim-Subscription-Key':self.key,'X-Response-MediaType':'application/json','X-Data-Format':'DATEXII','Accept':'application/json'})
            with self.opener.open(req,timeout=60) as response:
                raw=response.read(32*1024**2+1); nxt=response.headers.get('x-next')
            if len(raw)>32*1024**2: raise ValueError('Response too large')
            p=json.loads(raw)['D2Payload']; t=stamp(p.get('publicationTime'))
            if t is None or not -120<=time.time()-t<=180: raise ValueError('Stale or invalid publication timestamp')
            yield p
            if not nxt: return
            url=urljoin(url,nxt)
        raise ValueError('Pagination limit exceeded')

def atomic(path,doc):
    fd,tmp=tempfile.mkstemp(dir=path.parent,prefix='.nh-')
    try:
        with os.fdopen(fd,'w') as f: json.dump(doc,f,allow_nan=False); f.flush(); os.fsync(f.fileno())
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)

def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--data',type=pathlib.Path,default=pathlib.Path('data/nh-api/development')); p.add_argument('--key-file',type=pathlib.Path,default=pathlib.Path.home()/'.config/ahead-open-traffic/nh-api-key'); p.add_argument('--samples',type=pathlib.Path); a=p.parse_args(); os.umask(0o077); a.data.mkdir(parents=True,exist_ok=True)
    now=dt.datetime.now(dt.timezone.utc); fmt=lambda t:t.strftime('%Y-%m-%dT%H:%M:%S'); window={'startDateTime':fmt(now-dt.timedelta(hours=24)),'endDateTime':fmt(now)}
    jobs=[('dvms','dvms',{}),('closures-planned','closures',{'closureType':'planned'}),('closures-unplanned','closures',{'closureType':'unplanned',**window}),('speed-planned','speed',{'speedRestrictionType':'planned'}),('speed-unplanned','speed',{'speedRestrictionType':'unplanned',**window})]+[(n,'features',{'limitOrFeatureType':v}) for n,v in [('emergency-areas','emergencyArea'),('emergency-telephones','emergencyTelephone'),('bus-stops','busStop')]]
    client=None if a.samples else Client(a.key_file.read_text().strip()); failed=False
    for name,kind,params in jobs:
        try:
            started=time.time(); records={}; pages=0
            source=[json.loads((a.samples/(name+'.json')).read_text())['D2Payload']] if a.samples else client.pages(kind,params)
            for page in source:
                pages+=1
                for r in normalise(kind,page):
                    if r['id'] in records and records[r['id']]!=r: raise ValueError('Conflicting duplicate record')
                    records[r['id']]=r
            atomic(a.data/(name+'.json'),{'private':True,'navigation_eligible':False,'redistribution_allowed':False,'attribution':ATTR,'sample_only':bool(a.samples),'complete_query':not bool(a.samples),'retrieval_started':started,'retrieval_finished':time.time(),'query':params,'records':list(records.values())})
            print(name,'pages=',pages,'records=',len(records),flush=True)
        except Exception as e:
            failed=True; print(name,'FAILED',type(e).__name__,getattr(e,'code',''),flush=True)
            if getattr(e,'code',None)==429: break
    return int(failed)
if __name__=='__main__': raise SystemExit(main())
