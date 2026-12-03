import unittest
from private_feed import incident_metadata

class IncidentMetadataTests(unittest.TestCase):
    def test_multiple_references_and_private_fields(self):
        item={'network_references':[
            {'status':'source_direction_confirmed','road':'M1','direction':'northBound','link_id':'a',
             'openlr':'raw-private','road_name':'private','from_node':{'id':'hidden','coordinates':[-1,53]}},
            {'status':'source_direction_confirmed','road':'M1','direction':'southBound','link_id':'b'},
            {'status':'unresolved','road':'M2','direction':'eastBound','openlr':'raw'}],
            'lanes_restricted':0,'lanes_operational':2.0}
        d=incident_metadata(item)
        refs=d['network_references']
        self.assertEqual(len(refs),3)
        self.assertEqual(d['reference_counts'],{'total':3,'source_direction_confirmed':2,'unresolved':1})
        self.assertEqual(refs[0]['source_direction'],'northBound')
        self.assertEqual(refs[1]['source_direction'],'southBound')
        self.assertNotIn('openlr',refs[0])
        self.assertNotIn('road_name',refs[0])
        self.assertEqual(refs[0]['from_node'],{'coordinates':[-1,53]})
        self.assertNotIn('road',refs[2])
        self.assertFalse(refs[2]['source_direction_confirmed'])
        self.assertEqual(d['lanes_restricted'],0)
        self.assertEqual(d['lanes_operational'],2)
    def test_invalid_metadata(self):
        d=incident_metadata({'network_references':[{'status':'link_resolved','road':'../M1','direction':'bad','to_node':{'coordinates':[0,100]}}],'lanes_restricted':-1,'lanes_operational':1.5})
        r=d['network_references'][0]
        self.assertNotIn('road',r)
        self.assertNotIn('to_node',r)
        self.assertNotIn('lanes_restricted',d)
        self.assertNotIn('lanes_operational',d)
        self.assertFalse(r['source_direction_confirmed'])
    def test_old_snapshot(self):
        self.assertEqual(incident_metadata({})['network_references'],[])
