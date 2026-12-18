"""Ephemeral, sealed transport for a reference-conditioned animation render."""
import os,sys,time,json,base64,zipfile,io,re,hashlib
from pathlib import Path
from urllib.request import Request,urlopen,build_opener,HTTPRedirectHandler
from urllib.parse import urlsplit,urlencode,quote
from urllib.error import HTTPError,URLError
class ScopedRedirect(HTTPRedirectHandler):
 def redirect_request(self,req,fp,code,msg,headers,newurl):
  new=super().redirect_request(req,fp,code,msg,headers,newurl)
  if new and urlsplit(newurl).netloc!=urlsplit(req.full_url).netloc:new.remove_header('Authorization')
  return new
def safeget(url,auth=None):
 h={'User-Agent':'protected-animation-client'}
 if auth:h['Authorization']='Bearer '+auth
 with build_opener(ScopedRedirect()).open(Request(url,headers=h),timeout=90) as r:return r.read()
def gh(path):
 return json.loads(safeget('https://api.github.com/repos/'+os.environ['GITHUB_REPOSITORY']+path,os.environ['GH_TOKEN']))
run='50199218253'
for label,fn in [dict(ready=('ready','ready.pem'),reply=('return','result.bin'))[sys.argv[1]]]:
 for i in range(220):
  a=next((k for k in gh('/actions/runs/'+run+'/artifacts')['artifacts'] if k['name']==label+'-'+run),None)
  if a:break
  if i%6==0 and gh('/actions/runs/'+run)['status']=='completed':sys.exit(0)
  time.sleep(10)
 else:sys.exit(1)
 z=zipfile.ZipFile(io.BytesIO(safeget(a['archive_download_url'],os.environ['GH_TOKEN'])))
 data=z.read(fn)
 if label=='ready':assert data.startswith(b'-----BEGIN PUBLIC KEY-----')
 assert len(data)<25000
 print('::notice::'+label+'--'+base64.b64encode(data).decode(),flush=True)
