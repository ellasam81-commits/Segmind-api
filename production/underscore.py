"""Original, deterministic chamber-horror beds; no samples or external services.

    sound = bed(21, 60.0, {
        'family': 'mirror', 'rises': [[18.0, 24.0]],
        'hush': [[31.0, 34.0]], 'note': 'identity confrontation',
    })

Returns exactly round(duration * sr) stereo float32 samples. Rises swell toward
their window end, then release over 1.4 seconds; hush windows soften the bed by
about 18 dB, with rounded edges. Times are local seconds, not normalized values.
The descriptive note is deliberately not interpreted as an instruction or seed.
Each episode has its own tuning, bowing, air, phrasing and room. These are beds,
not character motifs, Foley, voices, knocks or bells. Typical ungained output is
approximately -29 LUFS; the final mixer owns dialogue ducking and film loudness.

Only NumPy/SciPy are required. Synthesis runs at at most 16 kHz, then uses a
band-limited resampler; there is no content above the useful string/air band.
"""

import math

import numpy as np
from scipy.signal import butter, iirpeak, oaconvolve, resample_poly, sosfilt, tf2sos


_FAMILIES = ('investigation', 'pursuit', 'mirror', 'fire', 'threshold')
_PROFILE = {
    # root register, interval, bow speed, upper-air amount, target LUFS
    'investigation': (47, 7.0, 0.19, .060, -29.0),
    'pursuit':      (45, 1.0, 1.75, .045, -28.0),
    'mirror':       (50, .32, 0.14, .105, -29.1),
    'fire':         (46, 6.0, 0.52, .125, -28.3),
    'threshold':    (43, 7.0, 0.11, .065, -29.3),
}


def _ease(x):
    x = np.clip(x, 0., 1.)
    return x * x * (3. - 2. * x)


def _wander(t, spacing, rng):
    """Nonperiodic smooth control; no interpolated white-noise pitch steps."""
    position = t / spacing
    index = position.astype(np.int64)
    knots = rng.uniform(-1., 1., int(index[-1]) + 2)
    return knots[index] + (knots[index + 1] - knots[index]) * _ease(position - index)


def _windows(spot, key, duration):
    windows = []
    for pair in spot.get(key, ()) or ():
        if len(pair) != 2:
            raise ValueError(f"spot[{key!r}] needs [start, end] pairs in seconds")
        start, end = map(float, pair)
        if not np.isfinite([start, end]).all() or end <= start:
            raise ValueError(f"Invalid {key} window: {pair!r}")
        if end > 0 and start < duration:
            windows.append((max(0., start), min(duration, end)))
    return windows


def _phrases(t, family, rng):
    """Overlapping bow changes and spaces, rather than a looped LFO drone."""
    envelope = np.zeros_like(t)
    start = -rng.uniform(.3, 2.)
    while start < t[-1]:
        length = rng.uniform(3.8, 8.5) if family != 'threshold' else rng.uniform(5.5, 11.)
        attack = rng.uniform(.55, 1.7)
        release = rng.uniform(.9, 2.3)
        envelope += rng.uniform(.55, 1.) * _ease((t - start) / attack) * _ease((start + length - t) / release)
        start += length * rng.uniform(.66, 1.12)
    return .12 + .88 * np.minimum(envelope, 1.3) / 1.3


def _articulation(t, rng, speed):
    """Soft bowed 3+2/2+3 groupings; attacks have no percussive spike."""
    envelope = np.full_like(t, .16)
    pattern = rng.choice(np.array([[1., 1., 1.5, 1.], [1.5, 1., 1., 1.], [.75, 1.25, 1., 1.5]]))
    start, k = -rng.uniform(0., .5), 0
    while start < t[-1]:
        interval = float(pattern[k % 4]) / speed * rng.uniform(.92, 1.08)
        lo = max(0, int(start * (len(t) - 1) / max(t[-1], 1.e-6)))
        hi = min(len(t), int((start + interval * 1.25) * (len(t) - 1) / max(t[-1], 1.e-6)) + 1)
        if hi > lo:
            local = t[lo:hi] - start
            release = _ease((interval * 1.25 - local) / min(.10, interval * .22))
            envelope[lo:hi] += rng.uniform(.58, .9) * _ease(local / .10) * np.exp(-np.maximum(local - .10, 0.) / (interval * .49)) * release
        start += interval
        k += 1
    return np.minimum(envelope, 1.2)


