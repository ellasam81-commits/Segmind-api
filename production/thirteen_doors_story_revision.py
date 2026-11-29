"""Build the reviewed feature from original episode masters without using a generation service."""
import hashlib, json, math, os, shutil, subprocess
from pathlib import Path
from flashback import render_flashback
from concurrent.futures import ThreadPoolExecutor
import numpy as np
from PIL import Image, ImageDraw, ImageFont
from scipy.ndimage import binary_dilation, gaussian_filter, grey_closing

P = Path(os.environ.get('TD_EDIT_ROOT', Path(__file__).resolve().parent)).resolve()
S = Path(os.environ.get('TD_EPISODES', '/workspace/thirteen-doors-feature/episodes')).resolve()
W = P/'render'
W.mkdir(parents=True,exist_ok=True)
os.environ.setdefault('XDG_CACHE_HOME', str(W/'cache'))
(W/'cache').mkdir(exist_ok=True)
RATE=48000
FPS=24
EXTRA=156
NAME='Thirteen-Doors-Episodes-01-50-Story-Revision-1080p.mp4'
ENC=['-c:v','libx264','-threads','3','-preset','veryfast','-crf','15','-profile:v','high','-level:v','4.0','-pix_fmt','yuv420p','-video_track_timescale','12288']
def run(cmd,**kw):
    return subprocess.run(cmd,check=True,**kw)
def ff(args):
    return run(['ffmpeg','-hide_banner','-v','error','-nostdin','-y','-filter_threads','1','-filter_complex_threads','1',*map(str,args)])
def probe(f):
    return json.loads(subprocess.check_output(['ffprobe','-v','error','-show_format','-show_streams','-show_chapters','-of','json',str(f)]))
def episode(n):
    return S/f'ep{n:02}.mp4'
def frame(ep,n,name):
    out=W/name
    ff(['-ss',f'{n/24:.8f}','-threads','2','-i',episode(ep),'-frames:v','1','-threads','1',out])
    return out
def face_font(size):
    return ImageFont.truetype('/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc',size,index=2)
def labels(ep, title):
    im=Image.new('RGBA',(1920,1080))
    d=ImageDraw.Draw(im)
    for xy,text,size,anchor,outline in [((48,38),f'《十三扇门》 第{ep}集',25,'lt',2),((39,86),title,17,'lt',2),((1880,38),'作者：林爱丽',23,'rt',2)]:
        d.text(xy,text,font=face_font(size),fill=(236,235,231,255),stroke_width=outline,stroke_fill=(12,11,13,245),anchor=anchor)
    im.save(W/f'labels-{ep}.png')
def new_caption():
    im=Image.new('RGBA',(1920,1080));d=ImageDraw.Draw(im)
    for y,text,size in [(966,'空楼……哪来的敲门声？',37),(1014,"An empty building... Where’s that knocking from?",28)]:
        d.text((960,y),text,font=face_font(size),fill=(246,245,240,255),stroke_width=2,stroke_fill=(8,9,12,255),anchor='mm')
    im.save(W/'phone-line.png')
def clean_register():
    still=frame(50,1023,'register.png')
    im=np.array(Image.open(still).convert('RGB'),dtype=np.float32)
    # Only the two existing ink characters on the final ruled line are affected.
    # The label, page ruling, paper, and all other writing keep their original pixels.
    x0,x1=1022,1345;y0,y1=742,867
    roi=im[y0:y1,x0:x1]
    donor=im[y0-3:y1-3,x0+310:x1+310].copy()
    yy,xx=np.indices(roi.shape[:2])
    edge=np.minimum.reduce([xx,roi.shape[1]-1-xx,yy,roi.shape[0]-1-yy])
    rim=edge<5
    offset=np.median((roi-donor)[rim],axis=0)
    donor+=offset
    mix=np.clip(edge/9.0,0,1);mix=(mix*mix*(3-2*mix))[:,:,None]
    # Rebuild only the ink strokes. Keep the surrounding paper grain and the actual ruling.
    lum=roi.mean(axis=2); ink=(grey_closing(lum,size=(27,27))-lum>9) | (donor.mean(axis=2)-lum>22)
    ink=binary_dilation(ink,iterations=3)&(edge>=5)
    known=(~ink).astype(np.float32);weights=gaussian_filter(known,8)
    interp=gaussian_filter(roi*known[:,:,None],(8,8,0))/np.maximum(weights[:,:,None],1e-7)
    paper=gaussian_filter(donor,(3,3,0))
    trust=np.clip(weights/.10,0,1)[:,:,None]
    fill=trust*interp+(1-trust)*paper+.55*(donor-paper)
    mix=mix*gaussian_filter(ink.astype(np.float32),.65)[:,:,None]
    out=im.copy();out[y0:y1,x0:x1]=roi*(1-mix)+fill*mix
    Image.fromarray(np.clip(out,0,255).astype(np.uint8)).save(W/'register-blank.png')
    return still
