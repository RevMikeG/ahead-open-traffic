"""Version-exact NTIS road references. No fabricated road geometry."""
import math
import re
import sqlite3
from pathlib import Path
from functools import lru_cache

VERSION = re.compile(r'^[0-9]+(?:\.[0-9]+)+$')

class ReferenceResolver:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.connections = {}

    def close(self):
        self.lookup.cache_clear()
        for db in self.connections.values():
            db.close()
        self.connections.clear()

    def database(self, version):
        if not VERSION.fullmatch(version):
            return None
        if version not in self.connections:
            path = self.directory / (version + '.sqlite3')
            if not path.is_file():
                return None
            db = sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True)
            db.row_factory = sqlite3.Row
            row = db.execute("SELECT value FROM metadata WHERE key='version'").fetchone()
            if row is None or row[0] != version:
                db.close()
                return None
            self.connections[version] = db
        return self.connections[version]

    @lru_cache(maxsize=65536)
    def lookup(self, version, table, ident):
        db = self.database(version)
        if db is None:
            return None
        rows = db.execute("""SELECT DISTINCT name,lat,lon,road,direction,from_node,to_node,
            start_node,in_link_direction,openlr,link_id,link_version,referent_node,chainage
            FROM refs WHERE version=? AND table_id=? AND id=? LIMIT 2""",
            (version,table,ident.lower())).fetchall()
        # Ambiguous duplicate IDs are not resolved by choosing an arbitrary row.
        return dict(rows[0]) if len(rows)==1 else None

    def oriented_link(self, version, ident, start_id):
        # Filter before limiting results. Never select an arbitrary duplicate.
        db = self.database(version)
        if db is None or not start_id:
            return None
        rows = db.execute("""SELECT DISTINCT name,lat,lon,road,direction,from_node,to_node,
            start_node,in_link_direction,openlr,link_id,link_version,referent_node,chainage
            FROM refs WHERE version=? AND table_id='NTIS_Network_Links' AND id=?
            AND start_node=? AND from_node=? AND lower(in_link_direction)='true'
            AND road IS NOT NULL AND road<>'' AND direction IS NOT NULL AND direction<>''
            LIMIT 2""", (version, ident.lower(), start_id, start_id)).fetchall()
        return dict(rows[0]) if len(rows)==1 else None

    def reverse_candidate(self, version, ident, start_id):
        """Private diagnostic only; do not confirm reverse-link semantics."""
        db = self.database(version)
        if db is None or not start_id:
            return None
        rows = db.execute("""SELECT DISTINCT name,lat,lon,road,direction,from_node,to_node,
            start_node,in_link_direction,openlr,link_id,link_version,referent_node,chainage
            FROM refs WHERE version=? AND table_id='NTIS_Network_Links' AND id=? LIMIT 3""",
            (version, ident.lower())).fetchall()
        if len(rows)!=2:
            return None
        reverse=[r for r in rows if (r['in_link_direction'] or '').lower()=='false']
        forward=[r for r in rows if (r['in_link_direction'] or '').lower()=='true']
        if len(reverse)!=1 or len(forward)!=1:
            return None
        r,f=reverse[0],forward[0]
        opposite={'northBound':'southBound','southBound':'northBound',
                  'eastBound':'westBound','westBound':'eastBound',
                  'clockwise':'anticlockwise','anticlockwise':'clockwise'}
        if not (r['start_node']==r['from_node']==start_id==f['to_node']
                and r['to_node'] and r['to_node']!=start_id
                and r['to_node']==f['from_node']==f['start_node']
                and r['road'] and r['road']==f['road']
                and opposite.get(r['direction'])==f['direction']
                and r['direction'] in opposite
                and r['openlr'] and f['openlr'] and r['openlr']!=f['openlr']):
            return None
        return {'road':r['road'],'direction':r['direction'],
                'status':'reverse_orientation_provisional'}

    def resolve(self, location):
        ref=location.get('reference',{})
        version,ident=ref.get('version',''),ref.get('id','')
        result={'model_version':version,'link_id':ident,'status':'unresolved'}
        start=location.get('start_node',{})
        start_id=start.get('id','').lower()
        link=self.lookup(version,'NTIS_Network_Links',ident)
        if link is None and start.get('version')==version and start_id:
            link=self.oriented_link(version,ident,start_id)
        if link is None:
            if start.get('version')==version and start_id:
                candidate=self.reverse_candidate(version,ident,start_id)
                if candidate is not None:
                    # Keep the public/private API's existing unresolved status.
                    # The provisional evidence is for local evaluation only.
                    result['reverse_candidate']=candidate
            return result
        result.update(status='link_resolved',road=link['road'],road_name=link['name'],
                      direction=link['direction'],openlr=link['openlr'])
        # Confirm source direction only when explicit versioned start node
        # agrees with the oriented reference. This is not GPS road matching.
        if (start.get('version')==version and start_id and
            start_id==link['start_node']==link['from_node'] and
            (link['in_link_direction'] or '').lower()=='true' and link['direction']):
            result['status']='source_direction_confirmed'
        a,b=location.get('start_chainage'),location.get('end_chainage')
        if all(isinstance(v,(int,float)) and math.isfinite(v) for v in (a,b)) and 0<=a<=b:
            result['start_chainage']=a
            result['end_chainage']=b
        for key in ('from_node','to_node'):
            node=self.lookup(version,'NTIS_Network_Nodes',link[key])
            if node and node['lat'] is not None and node['lon'] is not None:
                result[key]={'id':link[key],'coordinates':[node['lon'],node['lat']]}
        return result
