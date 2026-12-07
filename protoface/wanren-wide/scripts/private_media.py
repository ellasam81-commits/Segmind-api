"""One-run encrypted input and output, for a workflow hosted in a public repository."""
import argparse
import base64
import io
import json
import os
from pathlib import Path
import re
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import zipfile

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

def keys(private_path, public_path):
    private = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    private_path.write_bytes(private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    private_path.chmod(0o600)
    public_path.write_bytes(private.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))

def cipher_pad():
    return padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None)

def seal(content, public, purpose):
    key = AESGCM.generate_key(bit_length=256)
    nonce = os.urandom(12)
    wrapped = serialization.load_pem_public_key(public).encrypt(key, cipher_pad())
    fields = [wrapped, nonce, AESGCM(key).encrypt(nonce, content, purpose.encode())]
    return json.dumps([base64.b64encode(f).decode() for f in fields]).encode()

def unseal(packet, private, purpose):
    wrapped, nonce, ciphertext = [base64.b64decode(f, validate=True) for f in json.loads(packet)]
    key = serialization.load_pem_private_key(private, password=None).decrypt(wrapped, cipher_pad())
    return AESGCM(key).decrypt(nonce, ciphertext, purpose.encode())

def input_files(name):
    return bool(re.fullmatch(r"episode/(director\.md|(?:edit|shots|dialogue|groups|framing)\.json|face-master\.png|hero\.jpg|frames/S\d{2}\.jpg)|return\.pem",name))

def receive(run_id, private_path):
    route = f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}/contents/protoface/wanren-wide/inputs/{run_id}.json?ref=main"
    req = Request(route,headers={'Authorization':'Bearer '+os.environ['GH_TOKEN'],'Accept':'application/vnd.github.raw+json','User-Agent':'wanren-media'})
    for _ in range(180):
        try:
            with urlopen(req,timeout=45) as resp:packet=resp.read()
            break
        except HTTPError as error:
            if error.code!=404:raise
            time.sleep(10)
    else:raise TimeoutError('No encrypted storyboard package arrived')
    raw=unseal(packet,private_path.read_bytes(),'input-'+run_id)
    with zipfile.ZipFile(io.BytesIO(raw)) as pack:
        for item in pack.infolist():
            if not input_files(item.filename) or item.file_size>12_000_000:raise ValueError('Unexpected storyboard input')
            path=Path(item.filename);path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(pack.read(item))
    private_path.unlink()

def results(run_id, dest):
    if not Path('return.pem').exists():return
    data=io.BytesIO()
    with zipfile.ZipFile(data,'w',zipfile.ZIP_DEFLATED,compresslevel=1) as archive:
        for name in ('episode.mp4','charges.json','review.md','review-frames.jpg'):
            path=Path('output',name)
            if path.is_file():archive.write(path,name)
    dest.write_bytes(seal(data.getvalue(),Path('return.pem').read_bytes(),'output-'+run_id))

if __name__=='__main__':
    ap=argparse.ArgumentParser()
    ap.add_argument('mode',choices=['ready','receive','results'])
    a=ap.parse_args();tmp=Path(os.environ['RUNNER_TEMP'])
    private=tmp/'wanren-private.pem';rid=os.environ['GITHUB_RUN_ID']
    if a.mode=='ready':keys(private,Path('ready.pem'))
    elif a.mode=='receive':receive(rid,private)
    else:results(rid,Path('results.sealed.json'))
