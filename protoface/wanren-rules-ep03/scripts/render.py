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
CUT='cabinet-480p-v1'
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
    expected={f'B{i:02}' for i in range(1,12)}
    if not expected.issubset(runs):
        raise RuntimeError('An existing provider run is missing. Stop before submitting anything.')
    diagnostic={}
    def record(unit,step,error):
        detail=error.read(8192).decode('utf-8',errors='replace') if isinstance(error,HTTPError) else str(error)
        diagnostic[unit]={'step':step,'http':getattr(error,'code',None),'detail':detail}
        (OUT/'diagnostic.json').write_text(json.dumps(diagnostic,ensure_ascii=False))
        print(unit,step,'HTTP',getattr(error,'code',None),flush=True)
    def store_result(unit,row):
        dest=OUT/(unit+'.mp4')
        if row['status']!='completed' or dest.exists():return
        for attempt in range(3):
            try:
                with urlopen(row['video']['url'],timeout=180) as response:data=response.read()
                if len(data)<1024:raise ValueError('Incomplete video response')
                dest.write_bytes(data);return
            except (HTTPError,URLError,TimeoutError,ValueError) as error:
                if attempt==2:record(unit,'retrieval',error)
                else:time.sleep(2**attempt)
    for unit,row in runs.items():store_result(unit,row)
    while todo or any(row['status'] not in ('completed','failed','canceled') for row in runs.values()):
        active=sum(row['status'] not in ('completed','failed','canceled') for row in runs.values())
        while todo and active<3:
            unit,body,key=todo.pop(0)
            if total+8>CAP:raise RuntimeError('Episode credit ceiling reached')
            try:row=api('/run/'+MODEL,body,key)
            except HTTPError as error:
                record(unit,'submission',error)
                if error.code in (401,402,403):todo.clear()
                continue
            reserved=int(row['credit_estimate']['maximum_reserved_credits']);total+=reserved
            if reserved>8:raise RuntimeError('Price differs from the approved per-block estimate')
            runs[unit]=row;active+=1
            print(unit,row['id'],'reserved',reserved,flush=True)
        for unit,row in list(runs.items()):
            if row['status'] in ('completed','failed','canceled'):continue
            status=api('/runs/'+row['id']+'/status')['status']
            if status in ('completed','failed','canceled'):
                final=api('/runs/'+row['id']);runs[unit]=final
                print(unit,status,cost(final),flush=True)
                store_result(unit,final)
        if todo or any(row['status'] not in ('completed','failed','canceled') for row in runs.values()):time.sleep(5)
    ledger=[{'id':row['id'],'unit':row['metadata']['unit'],'status':row['status'],'credits':cost(row)} for row in history()]
    (OUT/'charges.json').write_text(json.dumps(ledger,indent=2))
    print('Returned groups',len(list(OUT.glob('B*.mp4'))),flush=True)
    print('Episode charged',sum(e['credits'] for e in ledger),flush=True)
if __name__=='__main__':run()
