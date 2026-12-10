import tempfile
import sqlite3
import unittest
from pathlib import Path
from ntis_resolve import ReferenceResolver

class ResolveTests(unittest.TestCase):
    def test_exact_version_and_direction(self):
        with tempfile.TemporaryDirectory() as d:
            db=sqlite3.connect(Path(d)/'149.254.sqlite3')
            db.executescript("""CREATE TABLE metadata(key,value);
            INSERT INTO metadata VALUES ('version','149.254');
            CREATE TABLE refs(version,table_id,id,name,lat,lon,road,direction,from_node,to_node,
              start_node,in_link_direction,openlr,link_id,link_version,referent_node,chainage);""")
            db.execute('INSERT INTO refs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                ('149.254','NTIS_Network_Links','link','A1 northbound',None,None,'A1','northBound',
                 'a','b','a','true','encoded','','','',None))
            db.commit()
            db.close()
            r=ReferenceResolver(d)
            self.addCleanup(r.close)
            loc={'reference':{'version':'149.254','id':'link'},'start_node':{'version':'149.254','id':'a'},
                 'start_chainage':0,'end_chainage':85}
            result=r.resolve(loc)
            self.assertEqual(result['status'],'source_direction_confirmed')
            self.assertEqual(result['road'],'A1')
            loc['start_node']['id']='b'
            self.assertEqual(r.resolve(loc)['status'],'link_resolved')
            loc['reference']['version']='149.255'
            self.assertEqual(r.resolve(loc)['status'],'unresolved')

    def test_duplicate_links_require_unique_explicit_orientation(self):
        with tempfile.TemporaryDirectory() as d:
            db=sqlite3.connect(Path(d)/'150.255.sqlite3')
            db.executescript("""CREATE TABLE metadata(key,value);
            INSERT INTO metadata VALUES ('version','150.255');
            CREATE TABLE refs(version,table_id,id,name,lat,lon,road,direction,from_node,to_node,
              start_node,in_link_direction,openlr,link_id,link_version,referent_node,chainage);""")
            north=('150.255','NTIS_Network_Links','link','A1 northbound',None,None,'A1','northBound',
                   'a','b','a','true','north','','','',None)
            south=('150.255','NTIS_Network_Links','link','A1 southbound',None,None,'A1','southBound',
                   'b','a','b','false','south','','','',None)
            db.executemany('INSERT INTO refs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',[north,south])
            db.commit()
            db.close()
            r=ReferenceResolver(d)
            try:
                loc={'reference':{'version':'150.255','id':'link'},
                     'start_node':{'version':'150.255','id':'a'}}
                self.assertIsNone(r.lookup('150.255','NTIS_Network_Links','link'))
                result=r.resolve(loc)
                self.assertEqual(result['status'],'source_direction_confirmed')
                self.assertEqual(result['direction'],'northBound')
                loc['start_node']['id']='b'
                reverse=r.resolve(loc)
                self.assertEqual(reverse['status'],'unresolved')
                self.assertEqual(reverse['reverse_candidate'], {
                    'road':'A1','direction':'southBound',
                    'status':'reverse_orientation_provisional'})
                self.assertNotIn('direction',reverse)
                loc['start_node']['version']='149.254'
                self.assertNotIn('reverse_candidate',r.resolve(loc))
                loc['start_node']['version']='150.255'
                loc['start_node']['id']='a'
                loc['start_node']['version']='149.254'
                self.assertEqual(r.resolve(loc)['status'],'unresolved')
                loc.pop('start_node')
                self.assertEqual(r.resolve(loc)['status'],'unresolved')
            finally:
                r.close()
            db=sqlite3.connect(Path(d)/'150.255.sqlite3')
            conflicting=list(north)
            conflicting[12]='different-openlr'
            db.execute('INSERT INTO refs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',conflicting)
            db.commit()
            db.close()
            r=ReferenceResolver(d)
            try:
                loc['start_node']={'version':'150.255','id':'a'}
                self.assertEqual(r.resolve(loc)['status'],'unresolved')
            finally:
                r.close()

    def test_reverse_candidates_reject_inconsistent_pairs(self):
        north=('150.255','NTIS_Network_Links','link','A1 northbound',None,None,'A1','northBound',
               'a','b','a','true','north','','','',None)
        south=('150.255','NTIS_Network_Links','link','A1 southbound',None,None,'A1','southBound',
               'b','a','b','false','south','','','',None)
        loc={'reference':{'version':'150.255','id':'link'},
             'start_node':{'version':'150.255','id':'b'}}
        for index,value in ((6,'A2'),(7,'eastBound'),(9,'c'),(10,'c'),
                            (11,'true'),(12,''),(12,'north')):
            with self.subTest(field=index,value=value), tempfile.TemporaryDirectory() as d:
                db=sqlite3.connect(Path(d)/'150.255.sqlite3')
                db.executescript("""CREATE TABLE metadata(key,value);
                INSERT INTO metadata VALUES ('version','150.255');
                CREATE TABLE refs(version,table_id,id,name,lat,lon,road,direction,from_node,to_node,
                  start_node,in_link_direction,openlr,link_id,link_version,referent_node,chainage);""")
                bad=list(south)
                bad[index]=value
                db.executemany('INSERT INTO refs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',[north,bad])
                db.commit()
                db.close()
                r=ReferenceResolver(d)
                try:
                    self.assertNotIn('reverse_candidate',r.resolve(loc))
                finally:
                    r.close()