def fix_episode(ep, repairs):
    # Each crop begins and ends on an observed hard cut. The underlying shot stays in motion.
    src=episode(ep)
    cached=W/f'corrected-ep{ep}.mp4'
    if os.environ.get('TD_REUSE_VERIFIED_SHOTS')=='1' and cached.exists() and int(probe(cached)['streams'][0]['nb_frames'])==1440:
        return cached
    branches=['base']+[f'v{i}' for i in range(len(repairs))]
    graph=['[0:v]split='+str(len(branches))+''.join('['+n+']' for n in branches)]
    base='base'
    for i,(start,end,geometry) in enumerate(repairs):
        graph.append(f"[v{i}]crop={geometry},scale=1920:1080:flags=lanczos,setsar=1[replacement{i}]")
        label=f'x{i}'
        graph.append(f"[{base}][replacement{i}]overlay=enable='between(n,{start},{end-1})'[{label}]")
        base=label
    enabled='+'.join(f'between(n,{a},{b-1})' for a,b,_ in repairs)
    graph.append(f"[{base}][1:v]overlay=enable='{enabled}',format=yuv420p[done]")
    out=W/f'corrected-ep{ep}.mp4'
    ff(['-threads','2','-i',src,'-i',W/f'labels-{ep}.png','-filter_complex',';'.join(graph),'-map','[done]','-an',*ENC,out])
    assert int(probe(out)['streams'][0]['nb_frames'])==1440
    return out
def coda_picture():
    # Listening eyes and handset, the real opening staircase, then the authentic keeper's ledger.
    face=frame(50,1439,'answer.png'); ledger=clean_register();new_caption()
    out=W/'coda-picture.mp4'
    g=[
     "[0:v]crop=1424:801:130:186,scale=1920:1080:flags=lanczos,setsar=1,trim=end_frame=12,setpts=PTS-STARTPTS,format=yuv420p[listen]",
     "[1:v]trim=end_frame=51,setpts=PTS-STARTPTS,crop=1536:864:190:170,scale=1920:1080:flags=lanczos,setsar=1,format=yuv420p[stairs]",
     # The ink fades from the right, in the order one would notice the final character disappearing.
     "[2:v]format=yuv444p,split[page][original];[original]crop=346:146:1010:730[oa];[3:v]format=yuv444p,crop=346:146:1010:730[ob]",
     "[oa][ob]blend=all_expr='A+(B-A)*clip((T-1.68)*2.05+(X-310)/235+0.06*sin((Y+730)*0.038),0,1)'[wipe];[page][wipe]overlay=1010:730:format=yuv444[ink]",
     "[ink]crop=1552:873:184:160,scale=2560:1440:flags=lanczos,zoompan=z='1+0.00070*on':x='(iw-iw/zoom)*0.62':y='(ih-ih/zoom)*0.75':d=1:s=1920x1080:fps=24,trim=end_frame=81,setpts=PTS-STARTPTS,setsar=1,format=yuv420p[ledger]",
     "color=c=0x080a10:s=1920x1080:r=24,trim=end_frame=12,setpts=PTS-STARTPTS,setsar=1,format=yuv420p[dark]",
     "[listen][stairs][ledger][dark]concat=n=4:v=1:a=0[scene]",
     "[scene][4:v]overlay[credited]",
     "[credited][5:v]overlay=enable='between(t,0.14,2.45)',format=yuv420p[done]"
    ]
    still=['-loop','1','-framerate','24']
    ff([*still,'-t','0.5','-i',face,'-ss','45','-threads','2','-i',episode(1),*still,'-t','3.375','-i',ledger,*still,'-t','3.375','-i',W/'register-blank.png','-i',W/'labels-50.png','-i',W/'phone-line.png','-filter_complex',';'.join(g),'-map','[done]','-an','-frames:v',EXTRA,*ENC,out])
    assert int(probe(out)['streams'][0]['nb_frames'])==EXTRA
    return out
