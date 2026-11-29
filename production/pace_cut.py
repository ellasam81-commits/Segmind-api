"""Remove approved picture-frame intervals, keeping untouched GOPs and the native mix."""
import argparse
import bisect
import itertools
import json
import struct
import subprocess
import tempfile
from fractions import Fraction
from pathlib import Path

import numpy as np

from payoff_cut import FF, box, children, gop_sources, num, open_movie, packets, require


HERE = Path(__file__).resolve().parent
RATE = 48000
CLOCK = 12288


def metadata(path):
    return json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-show_format', '-show_streams',
                                             '-show_chapters', '-of', 'json', str(path)]))


def track(meta, kind):
    [s] = [s for s in meta['streams'] if s['codec_type'] == kind]
    return s


def chapter_clock(meta):
    return [(Fraction(c['time_base']) * c['start'], Fraction(c['time_base']) * c['end'], c['tags']['title'])
            for c in meta['chapters']]


def shift(t, ranges):
    return t - sum(max(0, min(b, t) - a) for a, b in ranges)


def retained_spans(count, cuts):
    start = 0
    for first, last in cuts:
        if start < first:
            yield start, first
        start = last
    if start < count:
        yield start, count


def run_table(numbers):
    runs = [(sum(1 for _ in group), value) for value, group in itertools.groupby(numbers)]
    return b'\0' * 4 + num(len(runs)) + b''.join(struct.pack('>II', *row) for row in runs)


def array_table(numbers):
    return b'\0' * 4 + num(len(numbers)) + np.asarray(numbers, dtype='>u4').tobytes()


def video_moov(source, sizes, offsets, keys, pts, ctts, end, delay):
    # Each retained sample is a chunk. Copy the original AVC descriptor, geometry,
    # pixel aspect, color and handler, and rebuild just this one track's time/index tables.
    header = dict(children(source))[b'mvhd']
    require(header[0] == 0, 'Expected version 0 movie clock')
    header = header[:12] + num(CLOCK) + num(end) + header[20:]
    tables = {
        b'stsz': b'\0' * 8 + num(len(sizes)) + np.asarray(sizes, dtype='>u4').tobytes(),
        b'stco': array_table(offsets),
        b'stsc': b'\0' * 4 + num(1) + num(1) + num(1) + num(1),
        b'stss': array_table(keys),
        b'stts': run_table(b-a for a,b in zip(pts, pts[1:]+[end])),
        b'ctts': run_table(ctts),
    }

    def rewrite(tag, data):
        if tag == b'tkhd':
            require(data[0] == 0, 'Expected 32-bit track clock')
            return data[:20] + num(end) + data[24:]
        if tag == b'mdhd':
            require(data[0] == 0 and int.from_bytes(data[12:16], 'big') == CLOCK, 'Unexpected video clock')
            return data[:16] + num(end) + data[20:]
        if tag == b'edts':
            return box(b'elst', b'\0'*4 + num(1) + num(end) + num(delay) + num(65536))
        if tag in (b'stbl', b'minf', b'mdia', b'trak'):
            out = []
            for k, p in children(data):
                if k == b'tref':  # The temporary single-track file has no chapter text track.
                    continue
                if tag == b'stbl' and k not in {b'stsd', *tables}:
                    raise ValueError(f'Unsupported video sample table {k}')
                out.append(box(k, tables[k] if k in tables else rewrite(k, p)))
            return b''.join(out)
        return data

    for k, p in children(source):
        if k == b'trak':
            media = dict(children(p))[b'mdia']
            if dict(children(media))[b'hdlr'][8:12] == b'vide':
                return box(b'moov', box(b'mvhd', header) + box(b'trak', rewrite(b'trak', p)))
    raise ValueError('Missing video track')