def _notes(t, root, voice, family, rng):
    pitch = np.full_like(t, root)
    start = rng.uniform(4., 9.) + voice * .73
    previous = 0.
    # Small, infrequent harmonic substitutions, with independently timed glides.
    palette = np.array([0., -1., 2., 0., 1.]) if family != 'mirror' else np.array([0., -.47, .38, -.85, .15])
    while start < t[-1]:
        following = float(rng.choice(palette))
        pitch += (following - previous) * _ease((t - start) / rng.uniform(.7, 2.0))
        previous = following
        start += rng.uniform(6.1, 12.8)
    if family == 'mirror':
        pitch += (1 if voice % 2 else -1) * .17 * _wander(t, 5.3 + voice, rng)
    elif family == 'threshold' and voice == 1:
        pitch -= .8 * _ease((t - t[-1] * .47) / max(1., t[-1] * .4))
    return pitch


def _string(t, rate, pitch, voice, family, rng):
    cents = 4.1 * _wander(t, .72, rng) + 2.2 * _wander(t, 2.7, rng)
    vibrato_speed = rng.uniform(4.4, 5.7) + .15 * _wander(t, 1.6, rng)
    vibrato = np.sin(np.cumsum(vibrato_speed) * (2. * np.pi / rate) + rng.uniform(0., 6.28))
    cents += rng.uniform(4., 8.) * vibrato * (.65 + .35 * _wander(t, 1.9, rng))
    hz = 440. * np.exp2((pitch - 69. + cents / 100.) / 12.)
    phase = np.cumsum(hz) * (2. * np.pi / rate) + rng.uniform(-np.pi, np.pi)
    contact = rng.uniform(.085, .17)
    harmonic = np.zeros_like(t)
    # Body/formant weighting and varying bow contact produce a string spectrum,
    # not a plain oscillator plus hiss. Upper voices favour bowed harmonics.
    fundamental = float(np.median(hz))
    max_harmonic = min(25, int(min(3500., rate * .40) / float(np.max(hz))))
    for h in range(1, max_harmonic + 1):
        frequency = h * fundamental
        wood = (.43 + .65 * np.exp(-((frequency - 480.) / 190.) ** 2)
                + .42 * np.exp(-((frequency - 1050.) / 340.) ** 2)
                + .20 * np.exp(-((frequency - 2100.) / 650.) ** 2))
        weight = wood * (.19 + .81 * abs(np.sinc(h * contact))) / h ** 1.12
        if h == 1 and frequency < 160.:
            weight *= .55  # Retain cello weight without relying on phone-invisible bass.
        if voice == 2 and h <= 2:
            weight *= .40
        shade = 1. + .10 * np.sin(phase / (h * 203. + 91.) + h)
        harmonic += weight * shade * np.sin(h * phase + .10 * np.sin(h * contact * 4.7))
    bow = sosfilt(butter(2, [340., min(3700., rate * .42)], btype='bandpass', fs=rate, output='sos'), rng.standard_normal(len(t)))
    bow *= .065 + (.035 if family == 'fire' else 0.)
    if family == 'fire':
        pressure = .76 + .24 * np.sin(2 * np.pi * (6.2 * t + .18 * _wander(t, 1.3, rng))) ** 2
    else:
        pressure = .88 + .12 * _wander(t, .31, rng)
    return (harmonic + bow) * pressure


def _air(t, rate, family, amount, rng):
    noise = rng.standard_normal(len(t))
    air = sosfilt(butter(2, [470., min(3300., rate * .40)], btype='bandpass', fs=rate, output='sos'), noise)
    density = .37 + .40 * _ease(_wander(t, 2.6, rng) + .3)
    if family == 'fire':
        # Continuous friction, not literal crackle or impulsive fire Foley.
        density *= .6 + .4 * _ease(_wander(t, .42, rng) + .3)
    return amount * air * density


