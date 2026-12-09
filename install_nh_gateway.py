"""Guarded insertion into the deployed gateway; does not enable or restart it."""
import ast, pathlib, shutil
p=pathlib.Path('public_feed.py'); s=p.read_text(); tree=ast.parse(s)
if 'nh_gateway.handle(' in s: raise SystemExit('Already patched; inspect current source')
outer=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='handler']
if len(outer)!=1: raise SystemExit('Unexpected handler structure')
args={a.arg for a in outer[0].args.args+outer[0].args.kwonlyargs}
if not {'enable_uk','trusted_tunnel','credentials'}<=args: raise SystemExit('Authentication interface differs; inspect source')
needle='            parsed=urlsplit(self.path)\n'
if s.count(needle)!=1: raise SystemExit('Unexpected GET structure; no changes made')
hook=needle+'''            if nh_gateway.handle(self, parsed, enable_uk=enable_uk,
                                 trusted_tunnel=trusted_tunnel, credentials=credentials,
                                 authorised=private_feed.authorised):
                return
'''
new=s.replace(needle,hook).replace('import private_feed\n','import private_feed\nimport nh_gateway\n',1)
if 'import nh_gateway\n' not in new: raise SystemExit('Unexpected imports')
compile(new,str(p),'exec'); backup=p.with_name('public_feed.py.pre-nh-gateway')
if backup.exists(): raise SystemExit('Backup already exists; no changes made')
shutil.copy2(p,backup); tmp=p.with_suffix('.py.nh-tmp'); tmp.write_text(new); shutil.copymode(p,tmp); tmp.replace(p)
print('Gateway patched; NH disabled until explicitly configured')