def encode_boundary(key, kept, source, work):
    spans = []
    for _, group in itertools.groupby(enumerate(kept), lambda pair: pair[1]-pair[0]):
        values = [value-key for _, value in group]
        spans.append((values[0], values[-1]))
    select = '+'.join(f'between(n,{a},{b})' for a, b in spans)
    path = work / f'edge-{key}.mp4'
    subprocess.run(FF+['-threads','2','-f','h264','-i',str(source),'-an','-filter_threads','1',
        '-vf',f"select='{select}',settb=1/24,setpts=N,setsar=1",'-r','24','-fps_mode','cfr',
        '-c:v','libx264','-threads','3','-pix_fmt','yuv420p','-preset','veryfast','-crf','14',
        '-profile:v','high','-level','4.0','-x264-params',
        'keyint=10000:min-keyint=10000:scenecut=0:open-gop=0:bframes=0:repeat-headers=1',
        '-video_track_timescale',str(CLOCK),str(path)], check=True)
    out = packets(path)
    require(len(out)==len(kept) and sum(p[4] for p in out)==1 and out[0][4], 'Edge GOP frame count/key mismatch')
    require([p[0] for p in out] == sorted(p[0] for p in out), 'Expected a no-B-frame edge GOP')
    return path, out


def assemble_video(film, work, pkts, clock, end_clock, cuts, ticks):
    count = len(pkts)
    keys = [i for i,p in enumerate(pkts) if p[4]] + [count]
    keep = np.ones(count, bool)
    for a,b in cuts:
        keep[a:b] = False
    ordered = [shift(t, ticks) for t, is_kept in zip(clock,keep) if is_kept]
    end = shift(end_clock, ticks)
    delay = -pkts[0][1]
    require(all(dts == t-delay for (_,dts,*_),t in zip(pkts,clock)), 'Unsupported decode clock')
    partial = {a for a,b in zip(keys,keys[1:]) if keep[a:b].any() and not keep[a:b].all()}
    gops = gop_sources(film, pkts, keys, partial, work)
    atoms, old_meta = open_movie(film)
    outpath = work/'video.mp4'
    sizes, offsets, sync, ctts = [],[],[],[]
    with film.open('rb') as original, outpath.open('w+b') as out:
        tag,start,size = atoms[0]
        require(tag==b'ftyp', 'Expected MP4 file-type header')
        original.seek(start);out.write(original.read(size))
        mdat = out.tell();out.write(num(0)+b'mdat')
        for a,b in zip(keys, keys[1:]):
            if not keep[a:b].any():
                continue
            retained = [i for i in range(a,b) if keep[i]]
            if a in partial:
                path, group = encode_boundary(a,retained,gops[a],work)
                input_file = path.open('rb')
                times = [clock[i] for i in retained]
            else:
                group = pkts[a:b]
                input_file = original
                times = [p[0] for p in group]
            try:
                for row, t in zip(group,times):
                    _,_,size,offset,key = row
                    dts = ordered[len(sizes)]-delay
                    composition = shift(t,ticks)-dts
                    require(composition>=0, 'Negative composition offset at join')
                    ctts.append(composition)
                    if key:
                        sync.append(len(sizes)+1)
                    input_file.seek(offset)
                    data = input_file.read(size)
                    require(len(data)==size, 'Truncated original or edge packet')
                    offsets.append(out.tell());sizes.append(size);out.write(data)
            finally:
                if a in partial: input_file.close()
        end_media = out.tell()
        out.seek(mdat);out.write(num(end_media-mdat));out.seek(end_media)
        out.write(video_moov(old_meta,sizes,offsets,sync,ordered,ctts,end,delay))
    return outpath, ordered, end, sorted(partial)


def write_chapters(before,ranges,work):
    final = []
    lines = [';FFMETADATA1']
    for a,b,title in before:
        # Reject removal of an entire chapter, even if the editor provided two adjacent cuts.
        x,y=shift(a,ranges),shift(b,ranges)
        require(y-x >= Fraction(1,24), f'Cut removes whole chapter {title}')
        start,end=round(x*1000),round(y*1000)
        final.append((Fraction(start,1000),Fraction(end,1000),title))
        require(title.startswith('第') and title.endswith('集') and title[1:-1].isdigit(),'Unexpected chapter title')
        lines.extend(['[CHAPTER]','TIMEBASE=1/1000',f'START={start}',f'END={end}',f'title={title}'])
    path=work/'chapters.ffmeta'
    path.write_text('\n'.join(lines)+'\n')
    return path,final


