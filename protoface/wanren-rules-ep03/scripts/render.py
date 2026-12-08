"""Render the episode's fourteen 5-second camera blocks using the private input packet."""
import base64
import hashlib
import json
import os
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

API='https://api.protoface.com/v1'
MODEL='minimax/minimax-h3'
EPISODE='wanren-zero-ep03'
CUT='opening-action-retake-v1'
CAP=150
OUT=Path('output')
OUT.mkdir(exist_ok=True)

def api(path, body=None, key=None):
    headers={'Authorization':'Bearer '+os.environ['PROTOFACE_API_KEY']}
    if key:headers['Idempotency-Key']=key
    data=None
    if body is not None:
        headers['Content-Type']='application/json'
        data=json.dumps(body,ensure_ascii=False).encode()
    for attempt in range(7):
        try:
            with urlopen(Request(API+path,headers=headers,data=data),timeout=90) as response:return json.load(response)
        except HTTPError as exc:
            if exc.code not in (429,500,502,503,504) or attempt==6:raise
        except URLError:
            if attempt==6:raise
        time.sleep(min(40,2**(attempt+1)))

def history():
    found=[];cursor=None
    while True:
        query={'limit':100}
        if cursor:query['starting_after']=cursor
        page=api('/runs?'+urlencode(query))
        for brief in page['data']:
            if brief.get('created_at','9999')<'2026-12-07':return found
            full=brief if 'metadata' in brief else api('/runs/'+quote(brief['id'],safe=''))
            if (full.get('metadata') or {}).get('episode')==EPISODE:
                found.append(api('/runs/'+quote(full['id'],safe='')))
        if not page.get('has_more'):return found
        cursor=page['next_cursor']

def cost(row):
    if row['status'] in ('completed','canceled','failed'):return int(row['credits']['charged'])
    return int(row['credit_estimate']['maximum_reserved_credits'])

def run():
    refs=json.loads(Path('episode/render.json').read_text())
    if [r['id'] for r in refs]!=['B01','B02','B03','B04']:
        raise ValueError('Expected four opening takes')
    previous=history()
    running={};todo=[]
    for ref in refs:
        unit=ref['id']
        image=Path('episode/refs',unit+'.jpg').read_bytes()
        body=dict(operation='video.general',duration_seconds=5,quality='480p',aspect_ratio='16:9',
                  generate_audio=True,enhance_prompt=False,prompt=ref['prompt'],
                  reference=['data:image/jpeg;base64,'+base64.b64encode(image).decode()])
        sig=hashlib.sha256(json.dumps(body,sort_keys=True).encode()).hexdigest()[:28]
        hit=next((r for r in previous if r.get('metadata',{}).get('sig')==sig and r['metadata'].get('cut')==CUT),None)
        if hit:
            running[unit]=hit
        else:
            body['metadata']=dict(episode=EPISODE,cut=CUT,unit=unit,sig=sig)
            todo.append((unit,body,EPISODE+'-'+CUT+'-'+unit+'-'+sig))
    spent=sum(cost(row) for row in previous)
    if spent<104 or spent+8*len(todo)>CAP:
        raise ValueError('Episode ledger outside approved retake budget')
    print('Existing credits',spent,'new takes',len(todo),'maximum total',spent+8*len(todo),flush=True)
    failures={}
    for unit,body,key in todo:
        try:
            row=api('/run/'+MODEL,body,key)
        except HTTPError as e:
            failures[unit]={'code':e.code,'step':'submit'}
            if e.code in (401,402,403,429):break
            continue
        running[unit]=row
        if row['credit_estimate']['maximum_reserved_credits']>8:
            raise ValueError('Unexpected provider price')
    for _ in range(240):
        pending=False
        for unit,row in list(running.items()):
            if (OUT/(unit+'.mp4')).is_file() or unit in failures:continue
            state=api('/runs/'+quote(row['id'],safe=''))
            if state['status']=='completed':
                with urlopen(state['video']['url'],timeout=120) as response:
                    clip=response.read()
                if len(clip)<2048:raise ValueError('Incomplete video')
                (OUT/(unit+'.mp4')).write_bytes(clip)
                print(unit,'completed',cost(state),flush=True)
            elif state['status'] in ('failed','canceled'):failures[unit]={'status':state['status']}
            else:pending=True
        if not pending:break
        time.sleep(5)
    (OUT/'diagnostic.json').write_text(json.dumps(failures))
    ledger=[dict(id=r['id'],unit=r['metadata']['unit'],cut=r['metadata'].get('cut'),status=r['status'],credits=cost(r)) for r in history()]
    (OUT/'charges.json').write_text(json.dumps(ledger))
    if len(list(OUT.glob('B*.mp4')))!=4:raise RuntimeError('Some opening takes outstanding')

if __name__=='__main__':run()
