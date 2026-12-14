"""Branch-scoped, one-shot H3 render with sealed reference and media transport."""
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
model='minimax/minimax-h3'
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
        url='https://api.github.com/repos/'+os.environ['GITHUB_REPOSITORY']+'/contents/protoface/bridge-a93c/packets/'+rid+'/'+name+'?ref='+quote(os.environ['GITHUB_REF_NAME'],safe='')
        req=Request(url,headers={'Accept':'application/vnd.github.raw+json','Authorization':'Bearer '+os.environ['GH_TOKEN'],'User-Agent':'private-film'})
        for _ in range(180):
            try:
                with urlopen(req,timeout=30) as r:return r.read()
            except HTTPError as e:
                if e.code not in [404,502,503,504]: raise
                time.sleep(7)
        raise TimeoutError('No packet')
    meta=json.loads(get('index.json'))
    assert 0<meta['parts']<=10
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
p=api('models/'+model)['pricing']
print("Billing basis:",json.dumps({k:p.get(k) for k in ['meter','duration_basis','rounding','currency','dynamic','passthrough']}))
print("Quality rate:",json.dumps(p['qualities']['480p']))
for a in p['add_ons']:
    print('Fee:',json.dumps({k:v for k,v in a.items() if k not in ['by_quality','description']}),json.dumps(a.get('by_quality',{}).get('480p')))
