"""Original suspense cues for the revised episode clocks, synthesized as bowed strings."""
import numpy as np
from scipy.signal import butter, oaconvolve, sosfilt


def _smooth_ramp(value):
    value = np.clip(value, 0.0, 1.0)
    return value * value * (3.0 - 2.0 * value)


def _wander(t, rate, rng):
    points = np.arange(0.0, t[-1] + 2.0 / rate, 1.0 / rate)
    return np.interp(t, points, rng.uniform(-1.0, 1.0, len(points)))


def _player(t, rate, notes, vibrato, position, pulse, rng):
    # Each player varies intonation, vibrato speed, bow contact and bow pressure.
    pitches = np.interp(t, [a for a, _ in notes], [b for _, b in notes])
    pitch_drift = 3.7 * _wander(t, 1.8, rng) + 1.7 * _wander(t, 6.0, rng)
    vibrato_speed = rng.uniform(4.5, 5.7) + .34 * _wander(t, 1.2, rng)
    vibrato_phase = np.cumsum(vibrato_speed) * (2 * np.pi / rate)
    cents = pitch_drift + vibrato * _smooth_ramp(t / .70) * np.sin(vibrato_phase)
    hz = 440.0 * 2.0 ** ((pitches - 69.0 + cents / 100.0) / 12.0)
    cycles = np.cumsum(hz) * (2 * np.pi / rate) + rng.uniform(-np.pi, np.pi)
    # A Helmholtz bow motion gives a harmonic string spectrum. The contact point
    # weakens upper harmonics; broad resonances add the wooden body's colour.
    voice = np.zeros(len(t))
    center = np.median(hz)
    top = min(rate * .43, 3500)
    for n in range(1, min(27, int(top / hz.max())) + 1):
        f = n * center
        wood = (.50 + .50 * np.exp(-((f - 430) / 170) ** 2)
                + .36 * np.exp(-((f - 870) / 310) ** 2)
                + .19 * np.exp(-((f - 1450) / 450) ** 2))
        contact = .2 + .8 * abs(np.sinc(n * position))
        weight = wood * contact / n ** 1.03
        voice += weight * np.sin(n * cycles + .14 * np.sin(n * position * 4.0))
    friction = sosfilt(butter(2, [470, min(3000, rate * .38)], fs=rate,
                             btype='bandpass', output='sos'), rng.standard_normal(len(t)))
    pressure = (.90 + .10 * _wander(t, 2.1, rng)) * pulse
    return (voice + .034 * friction) * pressure


def _room(stereo, rate, rng):
    # A short, dark chamber places the players together without covering speech.
    late = rng.standard_normal((int(.73 * rate), 2))
    late = sosfilt(butter(2, [155, min(2350, rate * .37)], fs=rate,
                          btype='bandpass', output='sos'), late, axis=0)
    taps = np.arange(len(late)) / rate
    late *= (np.exp(-taps / .16) * _smooth_ramp((taps - .028) / .033))[:, None]
    late /= np.sqrt(np.sum(late**2, axis=0))
    mono = stereo.mean(axis=1)
    wet = np.column_stack([oaconvolve(mono, late[:, ch])[:len(mono)] for ch in (0, 1)])
    for seconds, amount in ((.023, .09), (.047, .058)):
        delay = round(seconds * rate)
        stereo[delay:] += amount * stereo[:-delay, ::-1].copy()
    return stereo + .145 * wet


def cue(episode, sample_rate=48000):
    """Return the local start time and stereo float32 samples for episodes 30, 38 or 50."""
    if episode not in (30, 38, 50):
        raise ValueError('Score cues are defined for episodes 30, 38 and 50.')
    if not isinstance(sample_rate, (int, np.integer)) or sample_rate < 8000:
        raise ValueError('sample_rate must be an integer of at least 8000 Hz.')
    rate = int(sample_rate)
    start, end, attack, release, gain = {
        30: (18.30, 28.88, .78, .22, .0355),
        38: (18.00, 20 + 23/24, .42, .43, .0295),
        50: (54.70, 58 + 13/24, .54, .60, .0325),
    }[episode]
    n = round(end * rate) - round(start * rate)
    t = np.arange(n, dtype=np.float64) / rate
    u = t / t[-1]
    rng = np.random.default_rng(3023850 + episode)
    if episode == 30:
        pressure_rate = 1.03 + .54 * u ** 1.6
        # Cello D and viola A begin in an open fifth. A narrowing upper
        # semitone enters as the count is understood, then releases before the question.
        parts = [
            ([(0, 50), (10.58, 50)],         .94, -.22, 5, .122, 0, .80),
            ([(0, 57), (4.6, 57), (6.6, 56), (10.58, 56)], .56, .26, 6, .109, .5, 1.15),
            ([(0, 62), (5.1, 62), (7.9, 63), (10.58, 63)], .39, .46, 8, .115, 3.0, 1.85),
            ([(0, 50.04), (10.58, 50.04)], .32, -.44, 7, .162, 1.9, 1.7),
        ]
        rise = .61 + .49 * _smooth_ramp(u)
    elif episode == 38:
        pressure_rate = 4.9 + 1.12 * u
        parts = [
            ([(0, 57), (2.96, 57)], .77, -.28, 4, .129, 0, .49),
            ([(0, 63), (2.96, 62.35)], .53, .34, 7, .112, .13, .72),
            ([(0, 50), (2.96, 50)], .56, -.04, 5, .159, .26, .84),
        ]
        rise = .72 + .31 * _smooth_ramp(u / .69)
    else:
        pressure_rate = .79 + .20 * u
        parts = [
            ([(0, 50), (3.84, 50)], .83, -.23, 5, .139, 0, .71),
            ([(0, 57), (1.5, 57), (2.85, 56.1), (3.84, 56.1)], .55, .32, 5, .109, .07, .95),
            ([(0, 62), (3.84, 62.83)], .27, .10, 8, .123, .78, 1.1),
        ]
        rise = .74 + .30 * _smooth_ramp(u / .72)
    stereo = np.zeros((n, 2))
    bow_phase = np.cumsum(pressure_rate) * (2 * np.pi / rate)
    for notes, level, pan, vib, position, enter, swell in parts:
        pulse = .61 + .39 * (.5 + .5 * np.cos(bow_phase + rng.uniform(-.95, .95)))
        played = _player(t, rate, notes, vib, position, pulse, rng)
        played *= level * _smooth_ramp((t - enter) / swell)
        stereo += played[:, None] * np.sqrt([(1-pan)/2, (1+pan)/2])
    stereo = _room(stereo, rate, rng)
    envelope = rise * _smooth_ramp(t / attack) * _smooth_ramp((t[-1]-t) / release)
    stereo *= envelope[:, None]
    stereo *= gain / max(np.sqrt(np.mean(stereo ** 2)), 1.e-6)
    return start, stereo.astype(np.float32)
