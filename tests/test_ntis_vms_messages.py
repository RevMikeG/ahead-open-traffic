import unittest
from xml.etree import ElementTree as ET
from ntis_vms import message_details, classify
class MessageTests(unittest.TestCase):
    def test_nested_text(self):
        root=ET.fromstring('<vms><vmsMessage messageIndex="1"><vmsMessage><textPage pageNumber="0"><vmsText><vmsTextLine lineIndex="0"><vmsTextLine><vmsTextLine> TEST </vmsTextLine></vmsTextLine></vmsTextLine></vmsText></textPage></vmsMessage></vmsMessage></vms>')
        messages=message_details(root)
        self.assertEqual(messages[0]['pages'][0]['lines'][0]['text'],'TEST')
        self.assertEqual(classify({'working':True,'messages':messages})['state'],'reported')
    def test_unknown_not_blank(self):
        self.assertEqual(classify({'working':True,'pictograms':[]})['state'],'unknown')
