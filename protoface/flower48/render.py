"""Render only requested five-second units. Plaintext material stays off the repository."""
import base64
import concurrent.futures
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
import numpy as np
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ep36-40'))
from private_transport import seal, unseal
from review import compare_panels, speech_review

MODEL = 'minimax/minimax-h3'
IDS = set(range(1, 13))
TRANSIENT = {408, 429, 500, 502, 503, 504}


def selection(value):
    parts = sorted(IDS) if value == 'all' else [int(n) for n in value.split(',')]
    if not parts or len(parts) != len(set(parts)) or not set(parts) <= IDS:
        raise ValueError('Invalid selected unit numbers')
    return parts


def fetch(client, method, url, **options):
    for i in range(6):
        try:
            r = client.request(method, url, **options)
        except httpx.TransportError:
            if i == 5:
                raise
        else:
            if r.status_code not in TRANSIENT or i == 5:
                if not r.is_success:
                    raise RuntimeError(f'{method} HTTP {r.status_code}')
                return r
        time.sleep(min(4 * (i + 1), 20))


def exchange(run, attempt, root):
    repo = os.environ['GITHUB_REPOSITORY']
    path = f'https://api.github.com/repos/{repo}/contents/packet.json'
    headers = {'Authorization': 'Bearer '+os.environ['GH_TOKEN'], 'Accept': 'application/vnd.github.raw+json'}
    with httpx.Client(timeout=40) as c:
        for _ in range(180):
            try:
                r = c.get(path, params={'ref':f'flower-transfer/{run}-{attempt}','t':int(time.time())}, headers=headers)
            except httpx.TransportError:
                time.sleep(10)
                continue
            if r.status_code == 200:
                clear = unseal(r.json(), (root/'input.pem').read_bytes(), f'{run}-{attempt}')
                return zipfile.ZipFile(io.BytesIO(clear))
            if r.status_code not in TRANSIENT | {404}:
                raise RuntimeError(f'GitHub exchange HTTP {r.status_code}')
            time.sleep(10)
    raise TimeoutError('Encrypted packet did not arrive')


def body_for(archive, clip):
    n = clip['id']
    frames = clip['panels']
    if [p['id'] for p in frames] != list(range(4*n-3,4*n+1)) or [p['frames'] for p in frames].count(0) or sum(p['frames'] for p in frames) != 120 or min(p['frames'] for p in frames) < 1:
        raise ValueError(f'Invalid four-frame storyboard in unit {n}')
    def uri(name, mime):
        return f'data:{mime};base64,' + base64.b64encode(archive.read(name)).decode()
    return dict(prompt=clip['prompt'],reference=[uri(f"frames/{p['id']:02}.jpg",'image/jpeg') for p in frames],
                audio=[uri(f'voice/{n:02}.mp3','audio/mpeg')],quality='480p',duration_seconds=5,
                aspect_ratio='16:9',generate_audio=True,enhance_prompt=False)


def inspect_movie(path):
    info = json.loads(subprocess.check_output(['ffprobe','-v','error','-show_streams','-show_format','-of','json',str(path)]))
    dur = float(info['format']['duration'])
    raw = subprocess.check_output(['ffmpeg','-v','error','-i',str(path),'-an','-vf','fps=8,scale=160:90','-f','rawvideo','-pix_fmt','rgb24','-'])
    frames = np.frombuffer(raw,dtype=np.uint8).reshape(-1,90,160,3)
    if len(frames)<2:
        raise ValueError('Clip contains fewer than two decodable frames')
    diffs = np.abs(np.diff(frames.astype(float),axis=0)).mean((1,2,3))
    result={'duration':dur,'audio':any(s['codec_type']=='audio' for s in info['streams']),
            'motion_median':round(float(np.median(diffs)),2),'possible_cuts':[round((i+1)/8,3) for i in np.where(diffs>20)[0]],
            'review_flags':[]}
    if np.median(diffs)<.8: result['review_flags'].append('low motion')
    if dur<4.9: result['review_flags'].append('short output')
    if not result['audio']: result['review_flags'].append('no native audio')
    picks=np.linspace(0,len(frames)-1,12).astype(int)
    sheet=Image.new('RGB',(4*160,3*104),'black')
    draw=ImageDraw.Draw(sheet)
    for i,j in enumerate(picks):
        x=i%4*160;y=i//4*104
        sheet.paste(Image.fromarray(frames[j]),(x,y))
        draw.text((x+2,y+90),f'{j/8:.2f}s',fill='white')
    buf=io.BytesIO();sheet.save(buf,format='JPEG',quality=88)
    return result,buf.getvalue()


