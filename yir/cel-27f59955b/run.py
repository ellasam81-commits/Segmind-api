"""Branch-scoped, one-shot Kling render with sealed reference and media transport."""
import base64, io, os, hashlib, json, time, re, zipfile, sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.request import urlopen, Request
from urllib.error import HTTPError
from urllib.parse import quote
from cryptography.hazmat.primitives.asymmetric import rsa,padding
from cryptography.hazmat.primitives import hashes,serialization
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import threading
from decimal import Decimal
from math import ceil

root=Path(os.environ['RUNNER_TEMP'])
rid=os.environ['GITHUB_RUN_ID']
loc=root/'receive.key'
pad=padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),algorithm=hashes.SHA256(),label=None)
model='klingai/kling-4.5-preview'
def pack(public,raw,tag):
    key=os.urandom(32);iv=os.urandom(12)
    return serialization.load_pem_public_key(public).encrypt(key,pad)+iv+AESGCM(key).encrypt(iv,raw,tag.encode())
def unpack(private,data,tag):
    key=serialization.load_pem_private_key(private,None).decrypt(data[:384],pad)
    return AESGCM(key).decrypt(data[384:396],data[396:],tag.encode())
def begin():
    key=rsa.generate_private_key(public_exponent=65537,key_size=3072)
    loc.write_bytes(key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption()))
    loc.chmod(0o600)
    Path('receiver.pem').write_bytes(key.public_key().public_bytes(serialization.Encoding.PEM,serialization.PublicFormat.SubjectPublicKeyInfo))
def receive():
    def get(name):
        url='https://api.github.com/repos/'+os.environ['GITHUB_REPOSITORY']+'/contents/yir/cel-27f59955b/packets/'+rid+'/'+name+'?ref='+quote(os.environ['GITHUB_REF_NAME'],safe='')
        req=Request(url,headers={'Accept':'application/vnd.github.raw+json','Authorization':'Bearer '+os.environ['GH_TOKEN'],'User-Agent':'private-film'})
        for _ in range(140):
            try:
                with urlopen(req,timeout=30) as r:return r.read()
            except HTTPError as e:
                if e.code not in [404,502,503,504]: raise
                time.sleep(7)
        raise TimeoutError('No packet')
    meta=json.loads(get('index.json'))
    assert 0<meta['parts']<=36
    data=base64.b64decode(b''.join(get('%02d.dat'%i) for i in range(meta['parts'])),validate=True)
    assert hashlib.sha256(data).hexdigest()==meta['sha256']
    (root/'packet.zip').write_bytes(unpack(loc.read_bytes(),data,'input:'+rid))
    loc.unlink()
recipient="-----BEGIN PUBLIC KEY-----\nMIIBojANBgkqhkiG9w0BAQEFAAOCAY8AMIIBigKCAYEAshK6qirL20rpARH+fjAr\nk9C5KvOQBZpYGN19tEZAuFj/ZC4xfx0WLNLNiq/Kpm/IacOkUZCyMl6Mge6rYRXK\n/BFqZXvdK3pAnCMGYwkYHrzIYQy6uVwpqpfrvV2DSBJFOxHFXWJsmGX2l+kqC25/\n6NnZk5G0ccgZGqGvb2jnX44V/d+t0JUspp4Y01U4ulcXCRDpdcMRGJjBa1VHpDJG\nuaOeaMpgyIDgIYwiPEERz4W73ggzS1By8GfIF+rjgI0c0B5mLmBoTEhMaiTDDQFL\n+SQnjBrSuch2fGsZGJsDA8FPTBn5LNFsPEBchh4v0eIriS6RT4MNZq32BjEYH8Hn\ncNaMlkQ3//MSuamuSzpDFHjrLnkYD3c6QBOMJ579p4VYfNKkMHkbkw9yJ1g50AEC\nh9xOWase/07RfkEnceXi7XaMaw+7ZIy6efX569YxzIrHodP129T4nbPsuYafMkan\nNcOSg8DeFC92jC7D6clWwWhXojfqZiMpssPF6z6IzWd1AgMBAAE=\n-----END PUBLIC KEY-----\n".encode()
class ServiceError(Exception):
    pass
