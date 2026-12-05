"""Assemble private, reviewed takes against the original 48-panel timing, without an API call."""

import argparse
import json
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

WIDTH, HEIGHT, FPS = 854, 480, 24


@lru_cache(maxsize=2)
def read_take(path):
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened() or abs(cap.get(cv2.CAP_PROP_FPS) - FPS) > 0.01:
        raise ValueError(f"Expected 24 fps footage at {path}")
    frames = []
    while True:
        success, frame = cap.read()
        if not success:
            break
        frames.append(frame)
    cap.release()
    return frames


def crop_at(frame, shot, position):
    source_h, source_w = frame.shape[:2]
    if shot["crop"] is None:
        return cv2.resize(frame, (WIDTH, HEIGHT), interpolation=cv2.INTER_AREA)
    x, y, width = np.rint(
        (1 - position) * np.array(shot["crop"]) + position * np.array(shot["end_crop"])
    ).astype(int)
    height = round(width * HEIGHT / WIDTH)
    if (
        x < 0
        or y < 0
        or width <= 0
        or height <= 0
        or x + width > source_w
        or y + height > source_h
    ):
        raise ValueError(f"Crop outside source in panel {shot['panel']}")
    return cv2.resize(
        frame[y : y + height, x : x + width],
        (WIDTH, HEIGHT),
        interpolation=cv2.INTER_CUBIC,
    )


def read_artwork(shot, folder, frame_count):
    """Load the optional hand-corrected, transparent drawings for one panel."""
    if "artwork_track" not in shot:
        return {}
    path = (folder / shot["artwork_track"]).resolve()
    if not path.is_relative_to(folder.resolve()):
        raise ValueError("Artwork track outside the production folder")
    overlays = {}
    for key, (x, y, filename) in json.loads(path.read_text()).items():
        index = int(key)
        image_path = (path.parent / filename).resolve()
        if not image_path.is_relative_to(path.parent) or not 0 <= index < frame_count:
            raise ValueError(f"Invalid artwork reference in panel {shot['panel']}")
        image = cv2.imread(str(image_path), cv2.IMREAD_UNCHANGED)
        if (
            image is None
            or image.ndim != 3
            or image.shape[2] != 4
            or image.dtype != np.uint8
        ):
            raise ValueError(f"Expected an 8-bit transparent drawing at {filename}")
        h, w = image.shape[:2]
        if x < 0 or y < 0 or x + w > WIDTH or y + h > HEIGHT:
            raise ValueError(f"Artwork extends outside panel {shot['panel']}")
        overlays[index] = (x, y, image)
    return overlays


def composite_artwork(frame, drawing):
    x, y, image = drawing
    h, w = image.shape[:2]
    region = frame[y : y + h, x : x + w]
    alpha = image[:, :, 3:] / np.float32(255)
    region[:] = np.rint(region * (1 - alpha) + image[:, :, :3] * alpha)


def apply_effect(frame, shot, position):
    if not shot.get("effect"):
        return frame
    if shot["effect"] != "gold_on_paper":
        raise ValueError(f"Unrecognized effect in panel {shot['panel']}")
    # A moving glint follows existing warm ink/paper pixels in the centre of the seal insert.
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    yellow = cv2.inRange(hsv, (9, 94, 120), (32, 255, 255)).astype("float32") / 255
    y, x = np.ogrid[0:HEIGHT, 0:WIDTH]
    region = np.exp(
        -0.5 * ((x / WIDTH - 0.50) / 0.103) ** 2
        - 0.5 * ((y / HEIGHT - 0.45) / 0.29) ** 2
    )
    band = np.exp(
        -0.5 * ((x / WIDTH + 0.17 * y / HEIGHT - 0.25 - 0.60 * position) / 0.037) ** 2
    )
    mask = (yellow * region * band * np.sin(np.pi * position)).astype("float32")
    bloom = cv2.GaussianBlur(mask, (0, 0), 6)
    light = (mask * 0.39 + bloom * 0.43)[:, :, None]
    return np.clip(frame + light * np.float32([69, 160, 198]), 0, 255).astype("uint8")


