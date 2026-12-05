"""Private review material for a single storyboard unit. No external media service is called."""

import io
import subprocess
import threading
import unicodedata
from difflib import SequenceMatcher
from functools import lru_cache

import numpy as np
from PIL import Image, ImageDraw, ImageOps

speech_lock = threading.Lock()


@lru_cache(maxsize=1)
def speech_tools():
    from faster_whisper import WhisperModel
    from opencc import OpenCC

    return WhisperModel(
        "small", device="cpu", compute_type="int8", cpu_threads=2
    ), OpenCC("t2s")


def speech_review(path, cues):
    raw = subprocess.check_output(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(path),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-f",
            "f32le",
            "-",
        ]
    )
    with speech_lock:
        model, chinese = speech_tools()
        segments, _ = model.transcribe(
            np.frombuffer(raw, dtype=np.float32),
            language="zh",
            word_timestamps=True,
            condition_on_previous_text=False,
            beam_size=3,
        )
        words = [
            {"start": round(w.start, 2), "end": round(w.end, 2), "word": w.word}
            for segment in segments
            for w in segment.words
        ]

        def normalized(s):
            return "".join(
                c
                for c in chinese.convert(unicodedata.normalize("NFKC", s)).casefold()
                if c.isalnum()
            )

        expected = normalized("".join(c["text"] for c in cues))
        actual = normalized("".join(w["word"] for w in words))
    score = SequenceMatcher(None, expected, actual, autojunk=False).ratio()
    outside = [
        w
        for w in words
        if not any(
            c["start"] - 0.35 <= (w["start"] + w["end"]) / 2 <= c["end"] + 0.35
            for c in cues
        )
    ]
    flags = []
    if actual != expected:
        flags.append("check transcription against locked dialogue")
    if outside:
        flags.append("possible speech outside cue")
    return {
        "words": words,
        "text_similarity": round(score, 3),
        "outside_cues": outside,
    }, flags


def compare_panels(path, clip, reference_images):
    # Decode in display order. The source can include a few generated tail frames beyond 5 seconds.
    raw = subprocess.check_output(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(path),
            "-an",
            "-vf",
            "fps=24,scale=224:126",
            "-pix_fmt",
            "rgb24",
            "-f",
            "rawvideo",
            "-",
        ]
    )
    frames = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 126, 224, 3)
    if len(frames) < 120:
        raise ValueError("Not enough decoded frames for all 48-panel timings")
    canvas = Image.new("RGB", (4 * 224, 4 * 149), "#171717")
    draw = ImageDraw.Draw(canvas)
    first = 0
    reviews = []
    for row, (panel, reference) in enumerate(
        zip(clip["panels"], reference_images, strict=True)
    ):
        n = panel["frames"]
        y = row * 149
        with Image.open(io.BytesIO(reference)) as im:
            canvas.paste(ImageOps.fit(im.convert("RGB"), (224, 126)), (0, y))
        draw.text((4, y + 127), f"Reference: panel {panel['id']:02}", fill="white")
        for col, fraction in enumerate((0.12, 0.50, 0.86), 1):
            f = first + round((n - 1) * fraction)
            canvas.paste(Image.fromarray(frames[f]), (col * 224, y))
            draw.text((col * 224 + 4, y + 127), f"{f/24:.2f}s", fill="white")
        sample = frames[first : first + n, ::4, ::4].astype(np.int16)
        motion = np.abs(np.diff(sample, axis=0)).mean((1, 2, 3))
        reviews.append(
            {
                "panel": panel,
                "first_frame": first,
                "stop_frame": first + n,
                "median_picture_change": (
                    round(float(np.median(motion)), 2) if len(motion) else None
                ),
                "overlapping_cues": [
                    c
                    for c in clip["cues"]
                    if c["end"] > first / 24 and c["start"] < (first + n) / 24
                ],
            }
        )
        first += n
    buf = io.BytesIO()
    canvas.save(buf, format="JPEG", quality=90)
    return buf.getvalue(), reviews
