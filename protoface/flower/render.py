import base64
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import zipfile

import httpx
from jsonschema import validate
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ep01'))
from produce import api, data_uri
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ep36-40'))
from private_transport import unseal

model = 'minimax/minimax-h3'
root = Path(os.environ['RUNNER_TEMP'])
out = Path('flower-output')
out.mkdir(exist_ok=True)
run = os.environ['GITHUB_RUN_ID']
branch = os.environ['GITHUB_REF_NAME']
repo = os.environ['GITHUB_REPOSITORY']
url = f'https://api.github.com/repos/{repo}/contents/protoface/flower/input-{run}.json'
for _ in range(120):
    r = httpx.get(url, params={'ref': branch, 't': int(time.time())}, headers={'Accept':'application/vnd.github.raw+json'}, timeout=45)
    if r.status_code == 200:
        break
    if r.status_code not in (404, 502, 503):
        r.raise_for_status()
    time.sleep(10)
else:
    raise TimeoutError('Reference transfer timed out')
bundle = unseal(r.json(), (root/'input.pem').read_bytes(), run)
with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
    archive.extractall(root/'assets')
assets = root/'assets'
clips = json.loads((assets/'clips.json').read_text())
client = httpx.Client(base_url='https://api.protoface.com', headers={'Authorization':'Bearer '+os.environ['PROTOFACE_API_KEY']},timeout=120)
contract = api(client,'GET','/v1/models/'+model)
schema = contract['request_schemas']['video.general']
for index, clip in enumerate(clips,1):
    target = out/f'clip-{index:02}.mp4'
    voice = root/(clip['speaker']+'.mp3')
    body = dict(prompt=clip['prompt'], reference=[data_uri(assets/f'board-{index:02}.jpg')],quality='480p',duration_seconds=5,aspect_ratio='16:9',generate_audio=True,enhance_prompt=False)
    if clip['speaker'] and voice.exists():
        body['audio'] = [data_uri(voice,'audio/mpeg')]
        body['prompt'] += ' 音频仅用于保持说话人的音色，台词完全按本段。'
    validate(body,schema)
    digest = hashlib.sha256(json.dumps(body,sort_keys=True).encode()).hexdigest()
    created = api(client,'POST','/v1/run/'+model,headers={'Idempotency-Key':'precious-flower-'+digest[:40]},json=body)
    rid = created['id']
    print(f'Clip {index}: {rid}',flush=True)
    (out/f'run-{index:02}.json').write_text(json.dumps({'id':rid,'part':index}))
    for _ in range(240):
        status = api(client,'GET',f'/v1/runs/{rid}/status')['status']
        if status == 'completed':
            break
        if status in ('failed','canceled'):
            raise RuntimeError(f'Clip {index}: {status}')
        time.sleep(10)
    else:
        raise TimeoutError(rid)
    result = api(client,'GET',f'/v1/runs/{rid}')
    media = (result.get('video') or {}).get('url') or next(x['file']['url'] for x in result['outputs'] if x['modality']=='video')
    raw = root/'current.mp4'
    response = httpx.get(media,follow_redirects=True,timeout=120)
    response.raise_for_status()
    raw.write_bytes(response.content)
    subprocess.run(['ffmpeg','-loglevel','error','-y','-i',str(raw),'-map','0:v:0','-map','0:a:0','-vf','scale=854:480:force_original_aspect_ratio=decrease,pad=854:480:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=24,tpad=stop_mode=clone:stop_duration=0.2','-af','apad','-t','5','-c:v','libx264','-pix_fmt','yuv420p','-c:a','aac','-ar','48000','-ac','2',str(target)],check=True)
    if clip['speaker'] and not voice.exists():
        subprocess.run(['ffmpeg','-loglevel','error','-i',str(raw),'-ss',str(clip['start']),'-t',str(clip['length']),'-vn','-ac','1',str(voice)],check=True)
listing = out/'clips.txt'
listing.write_text(''.join(f"file 'clip-{i:02}.mp4'\n" for i in range(1,13)))
subprocess.run(['ffmpeg','-loglevel','error','-f','concat','-safe','0','-i',str(listing),'-c:v','copy','-c:a','aac','-t','60','-movflags','+faststart',str(out/'Precious-Flower-480p.mp4')],check=True)
