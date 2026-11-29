"""Insert matched chapter cutaways without disturbing any audio or chapter samples."""
import argparse
import bisect
import csv
import itertools
import json
import struct
import subprocess
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

W, H = 1920, 1080
FRAME_BYTES = W * H * 3 // 2
FF = ['ffmpeg', '-v', 'error', '-nostdin', '-xerror', '-y']
HERE = Path(__file__).resolve().parent


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def packets(path):
    raw = subprocess.check_output(['ffprobe', '-v', 'error', '-select_streams', 'v:0',
        '-show_packets', '-show_entries', 'packet=pts,dts,size,pos,flags', '-of', 'csv=p=0', str(path)])
    return [(int(p), int(d), int(n), int(o), 'K' in flags)
            for p, d, n, o, flags, *_ in csv.reader(raw.decode().splitlines())]


def nals(data):
    i = 0
    while i < len(data):
        size = int.from_bytes(data[i:i+4], 'big')
        require(size > 0 and i+4+size <= len(data), 'Malformed length-prefixed AVC')
        yield data[i+4:i+4+size]
        i += 4+size


def gop_sources(film, pkts, keys, groups, work):
    """Extract frame-accurate closed GOPs. Raw H.264 decodes in presentation order."""
    data = {}
    with film.open('rb') as f:
        for lo in sorted(groups):
            hi = keys[keys.index(lo)+1]
            path = work / f'gop-{lo}.h264'
            with path.open('wb') as out:
                for _, _, size, offset, is_key in pkts[lo:hi]:
                    f.seek(offset)
                    units = list(nals(f.read(size)))
                    if is_key:
                        kinds = [u[0] & 31 for u in units]
                        require(7 in kinds and 8 in kinds and 5 in kinds, 'Expected independent in-band IDR')
                    for unit in units:
                        out.write(b'\0\0\0\1')
                        out.write(unit)
            data[lo] = path
    return data


