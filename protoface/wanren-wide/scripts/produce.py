"""Build the pilot, or render/repair it via Protoface. Run from the repo root."""
import argparse
import base64
import hashlib
import json
import math
import os
import shutil
import subprocess
import time
from pathlib import Path
from urllib.parse import urlencode, quote
from urllib.request import Request, urlopen

from PIL import Image

ROOT = Path('episode')
OUT = Path('output')
OUT.mkdir(exist_ok=True)
SHOTS = json.loads((ROOT / 'shots.json').read_text())
MODEL = 'minimax/minimax-h3'
API = 'https://api.protoface.com/v1'
SERIES = 'wanren-zero-ep01'
CUT = 'ep01-wide-480p-cover-face-v1'
CUES = json.loads((ROOT/'dialogue.json').read_text())
BLOCKS = {s['group']: [] for s in SHOTS}
for shot in SHOTS:
    BLOCKS[shot['group']].append(shot)
BLOCK_SECONDS = 5
MIN_RENDER_SECONDS = 4
CREDITS_PER_SECOND = 1
REFERENCE_CREDITS = 3
EPISODE_SECONDS = BLOCK_SECONDS * len(BLOCKS)
CAP = 150


def dump(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False))


def call(path, body=None, key=None):
    headers = {'Authorization': 'Bearer ' + os.environ['PROTOFACE_API_KEY']}
    if key:
        headers['Idempotency-Key'] = key
    data = None
    if body is not None:
        headers['Content-Type'] = 'application/json'
        data = json.dumps(body, ensure_ascii=False).encode()
    with urlopen(Request(API + path, data=data, headers=headers), timeout=90) as response:
        return json.load(response)


def inventory():
    rows = []
    cursor = None
    while True:
        query = {'limit': 100}
        if cursor:
            query['starting_after'] = cursor
        page = call('/runs?' + urlencode(query))
        for brief in page['data']:
            if brief.get('created_at', '9999') < '2026-12-07':
                return sorted(rows, key=lambda r:r['created_at'])
            # Some list projections omit metadata. Read details when necessary.
            r = brief if 'metadata' in brief else call('/runs/' + quote(brief['id'], safe=''))
            if (r.get('metadata') or {}).get('episode') == SERIES:
                rows.append(call('/runs/' + quote(r['id'], safe='')))
        if not page.get('has_more'):
            return sorted(rows, key=lambda r: r['created_at'])
        cursor = page['next_cursor']


def reserved_or_charged(r):
    if r['status'] in ('failed', 'canceled', 'completed'):
        return int(r['credits']['charged'])
    return int(r['credit_estimate']['maximum_reserved_credits'])


def localtime(frames):
    return f'{frames/24:.3f}'


def prompt(unit, shots, correction=''):
    offset = shots[0]['start']
    guide = '分隔线右侧是一张动作参考。' if len(shots)==1 else '本段五秒，分隔线右侧三格从上至下依次对应三个镜头。'
    sections = [(ROOT/'director.md').read_text(), guide+'方括号标出每镜在本段的起止秒数；“本镜”时间从相应切点重新计零。输出单幅满屏动画，干净对白与拟音，配乐后加。']
    for s in shots:
        sections.append(f"{s['id']} [{localtime(s['start']-offset)}, {localtime(s['end']-offset)}) 秒  {s['title']}\n"+
                        '\n'.join(s[k] for k in ['camera','action','face','voice','sound','cut']))
    track=[]
    for shot in shots:
        if 'words' in shot:
            start=shot['start']/24
            end=shot['end']/24
            matching=[c for c in CUES if min(end,c['end'])>max(start,c['start']) and c['speaker']==shot['speaker']]
            lo=max(start,matching[0]['start']) if matching else start
            hi=min(end,matching[-1]['end']) if matching else end
            track.append(f"{lo-offset/24:.2f}–{hi-offset/24:.2f}秒，{shot['speaker']}，{shot['words']}")
    sections.append('片段录音时间表，每句只说一次。'+' / '.join(track) if track else '本段全程无对白，无有声心声。')
    if len(shots)==1:
        sections.append('右侧单格对应这个镜头。目标动作和台词在上述时间内演完，剩余到第4秒只延续最后姿态与环境声，不重复动作。')
    if correction:
        sections.append('本次返修重点：'+correction)
    return '\n\n'.join(sections)


