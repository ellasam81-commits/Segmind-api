"""Remix the original dialogue and picture with a newly spotted score across the feature."""
import argparse
import json
import re
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
from scipy.signal import butter, correlate, correlation_lags, sosfilt

from music import cue
from underscore import bed

HERE = Path(__file__).resolve().parent
RATE = 48000
FPS = 24
CUTS = {24: [(1209, 1224)], 25: [(337, 355), (970, 1006)], 30: [(600, 720)], 49: [(1320, 1392)]}
FOCUS = {30: (18.30, 28.88), 38: (18.00, 20 + 23/24), 50: (54.70, 58 + 13/24)}
SPEECH_FILTER = butter(3, [430, 3200], btype='bandpass', fs=RATE, output='sos')

def metadata(path):
    return json.loads(subprocess.check_output(['ffprobe','-v','error','-show_format','-show_streams','-show_chapters','-of','json',str(path)]))

def decode(f, stream, length, dest):
    args = ['ffmpeg','-v','error','-nostdin','-y','-threads','1','-i',str(f),'-map',f'0:a:{stream}',
            '-af',f'aresample={RATE},apad,atrim=end_sample={length}','-ar',str(RATE),'-ac','2','-f','f32le',str(dest)]
    subprocess.run(args, check=True)
    if dest.stat().st_size != 8 * length:
        raise ValueError(f'Incorrect PCM duration for {f}')

def curve(t, a, b):
    v = np.clip((t-a) / (b-a), 0., 1.)
    return v*v*(3-2*v)

def interpolate(control, grid, n):
    return np.interp(np.arange(n)/RATE, grid, control).astype(np.float32)[:,None]

def dialogue_guide(grid, lines):
    voice = np.zeros_like(grid)
    for a,b in lines:
        voice = np.maximum(voice, curve(grid,a-.13,a+.035)*(1-curve(grid,b+.035,b+.27)))
    return voice

def align_dialogue(native, old, lines, offset):
    # Use several actual spoken lines. Calibrate level from the band where speech dominates.
    candidates = sorted(((a-offset,b-offset) for a,b in lines if b-a>.65 and a>offset+.12),
                        key=lambda pair: pair[1]-pair[0],reverse=True)[:12]
    fits = []
    for a,b in candidates:
        i = round((a+.09)*RATE)
        k = min(round((b-.06)*RATE),i+int(2.15*RATE),len(native),len(old))
        if k-i < RATE//2:continue
        m = sosfilt(SPEECH_FILTER, old[i:k].mean(axis=1))[::6]
        d = sosfilt(SPEECH_FILTER, native[i:k].mean(axis=1))[::6]
        energy = np.linalg.norm(m)*np.linalg.norm(d)
        if energy < .01:continue
        cor = correlate(m,d,method='fft')
        lags = correlation_lags(len(m),len(d))
        pick = np.abs(lags)<=800
        index = int(np.argmax(cor[pick]))
        lag = int(lags[pick][index])
        score = float(cor[pick][index]/energy)
        mi,di = (m[lag:],d[:len(d)-lag]) if lag>=0 else (m[:len(m)+lag],d[-lag:])
        scale = float(np.dot(mi,di)/max(np.dot(di,di),1e-12))
        fits.append((score,lag*6,scale))
    if not fits:return None
    good = sorted(fits,reverse=True)[:4]
    if np.median([q[0] for q in good])<.77:return None
    lag = int(np.median([q[1] for q in good]))
    agreeing = [q for q in fits if abs(q[1]-lag)<36 and q[0]>.70]
    if not agreeing:return None
    gain = float(np.median([q[2] for q in agreeing]))
    if not .17 < gain < 3.2:return None
    return lag,gain,float(np.median([q[0] for q in agreeing]))