def cut_audio(film, sample_count, cuts, work):
    raw=work/'native.f32'
    subprocess.run(FF+['-threads','2','-i',str(film),'-map','0:a:0','-vn','-af',
        f'apad,atrim=end_sample={sample_count}','-ar',str(RATE),'-ac','2','-f','f32le',str(raw)],check=True)
    require(raw.stat().st_size==sample_count*8,'Incorrect PCM sample count')
    pcm=np.memmap(raw,dtype='<f4',mode='r').reshape(-1,2)
    outpath=work/'conformed.m4a'
    args=FF+['-f','f32le','-ar',str(RATE),'-ac','2','-i','pipe:0','-c:a','aac','-b:a','256k','-threads','2',str(outpath)]
    width=round(.010*RATE)
    with subprocess.Popen(args,stdin=subprocess.PIPE) as process:
        for a,b in retained_spans(sample_count,cuts):
            for i in range(a,b,262144):
                k=min(b,i+262144)
                y=pcm[i:k]
                if (a and i<a+width) or (b<sample_count and k>b-width):
                    t=np.arange(i,k)
                    gain=np.ones(len(t),np.float32)
                    if a:gain*=np.sin(np.pi*.5*np.clip((t-a)/(width-1),0,1))**2
                    if b<sample_count:gain*=np.sin(np.pi*.5*np.clip((b-1-t)/(width-1),0,1))**2
                    y=y*gain[:,None]
                process.stdin.write(y.tobytes())
        process.stdin.close()
        require(process.wait()==0,'AAC encode failed')
    del pcm
    raw.unlink()
    return outpath


def window(film, start, length):
    cmd=FF+['-ss',f'{start:.7f}','-threads','1','-i',str(film),'-t',f'{length:.7f}',
            '-map','0:a:0','-vn','-ar','16000','-ac','1','-f','f32le','pipe:1']
    return np.frombuffer(subprocess.check_output(cmd),dtype='<f4')


def verify_audio(film,final,srcjoin,dstjoin):
    results=[]
    for (a,b),j in zip(srcjoin,dstjoin):
        for start,dest in ((a-.85,j-.85),(b+.09,j+.09)):
            x=window(film,start,.70);y=window(final,dest,.70)
            n=min(len(x),len(y));require(n>10000,'Short join audio comparison')
            x=x[256:n-256];y=y[256:n-256]
            level=float(np.sqrt(np.mean(x*x)))
            if level<.001:
                err=float(np.sqrt(np.mean((x-y)**2)))
                require(err<.0012,('Unexpected signal in quiet join',start,err))
                results.append({'source':round(start,5),'quiet_rms_error':round(err,7)})
                continue
            # Max +/- 2 ms to find any encoder/seek drift. Report actual sync resolution.
            s=32;xmid=x[s:-s];base=np.linalg.norm(xmid)
            offsets=range(-s,s+1)
            corr=[float(np.dot(xmid,y[s+d:len(y)-s+d])/(base*np.linalg.norm(y[s+d:len(y)-s+d])+1e-12))
                  for d in offsets]
            pos=int(np.argmax(corr));lag=offsets[pos];match=corr[pos]
            require(match>.960 and abs(lag)<=5,('Audio join differs',start,match,lag))
            results.append({'source':round(start,5),'correlation':round(match,5),'offset_ms':round(lag/16,4)})
    return results


def verify_join_pictures(film, final, clock, cuts, ticks):
    def frame(path, t):
        cmd=FF+['-ss',f'{max(0,t/CLOCK-.002):.8f}','-threads','2','-i',str(path),
                '-map','0:v:0','-frames:v','1','-filter_threads','1',
                '-vf','scale=240:136:flags=area','-pix_fmt','rgb24','-threads','1','-f','rawvideo','pipe:1']
        rgb=np.frombuffer(subprocess.check_output(cmd),dtype='uint8')
        require(rgb.size==240*136*3, 'Failed to decode join comparison frame')
        return rgb.astype(np.int16)
    rows=[]
    for a,b in cuts:
        for i in (a-1,b):
            if i<0 or i>=len(clock):continue
            ref=frame(film,clock[i]);actual=frame(final,shift(clock[i],ticks))
            delta=np.abs(actual-ref)
            mean=float(delta.mean())
            require(mean<3.0,('Wrong picture at retained join edge',i,mean))
            rows.append({'retained_source_frame':i,'rgb_mae':round(mean,4)})
    return rows


