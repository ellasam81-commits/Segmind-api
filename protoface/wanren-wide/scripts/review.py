"""Create evidence for a frame-by-frame and real-time human review of one export."""
import json
import re
import subprocess
from pathlib import Path
from PIL import Image, ImageDraw

out=Path('output')
video=out/'episode.mp4'
shots=json.loads(Path('episode/shots.json').read_text())
def probe(*args):
    return subprocess.check_output(['ffprobe','-v','error',*args,'-of','json',str(video)])

meta=json.loads(probe('-show_streams','-show_format'))
v=next(x for x in meta['streams'] if x['codec_type']=='video')
a=next(x for x in meta['streams'] if x['codec_type']=='audio')
assert (v['width'],v['height'],v['avg_frame_rate'],int(v['nb_frames']))==(854,480,'24/1',1680)
assert v['display_aspect_ratio']=='16:9'
assert abs(float(v['duration'])-70)<0.045 and abs(float(a['duration'])-70)<0.1

report=['# 成片审看单','技术检查已确认 854×480、24 fps、1680 帧，并包含约 70 秒的音轨。',
        '逐镜以原速看动作与听词，再以 0.5 倍速看唇形、手指、视线和切点。每个问题记录帧号、角色、预期、实际、修法。技术检查不能代替表演审看。']
sheet=Image.new('RGB',(3*256,len(shots)*164),'#152027')
draw=ImageDraw.Draw(sheet)
for i,s in enumerate(shots):
    secs=(s['start']/24,(s['end']-s['start'])/24)
    proc=subprocess.run(['ffmpeg','-hide_banner','-ss',str(secs[0]),'-t',str(secs[1]),'-i',str(video),
                         '-vf','freezedetect=n=-50dB:d=0.55','-af','volumedetect','-f','null','-'],
                        stderr=subprocess.PIPE,text=True,check=True)
    peak=re.findall(r'max_volume: ([^ ]+) dB',proc.stderr)
    freeze='检测到长停格，复核是否有意停顿' if 'freeze_start:' in proc.stderr else '未触发长停格阈值'
    report.extend([f"\n## {s['id']} {s['title']} · {s['start']}–{s['end']-1} 帧",
                   s['action'],s['face'],s['voice'],s['cut'],
                   f"峰值 {peak[-1] if peak else '未知'} dB；{freeze}。",
                   '待审：□ 对白字词／说话人／嘴型  □ 心声闭唇  □ 手脚和道具接触  □ 人设与方向  □ 情绪、声效、节奏。'])
    for col,n in enumerate([s['start']+1,(s['start']+s['end'])//2,s['end']-2]):
        pix=subprocess.check_output(['ffmpeg','-loglevel','error','-ss',str(n/24),'-i',str(video),'-frames:v','1',
                                     '-vf','scale=256:144','-pix_fmt','rgb24','-f','rawvideo','pipe:1'])
        sheet.paste(Image.frombytes('RGB',(256,144),pix),(col*256,i*164))
        draw.text((col*256+5,i*164+146),f"{s['id']} / F{n:03}",fill='white')
sheet.save(out/'review-frames.jpg',quality=88)
(out/'review.md').write_text('\n\n'.join(report))