def make_mix(film, originals, dest):
    spots = json.loads((HERE/'spotting.json').read_text())
    lines = json.loads((HERE/'dialogue_windows.json').read_text())
    meta = metadata(film)
    chapters = meta['chapters']
    audio = next(s for s in meta['streams'] if s['codec_type']=='audio')
    assert len(chapters)==len(spots)==len(lines)==50 and audio['sample_rate']=='48000'
    src_frames=int(next(s for s in meta['streams'] if s['codec_type']=='video')['nb_frames'])
    assert src_frames==72434 and abs(float(meta['format']['duration'])-3018.612)<.08
    samples=round(float(audio['duration'])*RATE)
    dest.parent.mkdir(exist_ok=True,parents=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        work=Path(tmp)
        decode(film,0,samples,work/'old.pcm')
        old_track=np.memmap(work/'old.pcm',mode='r',dtype='<f4').reshape(-1,2)
        rendered=np.memmap(work/'new.pcm',mode='w+',dtype='<f4',shape=(samples,2))
        def mix_one(pair):
            idx,chapter=pair; ep=idx+1
            first=round(float(chapter['start_time'])*RATE)
            last=round(float(chapters[idx+1]['start_time'])*RATE) if ep<50 else samples
            old=old_track[first:last]
            n=len(old);dur=n/RATE
            p=spots[str(ep)]; intervals=lines[str(ep)]
            grid=np.arange(0,dur+.022,.01)
            talk=dialogue_guide(grid,intervals)
            mix=old.copy();mode='mixed native dialogue and effects';alignment=None
            if ep<=40:
                src=originals/f'ep{ep:02}.mp4'
                offset=2.5 if ep==1 else 0.;off=round(offset*RATE)
                ranges=CUTS.get(ep,[])
                uncut=n-off+sum((b-a)*2000 for a,b in ranges)
                part=work/f'original-{ep:02}.pcm'
                decode(src,1,uncut,part)
                wave=np.fromfile(part,dtype='<f4').reshape(-1,2);part.unlink()
                if ranges:
                    keep=np.ones(uncut,dtype=bool)
                    for a,b in ranges:
                        ia,ib=a*2000,b*2000;keep[ia:ib]=False
                        wave[ia-192:ia]*=np.linspace(1,0,192)[:,None]
                        wave[ib:ib+192]*=np.linspace(0,1,192)[:,None]
                    wave=wave[keep]
                aligned=align_dialogue(wave,old[off:],intervals,offset)
                if aligned:
                    lag,gain,cc=aligned
                    if lag:
                        shifted=np.zeros_like(wave)
                        if lag>0:shifted[lag:]=wave[:-lag]
                        else:shifted[:lag]=wave[-lag:]
                        wave=shifted
                    dry=wave*gain
                    f=.96*curve(grid,offset+.025,offset+.43)*(1-curve(grid,dur-.41,dur-.02))
                    w=interpolate(f,grid,n)[off:]
                    mix[off:]=old[off:]*(1-w)+dry*w
                    mode='aligned original dialogue/effects stem';alignment={'lag_samples':lag,'gain':gain,'cc':cc}
            if alignment is None:
                # Baked source: keep the central voice and stereo scene cues; reserve a little
                # space for new instruments mainly during pauses, with smooth boundaries.
                shape=curve(grid,.10,1.0)*(1-curve(grid,dur-1.0,dur-.10))
                if ep==50:shape*=1-curve(grid,57.85,58.53)
                w=interpolate(shape*(.14-.10*talk),grid,n)
                mix*=1-w
            score=bed(ep,dur,p,sr=RATE)
            assert score.shape==(n,2) and np.isfinite(score).all()
            # Govern instrumental intensity around words; maintain enough midrange to read on a phone.
            control=1.16-.29*talk
            if ep in FOCUS:
                a,b=FOCUS[ep]
                end={30:30.05,38:25.,50:dur+2}[ep]
                control*=1-curve(grid,a-.75,a+.05)*(1-curve(grid,end,end+.75))
            if ep==1:control*=curve(grid,2.45,3.30)
            if ep==50:control*=1-curve(grid,54.24,54.74)
            score*=interpolate(control,grid,n)
            if ep in FOCUS:
                point,accent=cue(ep,RATE);i=round(point*RATE);k=i+len(accent)
                assert k<=n
                voice_space=interpolate(1.06-.27*talk,grid,n)
                score[i:k]+=accent*voice_space[i:k]
            if ep==50:
                # Do not accidentally score the phone call, last knock or silence after it.
                tail=round((58+13/24)*RATE)
                assert np.max(np.abs(score[tail:]))<1e-6
                mix[tail:]=old[tail:]
            mix+=score
            framed=score[:n//2400*2400].reshape(-1,2400,2)
            instrument_rms=np.sqrt((framed**2).mean(axis=(1,2)))
            active_seconds=float(np.count_nonzero(instrument_rms>.0028)*.05)
            assert active_seconds>min(12,dur*.23),(ep,active_seconds)
            assert np.isfinite(mix).all()
            rendered[first:last]=mix
            result={'ep':ep,'family':p['family'],'mode':mode,'alignment':alignment,
                    'audible_score_seconds':round(active_seconds,2),'added_score_peak':round(float(np.max(np.abs(score))),4)}
            print('Scored chapter',ep,mode,flush=True)
            return result
        with ThreadPoolExecutor(max_workers=2) as pool: details=list(pool.map(mix_one,enumerate(chapters)))
        rendered.flush()
        assert [p['ep']for p in details]==list(range(1,51))
        rawargs=['-f','f32le','-ar','48000','-ac','2','-i',str(work/'new.pcm')]
        meter=subprocess.run(['ffmpeg','-nostdin','-hide_banner','-nostats',*rawargs,'-af','ebur128=peak=true:framelog=verbose','-f','null','-'],capture_output=True,check=True).stderr.decode().rsplit('Summary:',1)[-1]
        loud=float(re.search(r'I:\s*([-\d.]+)',meter)[1])
        gain=float(np.clip(-16-loud,-1.7,1.7))
        stage=work/'rendered.mp4'
        chain=f'volume={gain}dB,alimiter=limit=0.859:level=false:attack=5:release=65:latency=1,apad,atrim=end_sample={samples}'
        subprocess.run(['ffmpeg','-v','error','-nostdin','-y','-i',str(film),*rawargs,'-map','0:v:0','-map','1:a:0','-map_metadata','0','-map_chapters','0','-c:v','copy','-c:a','aac','-b:a','192k','-af',chain,'-threads','2','-movflags','+faststart',str(stage)],check=True)
        out=metadata(stage)
        assert out['chapters']==chapters
        assert abs(float(out['format']['duration'])-float(meta['format']['duration']))<.055
        stage.replace(dest)
    report={'chapters_scored':len(details),'original_dialogue_stems':sum(x['alignment'] is not None for x in details),
            'before_final_gain_lufs':loud,'final_gain_db':gain,'chapters':details,'paid_generation_calls':0}
    dest.with_suffix('.mix.json').write_text(json.dumps(report,indent=2,ensure_ascii=False))
    print('Wrote',dest,'with',len(details),'scored chapters',flush=True)
if __name__=='__main__':
    args=argparse.ArgumentParser()
    for arg in ('film','episodes','output'):args.add_argument('--'+arg,required=True,type=Path)
    ns=args.parse_args()
    make_mix(ns.film,ns.episodes,ns.output)
