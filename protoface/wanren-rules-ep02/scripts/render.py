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
EPISODE='wanren-zero-ep02'
CUT='rules-wall-480p-v1'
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
    if len(refs)!=14:raise ValueError('Expected fourteen camera blocks')
    rows=history()
    total=sum(cost(row) for row in rows)
    todo=[];runs={}
    for ref in refs:
        unit=ref['id']
        image=Path('episode/refs',unit+'.jpg').read_bytes()
        body=dict(operation='video.general',duration_seconds=5,quality='480p',aspect_ratio='16:9',generate_audio=True,enhance_prompt=False,prompt=ref['prompt'],reference=['data:image/jpeg;base64,'+base64.b64encode(image).decode()])
        sig=hashlib.sha256(json.dumps(body,sort_keys=True).encode()).hexdigest()[:28]
        matches=[row for row in rows if row['metadata'].get('sig')==sig and row['metadata'].get('unit')==unit]
        prior=next((row for row in matches if row['status'] not in ('failed','canceled')),None)
        if prior:runs[unit]=prior
        else:
            body['metadata']={'episode':EPISODE,'cut':CUT,'unit':unit,'sig':sig}
            todo.append((unit,body,f'{EPISODE}-{unit}-{sig}-{1+len(matches)}'))
    if total+len(todo)*8>CAP:raise RuntimeError('Projected episode credits exceed 150')
    while todo or any(row['status'] not in ('completed','failed','canceled') for row in runs.values()):
        active=sum(row['status'] not in ('completed','failed','canceled') for row in runs.values())
        while todo and active<3:
            unit,body,key=todo.pop(0)
            if total+8>CAP:raise RuntimeError('Episode credit ceiling reached')
            row=api('/run/'+MODEL,body,key)
            reserved=int(row['credit_estimate']['maximum_reserved_credits']);total+=reserved
            if reserved>8:raise RuntimeError('Price differs from the approved per-block estimate')
            runs[unit]=row;active+=1
            print(unit,row['id'],'reserved',reserved,flush=True)
        time.sleep(5)
        for unit,row in list(runs.items()):
            if row['status'] in ('completed','failed','canceled'):continue
            status=api('/runs/'+row['id']+'/status')['status']
            if status in ('completed','failed','canceled'):
                final=api('/runs/'+row['id']);runs[unit]=final
                print(unit,status,cost(final),flush=True)
                if status!='completed':raise RuntimeError(f'{unit} {status}')
    for unit,row in sorted(runs.items()):
        if row['status']!='completed':raise RuntimeError(unit+' unfinished')
        with urlopen(row['video']['url'],timeout=180) as response:(OUT/(unit+'.mp4')).write_bytes(response.read())
    ledger=[{'id':row['id'],'unit':row['metadata']['unit'],'status':row['status'],'credits':cost(row)} for row in history()]
    (OUT/'charges.json').write_text(json.dumps(ledger,indent=2))
    print('Episode charged',sum(e['credits'] for e in ledger),flush=True)
if __name__=='__main__':run()