class Retime:
    """Bidirectional motion interpolation between adjacent frames of a single approved shot."""

    def __init__(self):
        self.flow = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_FAST)
        self.previous = None

    def interpolate(self, a, b, t, index):
        if t < 0.08:
            return a
        if t > 0.92:
            return b
        h, w = a.shape[:2]
        if self.previous != index:
            low_w, low_h = w // 2, h // 2
            small = [
                cv2.resize(
                    cv2.cvtColor(v, cv2.COLOR_BGR2GRAY),
                    (low_w, low_h),
                    interpolation=cv2.INTER_AREA,
                )
                for v in (a, b)
            ]
            self.fields = [
                cv2.resize(self.flow.calc(src, dst, None), (w, h))
                * np.array([w / low_w, h / low_h], dtype="float32")
                for src, dst in (small, small[::-1])
            ]
            self.grid = np.indices((h, w), dtype="float32")[::-1].transpose(1, 2, 0)
            self.previous = index
        forward, back = self.fields

        def warp(im, field, amount):
            return cv2.remap(
                im,
                np.ascontiguousarray(
                    self.grid - field * np.float32(amount), dtype=np.float32
                ),
                None,
                cv2.INTER_LINEAR,
                borderMode=cv2.BORDER_REPLICATE,
            )

        return cv2.addWeighted(warp(a, forward, t), 1 - t, warp(b, back, 1 - t), t, 0)


def assemble(args):
    manifest = json.loads(args.clips.read_text())
    panels = [p for unit in manifest for p in unit["panels"]]
    edit = json.loads(args.edit.read_text())
    if [p["id"] for p in panels] != list(range(1, 49)) or [
        s["panel"] for s in edit
    ] != list(range(1, 49)):
        raise ValueError("Expected 48 ordered panels and edit decisions")
    if len(manifest) != 12 or any(
        len(u["panels"]) != 4 or sum(p["frames"] for p in u["panels"]) != 120
        for u in manifest
    ):
        raise ValueError(
            "Each five-second unit must contain four panels totaling 120 frames"
        )
    out = args.output.resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    scratch = tempfile.TemporaryDirectory(dir=out.parent)
    temporary = Path(scratch.name, "episode.mp4")
    vf = "fade=t=out:s=1433:n=7"
    if args.subs:
        # A fixed link name avoids filter escaping of Unicode, spaces and punctuation in the subtitle path.
        subsdir = tempfile.TemporaryDirectory()
        Path(subsdir.name, "captions.ass").symlink_to(args.subs.resolve())
        vf = f"ass={subsdir.name}/captions.ass," + vf
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-y",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "bgr24",
        "-s",
        f"{WIDTH}x{HEIGHT}",
        "-r",
        str(FPS),
        "-i",
        "pipe:0",
        "-i",
        str(args.audio),
        "-map",
        "0:v",
        "-map",
        "1:a:0",
        "-vf",
        vf,
        "-c:v",
        "libx264",
        "-threads",
        "3",
        "-preset",
        "fast",
        "-crf",
        "17",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-ac",
        "2",
        "-ar",
        "48000",
        "-b:a",
        "192k",
        "-t",
        "60",
        "-movflags",
        "+faststart",
        str(temporary),
    ]
    cv2.setNumThreads(2)
    with subprocess.Popen(cmd, stdin=subprocess.PIPE) as proc:
        try:
            for panel, shot in zip(panels, edit):
                seq = read_take(
                    args.sources
                    / f"take-{shot['take']}"
                    / f"{shot['unit']:02d}"
                    / "native.mp4"
                )
                start, stop, n = shot["first"], shot["stop"], panel["frames"]
                if not 0 <= start < stop <= len(seq) or n < 1:
                    raise ValueError(f"Invalid source range in panel {panel['id']}")
                artwork = read_artwork(shot, args.edit.parent, n)
                retime = Retime()
                for i, f in enumerate(np.linspace(start, stop - 1, n)):
                    left = int(f)
                    fr = retime.interpolate(
                        seq[left], seq[min(left + 1, stop - 1)], f - left, left
                    )
                    position = i / max(n - 1, 1)
                    framed = crop_at(fr, shot, position)
                    if i in artwork:
                        composite_artwork(framed, artwork[i])
                    proc.stdin.write(apply_effect(framed, shot, position).tobytes())
            proc.stdin.close()
            if proc.wait():
                raise RuntimeError("Encoding failed")
        except BaseException:
            proc.kill()
            temporary.unlink(missing_ok=True)
            raise
    probe = json.loads(
        subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(temporary)]
        )
    )["streams"]
    if (
        int(probe[0]["nb_frames"]) != 1440
        or abs(float(probe[1]["duration"]) - 60) > 0.025
    ):
        temporary.unlink(missing_ok=True)
        raise ValueError(
            "Final verification failed. Expected 1440 picture frames and 60 seconds of audio"
        )
    temporary.replace(out)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("clips", "edit", "sources", "audio", "output"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    parser.add_argument(
        "--subs", type=Path, help="Optional speaker-labelled ASS track to burn in"
    )
    assemble(parser.parse_args())
