"""Send an encrypted private production folder or collect selected finished units with gh CLI."""
import argparse
import base64
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'ep36-40'))
from private_transport import seal, unseal, write_private


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('command',choices=['send','collect'])
    p.add_argument('repo');p.add_argument('run',type=int);p.add_argument('directory',type=Path)
    p.add_argument('--attempt',type=int,default=1);p.add_argument('--keys',type=Path,required=True)
    p.add_argument('--artifact-zip',type=Path,help='Already downloaded GitHub artifact archive')
    a=p.parse_args()
    session=f'{a.run}-{a.attempt}'
    priv=a.keys/(session+'.pem')
    def api(route,*args,body=None):
        argv=['gh','api',f'repos/{a.repo}/{route}',*args]
        if body is not None:argv+=['--input','-']
        return subprocess.check_output(argv,input=json.dumps(body).encode() if body is not None else None)
    with tempfile.TemporaryDirectory() as tmp:
        d=Path(tmp)
        artifact=('storyboard-exchange-' if a.command=='send' else 'storyboard-results-')+str(a.attempt)
        if a.artifact_zip:
            with zipfile.ZipFile(a.artifact_zip) as source:
                allowed=['public.pem'] if a.command=='send' else [f'{i:02}.json' for i in range(1,13)]
                entries=[name for name in allowed if name in source.namelist()]
                if not entries: raise ValueError('Wrong or empty artifact')
                for name in entries: (d/name).write_bytes(source.read(name))
        else:
            subprocess.run(['gh','run','download',str(a.run),'--repo',a.repo,'-n',artifact,'-D',tmp],check=True)
        if a.command=='collect':
            for file in sorted(d.glob('*.json')):
                unit=int(file.stem)
                if not 1<=unit<=12: raise ValueError('Unexpected unit')
                data=unseal(json.loads(file.read_text()),priv.read_bytes(),f'{session}-{unit:02}')
                with zipfile.ZipFile(io.BytesIO(data)) as z:
                    target=a.directory/f'{unit:02}';target.mkdir(parents=True,exist_ok=True)
                    for name in ('native.mp4','qa.json','review.jpg','reference-comparison.jpg'):
                        if name in z.namelist():write_private(target/name,z.read(name))
            return
        if not priv.exists():
            key=rsa.generate_private_key(public_exponent=65537,key_size=3072)
            write_private(priv,key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption()))
        key=serialization.load_pem_private_key(priv.read_bytes(),None)
        data=io.BytesIO()
        with zipfile.ZipFile(data,'w',compression=zipfile.ZIP_DEFLATED) as z:
            for name in ['clips.json',*[f'frames/{i:02}.jpg' for i in range(1,49)],*[f'voice/{i:02}.mp3' for i in range(1,13)]]:
                z.write(a.directory/name,name)
            z.writestr('return.pem',key.public_key().public_bytes(serialization.Encoding.PEM,serialization.PublicFormat.SubjectPublicKeyInfo))
        enc=seal(data.getvalue(),(d/'public.pem').read_bytes(),session)
        ref='flower-transfer/'+session
        head=json.loads(api(f'actions/runs/{a.run}'))['head_sha']
        existing=json.loads(api(f'git/matching-refs/heads/{ref}'))
        if not any(r['ref']=='refs/heads/'+ref for r in existing):
            api('git/refs','-X','POST',body={'ref':'refs/heads/'+ref,'sha':head})
        # Never replace an in-flight packet. A conflict signals it has already been sent.
        api('contents/packet.json','-X','PUT',body={'message':'Transfer encrypted production inputs','branch':ref,'content':base64.b64encode(json.dumps(enc).encode()).decode()})
        print('Sent encrypted packet for',session)

if __name__=='__main__':main()
