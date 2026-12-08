"""Re-render four previous account-owned shots. Keep all media and creative input at the provider."""
from pathlib import Path
import os,sys,json,re,time,base64,subprocess,shutil,hashlib
from urllib.request import Request,urlopen
from urllib.error import HTTPError,URLError
from urllib.parse import urlencode,quote,urlsplit
from cryptography.hazmat.primitives import hashes,serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
API='https://api.protoface.com/v1'
PROJECT='wanren-zero-ep03'
MODEL='minimax/minimax-h3'
CUT='native-opening-face-pickup-v1'
SOURCE_CUT='cabinet-480p-v1'
UNITS=['B04']
CAP=150
HERE=Path(__file__).parent
def api(path,body=None,key=None):
    headers={'Authorization':'Bearer '+os.environ['PROTOFACE_API_KEY'],'Content-Type':'application/json'}
    if key:headers['Idempotency-Key']=key
    data=json.dumps(body,ensure_ascii=False).encode() if body is not None else None
    for i in range(5):
        try:
            with urlopen(Request(API+path,headers=headers,data=data),timeout=65) as r:return json.load(r)
        except HTTPError as exc:
            if exc.code not in (429,500,502,503,504) or i==4:raise
        except (TimeoutError,URLError):
            if i==4:raise
        time.sleep(min(12,2**(i+1)))
def history():
    found=[];cursor=None
    for _ in range(80):
        q={'limit':100}
        if cursor:q['starting_after']=cursor
        page=api('/runs?'+urlencode(q))
        for item in page.get('data',[]):
            if item.get('created_at','9999')<'2026-12-07':return found
            full=item if 'metadata' in item else api('/runs/'+quote(item['id'],safe=''))
            if (full.get('metadata') or {}).get('episode')==PROJECT:
                found.append(api('/runs/'+quote(full['id'],safe='')))
        if not page.get('has_more'):return found
        cursor=page.get('next_cursor')
        if not cursor:raise RuntimeError('No continuation cursor')
    raise RuntimeError('Incomplete price ledger')
def charge(row):
    if row['status'] in ('completed','failed','canceled'):return int(row['credits']['charged'])
    return int(row['credit_estimate']['maximum_reserved_credits'])
def fields(node,level=0):
    if level>4 or not isinstance(node,dict):return
    yield node
    for k in ('request','inputs','input','payload','parameters','body','data','attributes','original_request'):
        yield from fields(node.get(k),level+1)
def recover_input(row):
    prompt='';reference=None
    for obj in fields(row):
        if isinstance(obj.get('prompt'),str):prompt=obj['prompt']
        for key in ('reference','reference_images','image_url','reference_image','images'):
            v=obj.get(key)
            if isinstance(v,list) and v:v=v[0]
            if isinstance(v,dict):v=v.get('url') or v.get('data_url')
            if isinstance(v,str) and v.startswith(('data:image/','https://')):
                reference=v;break
    return prompt,reference
def download(url):
    if urlsplit(url).scheme!='https':raise ValueError('Expected HTTPS media')
    with urlopen(Request(url,headers={'User-Agent':'episode-editor'}),timeout=90) as r:return r.read()
def fallback_still(src,second,box):
    import imageio_ffmpeg
    from PIL import Image
    import io
    clip=Path(os.environ['RUNNER_TEMP'])/('old-'+src['id'].replace('/','_')+'.mp4')
    clip.write_bytes(download(src['video']['url']))
    cmd=[imageio_ffmpeg.get_ffmpeg_exe(),'-v','error','-ss',str(second),'-i',str(clip),'-frames:v','1','-vf','scale=854:480','-f','image2pipe','-vcodec','png','-']
    frame=Image.open(io.BytesIO(subprocess.check_output(cmd))).convert('RGB')
    if box:frame=frame.crop(box).resize((854,480),Image.Resampling.LANCZOS)
    buf=io.BytesIO();frame.save(buf,'JPEG',quality=96)
    clip.unlink(missing_ok=True)
    return 'data:image/jpeg;base64,'+base64.b64encode(buf.getvalue()).decode()
# Universal movement refinement. Shot-specific names, beats, dialogue and guide art
# are recovered inside the authenticated provider job, never included in this repo.
def prompt_for(idx,text):
    lines=text.splitlines()
    timed=[re.sub(r'^.*?秒[：:]','',l,count=1) for l in lines if re.match(r'^\s*[\d.]+(至|[-–])',l)]
    spoken=next((l for l in lines if '“' in l),'')
    identity=lines[0] if lines else ''
    identity=re.sub(r'一组正好.*?内容。','',identity)
    beat_selection=((1,2),(1,2),(0,1),(0,1,2))[idx]
    selected=' '.join(s for j,s in enumerate(timed) if j in beat_selection)
    common=('Reference-conditioned cinematic animation, same visual style as the image. '
            'Perform one connected five-second action using anticipation, contact, weight transfer and follow-through. '
            'Skeletal and facial acting must change naturally; keep character design, hand anatomy and props consistent. '
            'For locomotion, show real planted feet, opposite arm swing and hair or garment inertia. '
            'For transfers, show separate approach, contact and release without duplicating the object. '
            'For speech, follow the provided words with natural Mandarin articulation, visible lips, eyes reacting before the head. '
            'Listeners and silent performers keep their mouths at rest. Maintain screen direction. '
            'One clean full-screen, uninterrupted shot. No typography, montage or additional actors.')
    return common+'\n'+identity+'\n'+selected+'\n'+spoken