def main():
    root=Path(os.environ['RUNNER_TEMP'])
    run=os.environ['GITHUB_RUN_ID']; attempt=os.environ['GITHUB_RUN_ATTEMPT']
    take=int(os.environ['PF_TAKE'])
    if not 1<=take<=99: raise ValueError('Invalid take')
    chosen=selection(os.environ['PF_PARTS'])
    dest=Path('sealed-results');dest.mkdir(exist_ok=True)
    with exchange(run,attempt,root) as inputs:
        clips=json.loads(inputs.read('clips.json'))
        if [c['id'] for c in clips]!=sorted(IDS): raise ValueError('Expected 12 units')
        recipient=inputs.read('return.pem')
        with httpx.Client(base_url='https://api.protoface.com',headers={'Authorization':'Bearer '+os.environ['PROTOFACE_API_KEY']},timeout=120) as client:
            model=fetch(client,'GET','/v1/models/'+MODEL).json()
            if model.get('available') is False: raise RuntimeError('Provider model unavailable')
            validate=Draft202012Validator(model['request_schemas']['video.general'])
            bodies={}
            for n in chosen:
                b=body_for(inputs,clips[n-1])
                error=next(validate.iter_errors(b),None)
                if error: raise ValueError(f'Unit {n} violates {list(error.path)} {error.validator}')
                bodies[n]=b
            def generate(n):
                body=bodies[n]
                digest=hashlib.sha256(json.dumps(body,sort_keys=True).encode()).hexdigest()
                req=fetch(client,'POST','/v1/run/'+MODEL,json=body,headers={'Idempotency-Key':f'pf48-{take}-{digest[:44]}'}).json()
                rid=req['id']
                print(f'Accepted unit {n:02} run {rid}',flush=True)
                for _ in range(540):
                    status=fetch(client,'GET',f'/v1/runs/{rid}/status').json()['status']
                    if status=='completed': break
                    if status in ('failed','canceled','cancelled'): raise RuntimeError(f'Provider status {status}, run {rid}')
                    time.sleep(7)
                else: raise TimeoutError(f'Provider run {rid}')
                result=fetch(client,'GET',f'/v1/runs/{rid}').json()
                url=(result.get('video') or {}).get('url') or next(o['file']['url'] for o in result['outputs'] if o['modality']=='video')
                with httpx.Client(follow_redirects=True,timeout=180) as media:
                    video=fetch(media,'GET',url).content
                path=root/f'part-{n:02}.mp4';path.write_bytes(video)
                # Preserve the paid output before diagnostics, even if decoding fails.
                report={'unit':n,'run':rid,'take':take,'credits':result.get('credits',{}).get('charged')}
                packet=io.BytesIO()
                with zipfile.ZipFile(packet,'w') as z:
                    z.writestr('native.mp4',video)
                    try:
                        metrics,sheet=inspect_movie(path);report.update(metrics);z.writestr('review.jpg',sheet)
                    except Exception as exc: report['review_flags']=['decode review required: '+type(exc).__name__]
                    flags = report.setdefault('review_flags', [])
                    try:
                        clip = clips[n-1]
                        references = [inputs.read(f"frames/{p['id']:02}.jpg") for p in clip['panels']]
                        comparison, report['panel_reviews'] = compare_panels(path, clip, references)
                        z.writestr('reference-comparison.jpg', comparison)
                    except Exception as exc:
                        flags.append('reference comparison unavailable: '+type(exc).__name__)
                    try:
                        report['speech'], speech_flags = speech_review(path, clips[n-1]['cues'])
                        flags.extend(speech_flags)
                    except Exception as exc:
                        flags.append('speech transcription unavailable: '+type(exc).__name__)
                    z.writestr('qa.json',json.dumps(report, ensure_ascii=False))
                encoded=seal(packet.getvalue(),recipient,f'{run}-{attempt}-{n:02}')
                (dest/f'{n:02}.json').write_text(json.dumps(encoded))
                print(f'Finished unit {n:02}, credits={report["credits"]}, flags={report.get("review_flags")}',flush=True)
            failures=[]
            with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
                jobs={pool.submit(generate,n):n for n in chosen}
                for job in concurrent.futures.as_completed(jobs):
                    try: job.result()
                    except Exception as exc:
                        n=jobs[job];failures.append(n)
                        print(f'Unit {n:02}: {type(exc).__name__} '+(str(exc) if isinstance(exc,(RuntimeError,TimeoutError)) else ''),flush=True)
            if failures: raise RuntimeError('Unfinished unit numbers '+str(sorted(failures)))


if __name__=='__main__':main()