def _reverse_washes(stereo, rate, family, rng):
    if family == 'pursuit':
        return
    n = len(stereo)
    start = rng.uniform(1., 5.)
    while start < n / rate - .3:
        length = rng.uniform(1.8, 3.7)
        a, b = int(start * rate), min(n, int((start + length) * rate))
        if b - a > 8:
            u = np.linspace(0., 1., b - a)
            envelope = _ease(u) ** 1.8 * _ease((1. - u) / .23)
            # Reverse an actual locally synthesized bow tail; never a static
            # sampled bell, knock, voice or repeated fixed musical phrase.
            source = stereo[max(0, a - (b - a)):a].copy()
            if len(source) < b - a:
                source = stereo[:b - a].copy()
            stereo[a:b] += .22 * source[::-1] * envelope[:, None]
        start += rng.uniform(7., 13.) if family != 'mirror' else rng.uniform(4.7, 9.)


def _room(stereo, rate, rng):
    count = max(16, round(rate * rng.uniform(.8, 1.25)))
    time = np.arange(count) / rate
    impulse = rng.standard_normal((count, 2))
    impulse = sosfilt(butter(2, [190., min(2700., rate * .39)], btype='bandpass', fs=rate, output='sos'), impulse, axis=0)
    impulse *= (_ease((time - .017) / .032) * np.exp(-time / rng.uniform(.16, .25)))[:, None]
    impulse /= np.sqrt(np.sum(impulse ** 2, axis=0))
    mono = stereo.mean(axis=1)
    for ch in range(2):
        stereo[:, ch] += .16 * oaconvolve(mono, impulse[:, ch])[:len(stereo)]
    return stereo


def _loudness(stereo, rate):
    """BS.1770-style K weighting and 400-ms relative gating, without a plugin."""
    # RBJ high shelf approximates the BS.1770 prefilter, followed by its
    # 38-Hz RLB highpass. Independent ffmpeg measurements verify the level.
    amplitude = 10. ** (4. / 40.)
    omega = 2. * np.pi * 1681.974 / rate
    cosine, sine = np.cos(omega), np.sin(omega)
    alpha = sine / 2. * np.sqrt(2.)
    beta = 2. * np.sqrt(amplitude) * alpha
    b = amplitude * np.array([(amplitude + 1) + (amplitude - 1) * cosine + beta,
                              -2 * ((amplitude - 1) + (amplitude + 1) * cosine),
                              (amplitude + 1) + (amplitude - 1) * cosine - beta])
    a = np.array([(amplitude + 1) - (amplitude - 1) * cosine + beta,
                  2 * ((amplitude - 1) - (amplitude + 1) * cosine),
                  (amplitude + 1) - (amplitude - 1) * cosine - beta])
    weighted = sosfilt(tf2sos(b, a), stereo, axis=0)
    weighted = sosfilt(butter(2, 38., btype='highpass', fs=rate, output='sos'), weighted, axis=0)
    power = np.sum(weighted ** 2, axis=1)
    width = max(1, min(len(power), round(.4 * rate)))
    starts = np.arange(0, max(1, len(power) - width + 1), max(1, round(.1 * rate)))
    sums = np.r_[0., np.cumsum(power)]
    blocks = (sums[starts + width] - sums[starts]) / width
    blocks = blocks[blocks > 10 ** ((-70. + .691) / 10.)]
    if not len(blocks):
        return -np.inf
    blocks = blocks[blocks >= np.mean(blocks) * .1]
    return -.691 + 10. * np.log10(max(float(np.mean(blocks)), 1.e-20))


