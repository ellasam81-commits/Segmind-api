"""Ephemeral, sealed transport for a reference-conditioned animation render."""
import os,sys,time,json,base64,zipfile,io,re,hashlib
from pathlib import Path
from urllib.request import Request,urlopen,build_opener,HTTPRedirectHandler
from urllib.parse import urlsplit,urlencode,quote
from urllib.error import HTTPError,URLError
from cryptography.hazmat.primitives.asymmetric import rsa,padding
from cryptography.hazmat.primitives import hashes,serialization
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
ROOT=Path(os.getenv('RUNNER_TEMP','/tmp'))/'pf-active'
ROOT.mkdir(exist_ok=True)
def keys():
 k=rsa.generate_private_key(public_exponent=65537,key_size=3072)
 return k.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption()),k.public_key().public_bytes(serialization.Encoding.PEM,serialization.PublicFormat.SubjectPublicKeyInfo)
pad=padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),algorithm=hashes.SHA256(),label=None)
def seal(data,pub,tag):
 aes=AESGCM.generate_key(256);nonce=os.urandom(12)
 ek=serialization.load_pem_public_key(pub).encrypt(aes,pad)
 return ek+nonce+AESGCM(aes).encrypt(nonce,data,tag.encode())
def unseal(data,priv,tag):
 k=serialization.load_pem_private_key(priv,None);n=k.key_size//8
 aes=k.decrypt(data[:n],pad)
 return AESGCM(aes).decrypt(data[n:n+12],data[n+12:],tag.encode())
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
def receive(run):
 parts={}
 for _ in range(160):
  for a in gh('/actions/artifacts?per_page=100')['artifacts']:
   m=re.fullmatch('packet-'+run+r'-(\d+)-(\d+)',a['name'])
   if m and int(m[1]) not in parts:
    url='https://api.github.com/repos/'+os.environ['GITHUB_REPOSITORY']+'/actions/artifacts/'+str(a['id'])+'/zip'
    z=zipfile.ZipFile(io.BytesIO(safeget(url,os.environ['GH_TOKEN'])))
    parts[int(m[1])]=z.read('part.txt').strip();total=int(m[2])
  if parts and set(parts)==set(range(1,total+1)):break
  time.sleep(8)
 else:raise ValueError('Input delivery timeout')
 data=unseal(base64.b64decode(b''.join(parts[i] for i in sorted(parts))), (ROOT/'private.pem').read_bytes(),run)
 z=zipfile.ZipFile(io.BytesIO(data));(ROOT/'return.pem').write_bytes(z.read('return.pem'))
 (ROOT/'package.zip').write_bytes(data);(ROOT/'private.pem').unlink()
def api(path,body=None,key=None):
 h={'Authorization':'Bearer '+os.environ['PROTOFACE_API_KEY'],'Content-Type':'application/json'}
 if key:h['Idempotency-Key']=key
 for at in range(6):
  try:
   with urlopen(Request('https://api.protoface.com/v1'+path,headers=h,data=None if body is None else json.dumps(body).encode()),timeout=90) as r:return json.load(r)
  except HTTPError as e:
   if e.code not in [408,429,500,502,503,504] or at==5:raise
  except (TimeoutError,URLError):
   if at==5:raise
  time.sleep(min(18,2**at))
def render(run):
 z=zipfile.ZipFile(ROOT/'package.zip');spec=json.loads(z.read('plan.json'))
 project=spec['project'];items=spec['items'];assert len(items)<=11 and spec['cap']<=126
 total=0;active={};done={};errors={};queue=[]
 for item in items:
  unit=item['unit'];pics=[z.read(n+'.jpg') for n in item['refs']]
  signature=hashlib.sha256(b''.join(pics)+item['prompt'].encode()).hexdigest()[:24]
  body=dict(operation='video.general',duration_seconds=6,quality='480p',aspect_ratio='16:9',generate_audio=True,enhance_prompt=False,prompt=item['prompt'],metadata={'episode':project,'unit':unit,'sig':signature})
  if pics:body['reference']=['data:image/jpeg;base64,'+base64.b64encode(pic).decode() for pic in pics]
  queue.append((unit,body,project+'-'+unit+'-'+signature))
 assert sum(12 if 'reference' in b else 6 for _,b,_ in queue)<=spec['cap']
 def cost(v):return int(v['credits']['charged'])
 def save():
  data=dict(clips=done,errors=errors,charged_completed=sum(v['credits'] for v in done.values()),reserved_or_charged=total)
  Path('result.bin').write_bytes(seal(json.dumps(data).encode(),(ROOT/'return.pem').read_bytes(),run))
 for _ in range(360):
  while queue and len(active)<3:
   unit,body,key=queue.pop(0)
   if total+(12 if 'reference' in body else 6)>spec['cap']:queue.clear();break
   try:r=api('/run/protoface/h3-nova',body,key)
   except HTTPError as e:
    errors[unit]='submit HTTP '+str(e.code)
    if e.code in (401,402,403,404) or len(errors)>=3:queue.clear()
    save();continue
   active[unit]=r;reserved=int(r['credit_estimate']['maximum_reserved_credits']);total+=reserved
   if reserved>(12 if 'reference' in body else 6):queue.clear()
   print(unit,'accepted',flush=True)
  for unit,r in list(active.items()):
   v=api('/runs/'+quote(r['id'],safe=''))
   if v['status']=='completed':
    done[unit]=dict(url=v['video']['url'],credits=cost(v),id=v['id'])
   elif v['status'] in ('failed','canceled'):errors[unit]=v['status']+' '+str((v.get('error') or {}).get('code',''))
   else:continue
   del active[unit];save();print(unit,v['status'],flush=True)
  if not queue and not active:break
  time.sleep(5)
 save()
if __name__=='__main__':
 run=os.environ['GITHUB_RUN_ID'];mode=sys.argv[1]
 if mode=='ready':
  priv,pub=keys();(ROOT/'private.pem').write_bytes(priv);Path('ready.pem').write_bytes(pub)
 if mode=='receive':receive(run)
 if mode=='render':render(run)
