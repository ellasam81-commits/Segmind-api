from concurrent.futures import ThreadPoolExecutor, as_completed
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
from jsonschema import Draft202012Validator
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ep01'))
from produce import api, data_uri
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ep36-40'))
from private_transport import seal, unseal

model = 'minimax/minimax-h3'
root = Path(os.environ['RUNNER_TEMP'])
out = root/'flower-work'
out.mkdir(exist_ok=True)
run = os.environ['GITHUB_RUN_ID']
branch = os.environ['GITHUB_REF_NAME']
repo = os.environ['GITHUB_REPOSITORY']
url = f'https://api.github.com/repos/{repo}/contents/protoface/flower/input-{run}.json'
for _ in range(120):
    r = httpx.get(url, params={'ref': branch, 't': int(time.time())}, headers={'Accept':'application/vnd.github.raw+json','Authorization':'Bearer '+os.environ['GITHUB_TOKEN']}, timeout=45)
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
model_client = httpx.Client(base_url='https://api.protoface.com',
                          headers={'Authorization':'Bearer '+os.environ['PROTOFACE_API_KEY']},timeout=120)
contract = api(model_client,'GET','/v1/models/'+model)
schema = contract['request_schemas']['video.general']
delivery = Path('flower-output')
delivery.mkdir(exist_ok=True)
numbers = [clip['number'] for clip in clips]
allowed = set(range(1,13)) - {8}
if len(set(numbers)) != len(numbers) or not set(numbers) <= allowed:
    raise ValueError('Unexpected episode clip numbers')


def submit(body):
    digest = hashlib.sha256(json.dumps(body,sort_keys=True).encode()).hexdigest()
    for attempt in range(8):
        res = model_client.post('/v1/run/'+model,headers={'Idempotency-Key':'flower-ep1-'+digest[:40]},json=body)
        if res.status_code not in (429,502,503,504):
            break
        time.sleep(min(10+attempt*10,50))
    if not res.is_success:
        raise RuntimeError('Submit HTTP '+str(res.status_code)+' '+str(res.json().get('error',{}).get('code','')))
    return res.json()['id']


def render(clip):
    num = clip['number']
    voice_name = clip['speaker']
    voice = assets/(voice_name+'.mp3')
    body = dict(prompt=clip['prompt'],reference=[data_uri(assets/f'board-{num:02}.jpg')],quality='480p',
                duration_seconds=5,aspect_ratio='16:9',generate_audio=True,enhance_prompt=False)
    if voice_name and voice.exists():
        body['audio'] = [data_uri(voice,'audio/mpeg')]
        body['prompt'] += ' 声音参考只匹配此说话人的音色和新加坡华语口音，不复读参考台词。'
    error = next(Draft202012Validator(schema).iter_errors(body),None)
    if error:
        raise ValueError('Invalid field '+str(list(error.absolute_path))+' '+str(error.validator))
    rid = clip.get('recover') or submit(body)
    print('Accepted',num,rid,flush=True)
    for _ in range(360):
        response = model_client.get(f'/v1/runs/{rid}/status')
        if response.status_code in (429,502,503,504):
            time.sleep(10)
            continue
        response.raise_for_status()
        summary = response.json()
        if summary['status']=='completed':
            break
        if summary['status'] in ('failed','canceled','cancelled'):
            error=summary.get('error') or {}
            # Full provider feedback stays within the encrypted result.
            save_private(num,json.dumps({'id':rid,'error':error}).encode(),'error')
            raise RuntimeError('Provider status '+str(error.get('code','failed')))
        time.sleep(8)
    else:
        raise TimeoutError(rid)
    result=api(model_client,'GET',f'/v1/runs/{rid}')
    url=(result.get('video') or {}).get('url') or next(x['file']['url'] for x in result['outputs'] if x['modality']=='video')
    raw=out/f'{num:02}.mp4'
    response=httpx.get(url,follow_redirects=True,timeout=120)
    response.raise_for_status()
    raw.write_bytes(response.content)
    save_private(num,raw.read_bytes(),'video')
    if voice_name and not voice.exists():
        subprocess.run(['ffmpeg','-loglevel','error','-y','-i',str(raw),'-vn','-ar','24000','-ac','1','-t','5',str(voice)],check=True)
    print('Completed',num,'credits',result.get('credits',{}).get('charged'),flush=True)


def save_private(number,data,kind):
    name=f'{number:02}-{kind}'
    enc=seal(data,(assets/'return.pem').read_bytes(),run+'-'+name)
    (delivery/(name+'.json')).write_text(json.dumps(enc))


def series(group):
    failures=[]
    for clip in group:
        try:
            render(clip)
        except Exception as exc:
            failures.append(clip['number'])
            print('Failed part',clip['number'],type(exc).__name__,str(exc)[:150] if isinstance(exc,(ValueError,RuntimeError)) else '',flush=True)
    return failures


groups={}
for clip in clips:
    groups.setdefault(clip['speaker'] or 'ambient',[]).append(clip)
with ThreadPoolExecutor(max_workers=3) as pool:
    work=[pool.submit(series,group) for group in groups.values()]
    failed=[number for future in as_completed(work) for number in future.result()]
if failed:
    raise RuntimeError('Parts requiring review: '+str(sorted(failed)))