def api(path,body=None,key=None):
    token=os.environ.get('YIR_API_KEY','').strip()
    if not token: raise ServiceError('No API configuration')
    headers={'Authorization':'Bearer '+token,'Accept':'application/json','Content-Type':'application/json','User-Agent':'Studio storyboard render/1.0'}
    if key:headers['Idempotency-Key']='cel-27f59955b-'+key
    req=Request('https://gateway.yir.ai/v1'+path,data=json.dumps(body,ensure_ascii=False).encode() if body is not None else None,headers=headers)
    for n in range(4):
        try:
            with urlopen(req,timeout=80) as f:return json.load(f)
        except HTTPError as e:
            if body is not None or e.code not in (429,502,503,504) or n==3:
                info=e.read(4096).decode(errors='replace').replace(token,'[redacted]')
                raise ServiceError('HTTP '+str(e.code)+' '+info) from None
        except OSError:
            if n==3 or body is not None:raise
        time.sleep(4*(n+1))
def available():
    obj=api('/balance')
    assert obj['currency']=='USD'
    return Decimal(str(obj['available_amount']))
def check():
    begin()
    status={}
    try:
        balance=available()
        status['available']=str(balance)
        status['ready']=bool(balance>=Decimal('1.95'))
    except Exception as e:
        status['failure']=str(e)[:600]
    Path('check.box').write_bytes(pack(recipient,json.dumps(status).encode(),'status:'+rid))
    if not status.get('ready'):
        Path('notready').touch()
def save(i,meta,raw=None):
    buf=io.BytesIO()
    with zipfile.ZipFile(buf,'w') as z:
        z.writestr('result.json',json.dumps(meta,ensure_ascii=False))
        if raw:z.writestr('film.mp4',raw)
    out=Path('delivery')
    out.mkdir(exist_ok=True)
    temp=out/('%02d.tmp'%i)
    temp.write_bytes(pack(recipient,buf.getvalue(),'clip:'+rid+':'+str(i)))
    temp.replace(out/('%02d.box'%i))
def upload(z,i):
    data=[z.read(str(j)+'.jpg') for j in ([i,i+1] if i>=3 else [i])]
    info=[dict(name='scene%d_%d.jpg'%(i,j),media_type='image/jpeg',size=len(d)) for j,d in enumerate(data)]
    plans=api('/files',dict(files=info),'pair-'+str(i))['files']
    assert len(plans)==len(data)
    refs=[]
    for m,b,role in zip(plans,data,['first_frame','last_frame']):
        fid=m['id']
        assert re.fullmatch('file_[a-zA-Z0-9_-]+',fid)
        if m['status']=='pending_upload':
            part,=m['upload']['parts']
            assert part['url'].startswith('https://') and part['size']==len(b)
            req=Request(part['url'],b,{'Content-Type':'image/jpeg'},method='PUT')
            with urlopen(req,timeout=65) as f: assert 200<=f.status<300
            api('/files/'+fid+'/complete',{})
        for k in range(30):
            state=api('/files/'+fid)['status']
            if state=='ready':break
            if state in ('expired','failed'):raise ValueError('Image unavailable')
            time.sleep(2)
        else:raise TimeoutError('Not ready')
        refs.append(dict(role=role,file_id=fid))
    return refs