def reference(unit, shots):
    # Each 16:9 frame stays wide. Read the triptych vertically, top to bottom.
    width, height = 1024, 576
    strip = Image.new('RGB', (width, height * len(shots)))
    for i, shot in enumerate(shots):
        with Image.open(ROOT/'frames'/f"{shot['id']}.jpg") as panel:
            if panel.size != (width, height):
                raise ValueError(f"Invalid wide panel: {shot['id']}")
            strip.paste(panel, (0, i * height))
    strip.save(OUT/f'{unit}.jpg', quality=92)
    with Image.open(ROOT/'face-master.png') as original:
        portrait = original.crop((140, 72, 890, 1072)).convert('RGB')
        face_height = min(1040, strip.height)
        face = portrait.resize((3*face_height//4, face_height), Image.Resampling.LANCZOS)
    reference_image = Image.new('RGB', (face.width + 18 + width, strip.height), '#112528')
    reference_image.paste(face, (0, (strip.height - face.height)//2))
    reference_image.paste(strip, (face.width + 18, 0))
    reference_path = OUT/f'{unit}-reference.jpg'
    reference_image.save(reference_path, quality=93)
    return 'data:image/jpeg;base64,'+base64.b64encode(reference_path.read_bytes()).decode()


def plan():
    assert len(BLOCKS)==14 and len(SHOTS)==42 and SHOTS[0]['start']==0 and SHOTS[-1]['end']==EPISODE_SECONDS*24
    for i,s in enumerate(SHOTS):
        assert s['id']==f'S{i+1:02d}' and s['end']>s['start']
        assert i==0 or s['start']==SHOTS[i-1]['end']
    for unit, group in BLOCKS.items():
        assert len(group)==3 and group[-1]['end']-group[0]['start']==BLOCK_SECONDS*24
        reference(unit,group)
        (OUT/f'{unit}.txt').write_text(prompt(unit,group))
    shutil.copy(ROOT/'hero.jpg',OUT/'hero.jpg')
    print('42 shots / 14 x 5 s / 1680 frames at 24 fps. Estimate: 112 credits initial, 8 per block repair, 7 per shot repair.')


def fetch_run(unit, group, history, repair=''):
    seconds = MIN_RENDER_SECONDS if len(group)==1 else BLOCK_SECONDS
    estimate = math.ceil(seconds*CREDITS_PER_SECOND) + REFERENCE_CREDITS
    body = dict(operation='video.general',duration_seconds=seconds,quality='480p',
                aspect_ratio='16:9',generate_audio=True,enhance_prompt=False,
                reference=[reference(unit,group)],prompt=prompt(unit,group,repair))
    if repair:
        instructions=json.loads((ROOT/'edit.json').read_text()).get('targeted_repairs',{})
        spec = instructions.get(unit,{})
        if spec and repair == spec['direction']:
            frame = spec['frame']
            if frame not in {s['id'] for s in group}:
                raise ValueError('Repair keyframe must belong to the same unit')
            ref = (ROOT/'frames'/f'{frame}.jpg').read_bytes()
            body['reference'] = ['data:image/jpeg;base64,'+base64.b64encode(ref).decode()]
            body['prompt'] = repair
    sig=hashlib.sha256(json.dumps(body,sort_keys=True).encode()).hexdigest()[:28]
    previous=[r for r in history if r['metadata'].get('cut')==CUT and r['metadata'].get('sig')==sig and r['metadata'].get('unit')==unit
              and r['status'] not in ('failed','canceled')]
    if previous:
        r=previous[-1]
    else:
        spent=sum(map(reserved_or_charged,history))
        if spent+estimate>CAP:
            raise SystemExit(f'Episode budget: {spent} recorded, next estimate {estimate}, ceiling {CAP}.')
        attempt=1+sum(r['metadata'].get('sig')==sig and r['metadata'].get('unit')==unit for r in history)
        body['metadata']={'episode':SERIES,'cut':CUT,'unit':unit,'sig':sig}
        r=call('/run/'+MODEL,body,f'{SERIES}-{unit}-{sig}-{attempt}')
        print('Run',r['id'],'unit',unit,'reserved',r['credit_estimate'],flush=True)
    rid=r['id']
    last_state = None
    for _ in range(600):
        state=call('/runs/'+quote(rid,safe='')+'/status')['status']
        if state != last_state:
            print(unit, rid, state, flush=True)
            last_state=state
        if state in ('completed','failed','canceled'):
            break
        time.sleep(3)
    final=call('/runs/'+quote(rid,safe=''))
    if final['status']!='completed':
        raise SystemExit(f"{unit}: {rid} {final['status']}; resume same inputs to retrieve active job.")
    return final


def download(unit, run):
    dest=OUT/f'{unit}.mp4'
    with urlopen(run['video']['url'],timeout=120) as inp, dest.open('wb') as out:
        shutil.copyfileobj(inp,out)
    return dest


def ff(*args):
    subprocess.run(['ffmpeg','-hide_banner','-loglevel','error','-y',*map(str,args)],check=True)


def assemble(sources):
    edits=json.loads((ROOT/'edit.json').read_text())
    segments=[]
    for s in SHOTS:
        unit=s['id']
        source,start=sources[unit]
        duration=(s['end']-s['start'])/24
        e=edits.get(unit,{})
        audio_shift=float(e.get('audio_delay_ms',0))
        gain=float(e.get('audio_gain_db',0))
        video='fps=24,scale=854:480:force_original_aspect_ratio=decrease,pad=854:480:(ow-iw)/2:(oh-ih)/2,setdar=16/9:max=10000'
        if unit=='S42':
            font='/usr/share/fonts/opentype/noto/NotoSerifCJK-Bold.ttc'
            for row,words in enumerate(['这次，你会死在','一个小孩手里。']):
                video+=f",drawtext=fontfile={font}:text='{words}':fontsize=30:fontcolor=0x791e26:box=1:boxcolor=0xe9dfc5@0.92:boxborderw=10:x=(w-tw)/2:y=h*0.38+{row*45}"
        audio='aresample=48000,aformat=channel_layouts=stereo,'
        if audio_shift<0:
            audio+=f'atrim=start={-audio_shift/1000},asetpts=PTS-STARTPTS,'
        elif audio_shift>0:
            audio+=f'adelay={round(audio_shift)}:all=1,'
        audio+=f'volume={gain}dB,apad,atrim=duration={duration}'
        dest=OUT/f'{unit}.mp4.edit.mp4'
        ff('-ss',start,'-t',duration,'-i',source,'-vf',video,'-af',audio,
           '-t',duration,'-c:v','libx264','-threads',2,'-pix_fmt','yuv420p','-c:a','aac',dest)
        segments.append(dest)
    # Concatenate decoded tracks separately so AAC priming cannot shift picture cuts.
    inputs = [arg for segment in segments for arg in ('-threads', '1', '-i', segment)]
    music=f"aevalsrc=0.021*(sin(2*PI*55*t)+0.45*sin(2*PI*82.407*t))*(0.6+0.4*cos(2*PI*1.5*t)):s=48000:d={EPISODE_SECONDS}"
    video_tracks=''.join(f'[{i}:v]' for i in range(len(SHOTS)))
    audio_trims=''.join(f"[{i}:a]atrim=end_sample={(s['end']-s['start'])*2000},asetpts=PTS-STARTPTS[a{i}];" for i,s in enumerate(SHOTS))
    audio_tracks=''.join(f'[a{i}]' for i in range(len(SHOTS)))
    filt=(video_tracks+f'concat=n={len(SHOTS)}:v=1:a=0,setpts=N/(24*TB)[v];'+audio_trims+
          audio_tracks+f'concat=n={len(SHOTS)}:v=0:a=1[dialogue];'+
          f"[{len(SHOTS)}:a]volume='if(between(t,58.3,61),0,1)':eval=frame,afade=t=in:d=0.3,afade=t=out:st=67.4:d=1.4[m];"+
          "[dialogue][m]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95:latency=1[a]")
    ff(*inputs,'-f','lavfi','-i',music,'-filter_complex_threads',2,'-filter_complex',filt,
       '-map','[v]','-map','[a]','-r',24,'-aspect','16:9','-t',EPISODE_SECONDS,'-c:v','libx264',
       '-threads',2,'-c:a','aac','-movflags','+faststart',OUT/'episode.mp4')
    subprocess.run(['python','scripts/review.py'],check=True)


def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('mode',choices=['plan','render','repair','edit'])
    ap.add_argument('--shot',choices=[s['id'] for s in SHOTS]+list(BLOCKS),default='S08')
    ap.add_argument('--fix',default='')
    args=ap.parse_args()
    plan()
    if args.mode=='plan':
        return
    if args.mode=='repair' and not args.fix.strip():
        raise SystemExit('Describe the failed action, voice or lip movement for this shot.')
    if not os.environ.get('PROTOFACE_API_KEY'):
        raise SystemExit('Missing PROTOFACE_API_KEY repository secret.')
    if args.mode in ('render','repair'):
        global CREDITS_PER_SECOND, REFERENCE_CREDITS
        model=call('/models/'+MODEL)
        if not model.get('available'):
            raise SystemExit('MiniMax H3 is currently unavailable.')
        pricing=model['pricing']
        CREDITS_PER_SECOND=float(pricing['qualities']['480p']['credits_per_second'])
        addon=next(x for x in pricing['add_ons'] if x['id']=='reference_image')['by_quality']['480p']
        REFERENCE_CREDITS=math.ceil(max(0,1-addon.get('included',0))*addon['credits_each'])
        print('Live H3 rate:', CREDITS_PER_SECOND, 'credits/second +', REFERENCE_CREDITS, 'per submitted reference.', flush=True)
    history=inventory()
    units={r['metadata']['unit']:r for r in history if r['status']=='completed' and r['metadata'].get('cut')==CUT}
    if args.mode=='render':
        active={r['metadata'].get('unit') for r in history if r['metadata'].get('cut')==CUT and r['status'] not in ('failed','canceled')}
        projected=sum(map(reserved_or_charged,history)) + len(set(BLOCKS)-active)*(math.ceil(BLOCK_SECONDS*CREDITS_PER_SECOND)+REFERENCE_CREDITS)
        if projected>CAP:raise SystemExit(f'Full episode estimate {projected} exceeds {CAP} credits.')
        for unit,group in BLOCKS.items():
            if unit not in units:
                units[unit]=fetch_run(unit,group,history)
                history=inventory()
    if not set(BLOCKS)<=units.keys():
        raise SystemExit('Complete all fourteen base blocks before editing or repairing.')
    if args.mode=='repair':
        edits=json.loads((ROOT/'edit.json').read_text())
        batch=edits.get('targeted_repairs',{}) if args.fix=='use target notes' else {}
        requests={key:value['direction'] for key,value in batch.items()} or {args.shot:args.fix.strip()}
        for target, direction in requests.items():
            group=BLOCKS.get(target) or [s for s in SHOTS if s['id']==target]
            if not group:
                raise ValueError('Unknown repair unit')
            units[target]=fetch_run(target,group,history,direction)
            history=inventory()
    latest=inventory()
    dump(OUT/'charges.json',[dict(id=r['id'],unit=r['metadata']['unit'],status=r['status'],
                                  credits=reserved_or_charged(r)) for r in latest])
    sources={}
    for unit,group in BLOCKS.items():
        src=download(unit,units[unit])
        for s in group:
            sources[s['id']]=(src,(s['start']-group[0]['start'])/24)
            patch=units.get(s['id'])
            if patch and patch['created_at']>units[unit]['created_at']:
                sources[s['id']]=(download(s['id'],patch),0)
    assemble(sources)


if __name__=='__main__':
    main()
