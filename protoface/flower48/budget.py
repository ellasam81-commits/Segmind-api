"""Four fifteen-second H3 sequences with a live, 100-credit episode ceiling."""
import base64
import io
import json
import hashlib
import math
import os
import subprocess
import time
import zipfile
from decimal import Decimal
from pathlib import Path

import httpx
from jsonschema import Draft202012Validator
from PIL import Image, ImageOps
from render import MODEL, exchange, fetch, inspect_movie, seal


def amount(value):
    n = Decimal(str(value))
    if not n.is_finite() or n < 0:
        raise ValueError("Invalid price")
    return n


def quote(model, duration, pictures, voices):
    p = model['pricing']
    if (p.get('currency'), p.get('meter'), p.get('duration_basis'), p.get('rounding')) != ('credits','output_seconds','requested','ceil_per_job') or p.get('dynamic') or p.get('passthrough'):
        raise ValueError('Cannot bound the live model price')
    quality = p['qualities']['480p']
    base = max(amount(quality['minimum_credits']), max(amount(quality['minimum_seconds']), duration) * amount(quality['credits_per_second']))
    seen = set()
    for addon in p['add_ons']:
        kind = addon['id']
        if kind == 'reference_video':
            continue
        if kind not in ('reference_image', 'reference_audio') or kind in seen or addon['meter'] != 'count':
            raise ValueError('Unrecognized live billing rule')
        seen.add(kind)
        r = addon['by_quality']['480p']
        count = pictures if kind == 'reference_image' else voices
        base += max(0, count - amount(r['included'])) * amount(r['credits_each'])
    if seen != {'reference_image', 'reference_audio'}:
        raise ValueError('Incomplete live model price')
    return math.ceil(base)