def bed(episode: int, duration: float, spot: dict, sr: int = 48000) -> np.ndarray:
    """Render an original stereo bed; ``rises`` and singular ``hush`` are pairs.

    Family is one of investigation/pursuit/mirror/fire/threshold. Unknown keys
    (including production notes) are ignored. Episode is the independent seed;
    no files, global random state, process pools or external commands are used.
    """
    if isinstance(episode, (bool, np.bool_)) or not isinstance(episode, (int, np.integer)) or not 1 <= episode <= 50:
        raise ValueError('episode must be an integer from 1 to 50')
    if isinstance(sr, (bool, np.bool_)) or not isinstance(sr, (int, np.integer)) or sr < 8000:
        raise ValueError('sr must be an integer of at least 8000 Hz')
    duration = float(duration)
    if not np.isfinite(duration) or duration < 0:
        raise ValueError('duration must be finite and nonnegative')
    if not isinstance(spot, dict):
        raise TypeError('spot must be a dictionary')
    family = spot.get('family', 'investigation')
    if family not in _FAMILIES:
        raise ValueError(f'Unknown underscore family: {family!r}')
    rises, hush = _windows(spot, 'rises', duration), _windows(spot, 'hush', duration)
    target_count = round(duration * int(sr))
    if target_count < 2:
        return np.zeros((target_count, 2), np.float32)
    rate = min(int(sr), 16000)
    count = max(2, round(duration * rate))
    t = np.arange(count, dtype=np.float64) / rate
    rng = np.random.default_rng(np.random.SeedSequence([0x13D00A5, int(episode), _FAMILIES.index(family)]))
    root, interval, speed, air_amount, target = _PROFILE[family]
    root += int(rng.choice([-2, -1, 0, 1, 2, 3]))
    speed *= rng.uniform(.87, 1.16)
    # No fixed melody: two changing tensions and a quiet harmonic-pressure line.
    registers = (root, root + interval, root + rng.choice([12., 13., 18., 19.]))
    stereo = np.zeros((count, 2))
    for voice, note in enumerate(registers):
        pitch = _notes(t, note + rng.uniform(-.055, .055), voice, family, rng)
        played = _string(t, rate, pitch, voice, family, rng)
        envelope = _phrases(t, family, rng)
        if family == 'pursuit':
            envelope *= _articulation(t, rng, speed * (1. if voice < 2 else .52))
        else:
            envelope *= .80 + .20 * _wander(t, 1. / speed, rng)
        played *= envelope * (1., .68, .28)[voice]
        pan = (-.35, .36, -.10)[voice] + rng.uniform(-.12, .12)
        stereo += played[:, None] * np.sqrt([(1. - pan) / 2., (1. + pan) / 2.])
    air = _air(t, rate, family, air_amount, rng)
    stereo[:, 0] += air
    # A little decorrelated high air; core string energy stays mono compatible.
    stereo[:, 1] += .83 * air + .17 * np.roll(air, max(1, round(.013 * rate)))
    _reverse_washes(stereo, rate, family, rng)
    stereo = _room(stereo, rate, rng)
    fade = min(.6, duration / 2.)
    stereo *= (_ease(t / fade) * _ease(((count - 1) / rate - t) / fade))[:, None]
    # Calibrate BEFORE spotting: a long hush must remain quiet rather than
    # being undone by a global loudness-normalization boost.
    measured = _loudness(stereo, rate)
    if np.isfinite(measured):
        target += rng.uniform(-.22, .22)
        stereo *= 10. ** ((target - measured) / 20.)
    envelope = np.ones(count)
    for start, end in rises:
        progress = _ease((t - start) / max(end - start, 1. / rate))
        release = 1. - _ease((t - end) / 1.4)
        envelope *= 1. + .52 * progress * release
    for start, end in hush:
        edge = min(.45, (end - start) / 2.)
        active = _ease((t - start) / edge) * _ease((end - t) / edge)
        envelope *= 1. - .875 * active
    stereo *= envelope[:, None]
    # Leave generous mix headroom with no hard clipping or limiting spikes.
    stereo *= min(1., .22 / max(float(np.max(np.abs(stereo))), 1.e-12))
    if rate != sr:
        divisor = math.gcd(rate, int(sr))
        stereo = resample_poly(stereo, int(sr) // divisor, rate // divisor, axis=0)
    if len(stereo) < target_count:
        stereo = np.pad(stereo, ((0, target_count - len(stereo)), (0, 0)))
    stereo = stereo[:target_count]
    # Resampling can put a minute value on the exact endpoints. This final
    # smooth 0.6-second bookend is essentially unity where the earlier fade is.
    # Apply only a 1-ms edge guard to avoid squaring the composed chapter fade.
    guard = min(round(.001 * sr), target_count // 2)
    if guard:
        ramp = _ease(np.arange(guard) / max(1, guard - 1))[:, None]
        stereo[:guard] *= ramp
        stereo[-guard:] *= ramp[::-1]
    stereo[0] = stereo[-1] = 0.
    return stereo.astype(np.float32)
