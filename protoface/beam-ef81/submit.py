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
from jsonschema import Draft202012Validator
from decimal import Decimal
from math import ceil

root=Path(os.environ['RUNNER_TEMP'])
rid=os.environ['GITHUB_RUN_ID']
loc=root/'receive.key'
pad=padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),algorithm=hashes.SHA256(),label=None)
model='kuaishou/kling-v4.5-preview'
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
        url='https://api.github.com/repos/'+os.environ['GITHUB_REPOSITORY']+'/contents/protoface/beam-ef81/packets/'+rid+'/'+name+'?ref='+quote(os.environ['GITHUB_REF_NAME'],safe='')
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
def api(route,body=None,idem=None):
    hd={'Authorization':'Bearer '+os.environ['PROTOFACE_API_KEY'],'Content-Type':'application/json','User-Agent':'private-film'}
    if idem: hd['Idempotency-Key']=idem
    req=Request('https://api.protoface.com/v1/'+route,headers=hd,data=json.dumps(body,ensure_ascii=False).encode() if body else None)
    for i in range(5):
        try:
            with urlopen(req,timeout=130) as r:return json.load(r)
        except HTTPError as e:
            if body or e.code not in [429,500,502,503,504] or i==4: raise
        except OSError:
            if body or i==4:raise
        time.sleep(3*(i+1))
def inspect_model():
    m=api('models/'+model)
    assert m.get('available') and m.get('request_schemas',{}).get('video.animate')
    p=m['pricing']
    assert not p.get('dynamic') and not p.get('passthrough') and not p.get('add_ons')
    assert (p['currency'],p['meter'],p['duration_basis'],p['rounding'])==('credits','output_seconds','requested','ceil_per_job')
    q=p['qualities']['480p']
    price=ceil(max(Decimal(str(q['minimum_credits'])),max(5,q['minimum_seconds'])*Decimal(str(q['credits_per_second']))))
    print('Quote in credits per 5 seconds:',price,flush=True)
    Path('schema.json').write_text(json.dumps({'price':price,'schema':m['request_schemas']['video.animate']}))
    assert 0 < price <= 27
    if Decimal(str(api('billing/quota')['balance_credits'])) < 4*price:
        raise ValueError('Not enough available credits for this batch')
def produce():
    seq=[5,5,5,5]
    cap=108
    m=api('models/'+model)
    assert m.get('available')
    p=m['pricing']
    assert not p.get('dynamic') and not p.get('passthrough') and not p.get('add_ons')
    assert (p['currency'],p['meter'],p['duration_basis'],p['rounding'])==('credits','output_seconds','requested','ceil_per_job')
    q=p['qualities']['480p']
    archive=zipfile.ZipFile(root/'packet.zip')
    public=archive.read('recipient.pem')
    cues=json.loads(archive.read('plan.json'))
    assert len(seq)==len(cues)
    validate=Draft202012Validator(m['request_schemas']['video.animate'])
    jobs=[]
    for i,(cue,d) in enumerate(zip(cues,seq),1):
        ref=archive.read(str(i)+'.jpg')
        assert 1000<len(ref)<3000000
        body=dict(operation='video.animate',duration=d,resolution='480p',prompt=cue['prompt'],image='data:image/jpeg;base64,'+base64.b64encode(ref).decode(),economy_mode=False)
        if cue.get('end'):
            endframe=archive.read(str(i)+'-end.jpg')
            assert 1000<len(endframe)<3000000
            body['last_image']='data:image/jpeg;base64,'+base64.b64encode(endframe).decode()
        est=ceil(max(Decimal(str(q['minimum_credits'])),max(d,q['minimum_seconds'])*Decimal(str(q['credits_per_second']))))
        assert 0<est<=27
        err=next(validate.iter_errors(body),None)
        if err:raise ValueError('Unexpected field '+str(list(err.path)))
        jobs.append((i,body,est))
    total=sum(x[-1] for x in jobs)
    assert total<=cap
    if Decimal(str(api('billing/quota')['balance_credits']))<total:
        raise ValueError('Not enough available credits for requested batch')
    print('Maximum for this batch',total,flush=True)
    def save(i,meta,raw=None):
        buf=io.BytesIO()
        with zipfile.ZipFile(buf,'w') as z:
            z.writestr('result.json',json.dumps(meta))
            if raw:z.writestr('film.mp4',raw)
        Path('delivery').mkdir(exist_ok=True)
        Path('delivery/%02d.box'%i).write_bytes(pack(public,buf.getvalue(),'clip:'+rid+':'+str(i)))
    def shot(job):
        i,body,est=job
        meta={'part':i,'estimate':est}
        try:
            key='beam-ef81-'+hashlib.sha256(json.dumps(body,sort_keys=True).encode()).hexdigest()[:44]
            info=api('run/'+model,body,key)
            uid=info['id']
            assert re.fullmatch(r'run_[a-zA-Z0-9_-]+',uid)
            meta['id']=uid
            save(i,meta)
            assert Decimal(str(info['credit_estimate']['maximum_reserved_credits']))<=est
            print('Part',i,'accepted',est,flush=True)
            for _ in range(380):
                status=api('runs/'+uid+'/status')['status']
                if status in ['completed','failed','canceled','cancelled']:break
                time.sleep(7)
            r=api('runs/'+uid)
            meta.update(status=r.get('status'),credits=r.get('credits',{}).get('charged'),error=r.get('error'))
            assert r['status']=='completed'
            url=(r.get('video') or {}).get('url') or next(o['file']['url'] for o in r['outputs'] if o['modality']=='video')
            assert url.startswith('https://')
            for tries in range(4):
                try:
                    with urlopen(url,timeout=125) as response:raw=response.read()
                    assert len(raw)>4000 and b'ftyp' in raw[:80]
                    break
                except Exception:
                    if tries==3:raise
                    time.sleep(4)
            save(i,meta,raw)
            print('Part',i,'complete. Charged',meta['credits'],flush=True)
            return True
        except Exception as e:
            meta['diagnostic']=e.read(12000).decode(errors='replace') if isinstance(e,HTTPError) else str(e)[:1000]
            print('Part',i,'stopped',type(e).__name__,getattr(e,'code',''),flush=True)
            save(i,meta)
            return False
    with ThreadPoolExecutor(max_workers=3) as ex:
        futures=[ex.submit(shot,j) for j in jobs]
        results=[f.result() for f in as_completed(futures)]
    if not all(results):raise RuntimeError('Review sealed diagnostics; do not resubmit')
if __name__=='__main__':
    {'inspect':inspect_model,'begin':begin,'receive':receive,'produce':produce}[sys.argv[1]]()