def make_body(z, units, private_dir):
    def uri(data, mime):
        return 'data:'+mime+';base64,'+base64.b64encode(data).decode()
    panels = [panel for unit in units for panel in unit['panels']]
    refs = []
    for offset in (0, 6):
        sheet = Image.new('RGB', (896, 756))
        for i, panel in enumerate(panels[offset:offset+6]):
            with Image.open(io.BytesIO(z.read(f"frames/{panel['id']:02}.jpg"))) as pic:
                sheet.paste(ImageOps.fit(pic.convert('RGB'),(448,252)),(i%2*448,i//2*252))
        stream = io.BytesIO()
        sheet.save(stream,format='JPEG',quality=86)
        refs.append(uri(stream.getvalue(),'image/jpeg'))
    args = ['ffmpeg','-v','error']
    for unit in units:
        audio = private_dir/f"guide-{unit['id']:02}.mp3"
        audio.write_bytes(z.read(f"voice/{unit['id']:02}.mp3"))
        args.extend(['-i',str(audio)])
    guide_path = private_dir/f"track-{units[0]['id']:02}.mp3"
    subprocess.run(args+['-filter_complex','[0:a][1:a][2:a]concat=n=3:v=0:a=1[a]','-map','[a]','-t','14.84','-ar','24000','-ac','1','-b:a','80k','-y',str(guide_path)],check=True)
    guide=guide_path.read_bytes()
    prompt = ("Full-screen hand-drawn Singapore 2D anime, 16:9. Two reference sheets, each TWO columns x THREE rows, six beats read left-to-right then down. "
              "Perform ALL twelve beats in sequence, total 15s. Cut between individual full-bleed shots; never photograph or display the grid, panel borders, captions or a static page. "
              "The accompanying 15-second audio is the definitive timed voice performance. Use precisely those speakers, words and silences. Natural face/lip articulation for the named in-frame speaker only; silent listener's mouth rests, reacts with eyes. "
              "Do not read any production direction. No subtitles or writing over the image. Keep cast, wardrobe, prop and lighting continuity, spatially motivated movement and hand contact. "
              "Each block below lasts five seconds; all timestamps WITHIN each block are LOCAL, measured from its own start.\n"+
              '\n'.join(f"BLOCK {i+1} begins at {i*5}s. " + ' '.join(f"[{p['start']:.2f}-{p['end']:.2f}] {p['action']}" for p in u['panels']) + ' Voices: ' + (' / '.join(f"{c['start']:.2f}-{c['end']:.2f} {c['speaker']}({c['mode']}): {c['text']}" for c in u['cues']) or 'Silence') for i,u in enumerate(units)))
    return dict(prompt=prompt,reference=refs,audio=[uri(guide,'audio/mpeg')],quality='480p',duration_seconds=15,aspect_ratio='16:9',generate_audio=True,enhance_prompt=False)


def main():
    if os.environ['PF_TAKE'] != '1' or os.environ['PF_PARTS'] != 'all':
        raise ValueError('Budget edition accepts only the original complete episode')
    root=Path(os.environ['RUNNER_TEMP'])
    session=os.environ['GITHUB_RUN_ID']+'-'+os.environ['GITHUB_RUN_ATTEMPT']
    result_dir=Path('sealed-results')
    result_dir.mkdir(exist_ok=True)
    with exchange(os.environ['GITHUB_RUN_ID'],os.environ['GITHUB_RUN_ATTEMPT'],root) as archive, httpx.Client(base_url='https://api.protoface.com',headers={'Authorization':'Bearer '+os.environ['PROTOFACE_API_KEY']},timeout=150) as api:
        clips=json.loads(archive.read('clips.json'))
        if [c['id'] for c in clips] != list(range(1,13)) or [p['id'] for c in clips for p in c['panels']] != list(range(1,49)) or any(sum(p['frames'] for p in c['panels'])!=120 for c in clips):
            raise ValueError('Invalid 48-panel timing')
        model=fetch(api,'GET','/v1/models/'+MODEL).json()
        if not model.get('available'):
            raise RuntimeError('H3 is unavailable')
        rate=quote(model,15,2,1)
        if rate*4>100:
            raise RuntimeError('Live price exceeds 100 credits per episode. No renders submitted.')
        schema=Draft202012Validator(model['request_schemas']['video.general'])
        bodies=[make_body(archive,clips[i:i+3],root) for i in range(0,12,3)]
        for body in bodies:
            err=next(schema.iter_errors(body),None)
            if err: raise ValueError(f'Invalid body field {list(err.path)}')
        print(f'Live quotation: {rate} per sequence; {rate*4} per episode',flush=True)
        recipient=archive.read('return.pem')
        # Validate every payload before the first paid request. Hash-based keys survive reconnects.
        pending={}
        for n,body in enumerate(bodies,1):
            key='pf48-budget1-'+hashlib.sha256(json.dumps(body,sort_keys=True).encode()).hexdigest()[:48]
            request=api.post('/v1/run/'+MODEL,json=body,headers={'Idempotency-Key':key})
            if not request.is_success:
                # Only encrypted attachments may contain provider messages (which can echo input).
                diag=io.BytesIO()
                with zipfile.ZipFile(diag,'w') as log:
                    log.writestr('qa.json',json.dumps({'http':request.status_code,'detail':request.text[:12000],'accepted':pending}))
                (result_dir/f'{n:02}.json').write_text(json.dumps(seal(diag.getvalue(),recipient,f'{session}-{n:02}')))
                raise RuntimeError(f'Sequence {n} submission HTTP {request.status_code}; private diagnostic saved')
            job=request.json()
            pending[n]=job['id']
            print(f'Accepted sequence {n}: {job["id"]}',flush=True)
        errors=[]
        for _ in range(540):
            for n,rid in list(pending.items()):
                state=fetch(api,'GET',f'/v1/runs/{rid}/status').json()['status']
                if state in ('failed','canceled','cancelled'):
                    errors.append(n); del pending[n]; continue
                if state!='completed': continue
                result=fetch(api,'GET',f'/v1/runs/{rid}').json()
                url=(result.get('video') or {}).get('url') or next(o['file']['url'] for o in result['outputs'] if o['modality']=='video')
                with httpx.Client(follow_redirects=True,timeout=180) as media:
                    video=fetch(media,'GET',url).content
                native=root/f'sequence-{n}.mp4'; native.write_bytes(video)
                report={'sequence':n,'run':rid,'quoted':rate,'credits':result.get('credits',{}).get('charged')}
                stream=io.BytesIO()
                with zipfile.ZipFile(stream,'w') as z:
                    z.writestr('native.mp4',video)
                    try:
                        diag,still=inspect_movie(native);report.update(diag);z.writestr('review.jpg',still)
                    except Exception as error:
                        report['review_flags']=[type(error).__name__]
                    z.writestr('qa.json',json.dumps(report))
                (result_dir/f'{n:02}.json').write_text(json.dumps(seal(stream.getvalue(),recipient,f'{session}-{n:02}')))
                print(f'Finished sequence {n}: charged {report["credits"]}',flush=True)
                del pending[n]
            if not pending: break
            time.sleep(7)
        if pending or errors: raise RuntimeError(f'Unfinished sequences {sorted(list(pending)+errors)}')


if __name__=='__main__':
    main()