def regions(frame):
    size = W*H
    y = np.frombuffer(frame, dtype=np.uint8)
    return (y[:size].reshape(H,W), y[size:size+size//4].reshape(H//2,W//2),
            y[size+size//4:].reshape(H//2,W//2))


def validate_rect(rect, extra=False):
    require(len(rect) in ((4,5) if extra else (4,)), f'Bad rectangle {rect}')
    x,y,w,h=rect[:4]
    require(all(type(v) is int and v%2 == 0 for v in (x,y,w,h))
            and min(x,y)>=0 and min(w,h)>0 and x+w<=W and y+h<=H, f'Bad rectangle {rect}')
    if len(rect)==5:
        require(type(rect[4]) is int and 0<=rect[4]<=min(w,h)//2, 'Bad edge feather')


def masks(rects):
    result=[]
    for rect in rects:
        x,y,w,h=rect[:4]
        feather=rect[4] if len(rect)==5 else 0
        planes=[]
        for k in (1,2,2):
            cx,cy,cw,ch=x//k,y//k,w//k,h//k
            alpha=None
            if feather:
                # A mask against a frame edge does not fade out along that edge.
                sy,sx=np.ogrid[:ch,:cw]
                edge_x=np.minimum(sx if cx else cw, cw-1-sx if cx+cw<W//k else cw)
                edge_y=np.minimum(sy if cy else ch, ch-1-sy if cy+ch<H//k else ch)
                t=np.clip(np.minimum(edge_y, edge_x)/(feather/k),0,1).astype(np.float32)
                alpha=t*t*(3-2*t)
            planes.append((slice(cy,cy+ch),slice(cx,cx+cw),alpha))
        result.append(planes)
    return result


def prepare_overlay(path):
    glyphs=Image.open(path).convert('RGBA')
    require(glyphs.size==(W,H), 'Overlay must be native 1920x1080')
    rgba=np.asarray(glyphs)
    a_full=rgba[...,3]
    yy,xx=np.where(a_full>0)
    require(len(yy)>0,'Empty glyph overlay')
    x=int(xx.min())//2*2;y=int(yy.min())//2*2
    w=(int(xx.max())+2)//2*2-x;h=(int(yy.max())+2)//2*2-y
    px=rgba[y:y+h,x:x+w].astype(np.float32)
    alpha=px[...,3]/255
    rgb=px[...,:3]/255
    red,green,blue=rgb.transpose(2,0,1)
    luma=.2126*red+.7152*green+.0722*blue
    signal=(16+219*luma,128+112*(blue-luma)/(1-.0722),128+112*(red-luma)/(1-.2126))
    result=[]
    for dim,channel in zip((1,2,2),signal):
        premultiplied=channel*alpha
        if dim==1:
            transparency=1-alpha
        else:
            transparency=1-alpha.reshape(h//2,2,w//2,2).mean(axis=(1,3))
            premultiplied=premultiplied.reshape(h//2,2,w//2,2).mean(axis=(1,3))
        result.append((slice(y//dim,(y+h)//dim),slice(x//dim,(x+w)//dim),transparency,premultiplied))
    return result


def replace_patch(target, insert, smasks, overlay):
    if not smasks and overlay is None:
        return insert
    output=bytearray(insert)
    orig, dst=regions(target), regions(output)
    for rect in smasks:
        for i,(ys,xs,alpha) in enumerate(rect):
            if alpha is None:
                dst[i][ys,xs]=orig[i][ys,xs]
            else:
                d=dst[i][ys,xs]
                d[:]=np.rint(d*(1-alpha)+orig[i][ys,xs]*alpha).astype(np.uint8)
    if overlay is not None:
        for plane,(ys,xs,transparency,ink) in zip(dst,overlay):
            region=plane[ys,xs]
            region[:]=np.rint(region*transparency+ink).astype(np.uint8)
    return output


def bounded(keys, start, count):
    """Yield key number and presentation-offset ranges covering frame ordinals."""
    end=start+count
    k=bisect.bisect_right(keys,start)-1
    while keys[k]<end:
        lo,hi=keys[k:k+2]
        yield lo,max(start,lo)-lo,min(end,hi)-lo
        k+=1


def crop_sources(edits, keys, gops, work, plan_dir):
    replacements={}
    for i,e in enumerate(edits):
        s,n,t=e['source_start'],e['frames'],e['target_start']
        x,y,w,h=e['crop']
        refs=work/f'insert-{i}.yuv'
        with refs.open('wb') as buff:
            for key,a,b in bounded(keys,s,n):
                filters=f'trim=start_frame={a}:end_frame={b},crop={w}:{h}:{x}:{y},scale={W}:{H}:flags=lanczos,setsar=1,format=yuv420p'
                subprocess.run(FF+['-threads','2','-f','h264','-i',str(gops[key]),'-filter_threads','2',
                    '-vf',filters,'-fps_mode','passthrough','-f','rawvideo','-threads','1','pipe:1'],stdout=buff,check=True)
        require(refs.stat().st_size==n*FRAME_BYTES,'Wrong number of source frames')
        smasks=masks(e.get('keep_target',[]))
        overlay=prepare_overlay(plan_dir/e['overlay_png']) if e.get('overlay_png') else None
        for j in range(n):
            replacements[t+j]=(refs,j*FRAME_BYTES,smasks,overlay)
    return replacements


def exact_read(stream, length):
    data=stream.read(length)
    require(len(data)==length,'Unexpected video decode length')
    return data


def encode_gop(key,end,gop,replacements,work):
    dst=work/f'changed-{key}.mp4'
    dec=FF+['-threads','2','-f','h264','-i',str(gop),'-an','-fps_mode','passthrough',
            '-pix_fmt','yuv420p','-threads','1','-f','rawvideo','pipe:1']
    enc=FF+['-f','rawvideo','-pixel_format','yuv420p','-video_size',f'{W}x{H}','-framerate','24','-i','pipe:0',
            '-an','-vf','setsar=1','-c:v','libx264','-preset','veryfast','-crf','14','-threads','3',
            '-profile:v','high','-level','4.0','-pix_fmt','yuv420p',
            '-x264-params','keyint=10000:min-keyint=10000:scenecut=0:open-gop=0:bframes=2:repeat-headers=1',
            '-video_track_timescale','12288',str(dst)]
    sources={}
    with subprocess.Popen(dec,stdout=subprocess.PIPE) as reader, subprocess.Popen(enc,stdin=subprocess.PIPE) as writer:
        try:
            for i in range(key,end):
                old=exact_read(reader.stdout,FRAME_BYTES)
                if i in replacements:
                    path,offset,smasks,overlay=replacements[i]
                    if path not in sources:sources[path]=path.open('rb')
                    source=sources[path];source.seek(offset)
                    old=replace_patch(old,exact_read(source,FRAME_BYTES),smasks,overlay)
                writer.stdin.write(old)
            writer.stdin.close()
            require(reader.stdout.read(1)==b'', 'Extra decoded GOP pictures')
            require(reader.wait()==0 and writer.wait()==0, 'GOP encoder or decoder failed')
        finally:
            reader.stdout.close()
            if not writer.stdin.closed:writer.stdin.close()
            for file in sources.values():file.close()
    result=packets(dst)
    require(len(result)==end-key and [i for i,p in enumerate(result) if p[4]]==[0],'Unexpected encoded GOP structure')
    return dst,result


U32=struct.Struct('>I')
def num(value):return U32.pack(value)
def word(data,offset=0):return U32.unpack_from(data,offset)[0]
def box(tag,payload):return num(len(payload)+8)+tag+payload


def children(data):
    start=0
    while start<len(data):
        n=word(data,start)
        require(n>=8 and start+n<=len(data),'Invalid movie metadata box')
        yield data[start+4:start+8], data[start+8:start+n]
        start+=n


def open_movie(film):
    file_size=film.stat().st_size
    with film.open('rb') as f:
        atoms=[]
        while f.tell()<file_size:
            start=f.tell();n,tag=struct.unpack('>I4s',f.read(8))
            require(n>=8 and start+n<=file_size,'Expected 32-bit top-level movie atoms')
            atoms.append((tag,start,n))
            f.seek(start+n)
        moov=next(x for x in atoms if x[0]==b'moov')
        f.seek(moov[1]+8);data=f.read(moov[2]-8)
    require([x[0] for x in atoms].count(b'mdat')==1 and atoms[-1][0]==b'mdat'
            and moov[1]<atoms[-1][1],'Expected a faststart film with one trailing mdat')
    return atoms,data


def expanded_ctts(data):
    require(data[:4]==b'\0'*4,'Expected unsigned AVC composition offsets')
    runs=list(struct.iter_unpack('>II',data[8:]))
    require(len(runs)==word(data,4),'Bad original ctts')
    return [offset for count,offset in runs for _ in range(count)]


def patch_moov(src, packets_old, changes, ts_updates, map_chunk):
    def rewrite(data,video=False):
        out=[]
        for t,p in children(data):
            if t==b'trak':
                md=next(v for k,v in children(p) if k==b'mdia')
                handler=next(v for k,v in children(md) if k==b'hdlr')[8:12]
                p=rewrite(p,handler==b'vide')
            elif t in (b'mdia',b'minf',b'stbl'):
                p=rewrite(p,video)
            elif t==b'stsz' and video:
                require(word(p,4)==0 and word(p,8)==len(packets_old),'Unrecognized sample-size table')
                sizes=bytearray(p)
                for i,(_,new_size,_) in changes.items():
                    require(word(p,12+4*i)==packets_old[i][2],'Original sample size mismatch')
                    U32.pack_into(sizes,12+4*i,new_size)
                p=bytes(sizes)
            elif t==b'ctts' and video:
                original=expanded_ctts(p)
                require(len(original)==len(packets_old),'Wrong composition table count')
                for i,new in ts_updates.items():
                    require(original[i]==packets_old[i][0]-packets_old[i][1],'Presentation clock mismatch')
                    original[i]=new
                runs=[struct.pack('>II',sum(1 for _ in group),offset)
                      for offset,group in itertools.groupby(original)]
                p=p[:4]+num(len(runs))+b''.join(runs)
            elif t in (b'stco',b'co64'):
                fmt=struct.Struct('>I' if t==b'stco' else '>Q')
                offsets=[fmt.pack(map_chunk(x)) for x, in fmt.iter_unpack(p[8:])]
                require(len(offsets)==word(p,4),'Bad chunk-offset table')
                p=p[:8]+b''.join(offsets)
            out.append(box(t,p))
        return b''.join(out)
    return box(b'moov',rewrite(src))


def pipe_bytes(src,dst,count):
    while count:
        block=src.read(min(count,8*1024**2))
        require(bool(block),'Truncated source movie')
        dst.write(block);count-=len(block)


def rebuild(film,dest,pkt,changes,ts_updates):
    atoms,meta=open_movie(film)
    order=sorted(changes,key=lambda i:pkt[i][3])
    pos=[pkt[i][3] for i in order]
    delta=[0]
    for i in order:delta.append(delta[-1]+changes[i][1]-pkt[i][2])
    first=patch_moov(meta,pkt,changes,ts_updates,lambda x:x)
    before=next(a[2] for a in atoms if a[0]==b'moov')
    adjustment=len(first)-before
    newmoov=patch_moov(meta,pkt,changes,ts_updates,lambda x:x+adjustment+delta[bisect.bisect_left(pos,x)])
    require(len(newmoov)==len(first),'Unexpected chunk-offset field growth')
    sources={}
    try:
        with film.open('rb') as orig,dest.open('wb') as out:
            for tag,start,size in atoms:
                if tag==b'moov':
                    out.write(newmoov);orig.seek(start+size)
                elif tag==b'mdat':
                    out.write(num(size+delta[-1])+tag);orig.seek(start+8)
                    for i in order:
                        _,_,oldsize,offset,_=pkt[i]
                        pipe_bytes(orig,out,offset-orig.tell())
                        src,newsize,location=changes[i]
                        if src not in sources:sources[src]=src.open('rb')
                        f=sources[src];f.seek(location)
                        out.write(exact_read(f,newsize));orig.seek(offset+oldsize)
                    pipe_bytes(orig,out,start+size-orig.tell())
                else:pipe_bytes(orig,out,size)
        require(dest.stat().st_size==film.stat().st_size+adjustment+delta[-1],'Incorrect output bytes')
    finally:
        for f in sources.values():f.close()


def render(film,output,plan):
    edits=json.loads(plan.read_text())['edits']
    src=packets(film)
    keys=[i for i,r in enumerate(src) if r[4]]+[len(src)]
    require(keys[0]==0 and 1<=len(edits)<=100,'Invalid base or plan')
    ordered=sorted(p[0] for p in src)
    require(len(set(ordered))==len(ordered),'Duplicate presentation timestamps')
    groups=set();targets=set();occupied=set()
    for e in edits:
        t,s,n=e['target_start'],e['source_start'],e['frames']
        require(n>0 and all(type(v) is int for v in (s,t,n)) and min(s,t)>=0
                and max(t,s)+n<=len(src),'Inserted range out of bounds')
        validate_rect(e['crop'])
        for rect in e.get('keep_target',[]):validate_rect(rect,True)
        addresses=set(range(t,t+n))
        require(not occupied.intersection(addresses),'Target edits overlap');occupied.update(addresses)
        tar={k for k,_,_ in bounded(keys,t,n)};targets.update(tar);groups.update(tar)
        groups.update(k for k,_,_ in bounded(keys,s,n))
    for k in groups:
        end=keys[keys.index(k)+1]
        require(sorted(p[0] for p in src[k:end])==ordered[k:end],'Referenced GOP crosses another GOP presentation range')
    output.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        work=Path(tmp)
        gops=gop_sources(film,src,keys,groups,work)
        replacements=crop_sources(edits,keys,gops,work,plan.parent)
        changes={};ts_updates={}
        for k in sorted(targets):
            end=keys[keys.index(k)+1]
            out,pkt=encode_gop(k,end,gops[k],replacements,work)
            indices={val:i for i,val in enumerate(sorted(x[0] for x in pkt))}
            for i,p in enumerate(pkt):
                j=k+i;new_pts=ordered[k+indices[p[0]]];cto=new_pts-src[j][1]
                require(cto>=0,'Generated reorder depth exceeds original decode clock')
                changes[j]=(out,p[2],p[3]);ts_updates[j]=cto
        temp=work/'feature.mp4';rebuild(film,temp,src,changes,ts_updates)
        result=packets(temp)
        require(len(src)==len(result) and sorted(p[0] for p in result)==ordered,'Changed frame count or timeline')
        require(all(before[1]==after[1] and before[4]==after[4] for before,after in zip(src,result)),
                'Changed decode or random-access timing')
        temp.replace(output)
    print(json.dumps({'changes':len(edits),'inserted_frames':len(occupied),'reencoded_gops':len(targets),
                      'reencoded_gop_frames':len(changes),'frames':len(src),'output_bytes':output.stat().st_size}),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--film',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--plan',type=Path,default=HERE/'payoff'/'edits.json')
    args=parser.parse_args()
    render(args.film,args.output,args.plan)
