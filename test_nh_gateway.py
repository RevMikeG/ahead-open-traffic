import io, unittest, os
from unittest.mock import patch, Mock
from urllib.parse import urlsplit
import nh_gateway as g
class T(unittest.TestCase):
 def call(self,path,env={},trusted=False,cred=None,allow=False):
    h=Mock(); h.headers={}; h.wfile=io.BytesIO()
    with patch.dict(os.environ,env,clear=True):
        result=g.handle(h,urlsplit(path),enable_uk=True,trusted_tunnel=trusted,credentials=cred,authorised=lambda *_:allow)
    return result,h
 def test_unrelated(self): self.assertFalse(self.call('/v1/countries/GB.json')[0])
 def test_diagnostic_not_proxied(self): self.assertFalse(self.call('/v1/countries/GB.vms.json')[0])
 def test_disabled(self): self.call(g.HEALTH)[1].send_error.assert_called_once_with(404)
 def test_unauthenticated(self): self.call(g.HEALTH,{'AHEAD_ENABLE_PRIVATE_NH':'1'})[1].send_error.assert_called_once_with(403)
 def test_unverified_tunnel(self): self.call(g.HEALTH,{'AHEAD_ENABLE_PRIVATE_NH':'1'},True)[1].send_error.assert_called_once_with(403)
 def test_proxy(self):
    with patch('nh_gateway.http.client.HTTPConnection') as c:
        r=c.return_value.getresponse.return_value; r.status=304; r.read.return_value=b''; r.getheader.side_effect=lambda k: '"'+'a'*64+'"' if k=='ETag' else None
        _,h=self.call(g.HEALTH,{'AHEAD_ENABLE_PRIVATE_NH':'1'},False,('id','secret'),True)
        h.send_response.assert_called_once_with(304); h.send_header.assert_any_call('Cache-Control','private, no-store'); self.assertEqual(h.wfile.getvalue(),b'')
if __name__=='__main__': unittest.main()