def mono_audio(ep,stream,ss,t,filters):
    cmd=['ffmpeg','-v','error','-ss',str(ss),'-t',str(t),'-i',str(episode(ep)),'-map',f'0:a:{stream}','-af',filters,'-ac','1','-ar',str(RATE),'-f','f32le','pipe:1']
    return np.frombuffer(subprocess.check_output(cmd),dtype='<f4').copy()
def coda_sound():
    buf=np.zeros((EXTRA*RATE//FPS,2),dtype='float32')
    voice=mono_audio(1,1,50.13,2.53,'highpass=f=260,lowpass=f=3300')
    voice*=min(.113/(np.sqrt(np.mean(voice**2))+1e-9),.51/(np.max(np.abs(voice))+1e-9))
    voice[:384]*=np.linspace(0,1,384);voice[-960:]*=np.linspace(1,0,960)
    buf[:len(voice),0]+=.99*voice;buf[:len(voice),1]+=.80*voice
    # Room air is taken from the same room and its ends are crossfaded at each repetition.
    air=mono_audio(50,0,42.0,.80,'highpass=f=70,lowpass=f=3200')
    air*=.0026/max(float(np.sqrt(np.mean(air**2))),.0001)
    hop=len(air)//2;win=np.hanning(hop*2).astype('float32')
    for n in range(0,len(buf),hop):
        take=min(len(buf)-n,len(win));buf[n:n+take]+=((air[:take]*win[:take])[:,None]*[.8,1])
    rng=np.random.default_rng(1350)
    # Two narrow telephone taps, then one unfiltered knock with reflections in An Ning's room.
    for when,pitch,level,pan,near in [(2.91,620,.112,-.23,False),(3.33,552,.105,-.20,False),(4.46,148,.33,.42,True)]:
        t=np.arange(int(.37*RATE))/RATE
        pulse=(np.sin(2*np.pi*pitch*t)*np.exp(-t/(.052 if near else .024))+
               .37*np.sin(2*np.pi*pitch*2.31*t)*np.exp(-t/.031)+
               .18*np.sin(2*np.pi*(pitch*3.43)*t)*np.exp(-t/.013)+.23*rng.normal(size=len(t))*np.exp(-t/.0018))
        pulse*=1-np.exp(-t/.0008);pulse*=level/max(np.abs(pulse))
        echoes=[(0,1,pan),(.034,.27,-pan),(.073,.15,.12),(.123,.09,-.2)] if near else [(0,1,pan),(.014,.08,pan)]
        for delay,amp,pos in echoes:
            n=round((when+delay)*RATE);w=np.array([math.sqrt((1-pos)/2),math.sqrt((1+pos)/2)])
            buf[n:n+len(t)]+=pulse[:,None]*w*amp
    buf[:480]*=np.linspace(0,1,480)[:,None]
    buf[-16000:]*=np.linspace(1,0,16000)[:,None]
    assert np.max(np.abs(buf))<.8 and np.isfinite(buf).all()
    dst=W/'coda.f32';buf.astype('<f4').tofile(dst);return dst
def sha(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda:f.read(4*1024**2),b''):h.update(block)
    return h.hexdigest()
INTRO=60
# Episode 30 removes the two redundant cues in full. The other trims are caption-free.
BELL_CUT = (600, 720)
TRIMS={24:[(1209,1224)],25:[(337,355),(970,1006)],30:[BELL_CUT],49:[(1320,1392)]}
POCKETS={12:(35.25,42.95,.84),25:(13.70,24.86,.83),30:(33.63,39.88,.73),36:(14.75,19.98,.89)}
def make_intro():
    close=frame(1,846,'lock.png')
    # Use the first episode's original large credit treatment, matched to its two-line header.
    im=Image.new('RGBA',(1920,1080));d=ImageDraw.Draw(im)
    for xy,line,size,anchor in [((78,51),'《十三扇门》 第1集',47,'lt'),((78,122),'《被抹除的地址，三声敲门》',30,'lt'),((1862,54),'作者：林爱丽',43,'rt')]:
        d.text(xy,line,font=face_font(size),fill=(236,231,220,255),stroke_width=3,stroke_fill=(12,11,12,250),anchor=anchor)
    im.save(W/'opening-labels.png')
    out=W/'opening-picture.mp4'
    g="[0:v]crop=1424:801:256:160,scale=2560:1440:flags=lanczos,zoompan=z='1+0.00115*on':x='(iw-iw/zoom)*0.48':y='(ih-ih/zoom)*0.5':d=1:s=1920x1080:fps=24,trim=end_frame=36,setpts=PTS-STARTPTS,setsar=1,format=yuv420p[a];[1:v]trim=end_frame=24,setpts=PTS-STARTPTS,crop=1536:864:192:180,scale=1920:1080:flags=lanczos,setsar=1,format=yuv420p[b];[a][b]concat=n=2:v=1:a=0[j];[j][2:v]overlay,format=yuv420p[done]"
    ff(['-loop','1','-framerate','24','-t','1.5','-i',close,'-ss','28.625','-threads','2','-i',episode(1),'-i',W/'opening-labels.png','-filter_complex',g,'-map','[done]','-an','-frames:v',INTRO,*ENC,out])
    assert int(probe(out)['streams'][0]['nb_frames'])==INTRO
    air=mono_audio(1,1,28.24,2.50,'highpass=f=58,lowpass=f=2900')
    air=np.pad(air,(0,max(0,120000-len(air))))[:120000]
    air*=.007/max(np.sqrt(np.mean(air**2)),.002)
    buf=np.column_stack((air,air*.97)).astype('<f4');rng=np.random.default_rng(1401)
    for when,pitch,amp,bias in [(.20,395,.16,-.13),(.62,390,.12,-.12),(1.91,118,.28,.19)]:
        t=np.arange(15000)/RATE
        x=(np.sin(2*np.pi*pitch*t)*np.exp(-t/.048)+.39*np.sin(2*np.pi*2.73*pitch*t)*np.exp(-t/.027)+.16*rng.normal(size=len(t))*np.exp(-t/.0020))*(1-np.exp(-t/.0009))
        x*=amp/(np.max(np.abs(x))+1e-9)
        for delay,lev,pos in [(0,1,bias),(.034,.24,-bias),(.061,.13,bias)]:
            i=round((when+delay)*RATE);buf[i:i+len(t)]+=x[:,None]*np.array([1-pos,1+pos])*.74*lev
    buf[:960]*=np.linspace(0,1,960)[:,None];buf[-3840:]*=np.linspace(1,0,3840)[:,None]
    snd=W/'opening.f32';buf.tofile(snd);return out,snd
def trim_picture(ep):
    spans=TRIMS[ep];expression='+'.join(f'between(n,{a},{b-1})' for a,b in spans)
    dest=W/f'paced-ep{ep}.mp4'
    if os.environ.get('TD_REUSE_VERIFIED_SHOTS')=='1' and dest.exists():
        expected=int(probe(episode(ep))['streams'][0]['nb_frames'])-sum(b-a for a,b in spans)
        if int(probe(dest)['streams'][0]['nb_frames'])==expected:return dest
    ff(['-threads','2','-i',episode(ep),'-map','0:v:0','-vf',f"select='not({expression})',setpts=N/(24*TB)",'-an',*ENC,dest])
    before=int(probe(episode(ep))['streams'][0]['nb_frames'])
    assert int(probe(dest)['streams'][0]['nb_frames'])==before-sum(b-a for a,b in spans)
    return dest
def native_dialogue_pocket(ep,secs):
    from scipy.signal import butter,sosfilt,correlate,correlation_lags
    n=round(secs*RATE)
    def get(stream):
        cmd=['ffmpeg','-v','error','-threads','1','-i',str(episode(ep)),'-map',f'0:a:{stream}','-vn','-ac','2','-ar',str(RATE),'-af',f'apad,atrim=end_sample={n}','-f','f32le','pipe:1']
        return np.frombuffer(subprocess.check_output(cmd),dtype='<f4').reshape(-1,2).copy()
    mix,dry=get(0),get(1)
    a,b,depth=POCKETS[ep];l,r=int(a*RATE),int(b*RATE)
    filt=butter(3,[450,2800],btype='bandpass',fs=RATE,output='sos')
    def speech(x):return sosfilt(filt,x[l:r].mean(axis=1))[::6]
    m,d=speech(mix),speech(dry);corr=correlate(m,d,method='fft')
    shifts=correlation_lags(len(m),len(d));valid=np.abs(shifts)<600
    shift=int(shifts[valid][np.argmax(corr[valid])])*6
    if shift>0:dry=np.pad(dry,((shift,0),(0,0)))[:n]
    elif shift<0:dry=np.pad(dry[-shift:],((0,-shift),(0,0)))[:n]
    d=speech(dry)
    cc=float(np.dot(m,d)/(np.linalg.norm(m)*np.linalg.norm(d)+1e-10))
    assert cc>.60,(ep,cc,shift)
    projection=float(np.clip(np.dot(m,d)/(np.dot(d,d)+1e-10),.45,1.6))
    t=np.arange(r-l)/RATE
    envelope=np.minimum(np.clip(t/.30,0,1),np.clip((b-a-t)/.36,0,1));envelope=(depth*envelope*envelope*(3-2*envelope))[:,None]
    mix[l:r]=mix[l:r]*(1-envelope)+dry[l:r]*projection*envelope
    dest=W/f'pocket-{ep}.f32';mix.astype('<f4').tofile(dest)
    (W/f'pocket-{ep}.json').write_text(json.dumps(dict(ep=ep,sync_samples=shift,speech_correlation=cc,gain=projection,window=[a,b])))
    return dest

def write_audio(row):
    ep,secs=row
    levels=json.loads((P/'levels.json').read_text());l=levels[ep-1]
    gain=round(-16-l['LUFS'],2);n=round(secs*RATE);out=W/f'audio-{ep:02}.f32'
    chain=f'volume={gain}dB'
    if l['peak_dBTP']+gain>-1.3:chain+=',alimiter=limit=0.855:level=false:attack=5:release=75:latency=1'
    # A five millisecond de-click at each edit leaves original pause and dialogue timing intact.
    chain+=f',apad,atrim=end_sample={n},afade=t=in:ss=0:ns=240,afade=t=out:ss={n-240}:ns=240'
    srcargs=(['-f','f32le','-ar',RATE,'-ac','2','-i',native_dialogue_pocket(ep,secs)] if ep in POCKETS else ['-threads','1','-i',episode(ep)])
    ff([*srcargs,'-map','0:a:0','-af',chain,'-ac','2','-ar',RATE,'-f','f32le',out])
    assert out.stat().st_size==8*n
    if ep in TRIMS:
        x=np.fromfile(out,dtype='<f4').reshape(-1,2);keep=np.ones(n,dtype=bool)
        for af,bf in TRIMS[ep]:
            a,b=af*2000,bf*2000;keep[a:b]=False
            x[a-192:a]*=np.linspace(1,0,192)[:,None];x[b:b+192]*=np.linspace(0,1,192)[:,None]
        x[keep].tofile(out)
    return out
def main():
    labels(42,'撕碎的诱饵');labels(50,'看守者：安宁')
    revised={42:fix_episode(42,[(635,685,'1696:954:112:114')]),50:fix_episode(50,[(995,1045,'1696:954:112:116'),(1235,1301,'1472:828:224:246')])}
    intro,intro_sound=make_intro()
    coda=coda_picture(); sound=coda_sound()
    revised.update({ep:trim_picture(ep) for ep in TRIMS})
    memory = W / 'ep38-revised.mp4'
    render_flashback(episode(38), episode(32), memory)
    memory_streams = probe(memory)['streams']
    assert len(memory_streams) == 1 and memory_streams[0]['codec_type'] == 'video'
    assert int(memory_streams[0]['nb_frames']) == int(probe(episode(38))['streams'][0]['nb_frames'])
    revised[38] = memory

    rows=[];frames=0
    for ep in range(1,51):
        src=probe(episode(ep));rows.append((ep,float(src['format']['duration'])));frames+=int(next(s for s in src['streams'] if s['codec_type']=='video')['nb_frames'])
    concat=['ffconcat version 1.0',"file '"+str(intro)+"'",f'duration {INTRO/FPS:.6f}'];meta=[';FFMETADATA1','title=十三扇门｜第1—50集 悬疑修订版','artist=林爱丽'];offset=0
    cutframes=sum(b-a for ranges in TRIMS.values() for a,b in ranges)
    offset=INTRO/FPS
    for ep,secs in rows:
        secs-=sum(b-a for a,b in TRIMS.get(ep,[]))/FPS
        start=0 if ep==1 else round(offset*1000);offset+=secs;end=round((offset+(EXTRA/FPS if ep==50 else 0))*1000)
        concat.extend(["file '"+str(revised.get(ep,episode(ep)))+"'",f'duration {secs:.6f}'])
        meta.extend(['[CHAPTER]','TIMEBASE=1/1000',f'START={start}',f'END={end}',f'title=第{ep}集'])
    concat.extend(["file '"+str(coda)+"'",f'duration {EXTRA/FPS:.6f}'])
    (W/'film.ffconcat').write_text('\n'.join(concat)+'\n');(W/'chapters.ffmeta').write_text('\n'.join(meta)+'\n')
    raw=W/'stereo.f32'
    with ThreadPoolExecutor(max_workers=2) as pool:pieces=list(pool.map(write_audio,rows))
    with raw.open('wb')as dst:
        for f in [intro_sound]+pieces+[sound]:
            with f.open('rb') as src:shutil.copyfileobj(src,dst,4*1024**2)
    out=P/'delivery'/NAME;out.parent.mkdir(exist_ok=True)
    cmd=['ffmpeg','-v','warning','-nostdin','-y','-f','concat','-safe','0','-i',str(W/'film.ffconcat'),'-f','f32le','-ar',str(RATE),'-ac','2','-i',str(raw),'-f','ffmetadata','-i',str(W/'chapters.ffmeta'),'-map','0:v:0','-map','1:a:0','-map_metadata','2','-map_chapters','2','-c:v','copy','-c:a','aac','-b:a','192k','-threads','2','-movflags','+faststart',str(out)]
    with (W/'mux.log').open('w') as log:run(cmd,stdout=log,stderr=log)
    assert 'non-monoton' not in (W/'mux.log').read_text().lower()
    m=probe(out);v=next(s for s in m['streams'] if s['codec_type']=='video');a=next(s for s in m['streams'] if s['codec_type']=='audio')
    assert len(m['chapters'])==50 and int(v['nb_frames'])==frames-cutframes+INTRO+EXTRA and (v['width'],v['height'])==(1920,1080)
    assert abs(float(a['duration'])-float(v['duration']))<.05 and abs(float(v['duration'])-offset-EXTRA/FPS)<.065
    assert abs(float(m['chapters'][-1]['end_time'])-float(v['duration']))<.065
    report=dict(name=NAME,bell_cut_frames=list(BELL_CUT),flashback_source_episode=32,bytes=out.stat().st_size,sha256=sha(out),seconds=float(m['format']['duration']),frames=int(v['nb_frames']),chapters=50,opening_seconds=INTRO/FPS,cut_seconds=cutframes/FPS,coda_seconds=EXTRA/FPS,voice='EP01 original alternate dialogue and effects track, 50.13–52.66',loudness_target=-16)
    (P/'master-result.json').write_text(json.dumps(report,indent=2));print(json.dumps(report),flush=True)
if __name__=='__main__':main()