def conform(film, output, plan):
    meta=metadata(film)
    src=packets(film);count=len(src)
    clock=sorted(p[0] for p in src)
    source_video=track(meta,'video');source_audio=track(meta,'audio')
    require(Fraction(source_video['time_base'])==Fraction(1,CLOCK) and clock[0]==0,'Unexpected video timescale/origin')
    require(source_audio['sample_rate']==str(RATE) and source_audio['channels']==2 and source_audio['start_pts']==0
            and Fraction(source_audio['time_base'])==Fraction(1,RATE),'Unexpected original mix format')
    end=int(source_video['duration_ts'])
    cuts=json.loads(plan.read_text())['cuts']
    require(0<len(cuts)<=20 and all(len(r)==2 and all(type(v) is int for v in r) and 0<=r[0]<r[1]<=count for r in cuts)
            and all(a[1]<b[0] for a,b in zip(cuts,cuts[1:])), 'Cuts must be ordered disjoint source frame intervals')
    ticks=[(clock[a], (clock+[end])[b]) for a,b in cuts]
    seconds=[(Fraction(a,CLOCK), Fraction(b,CLOCK)) for a,b in ticks]
    samples=[(round(a*RATE),round(b*RATE)) for a,b in seconds]
    total_samples=int(source_audio['duration_ts'])
    final_samples=total_samples-sum(b-a for a,b in samples)
    output.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as d:
        work=Path(d)
        chapter_file,newchapters=write_chapters(chapter_clock(meta),seconds,work)
        video, new_pts,new_end,partial=assemble_video(film,work,src,clock,end,cuts,ticks)
        sound=cut_audio(film,total_samples,samples,work)
        stage=work/'final.mp4'
        subprocess.run(FF+['-i',str(video),'-i',str(sound),'-i',str(film),'-f','ffmetadata','-i',str(chapter_file),
            '-map','0:v:0','-map','1:a:0','-map_metadata','2','-map_chapters','3','-c','copy',
            '-video_track_timescale',str(CLOCK),'-movflags','+faststart',str(stage)],check=True)
        final_meta=metadata(stage); final_audio=track(final_meta,'audio')
        require(sorted(p[0] for p in packets(stage))==new_pts,'Incorrect final video timestamps')
        require(chapter_clock(final_meta)==newchapters,'Final chapter conform failed')
        require(abs(int(track(final_meta,'video')['duration_ts'])-new_end)<=1,'Final video length mismatch')
        require(abs(int(final_audio['duration_ts'])-final_samples)<=48,'Final audio length mismatch')
        ss=[(a/RATE,b/RATE) for a,b in samples]
        dd=[shift(a,samples)/RATE for a,b in samples]
        joins=verify_audio(film,stage,ss,dd)
        pictures=verify_join_pictures(film,stage,clock,cuts,ticks)
        stage.replace(output)
    report={'input_video_frames':count,'output_video_frames':len(new_pts),'partial_gop_starts':partial,
            'removed_frames':cuts,'removed_seconds':sum(b-a for a,b in ss),'output_duration_seconds':new_end/CLOCK,
            'audio_guard_ms':10,'audio_join_checks':joins,'picture_join_checks':pictures,'chapters':len(newchapters)}
    output.with_suffix('.pace.json').write_text(json.dumps(report,indent=2))
    print('PACING_VERIFIED',json.dumps(report),flush=True)


if __name__=='__main__':
    p=argparse.ArgumentParser()
    for arg in ['film','output']:p.add_argument('--'+arg,type=Path,required=True)
    p.add_argument('--plan',type=Path,default=HERE/'payoff'/'pace.json')
    args=p.parse_args()
    conform(args.film,args.output,args.plan)