def quote_one(i,z,cue):
    req=dict(model=model,input=dict(type='image',prompt=cue['prompt'],references=upload(z,i)),parameters=dict(duration=5,resolution='1080p',generate_audio=False,n=1))
    try: quote=api('/videos/quotes',req)
    except ServiceError as error:
        if not ('audio' in str(error).lower() and ('HTTP 400' in str(error) or 'HTTP 422' in str(error))): raise
        req['parameters']['generate_audio']=True
        quote=api('/videos/quotes',req)
    assert quote.get('supply',{}).get('available') and quote['currency']=='USD','No supply'
    charge=Decimal(str(quote.get('expected_amount') or quote['primary']['amount']))
    assert 0<=charge<=Decimal('0.4875'),'Quote exceeds maximum'
    return i,req,charge
def download(jid,meta,i):
    obj=api('/jobs/'+jid)
    bill=obj.get('billing') or {}
    meta.update(status=obj.get('status'),provider=obj.get('final_provider'),amount=bill.get('total_charged_by_yir'),currency=bill.get('currency'),settled=bill.get('status'),error=obj.get('error'))
    files=(obj.get('result')or {}).get('files')or []
    save(i,meta)
    if not files:return False
    url=files[0].get('url')
    assert url and url.startswith('https://')
    meta['url']=url
    save(i,meta)
    for n in range(4):
        try:
            with urlopen(url,timeout=115) as f:data=f.read()
            assert b'ftyp' in data[:60] and 4000<len(data)<115000000
            save(i,meta,data)
            return True
        except Exception:
            if n==3:raise
            time.sleep(4)
def work(task,limit):
    i,req,cost=task
    meta={'part':i,'estimate':str(cost),'limit':str(limit)}
    try:
        req['max_cost']=str(limit)
        assert limit<=Decimal('0.4875')
        jid=api('/videos/generations',req,'shot-'+str(i))['id']
        assert re.fullmatch('[a-zA-Z0-9_-]{4,128}',jid)
        meta['id']=jid
        save(i,meta)
        print('Scene',i,'accepted',flush=True)
        for k in range(360):
            try: state=api('/jobs/'+jid+'/status?wait=18')['status']
            except (TimeoutError,OSError,ServiceError):
                time.sleep(6)
                continue
            if state in ('succeeded','failed','cancelled','canceled'):break
            time.sleep(3)
        return download(jid,meta,i)
    except Exception as e:
        meta['diagnostic']=str(e)[:2400]
        save(i,meta)
        return False
def produce():
    status={'phase':'verify'}
    try:
        assert hashlib.sha256((root/'packet.zip').read_bytes()).hexdigest()=='27f59955bc773044400c0dbbb12624538f3558e991115c99848c133bca38acc9'
        z=zipfile.ZipFile(root/'packet.zip')
        assert z.read('recipient.pem')==recipient
        cues=json.loads(z.read('plan.json'))
        assert len(cues)==4
        jobs=[]
        for i,cue in enumerate(cues,1):
            status['phase']='quote'+str(i)
            jobs.append(quote_one(i,z,cue))
        status['quotes']=[str(x[2]) for x in jobs]
        status['phase']='balance'
        balance=available()
        total=sum(q[2] for q in jobs)
        assert total<=min(balance,Decimal('1.95')), 'Insufficient balance'
        remainder=balance-total
        limits=[]
        for i,_,amt in jobs:
            extra=min(Decimal('.4875')-amt,remainder)
            limits.append((amt+extra).quantize(Decimal('.000001'),rounding='ROUND_DOWN'))
            remainder-=extra
        assert sum(limits)<=Decimal('1.95') and len(limits)==4
        status['phase']='submit'
        save(0,status)
        with ThreadPoolExecutor(max_workers=4) as ex:
            ff=[ex.submit(work,job,cap) for job,cap in zip(jobs,limits)]
            done=[f.result() for f in as_completed(ff)]
        status['succeeded']=sum(done)
        status['phase']='done'
        save(0,status)
        if not all(done):raise ValueError('Review receipts')
    except Exception as e:
        status['diagnostic']=str(e)[:2500]
        save(0,status)
        sys.exit(1)
if __name__=='__main__':
    {'check':check,'receive':receive,'produce':produce}[sys.argv[1]]()
