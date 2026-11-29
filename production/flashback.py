"""Insert the filmed rescue into episode 38 while keeping its own burned text."""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile

import numpy as np
from scipy import ndimage


WIDTH = 1920
HEIGHT = 1080
FPS = 24
INSERT_START = 503
REACTION_FRAME = 527
RESCUE_START = 204


def _read_frames(path, first, count):
    cmd = [
        'ffmpeg', '-hide_banner', '-loglevel', 'error', '-nostdin',
        '-ss', f'{first / FPS:.10f}', '-threads', '2', '-i', str(path),
        '-map', '0:v:0', '-an', '-frames:v', str(count), '-threads', '1',
        '-pix_fmt', 'rgb24', '-f', 'rawvideo', 'pipe:1'
    ]
    raw = subprocess.check_output(cmd)
    return np.frombuffer(raw, np.uint8).reshape(count, HEIGHT, WIDTH, 3)


def _stream(path):
    raw = subprocess.check_output([
        'ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_streams',
        '-of', 'json', str(path)
    ])
    return json.loads(raw)['streams'][0]


def _luma(rgb):
    return np.einsum('...c,c->...', rgb, np.array([.299, .587, .114], np.float32))


def _ink(rgb):
    intensity = _luma(rgb)
    # The original white lettering has a dark outline. It yields a positive
    # local contrast even where the underlying scene has a bright window.
    low = ndimage.minimum_filter(intensity, size=7)
    return (intensity > 90) & (intensity-low>40)


def _native_lettering(rgb, shadow_radius):
    marks = _ink(rgb)
    inside = ndimage.binary_dilation(marks, iterations=1)
    opacity = ndimage.gaussian_filter(
        ndimage.binary_dilation(marks, iterations=shadow_radius).astype(np.float32), .56
    )
    # The source glyph colours and their antialiasing are preserved. Outside
    # the strokes, a soft outline separates the same text from the flames.
    foreground = np.where(inside[...,None], rgb, 7).astype(np.float32)
    return foreground, opacity[...,None]


def _remove_inscription(frame, rect, mask):
    x0,y0,x1,y1 = rect
    target = frame[y0:y1,x0:x1].astype(np.float32)
    # Interpolate the thin subtitle strokes from their immediate surroundings.
    # Diagonal interpolation discourages vertical streaks on the door jamb.
    known = (~mask).astype(np.float32)
    coverage = ndimage.gaussian_filter(known, 5)
    interp = ndimage.gaussian_filter(target * known[...,None], (5,5,0))
    interp /= np.maximum(coverage[...,None], 1e-8)
    where = ndimage.gaussian_filter(mask.astype(np.float32), .65)[...,None]
    frame[y0:y1,x0:x1] = np.clip(target*(1-where)+interp*where,0,255).astype(np.uint8)


def _transfer(frame, rect, letter):
    x0,y0,x1,y1=rect
    rgb, opacity = letter
    original = frame[y0:y1,x0:x1]
    original[:] = np.clip(original*(1-opacity) + rgb*opacity,0,255).astype(np.uint8)


def _area(image, rect):
    x0,y0,x1,y1=rect
    return image[y0:y1,x0:x1]


def render_flashback(ep38, ep32, output):
    ep38, ep32, output = map(Path, (ep38, ep32, output))
    expected=_stream(ep38)
    if (expected['width'], expected['height'], int(expected['nb_frames'])) != (WIDTH,HEIGHT,1440):
        raise ValueError('Expected the reviewed 1080p episode 38 master')
    count=REACTION_FRAME-INSERT_START
    rescue=_read_frames(ep32,RESCUE_START,count)
    dialogue=_read_frames(ep38,510,1)[0]

    # Episode number, episode subtitle and story subtitles. The series name
    # and author credit are identical at source and are left untouched.
    number=(459,42,498,102)
    subtitle=(70,109,366,167)
    captions=(585,978,1335,1045)
    # Read the old typography against a plain blue wall elsewhere in EP32.
    # That isolates the actual glyphs, including the numeral, without masking
    # bright vertical door jambs in the orange rescue scene.
    old_title=_read_frames(ep32,48*FPS,1)[0]
    removals=[]
    for rect in (number,subtitle):
        marks=_ink(_area(old_title,rect))
        removals.append((rect,ndimage.binary_dilation(marks,iterations=6)))
    new_ink=[(rect,_native_lettering(_area(dialogue,rect),radius)) for rect,radius in
             [(number,4),(subtitle,4),(captions,3)]]
    output.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as tempdir:
        raw=Path(tempdir)/'flashback.rgb'
        with raw.open('wb') as output_frames:
            for src in rescue:
                dst=src.copy()
                for rect,mask in removals:
                    _remove_inscription(dst,rect,mask)
                for rect,letters in new_ink:
                    _transfer(dst,rect,letters)
                output_frames.write(dst.tobytes())
        graph=(
            f'[0:v]split=2[head][tail];[head]trim=end_frame={INSERT_START},setpts=PTS-STARTPTS[a];'
            f'[1:v]format=yuv420p,setsar=1,setpts=PTS-STARTPTS[b];'
            f'[tail]trim=start_frame={REACTION_FRAME},setpts=PTS-STARTPTS[c];'
            '[a][b][c]concat=n=3:v=1:a=0,setsar=1[v]'
        )
        cmd=[
            'ffmpeg','-hide_banner','-v','error','-nostdin','-y','-filter_complex_threads','1',
            '-threads','2','-i',str(ep38),'-f','rawvideo','-video_size','1920x1080',
            '-framerate','24','-pixel_format','rgb24','-i',str(raw),'-filter_complex',graph,
            '-map','[v]','-an','-c:v','libx264','-threads','3','-preset','veryfast',
            '-crf','15','-profile:v','high','-level:v','4.0','-pix_fmt','yuv420p',
            '-r','24','-fps_mode','cfr','-video_track_timescale','12288','-movflags','+faststart',str(output)
        ]
        subprocess.run(cmd,check=True)
    result=_stream(output)
    assert (int(result['nb_frames']), float(result['duration'])) == (1440,60.0)
    return output


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('ep38')
    parser.add_argument('ep32')
    parser.add_argument('output')
    args=parser.parse_args()
    render_flashback(args.ep38, args.ep32, args.output)