def seal(data):
    pub=serialization.load_pem_public_key((HERE/'receiver.pem').read_bytes())
    aes=AESGCM.generate_key(bit_length=256);iv=os.urandom(12)
    ek=pub.encrypt(aes,padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),algorithm=hashes.SHA256(),label=None))
    enc=AESGCM(aes).encrypt(iv,json.dumps(data).encode(),os.environ['GITHUB_RUN_ID'].encode())
    Path('receipt.sealed').write_text(json.dumps([base64.b64encode(i).decode() for i in (ek,iv,enc)]))
def run():
    rows=history();sources={r['metadata']['unit']:r for r in rows if r['metadata'].get('cut')==SOURCE_CUT and r['status']=='completed'}
    if not all(k in sources for k in UNITS):
        base={r['metadata']['unit']:r for r in rows if r['metadata'].get('cut')!=CUT and r['status']=='completed'}
        sources={**base,**sources}
    if not all(k in sources for k in UNITS):raise RuntimeError('Previous shots are unavailable')
    prior=[r for r in rows if r['metadata'].get('cut')==CUT]
    opened={r['metadata']['unit']:r for r in prior if r['status'] not in ('failed','canceled')}
    todo=[u for u in UNITS if u not in opened];total=sum(charge(r) for r in rows)
    if total+8*len(todo)>CAP or sum(charge(r) for r in prior)+8*len(todo)>8:raise RuntimeError('Budget exceeded')
    print('Previous account charge:',total,'maximum new:',len(todo)*8,flush=True)
    bodies={}
    for unit in todo:
        descr,_=recover_input(sources[unit]); earlier,_=recover_input(sources['B01'])
        ref=fallback_still(sources['B07'],1.75,(376,91,660,251))
        first=descr.splitlines()[0] if descr else ''
        import re
        locks=re.findall(r'十四岁[^；。]+',first)
        words=re.findall(r'“([^”]+)”',descr)
        action=[re.sub(r'^.*?秒[：:]','',ln) for ln in earlier.splitlines() if ln.startswith('2.79')]
        cue=' '.join(action[:1]); spoken=next((x for x in words if len(x)<45),'')
        text=('Hand-drawn 2D anime, natural vigorous changes of pose. Exact same young person as reference throughout. Preserve the separate short textured locks hanging in front of the ears, loose locks and their roots, slim dark eyebrows, and the exact head shape in the reference. Medium close three-quarter view in the same archive aisle. '
              'This is one take of only this character. The other person is outside screen left. No text. A lone small flat rectangular food item stays the same size and color; no packaging, paper, sack, parcels or new props. '
              '0-1.4 seconds: bring forearm across chest in a swift weighted grab, pinch the small item out of the hand reaching in from screen left, retract the elbow toward own ochre jacket. Only hands overlap, face stays visible. '
              '1.4-2.2: pivot on the planted foot and look up toward the offscreen adult, strands and shoulder strap settle with gravity. '
              '2.2-4.4: speak the given short self-introduction in natural Mandarin in two clearly articulated phrases with a half-beat of closed lips between them, a wary look softening to stubborn pride. '
              '4.4-5: snap gaze left at a sound, fall silent, lips closed. Full-screen continuous performance, unbroken background. '
              +' Character design: '+(' '.join(locks))+' Prop continuity: '+cue+' Only spoken words: '+spoken)
        sig=hashlib.sha256((unit+CUT+text).encode()).hexdigest()[:22]
        bodies[unit]=(dict(operation='video.general',duration_seconds=5,quality='480p',aspect_ratio='16:9',generate_audio=True,enhance_prompt=False,prompt=text,reference=[ref],metadata=dict(episode=PROJECT,cut=CUT,unit=unit,sig=sig)),PROJECT+'-'+CUT+'-'+unit+'-'+sig)
    fail={}
    for unit,(body,key) in bodies.items():
        try:row=api('/run/'+MODEL,body,key)
        except HTTPError as e:
            fail[unit]='submit HTTP '+str(e.code)
            if e.code in (401,402,403):break
            continue
        opened[unit]=row
        if int(row['credit_estimate']['maximum_reserved_credits'])>8:raise RuntimeError('Price changed')
        print(unit,'accepted by provider',flush=True)
    finished={}
    for _ in range(180):
        for unit,row in opened.items():
            if unit in finished or unit in fail:continue
            item=api('/runs/'+quote(row['id'],safe=''))
            if item['status']=='completed':
                finished[unit]=dict(id=item['id'],url=item['video']['url'],credits=charge(item))
                print(unit,'ready',flush=True)
            elif item['status'] in ('failed','canceled'):fail[unit]=item['status']
        if all(u in finished or u in fail for u in opened):break
        time.sleep(6)
    ledger=history()
    seal(dict(clips=finished,fail=fail,episode_credits=sum(charge(r) for r in ledger),new_credits=sum(charge(r) for r in ledger if r['metadata'].get('cut')==CUT)))
    print('Completed native clips',len(finished),'of four',flush=True)
if __name__=='__main__':
    try:run()
    except HTTPError as e:print('Provider HTTP',e.code,flush=True);sys.exit(2)
    except Exception as e:print('Runner stopped:',type(e).__name__,str(e)[:100] if isinstance(e,(RuntimeError,ValueError)) else '',flush=True);sys.exit(3)
