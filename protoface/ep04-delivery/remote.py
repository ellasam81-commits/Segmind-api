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
 project=spec['project'];items=spec['items'];assert len(items)==3 and {i['unit'] for i in items}=={'B01','B10','B12'} and spec['cap']<=112
 known=[];cursor=None
 for _ in range(80):
  q={'limit':100}
  if cursor:q['starting_after']=cursor
  page=api('/runs?'+urlencode(q))
  for row in page['data']:
   if row.get('created_at','9999')<'2026-12-09':break
   row=row if 'metadata' in row else api('/runs/'+quote(row['id'],safe=''))
   if (row.get('metadata') or {}).get('episode')==project:known.append(api('/runs/'+quote(row['id'],safe='')))
  else:
   if page.get('has_more'):
    cursor=page['next_cursor'];continue
  break
 def cost(row):
  if row['status'] in ('completed','failed','canceled'):return int(row['credits']['charged'])
  return int(row['credit_estimate']['maximum_reserved_credits'])
 total=sum(map(cost,known));active={};done={};errors={};queue=[]
 for item in items:
  unit=item['unit'];pic=z.read(unit+'.jpg')
  signature=hashlib.sha256(pic+item['prompt'].encode()).hexdigest()[:24]
  seen=[r for r in known if r['metadata'].get('sig')==signature and r['metadata'].get('unit')==unit]
  old=next((r for r in seen if r['status'] not in ('failed','canceled')),None)
  if old:active[unit]=old;continue
  body=dict(operation='video.general',duration_seconds=5,quality='480p',aspect_ratio='16:9',generate_audio=True,enhance_prompt=False,prompt=item['prompt'],reference=['data:image/jpeg;base64,'+base64.b64encode(pic).decode()],metadata={'episode':project,'unit':unit,'sig':signature})
  queue.append((unit,body,project+'-'+unit+'-'+signature+'-'+str(1+len(seen))))
 if len({r['id'] for r in known if r['status']=='completed'})<11:raise ValueError('Parent ledger incomplete')
 if len(queue)>3:raise ValueError('At most three new shots')
 if total+len(queue)*8>spec['cap']:raise ValueError('Credit cap reached before submission')
 def save():
  data=dict(clips=done,errors=errors,charged_completed=sum(v['credits'] for v in done.values()),reserved_or_charged=total)
  Path('result.bin').write_bytes(seal(json.dumps(data).encode(),(ROOT/'return.pem').read_bytes(),run))
 for _ in range(360):
  while queue and len(active)<3:
   unit,body,key=queue.pop(0)
   try:r=api('/run/minimax/minimax-h3',body,key)
   except HTTPError as e:
    errors[unit]='submit HTTP '+str(e.code)
    if e.code in (401,402,403):queue.clear()
    save();continue
   active[unit]=r;reserved=int(r['credit_estimate']['maximum_reserved_credits']);total+=reserved
   if reserved>8:queue.clear()
   print(unit,'accepted',flush=True)
  for unit,r in list(active.items()):
   v=api('/runs/'+quote(r['id'],safe=''))
   if v['status']=='completed':
    done[unit]=dict(url=v['video']['url'],credits=cost(v),id=v['id'])
   elif v['status'] in ('failed','canceled'):errors[unit]=v['status']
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
