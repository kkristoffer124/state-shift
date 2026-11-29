"""State Shift - offline chiptune / lo-fi music composer.

Renders every music track of the game into assets/music/<name>.wav
(22050 Hz, mono, 16-bit) and writes / patches the matching .import file so Godot
imports it as Quite OK Audio with a forward loop over the whole file.

    python -I tools/music/compose.py            # all tracks
    python -I tools/music/compose.py lab cryo   # just some

Everything is rendered *circularly*: notes, reverb and echo tails that run past
the end of the loop wrap around to its start, and every filter / effect works on
the whole loop in the frequency domain.  Sample N-1 therefore flows straight into
sample 0 and the loop is seamless with loop_begin = 0, loop_end = N.

Only numpy + the standard library (no scipy / soundfile).  Deterministic: every
track seeds its own random generator.
"""
import math
import os
import re
import sys
import wave

import numpy as np

SR = 22050
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, "..", ".."))
OUT_DIR = os.path.join(ROOT, "assets", "music")

rng = np.random.default_rng(0)
# --stats: print each bus level (after gain / filters / echo) to balance the mix.
STATS = "--stats" in sys.argv


# ----------------------------------------------------------------------------------
# Pitch / harmony helpers
# ----------------------------------------------------------------------------------

PC = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}


def note(name):
    """'A4' / 'C#5' / 'Bb3' -> MIDI number."""
    m = re.fullmatch(r"([A-G])([#b]?)(-?\d)", name)
    if not m:
        raise ValueError(name)
    pc = PC[m.group(1)] + {"#": 1, "b": -1, "": 0}[m.group(2)]
    return 12 * (int(m.group(3)) + 1) + pc


def mtof(m):
    return 440.0 * 2.0 ** ((m - 69) / 12.0)


QUALITIES = {
    "": [0, 4, 7], "m": [0, 3, 7], "7": [0, 4, 7, 10], "maj7": [0, 4, 7, 11],
    "m7": [0, 3, 7, 10], "sus4": [0, 5, 7], "sus2": [0, 2, 7], "7sus4": [0, 5, 7, 10],
    "add9": [0, 4, 7, 14], "madd9": [0, 3, 7, 14], "m9": [0, 3, 7, 10, 14],
    "maj9": [0, 4, 7, 11, 14], "6": [0, 4, 7, 9], "m6": [0, 3, 7, 9], "dim": [0, 3, 6],
    "m7b5": [0, 3, 6, 10], "9": [0, 4, 7, 10, 14],
}


class Chord:
    def __init__(self, sym):
        self.sym = sym
        body, _, slash = sym.partition("/")
        m = re.fullmatch(r"([A-G][#b]?)(.*)", body)
        root = m.group(1)
        self.root = PC[root[0]] + (1 if root[1:] == "#" else -1 if root[1:] == "b" else 0)
        self.root %= 12
        self.quality = m.group(2)
        self.intervals = QUALITIES[self.quality]
        if slash:
            self.bass = (PC[slash[0]] + (1 if slash[1:] == "#" else -1 if slash[1:] == "b" else 0)) % 12
        else:
            self.bass = self.root

    @property
    def pcs(self):
        return [(self.root + i) % 12 for i in self.intervals]

    def tone(self, idx):
        """Chord tone by index (0 root, 1 third, 2 fifth, 3 seventh / extension)."""
        iv = self.intervals[idx % len(self.intervals)]
        return self.root + iv + 12 * (idx // len(self.intervals))

    def voicing(self, center=62, lo=52, hi=76, max_notes=4):
        """Close voicing of the chord tones around `center` (MIDI), lowest first."""
        out = []
        for pc in self.pcs[:max_notes] if len(self.pcs) <= max_notes else self._pick(max_notes):
            m = center - 6 + ((pc - (center - 6)) % 12)
            while m < lo:
                m += 12
            while m > hi:
                m -= 12
            out.append(m)
        return sorted(set(out))

    def _pick(self, n):
        # Drop the fifth first when there are too many tones (keeps 3rd, 7th, colour).
        pcs = list(self.pcs)
        if len(pcs) > n and len(pcs) >= 3:
            pcs.pop(2)
        return pcs[:n]


# ----------------------------------------------------------------------------------
# Oscillators (band-limited wavetables), envelopes
# ----------------------------------------------------------------------------------

TABLE_N = 2048
_tables = {}
_NH_STEPS = [1, 2, 3, 4, 6, 8, 12, 16, 24, 32, 48, 64]


def _table(kind, nh):
    key = (kind, nh)
    if key in _tables:
        return _tables[key]
    x = np.arange(TABLE_N) / TABLE_N
    w = np.zeros(TABLE_N)
    for n in range(1, nh + 1):
        sigma = np.sinc(n / (nh + 1))  # Lanczos: tame the Gibbs ringing
        if kind == "sine":
            a = 1.0 if n == 1 else 0.0
        elif kind == "saw":
            a = 1.0 / n
        elif kind == "square":
            a = 1.0 / n if n % 2 else 0.0
        elif kind == "tri":
            a = ((-1) ** ((n - 1) // 2)) / n ** 2 if n % 2 else 0.0
        elif kind == "soft":  # warm, flute / ocarina-like
            a = 0.45 ** (n - 1)
        elif kind == "organ":
            a = {1: 1.0, 2: 0.5, 3: 0.3, 4: 0.12, 6: 0.08}.get(n, 0.0)
        elif kind.startswith("pulse"):
            d = float(kind[5:])
            w += sigma * (2.0 / (n * math.pi)) * math.sin(math.pi * n * d) * np.cos(2 * math.pi * n * x)
            continue
        else:
            raise ValueError(kind)
        w += sigma * a * np.sin(2 * math.pi * n * x)
    w -= w.mean()
    w /= max(1e-9, np.abs(w).max())
    _tables[key] = w
    return w


def lookup(kind, phase, fmax):
    nh_max = max(1, int(9500.0 / max(fmax, 1.0)))
    nh = max(s for s in _NH_STEPS if s <= nh_max)
    tbl = _table(kind, nh)
    idx = (phase % 1.0) * TABLE_N
    i0 = idx.astype(np.int64)
    frac = idx - i0
    return tbl[i0] * (1.0 - frac) + tbl[(i0 + 1) % TABLE_N] * frac


def adsr(gate, a=0.005, d=0.2, s=0.7, r=0.15):
    ng = max(1, int(gate * SR))
    nr = max(1, int(r * SR))
    t = np.arange(ng) / SR
    a = max(a, 1e-4)
    e = np.where(t < a, t / a, s + (1.0 - s) * np.exp(-(t - a) / max(d, 1e-4)))
    tr = np.arange(nr) / SR
    rel = e[-1] * np.exp(-tr / (r / 4.0)) * (1.0 - tr / r)
    return np.concatenate([e, rel])


def voice(m, gate, vel=1.0, kind="saw", a=0.005, d=0.3, s=0.7, r=0.2, vib=None,
          bright=None, dark="sine", detune=0.0, unison=1, glide=None):
    """One synth note. vib=(rate_hz, depth_semitones, delay_s); bright=filter-env decay (s)
    crossfading from `kind` to the darker `dark` wave; glide=(semitones, seconds) bend in."""
    env = adsr(gate, a, d, s, r)
    n = len(env)
    t = np.arange(n) / SR
    freq = np.full(n, mtof(m))
    if glide:
        st, sec = glide
        freq *= 2.0 ** (st * np.exp(-t / max(sec, 1e-3)) / 12.0)
    if vib:
        rate, depth, delay = vib
        ramp = np.clip((t - delay) / 0.35, 0.0, 1.0)
        freq *= 2.0 ** (depth * ramp * np.sin(2 * math.pi * rate * t) / 12.0)
    out = np.zeros(n)
    for u in range(unison):
        cents = 0.0 if unison == 1 else detune * (2.0 * u / (unison - 1) - 1.0)
        fu = freq * 2.0 ** (cents / 1200.0)
        ph = rng.random() + np.cumsum(fu) / SR
        sig = lookup(kind, ph, fu.max())
        if bright is not None:
            dk = lookup(dark, ph, fu.max())
            sig = dk + (sig - dk) * np.exp(-t / bright)
        out += sig
    out /= math.sqrt(unison)
    return out * env * vel


def fm(m, gate, vel=1.0, ratio=1.0, index=1.5, idecay=0.3, a=0.002, d=1.0, s=0.0, r=0.4,
       vib=None):
    """Two-operator FM: ratio 1 = soft e-piano, 3.5 = glassy bell, 4 + short = mallet."""
    env = adsr(gate, a, d, s, r)
    n = len(env)
    t = np.arange(n) / SR
    f = mtof(m)
    ph = 2 * math.pi * f * t
    if vib:
        rate, depth, delay = vib
        ramp = np.clip((t - delay) / 0.35, 0.0, 1.0)
        ph = 2 * math.pi * np.cumsum(f * 2.0 ** (depth * ramp * np.sin(2 * math.pi * rate * t) / 12.0)) / SR
    mod = index * np.exp(-t / idecay) * np.sin(ph * ratio + rng.random() * 6.28)
    return np.sin(ph + mod) * env * vel


# ----------------------------------------------------------------------------------
# Drums / one-shots
# ----------------------------------------------------------------------------------

def _noise(n):
    return rng.standard_normal(n)


def kick(dec=0.22, hi=120.0, lo=46.0, sweep=0.035, click=0.25):
    n = int((dec * 4 + 0.05) * SR)
    t = np.arange(n) / SR
    f = lo + (hi - lo) * np.exp(-t / sweep)
    body = np.sin(2 * math.pi * np.cumsum(f) / SR) * np.exp(-t / dec)
    cl = filt(_noise(n), hp=1500, lp=6000) * np.exp(-t / 0.004) * click
    return (body + cl) * np.minimum(1.0, t / 0.001 + 0.2)


def snare(tone=185.0, dec=0.13, lp=7000, hp=900, tone_amt=0.45, snap=1.0):
    n = int((dec * 5 + 0.05) * SR)
    t = np.arange(n) / SR
    nz = filt(_noise(n), lp=lp, hp=hp) * np.exp(-t / dec) * snap
    bd = np.sin(2 * math.pi * tone * t) * np.exp(-t / 0.045) * tone_amt
    return nz * 0.9 + bd


def hat(dec=0.035, hp=7000, lp=10500):
    n = int((dec * 6 + 0.02) * SR)
    t = np.arange(n) / SR
    return filt(_noise(n), hp=hp, lp=lp) * np.exp(-t / dec)


def rim(f=820.0):
    n = int(0.08 * SR)
    t = np.arange(n) / SR
    return (np.sin(2 * math.pi * f * t) * 0.7 + filt(_noise(n), hp=2000) * 0.5) * np.exp(-t / 0.012)


def shaker(dec=0.05):
    n = int(0.18 * SR)
    t = np.arange(n) / SR
    env = np.minimum(1.0, t / 0.012) * np.exp(-t / dec)
    return filt(_noise(n), hp=4000, lp=9500) * env


def brush(dec=0.16):
    n = int(0.5 * SR)
    t = np.arange(n) / SR
    env = np.minimum(1.0, t / 0.02) * np.exp(-t / dec)
    return filt(_noise(n), hp=1500, lp=6500) * env


def tom(f=130.0, dec=0.18):
    n = int((dec * 4) * SR)
    t = np.arange(n) / SR
    fr = f * (1.0 + 0.6 * np.exp(-t / 0.03))
    return np.sin(2 * math.pi * np.cumsum(fr) / SR) * np.exp(-t / dec)


def clank(f=420.0, dec=0.12):
    """Metallic pipe hit: inharmonic partials."""
    n = int((dec * 5) * SR)
    t = np.arange(n) / SR
    out = np.zeros(n)
    for ratio, amp, dd in [(1.0, 1.0, 1.0), (2.76, 0.6, 0.7), (5.40, 0.35, 0.5), (8.93, 0.2, 0.35)]:
        out += amp * np.sin(2 * math.pi * f * ratio * t + rng.random() * 6.28) * np.exp(-t / (dec * dd))
    return out * 0.5


def blip(f0, f1, dur=0.07, dec=0.03):
    """Bubble / drip: sine gliding from f0 to f1."""
    n = int((dur + dec * 5) * SR)
    t = np.arange(n) / SR
    f = f1 + (f0 - f1) * np.exp(-t / (dur / 3.0))
    env = np.minimum(1.0, t / 0.002) * np.exp(-np.maximum(t - dur * 0.3, 0.0) / dec)
    return np.sin(2 * math.pi * np.cumsum(f) / SR) * env


# ----------------------------------------------------------------------------------
# Circular (frequency-domain) effects: every one of them preserves the loop.
# ----------------------------------------------------------------------------------

def _mag_lp(f, lp, order=2):
    return 1.0 / np.sqrt(1.0 + (f / lp) ** (2 * order))


def _mag_hp(f, hp, order=2):
    return 1.0 / np.sqrt(1.0 + (hp / np.maximum(f, 1e-3)) ** (2 * order))


def filt(x, lp=None, hp=None, order=2):
    """Zero-phase Butterworth-magnitude filter (circular)."""
    n = len(x)
    f = np.fft.rfftfreq(n, 1.0 / SR)
    h = np.ones_like(f)
    if lp:
        h *= _mag_lp(f, lp, order)
    if hp:
        h *= _mag_hp(f, hp, order)
    return np.fft.irfft(np.fft.rfft(x) * h, n=n)


def echo(x, sec, fb=0.45, lp=2500.0, hp=150.0):
    """Feedback delay, wet only. Closed form of the circular feedback loop."""
    n = len(x)
    f = np.fft.rfftfreq(n, 1.0 / SR)
    d = int(round(sec * SR))
    e = np.exp(-2j * math.pi * f * d / SR)
    h = _mag_lp(f, lp, 1) * _mag_hp(f, hp, 1)
    g = fb * h * e
    return np.fft.irfft(np.fft.rfft(x) * (h * e) / (1.0 - g), n=n)


def reverb(x, decay=1.8, lp=4500.0, hp=200.0, predelay=0.015, seed=7):
    """Exponentially decaying noise impulse response, convolved circularly."""
    n = len(x)
    r = np.random.default_rng(seed)
    n_ir = min(n, int(decay * 1.4 * SR))
    t = np.arange(n_ir) / SR
    ir = r.standard_normal(n_ir) * np.exp(-t * 6.9 / decay)
    # Later parts darker: blend a low-passed copy in over time.
    dark = filt(ir, lp=lp * 0.35)
    mixw = np.minimum(1.0, t / (decay * 0.6))
    ir = ir * (1.0 - mixw) + dark * mixw
    ir[: int(predelay * SR)] = 0.0
    ir /= math.sqrt(np.sum(ir ** 2))
    pad = np.zeros(n)
    pad[:n_ir] = ir
    f = np.fft.rfftfreq(n, 1.0 / SR)
    h = np.fft.rfft(pad) * _mag_lp(f, lp, 1) * _mag_hp(f, hp, 1)
    return np.fft.irfft(np.fft.rfft(x) * h, n=n)


def circ_conv(x, kernel):
    n = len(x)
    pad = np.zeros(n)
    k = kernel[:n]
    pad[: len(k)] = k
    return np.fft.irfft(np.fft.rfft(x) * np.fft.rfft(pad), n=n)


def wow(x, depth_ms=1.2, period=2.7):
    """Tape wow: periodic time warp with a whole number of cycles per loop."""
    n = len(x)
    cyc = max(1, round(n / SR / period))
    cyc2 = max(1, round(n / SR / 0.9))
    i = np.arange(n)
    pos = i + depth_ms * SR / 1000.0 * (np.sin(2 * math.pi * cyc * i / n)
                                      + 0.25 * np.sin(2 * math.pi * cyc2 * i / n + 1.3))
    return np.interp(pos, i, x, period=n)


# ----------------------------------------------------------------------------------
# Song: timeline, buses, arrangement helpers
# ----------------------------------------------------------------------------------

class Song:
    def __init__(self, name, bpm, chords, beats=4, swing=0.0, seed=1):
        """chords: one string per bar; several chords in a bar split it evenly
        ("Esus4 E7"), or give beats explicitly ("Gm6:2 A7:2")."""
        global rng
        rng = np.random.default_rng(seed)
        self.name = name
        self.bpm = bpm
        self.spb = 60.0 / bpm
        self.beats = beats
        self.swing = swing
        self.bars = len(chords)
        self.n = int(round(self.bars * beats * self.spb * SR))
        self.bus = {}
        self.timeline = []  # (start_beat_abs, len_beats, Chord)
        for b, entry in enumerate(chords):
            parts = entry.split()
            pos = 0.0
            for p in parts:
                sym, _, ln = p.partition(":")
                ln = float(ln) if ln else beats / len(parts)
                self.timeline.append((b * beats + pos, ln, Chord(sym)))
                pos += ln

    @property
    def length(self):
        return self.n / SR

    def chord_at(self, beat):
        beat %= self.bars * self.beats
        for start, ln, c in self.timeline:
            if start <= beat + 1e-6 < start + ln:
                return c
        return self.timeline[-1][2]

    def segments(self, bars):
        """Chord segments starting inside the given bar range."""
        lo, hi = bars[0] * self.beats, bars[-1] * self.beats + self.beats
        return [(s, ln, c) for s, ln, c in self.timeline if lo <= s < hi]

    def sec(self, beat):
        frac = beat % 1.0
        if self.swing:
            if abs(frac - 0.5) < 1e-6:
                beat += self.swing
            elif abs(frac - 0.25) < 1e-6 or abs(frac - 0.75) < 1e-6:
                beat += self.swing * 0.5
        return beat * self.spb

    def put(self, bus, beat, sig, gain=1.0, jitter=0.0):
        buf = self.bus.get(bus)
        if buf is None:
            buf = self.bus[bus] = np.zeros(self.n)
        t = self.sec(beat) + (rng.uniform(-jitter, jitter) if jitter else 0.0)
        pos = int(round(t * SR)) % self.n
        off = 0
        sig = sig * gain
        while off < len(sig):
            take = min(len(sig) - off, self.n - pos)
            buf[pos: pos + take] += sig[off: off + take]
            off += take
            pos = 0

    def bar_range(self, a, b):
        return list(range(a, b))

    # --- arrangement helpers ----------------------------------------------------------

    def melody(self, bus, start_bar, text, inst, transpose=0, vel=1.0, legato=0.92, jitter=0.0):
        """'E5:1 r:.5 G5:.5 ...' - durations in beats, played back to back."""
        beat = start_bar * self.beats
        for tok in text.split():
            name, _, d = tok.partition(":")
            d = float(d)
            if name != "r":
                v = vel * (1.0 + rng.uniform(-0.06, 0.06))
                self.put(bus, beat, inst(note(name) + transpose, d * self.spb * legato, v), jitter=jitter)
            beat += d

    def comp(self, bus, bars, pattern, inst, center=62, lo=52, hi=76, max_notes=4, strum=0.0, vel=1.0):
        """Chord hits: pattern = [(beat_in_bar, len_beats, vel), ...]."""
        for b in bars:
            for beat, ln, v in pattern:
                at = b * self.beats + beat
                c = self.chord_at(at)
                notes = c.voicing(center, lo, hi, max_notes)
                for k, m in enumerate(notes):
                    vv = vel * v * (1.0 + rng.uniform(-0.05, 0.05)) / math.sqrt(len(notes))
                    self.put(bus, at + k * strum, inst(m, ln * self.spb, vv), jitter=0.003)

    def pad(self, bus, bars, inst, center=60, lo=50, hi=74, max_notes=4, overlap=0.15, vel=1.0):
        for s, ln, c in self.segments(bars):
            notes = c.voicing(center, lo, hi, max_notes)
            for m in notes:
                self.put(bus, s, inst(m, ln * self.spb + overlap, vel / math.sqrt(len(notes))))

    def bass(self, bus, bars, pattern, inst, octave=2, vel=1.0):
        """pattern = [(beat_in_bar, len_beats, tone, vel)]; tone: 'R' (bass note), 'R8'
        (octave up), '3', '5', '7', 'A' (chromatic approach into the next chord)."""
        for b in bars:
            for beat, ln, tone, v in pattern:
                at = b * self.beats + beat
                c = self.chord_at(at)
                base = 12 * (octave + 1) + c.bass
                if tone == "R":
                    m = base
                elif tone == "R8":
                    m = base + 12
                elif tone == "3":
                    m = 12 * (octave + 1) + c.root + c.intervals[1]
                elif tone == "5":
                    m = 12 * (octave + 1) + c.root + 7
                elif tone == "7":
                    m = 12 * (octave + 1) + c.root + (c.intervals[3] if len(c.intervals) > 3 else 10)
                elif tone == "A":
                    nxt = self.chord_at(at + ln + 0.01)
                    m = 12 * (octave + 1) + nxt.bass - 1
                else:
                    raise ValueError(tone)
                while m - (12 * (octave + 1)) > 9:
                    m -= 12
                self.put(bus, at, inst(m, ln * self.spb, vel * v), jitter=0.002)

    def arp(self, bus, bars, step, inst, order="up", center=67, lo=57, hi=84, notes=4,
            gate=0.8, vel=1.0, accent=None):
        for b in bars:
            steps = int(round(self.beats / step))
            for i in range(steps):
                at = b * self.beats + i * step
                c = self.chord_at(at)
                vs = c.voicing(center, lo, hi, notes)
                vs = vs + [vs[0] + 12]
                k = len(vs)
                if order == "up":
                    m = vs[i % k]
                elif order == "down":
                    m = vs[::-1][i % k]
                elif order == "updown":
                    seq = vs + vs[-2:0:-1]
                    m = seq[i % len(seq)]
                else:  # "skip": 1-3-2-4 style
                    seq = [vs[0], vs[2 % k], vs[1 % k], vs[3 % k]]
                    m = seq[i % 4]
                a = 1.0 if accent is None else accent[i % len(accent)]
                self.put(bus, at, inst(m, step * self.spb * gate, vel * a), jitter=0.002)

    def drums(self, bus, bars, pattern, sample_fn, vel=1.0, jitter=0.002, vary=0.08):
        """pattern = [(beat_in_bar, vel), ...]; sample_fn() makes a fresh hit each time
        (so noise hits aren't identical) unless it's a precomputed array."""
        for b in bars:
            for beat, v in pattern:
                s = sample_fn() if callable(sample_fn) else sample_fn
                self.put(bus, b * self.beats + beat, s, vel * v * (1.0 + rng.uniform(-vary, vary)),
                         jitter=jitter)


# ----------------------------------------------------------------------------------
# Mastering
# ----------------------------------------------------------------------------------

TARGET_RMS_DB = -19.0  # weighted RMS, same for every track
CEILING = 0.89         # ~ -1 dBFS


def weighted_rms_db(x):
    # Rough K-weighting: cut lows (they read quieter), gentle presence lift.
    f = np.fft.rfftfreq(len(x), 1.0 / SR)
    h = _mag_hp(f, 120.0, 1) * (1.0 + 0.6 * _mag_hp(f, 2000.0, 1))
    w = np.fft.irfft(np.fft.rfft(x) * h, n=len(x))
    return 20 * math.log10(max(1e-9, math.sqrt(np.mean(w ** 2))))


def limiter(x, ceiling=CEILING, block=256):
    """Look-ahead block limiter (circular), gain smoothly interpolated between blocks."""
    n = len(x)
    need = np.minimum(1.0, ceiling / np.maximum(np.abs(x), 1e-9))
    nb = int(math.ceil(n / block))
    padn = nb * block
    g = np.concatenate([need, need[: padn - n]]) if padn > n else need
    gb = g.reshape(nb, block).min(axis=1)
    gb = np.minimum(gb, np.minimum(np.roll(gb, 1), np.roll(gb, -1)))
    centers = np.arange(nb) * block + block / 2.0
    gs = np.interp(np.arange(n), centers, gb, period=padn)
    y = x * gs
    reduced = float(np.mean(gs < 0.89))
    return np.clip(y, -ceiling, ceiling), reduced


def master(x, lp=9500.0, gain_db=0.0):
    x = filt(x, hp=32.0, lp=lp)
    x -= x.mean()
    cur = weighted_rms_db(x)
    x *= 10 ** ((TARGET_RMS_DB + gain_db - cur) / 20.0)
    peak_pre = 20 * math.log10(np.abs(x).max())
    x, reduced = limiter(x)
    return x, peak_pre, reduced


def mix(song, spec, reverb_cfg=(1.8, 4500.0), wow_cfg=None, lp=9500.0, sidechain=None):
    """spec: bus -> dict(gain, lp, hp, echo=(beats, fb, mix, lp), verb=send, duck=depth).
    sidechain: (beats list per bar, release_s) - ducks buses with `duck`."""
    out = np.zeros(song.n)
    verb_send = np.zeros(song.n)
    duck_env = None
    if sidechain:
        beats, rel = sidechain
        imp = np.zeros(song.n)
        for b in range(song.bars):
            for bt in beats:
                imp[int(round(song.sec(b * song.beats + bt) * SR)) % song.n] = 1.0
        t = np.arange(int(rel * 5 * SR)) / SR
        duck_env = np.minimum(1.0, circ_conv(imp, np.exp(-t / rel)))
    for name, cfg in spec.items():
        if name not in song.bus:
            continue
        x = song.bus[name] * cfg.get("gain", 1.0)
        if cfg.get("lp") or cfg.get("hp"):
            x = filt(x, lp=cfg.get("lp"), hp=cfg.get("hp"))
        if "echo" in cfg:
            beats, fb, wet, elp = cfg["echo"]
            x = x + wet * echo(x, beats * song.spb, fb, elp)
        if "duck" in cfg and duck_env is not None:
            x = x * (1.0 - cfg["duck"] * duck_env)
        out += x
        verb_send += x * cfg.get("verb", 0.0)
        if STATS:
            print("    %-8s %6.1f dB" % (name, 20 * math.log10(max(1e-9, math.sqrt(np.mean(x ** 2))))))
    if verb_send.any():
        out += reverb(verb_send, reverb_cfg[0], reverb_cfg[1])
    if wow_cfg:
        out = wow(out, *wow_cfg)
    return out, lp


# ----------------------------------------------------------------------------------
# Instruments (closures used by the tracks)
# ----------------------------------------------------------------------------------

def layer(*parts):
    """Sum signals of different lengths (release tails differ)."""
    n = max(len(p) for p in parts)
    out = np.zeros(n)
    for p in parts:
        out[: len(p)] += p
    return out


def epiano(m, g, v):
    return layer(fm(m, g, v, ratio=1.0, index=1.6, idecay=0.35, a=0.003, d=1.6, s=0.25, r=0.35) * 0.9,
                 fm(m + 24, g, v * 0.08, ratio=1.0, index=0.3, idecay=0.1, a=0.001, d=0.12, s=0.0, r=0.1))


def bell(m, g, v):
    return fm(m, g, v, ratio=3.5, index=1.3, idecay=0.5, a=0.002, d=1.8, s=0.0, r=1.2)


def glass(m, g, v):
    return layer(fm(m, g, v, ratio=7.0, index=0.6, idecay=0.08, a=0.001, d=1.4, s=0.0, r=1.0) * 0.8,
                 voice(m + 12, g, v * 0.18, "sine", a=0.002, d=0.6, s=0.0, r=0.6))


def mallet(m, g, v):
    return fm(m, g, v, ratio=4.0, index=1.8, idecay=0.03, a=0.001, d=0.35, s=0.0, r=0.2)


def piano(m, g, v):
    return layer(voice(m, g, v, "saw", a=0.002, d=0.9, s=0.12, r=0.3, bright=0.08, dark="tri") * 0.6,
                 fm(m, g, v * 0.5, ratio=2.0, index=0.8, idecay=0.12, a=0.002, d=1.2, s=0.0, r=0.3))


def pluck_sq(m, g, v):
    return voice(m, g, v, "pulse0.25", a=0.001, d=0.12, s=0.0, r=0.06, bright=0.04, dark="tri")


def chip_arp(m, g, v):
    return voice(m, g, v, "pulse0.125", a=0.001, d=0.09, s=0.1, r=0.04, bright=0.05, dark="square")


def lead_soft(m, g, v):
    return voice(m, g, v, "soft", a=0.04, d=0.4, s=0.75, r=0.25, vib=(5.2, 0.18, 0.25))


def lead_square(m, g, v):
    return voice(m, g, v, "pulse0.25", a=0.01, d=0.3, s=0.6, r=0.15, vib=(5.5, 0.15, 0.2),
                 bright=0.25, dark="soft")


def melodica(m, g, v):
    return voice(m, g, v, "saw", a=0.03, d=0.3, s=0.7, r=0.2, vib=(4.8, 0.12, 0.3),
                 bright=0.5, dark="organ")


def pad_saw(m, g, v):
    return voice(m, g, v, "saw", a=0.9, d=1.5, s=0.8, r=1.6, detune=9.0, unison=3,
                 bright=1.2, dark="tri")


def pad_glass(m, g, v):
    return voice(m, g, v, "tri", a=1.4, d=2.0, s=0.85, r=2.2, detune=7.0, unison=3)


def pad_organ(m, g, v):
    return voice(m, g, v, "organ", a=0.5, d=1.0, s=0.8, r=0.9, detune=5.0, unison=2)


def bass_round(m, g, v):
    return layer(voice(m, g, v, "tri", a=0.004, d=0.4, s=0.6, r=0.08),
                 voice(m, g, v * 0.35, "saw", a=0.004, d=0.15, s=0.2, r=0.06, bright=0.05, dark="sine"))


def bass_sub(m, g, v):
    return layer(voice(m, g, v, "sine", a=0.006, d=0.6, s=0.8, r=0.12),
                 voice(m + 12, g, v * 0.12, "tri", a=0.006, d=0.2, s=0.3, r=0.08))


def bass_chip(m, g, v):
    return voice(m, g, v, "pulse0.5", a=0.002, d=0.12, s=0.35, r=0.04, bright=0.06, dark="tri")


def bass_saw(m, g, v):
    return voice(m, g, v, "saw", a=0.002, d=0.16, s=0.3, r=0.05, bright=0.05, dark="tri")


def skank(m, g, v):
    return voice(m, g, v, "pulse0.3", a=0.001, d=0.08, s=0.0, r=0.05, bright=0.03, dark="organ")


def stab(m, g, v):
    return voice(m, g, v, "square", a=0.001, d=0.1, s=0.0, r=0.05, bright=0.05, dark="tri")


def pulse_low(m, g, v):
    return voice(m, g, v, "pulse0.5", a=0.004, d=0.15, s=0.4, r=0.05, bright=0.04, dark="sine")


# ----------------------------------------------------------------------------------
# Tracks
# ----------------------------------------------------------------------------------

def rain_bed(n, amount=1.0, seed=3):
    r = np.random.default_rng(seed)
    x = filt(r.standard_normal(n), hp=900, lp=6500, order=1)
    i = np.arange(n)
    cyc = max(1, round(n / SR / 7.0))
    x *= 1.0 + 0.25 * np.sin(2 * math.pi * cyc * i / n)
    # Droplets: sparse short ticks.
    drops = np.zeros(n)
    for _ in range(int(n / SR * 9)):
        p = r.integers(0, n)
        drops[p] = r.uniform(0.3, 1.0) * (1 if r.random() < 0.5 else -1)
    tick = filt(r.standard_normal(200), hp=3000) * np.exp(-np.arange(200) / 25.0)
    drops = circ_conv(drops, tick)
    return (x * 0.5 + drops * 0.5) * amount


def track_menu():
    """Title theme "Sample 47": lo-fi, warm, a little wistful. A minor, swung."""
    A = ["Am9", "Fmaj7", "Cmaj7", "G6/B"] * 2
    B = ["Dm9", "Em7", "Fmaj7", "G7sus4 G7", "Am9", "Fmaj7", "Dm7", "Esus4 E7"]
    s = Song("menu", 86, A + B + A, swing=0.07, seed=11)
    allb = s.bar_range(0, s.bars)
    s.comp("keys", allb, [(0, 1.4, 1.0), (1.5, 0.9, 0.65), (3.0, 0.9, 0.55)], epiano, center=63, lo=55, hi=74)
    s.bass("bass", allb, [(0, 1.4, "R", 1.0), (1.5, 0.45, "5", 0.6), (2.5, 1.0, "R", 0.8), (3.5, 0.45, "A", 0.55)],
           bass_round, octave=2)
    intro = s.bar_range(0, 4)
    groove = s.bar_range(4, s.bars)
    s.drums("drums", groove, [(0, 1.0), (1.75, 0.45), (2.5, 0.8)], lambda: kick(dec=0.2, click=0.1))
    s.drums("drums", groove, [(1, 0.8), (3, 0.85)], lambda: snare(tone=170, dec=0.11, lp=5000, snap=0.7))
    s.drums("hats", allb, [(i * 0.5, 0.7 if i % 2 == 0 else 0.45) for i in range(8)], lambda: hat(dec=0.03))
    s.drums("drums", intro, [(0, 0.6)], lambda: kick(dec=0.18, click=0.0))
    mA1 = "r:.5 E5:.5 G5:.5 A5:1 G5:.5 E5:1 | D5:.5 E5:.5 C5:2 r:1 | r:.5 G4:.5 C5:.5 D5:.5 E5:1 G5:1 | D5:1.5 B4:.5 A4:1 r:1"
    mA2 = "r:.5 E5:.5 G5:.5 A5:.5 B5:1 A5:.5 G5:.5 | A5:1 G5:.5 E5:.5 F5:1 E5:1 | D5:.5 E5:.5 G5:1 E5:1 D5:1 | D5:2 r:2"
    mB = ("F5:1 E5:.5 D5:.5 E5:1 A4:1 | G5:1 E5:.5 D5:.5 B4:2 | A5:1.5 G5:.5 F5:.5 E5:.5 C5:1 | D5:1 C5:1 B4:1 D5:1 | "
          "E5:.5 A5:.5 C6:1 B5:.5 A5:.5 G5:1 | A5:1 F5:1 E5:1 C5:1 | D5:.5 F5:.5 A5:1 G5:.5 F5:.5 E5:1 | A5:1.5 G#5:.5 B5:1 r:1")
    mA3 = "D5:.5 E5:.5 G5:1 E5:1 D5:1 | D5:1 B4:.5 A4:.5 G4:1 B4:1"
    mel = lambda txt: txt.replace("|", "")
    s.melody("lead", 4, mel(mA2), lead_square, vel=0.8)
    s.melody("lead", 8, mel(mB), lead_square, vel=0.85)
    s.melody("lead", 16, mel(mA1), lead_square, vel=0.8)
    s.melody("lead", 20, mel(mA2.rsplit("|", 2)[0]), lead_square, vel=0.8)
    s.melody("lead", 22, mel(mA3), lead_square, vel=0.8)
    s.melody("bell", 0, mel(mA1), bell, transpose=12, vel=0.35)
    # Vinyl crackle.
    n = s.n
    cr = np.zeros(n)
    idx = rng.integers(0, n, int(s.length * 14))
    cr[idx] = rng.uniform(-1, 1, len(idx))
    s.bus["crackle"] = filt(cr, hp=1500, lp=7000)
    out, lp = mix(s, {
        "keys": {"gain": 0.42, "verb": 0.3, "lp": 4200},
        "bass": {"gain": 0.6, "lp": 900},
        "drums": {"gain": 0.6, "verb": 0.08, "lp": 6000},
        "hats": {"gain": 0.3, "lp": 7500},
        "lead": {"gain": 0.6, "verb": 0.25, "lp": 3800, "echo": (0.75, 0.3, 0.25, 2200)},
        "bell": {"gain": 0.3, "verb": 0.4},
        "crackle": {"gain": 0.12},
    }, reverb_cfg=(2.0, 4000.0), wow_cfg=(1.4, 2.9), lp=8000)
    return s, out, lp


def track_lab():
    """Lab: curious, bubbly. D dorian chiptune with arps and bubble blips."""
    A = ["Dm7", "G7", "Dm7", "G7", "Bbmaj7", "Am7", "Gm7", "A7sus4 A7"]
    B = ["Bbmaj7", "C", "Am7", "Dm7", "Gm7", "C7", "Fmaj7", "A7"]
    s = Song("lab", 116, A + A + B + A, swing=0.0, seed=21)
    allb = s.bar_range(0, s.bars)
    s.arp("arp", allb, 0.25, chip_arp, order="updown", center=69, lo=62, hi=86, accent=[1.0, 0.55, 0.7, 0.55])
    s.bass("bass", allb, [(0, 0.4, "R", 1.0), (0.5, 0.35, "R8", 0.7), (1.0, 0.4, "5", 0.8), (1.5, 0.35, "R8", 0.6),
                          (2.0, 0.4, "R", 0.95), (2.5, 0.35, "R8", 0.65), (3.0, 0.4, "7", 0.75), (3.5, 0.35, "A", 0.7)],
           bass_chip, octave=2)
    groove = s.bar_range(4, s.bars)
    s.drums("drums", groove, [(0, 1.0), (1.5, 0.5), (2.0, 0.85)], lambda: kick(dec=0.15, hi=140, click=0.2))
    s.drums("drums", groove, [(1, 0.7), (3, 0.75)], lambda: snare(tone=220, dec=0.08, lp=8000, snap=0.8))
    s.drums("hats", allb, [(i * 0.25, [0.8, 0.35, 0.55, 0.35][i % 4]) for i in range(16)], lambda: hat(dec=0.02))
    # Bubbles: sparse, on 16ths, pitched to the chord.
    for b in allb:
        for i in range(16):
            if rng.random() < 0.16:
                at = b * 4 + i * 0.25
                c = s.chord_at(at)
                m = 72 + (c.pcs[rng.integers(0, len(c.pcs))] - 0) % 12 + (12 if rng.random() < 0.3 else 0)
                f = mtof(m)
                s.put("bubbles", at, blip(f * 0.55, f, dur=0.06, dec=0.025), rng.uniform(0.4, 0.9))
    mA = ("D5:.5 F5:.5 A5:.5 r:.5 G5:.5 F5:.5 E5:.5 F5:.5  D5:1 B4:.5 C5:.5 D5:1 r:1 "
          "D5:.5 F5:.5 A5:.5 C6:.5 B5:.5 A5:.5 G5:.5 A5:.5  F5:1.5 E5:.5 D5:1 r:1 "
          "D5:.5 F5:.5 A5:1 G5:.5 F5:.5 D5:1  E5:.5 G5:.5 C6:1 A5:2 "
          "Bb5:.5 A5:.5 G5:.5 F5:.5 D5:1 F5:1  E5:1 D5:1 C#5:1 E5:1")
    mB = ("F5:1 D5:.5 F5:.5 A5:2  G5:1 E5:.5 G5:.5 C6:2  A5:.5 G5:.5 E5:.5 C5:.5 E5:1 G5:1  F5:3 r:1 "
          "D5:.5 G5:.5 Bb5:1 A5:.5 G5:.5 F5:1  E5:1 G5:.5 Bb5:.5 C6:2  A5:1 G5:.5 F5:.5 E5:1 C5:1  C#5:1 E5:1 G5:1 A5:1")
    s.melody("lead", 8, mA, mallet, vel=0.9, legato=1.0)
    s.melody("lead", 16, mB, mallet, vel=0.9, legato=1.0)
    s.melody("lead", 24, mA, mallet, vel=0.9, legato=1.0)
    s.melody("lead2", 24, mA, lead_square, transpose=-12, vel=0.5, legato=0.8)
    s.melody("lead2", 16, mB, lead_soft, transpose=0, vel=0.35)
    out, lp = mix(s, {
        "arp": {"gain": 0.16, "lp": 5000, "echo": (0.75, 0.25, 0.25, 3000), "verb": 0.1},
        "bass": {"gain": 0.5, "lp": 1800},
        "drums": {"gain": 0.55, "verb": 0.05},
        "hats": {"gain": 0.15},
        "bubbles": {"gain": 0.22, "verb": 0.3, "echo": (0.5, 0.3, 0.3, 4000)},
        "lead": {"gain": 0.45, "verb": 0.2, "echo": (0.75, 0.2, 0.2, 3000)},
        "lead2": {"gain": 0.22, "verb": 0.2, "lp": 3500},
    }, reverb_cfg=(1.4, 5000.0), lp=9500)
    return s, out, lp


def track_cryo():
    """Cryo Wing: glassy, slow, still. E major / lydian colours, bells over a frozen pad."""
    A = ["Emaj9", "Emaj9", "C#m9", "C#m9", "Amaj9", "Amaj9", "F#m9", "Bsus4 B"]
    B = ["Cmaj7", "Gmaj7", "Amaj7", "Emaj7", "C#m7", "G#m7", "Amaj7", "Bsus4 B"]
    C = ["Amaj9", "G#m7", "F#m9", "B7sus4"]
    s = Song("cryo", 70, A + B + C, seed=31)
    allb = s.bar_range(0, s.bars)
    s.pad("pad", allb, pad_glass, center=60, lo=50, hi=72, max_notes=4, overlap=0.6)
    s.pad("padhi", allb, pad_saw, center=72, lo=64, hi=82, max_notes=3, overlap=0.5, vel=0.6)
    for b in allb:
        for i in range(8):
            if i in (0, 3, 5) or rng.random() < 0.25:
                at = b * 4 + i * 0.5
                c = s.chord_at(at)
                vs = c.voicing(79, 72, 91, 5)
                m = vs[rng.integers(0, len(vs))]
                s.put("bells", at, glass(m, 1.2, rng.uniform(0.35, 0.8)))
    s.bass("bass", allb, [(0, 3.9, "R", 1.0)], bass_sub, octave=1)
    s.drums("tick", allb, [(i, 0.5 if i else 0.8) for i in range(4)], lambda: rim(f=2600.0), jitter=0.0)
    s.drums("thump", s.bar_range(4, s.bars), [(0, 0.8), (2.5, 0.35)], lambda: kick(dec=0.3, hi=80, lo=40, click=0.0))
    m = ("B5:2 G#5:1 F#5:1  G#5:3 r:1  E5:1 G#5:1 B5:1 D#6:1  C#6:3 r:1 "
         "B5:1.5 A5:.5 G#5:2  E5:3 r:1  F#5:1 A5:1 C#6:1 G#5:1  E5:2 D#5:2 "
         "E5:2 G5:1 B5:1  D6:2 B5:2  C#6:2 A5:1 G#5:1  B5:3 r:1 "
         "G#5:1.5 E5:.5 C#5:2  D#5:1 F#5:1 B5:2  A5:1 G#5:1 E5:2  F#5:2 E5:1 D#5:1 "
         "r:2 B5:2  D#6:4  C#6:1 A5:1 G#5:2  E5:2 F#5:2")
    s.melody("lead", 0, m, lambda mm, g, v: layer(voice(mm, g, v, "sine", a=0.08, d=0.8, s=0.7, r=0.8,
                                                        vib=(4.5, 0.12, 0.4)), bell(mm + 12, g, v * 0.15)), vel=0.8)
    out, lp = mix(s, {
        "pad": {"gain": 0.3, "lp": 2200, "verb": 0.45},
        "padhi": {"gain": 0.13, "lp": 3000, "verb": 0.6},
        "bells": {"gain": 0.22, "verb": 0.7, "echo": (1.5, 0.35, 0.35, 3500)},
        "bass": {"gain": 0.3, "lp": 300},
        "tick": {"gain": 0.1, "verb": 0.3},
        "thump": {"gain": 0.35, "lp": 400},
        "lead": {"gain": 0.3, "verb": 0.55, "echo": (1.0, 0.3, 0.25, 3000)},
    }, reverb_cfg=(4.5, 5000.0), lp=8500)
    return s, out, lp


def track_sewer():
    """Sewers / filtration: dubby, drippy. G minor one-drop with tape echo."""
    A = ["Gm", "Gm", "Cm7", "Cm7", "Gm", "Gm", "Ebmaj7", "D7"]
    B = ["Ebmaj7", "Bb", "Cm7", "Gm", "Ebmaj7", "Bb", "Am7b5", "D7"]
    s = Song("sewer", 80, A + B + A, swing=0.1, seed=41)
    allb = s.bar_range(0, s.bars)
    s.comp("skank", allb, [(1, 0.25, 1.0), (3, 0.25, 0.9)], skank, center=67, lo=60, hi=76, max_notes=3)
    s.comp("organ", allb, [(1.5, 0.2, 0.5), (3.5, 0.2, 0.45)], lambda m, g, v: voice(m, g, v, "organ", a=0.003, d=0.1, s=0.3, r=0.05),
           center=60, lo=53, hi=68, max_notes=3)
    s.bass("bass", allb, [(0, 0.9, "R", 1.0), (1.0, 0.45, "R", 0.6), (1.5, 0.9, "5", 0.85), (2.75, 0.45, "3", 0.7), (3.25, 0.7, "R8", 0.55)],
           bass_sub, octave=1)
    # One drop: kick + rim together on beat 3.
    s.drums("drums", allb, [(2, 1.0)], lambda: kick(dec=0.25, hi=100, lo=44, click=0.1))
    s.drums("rim", allb, [(2, 0.9)], lambda: rim(f=700))
    s.drums("hats", allb, [(i * 0.5, 0.7 if i % 2 else 0.4) for i in range(8)], lambda: hat(dec=0.04, hp=6000))
    for b in allb:
        if b % 4 == 3:
            s.put("rim", b * 4 + 3.5, rim(f=760), 0.55)
    # Drips.
    for b in allb:
        for i in range(8):
            if rng.random() < 0.13:
                at = b * 4 + i * 0.5 + (0.25 if rng.random() < 0.3 else 0.0)
                c = s.chord_at(at)
                m = 79 + c.pcs[rng.integers(0, len(c.pcs))] % 12
                f = mtof(m)
                s.put("drips", at, blip(f * 0.6, f * 1.05, dur=0.04, dec=0.03), rng.uniform(0.5, 1.0))
    mB = ("G5:1.5 F5:.5 D5:2  F5:1 D5:.5 Bb4:.5 D5:2  Eb5:1.5 D5:.5 C5:1 G4:1  Bb4:3 r:1 "
          "G5:1 Bb5:1 G5:.5 F5:.5 D5:1  F5:1.5 D5:.5 Bb4:2  C5:1 Eb5:1 A4:1 C5:1  D5:2 F#5:1 A5:1")
    mA = ("r:1 D5:.5 F5:.5 G5:2  r:2 F5:.5 G5:.5 Bb5:1  G5:1.5 Eb5:.5 C5:2  r:4 "
          "r:1 Bb4:.5 C5:.5 D5:2  r:2 G4:1 Bb4:1  Bb4:1 D5:1 G5:2  F#5:2 D5:1 A4:1")
    s.melody("lead", 8, mB, melodica, vel=0.8)
    s.melody("lead", 16, mA, melodica, vel=0.8)
    out, lp = mix(s, {
        "skank": {"gain": 0.6, "lp": 3500, "hp": 250, "echo": (0.75, 0.55, 0.5, 1800), "verb": 0.15},
        "organ": {"gain": 0.25, "lp": 2500},
        "bass": {"gain": 0.5, "lp": 380},
        "drums": {"gain": 0.55, "lp": 2000},
        "rim": {"gain": 0.4, "echo": (0.75, 0.45, 0.45, 2500), "verb": 0.2},
        "hats": {"gain": 0.15, "lp": 8000},
        "drips": {"gain": 0.3, "echo": (1.5, 0.5, 0.5, 3000), "verb": 0.5},
        "lead": {"gain": 0.4, "lp": 3000, "echo": (0.75, 0.4, 0.4, 2000), "verb": 0.25},
    }, reverb_cfg=(2.6, 3500.0), wow_cfg=(1.0, 3.3), lp=7500)
    return s, out, lp


def track_boiler():
    """Boiler room: driving, percussive. C minor, pumping bass, metal clanks, steam."""
    A = ["Cm", "Cm", "Ab", "Bb", "Cm", "Cm", "Ab", "G"]
    B = ["Fm", "Ab", "Eb", "Bb", "Fm", "Ab", "Bb", "G7"]
    s = Song("boiler", 134, A + A + B + A, seed=51)
    allb = s.bar_range(0, s.bars)
    s.bass("bass", allb, [(i * 0.5, 0.42, "R8" if i in (3, 7) else "R", 1.0 if i % 2 == 0 else 0.75) for i in range(8)],
           bass_saw, octave=1)
    s.comp("stab", s.bar_range(8, s.bars), [(0.5, 0.2, 0.8), (1.5, 0.2, 0.6), (2.75, 0.2, 0.7), (3.5, 0.2, 0.6)], stab,
           center=64, lo=55, hi=72, max_notes=3)
    s.drums("kick", allb, [(0, 1.0), (1, 0.9), (2, 0.95), (3, 0.9)], lambda: kick(dec=0.16, hi=150, lo=48, click=0.3))
    s.drums("snare", s.bar_range(4, s.bars), [(1, 0.9), (3, 1.0)], lambda: snare(tone=200, dec=0.12, lp=7000))
    s.drums("hats", allb, [(i * 0.5 + 0.5 * 0, 0.4) for i in range(8)], lambda: hat(dec=0.025))
    s.drums("hats", allb, [(i * 0.5 + 0.25, 0.25) for i in range(8)], lambda: hat(dec=0.015))
    s.drums("clank", allb, [(0.75, 0.6), (2.25, 0.45), (3.75, 0.5)], lambda: clank(f=rng.choice([360.0, 420.0, 505.0]), dec=0.1))
    # Tom fills on the last bar of every section.
    for b in (7, 15, 23, 31):
        for k, (bt, f) in enumerate([(2.0, 190), (2.5, 160), (3.0, 135), (3.25, 120), (3.5, 105), (3.75, 95)]):
            s.put("toms", b * 4 + bt, tom(f, dec=0.15), 0.8)
    # Steam hiss swells every 4 bars.
    for b in range(3, s.bars, 4):
        n = int(2 * s.spb * SR)
        t = np.arange(n) / n
        hiss = filt(rng.standard_normal(n), hp=2500, lp=8000) * (t ** 2) * (1 - t) ** 0.3
        s.put("steam", b * 4 + 2, hiss, 0.6)
    mA = ("C5:.5 Eb5:.5 G5:1 F5:.5 Eb5:.5 D5:.5 Eb5:.5  C5:2 r:1 G4:.5 Bb4:.5 "
          "C5:.5 Eb5:.5 Ab5:1 G5:.5 F5:.5 Eb5:1  D5:1.5 Bb4:.5 F5:2 "
          "G5:.5 G5:.5 Bb5:1 Ab5:.5 G5:.5 F5:.5 G5:.5  Eb5:2 r:1 C5:.5 D5:.5 "
          "Eb5:1 C5:.5 Eb5:.5 Ab5:1 G5:1  B4:1 D5:1 F5:1 G5:1")
    mB = ("F5:1 Ab5:1 C6:1.5 Bb5:.5  Ab5:1 Eb5:1 C5:2  Eb5:.5 F5:.5 G5:1 Bb5:1 G5:1  F5:2 D5:2 "
          "C5:.5 F5:.5 Ab5:1 G5:.5 F5:.5 Eb5:1  Eb5:1 C5:1 Ab4:1 C5:1  D5:1 F5:1 Bb5:1 Ab5:1  G5:1 F5:1 D5:1 B4:1")
    s.melody("lead", 8, mA, lead_square, vel=0.85, legato=0.85)
    s.melody("lead", 16, mB, lead_square, vel=0.85, legato=0.85)
    s.melody("lead", 24, mA, lead_square, vel=0.85, legato=0.85)
    s.melody("lead2", 24, mA, chip_arp, transpose=12, vel=0.35, legato=0.6)
    out, lp = mix(s, {
        "bass": {"gain": 0.5, "lp": 1400, "duck": 0.55},
        "stab": {"gain": 0.25, "lp": 3500, "duck": 0.4, "echo": (0.75, 0.2, 0.2, 2500)},
        "kick": {"gain": 0.45, "lp": 5000},
        "snare": {"gain": 0.45, "verb": 0.12},
        "hats": {"gain": 0.18},
        "clank": {"gain": 0.22, "verb": 0.3, "lp": 6000},
        "toms": {"gain": 0.35, "verb": 0.15},
        "steam": {"gain": 0.2},
        "lead": {"gain": 0.45, "lp": 4500, "verb": 0.15, "echo": (0.75, 0.25, 0.2, 2500), "duck": 0.2},
        "lead2": {"gain": 0.2, "lp": 5000, "verb": 0.2},
    }, reverb_cfg=(1.3, 4500.0), lp=9000, sidechain=([0, 1, 2, 3], 0.09))
    return s, out, lp


def track_rooftop():
    """Rooftop: open, hopeful, rain. F major with piano, pad and a singing lead."""
    A = ["F", "C/E", "Dm7", "Bbmaj7", "F/A", "Gm7", "Bbmaj7", "Csus4 C"]
    B = ["Dm7", "Am7", "Bbmaj7", "F/A", "Gm7", "Dm7", "Bb", "C"]
    s = Song("rooftop", 94, A + B + A, swing=0.04, seed=61)
    allb = s.bar_range(0, s.bars)
    s.arp("piano", allb, 0.5, piano, order="skip", center=64, lo=55, hi=79, notes=4, gate=1.6,
          accent=[1.0, 0.6, 0.75, 0.6, 0.85, 0.6, 0.75, 0.6])
    s.pad("pad", allb, pad_saw, center=60, lo=52, hi=70, max_notes=4, overlap=0.4, vel=0.7)
    s.bass("bass", allb, [(0, 1.9, "R", 1.0), (2.0, 1.0, "R", 0.7), (3.0, 0.9, "5", 0.6)], bass_round, octave=2)
    groove = s.bar_range(8, s.bars)
    s.drums("drums", groove, [(0, 0.9), (2.5, 0.5)], lambda: kick(dec=0.2, click=0.05))
    s.drums("brush", groove, [(1, 0.8), (3, 0.85)], lambda: brush(dec=0.14))
    s.drums("shaker", allb, [(i * 0.5, 0.7 if i % 2 else 0.4) for i in range(8)], lambda: shaker())
    mA = ("C5:1 F5:1 G5:1 A5:1  G5:2 E5:1 C5:1  D5:1 F5:1 A5:1.5 G5:.5  F5:2 D5:1 C5:1 "
          "A4:1 C5:1 F5:1 A5:1  Bb5:1.5 A5:.5 G5:1 F5:1  D5:1 F5:1 A5:2  G5:2 F5:1 E5:1")
    mB = ("A5:1.5 G5:.5 F5:1 E5:1  C5:1 E5:1 G5:2  F5:1.5 E5:.5 D5:1 F5:1  C5:3 r:1 "
          "Bb4:1 D5:1 G5:1.5 F5:.5  F5:1 E5:1 D5:1 A4:1  Bb4:1 D5:1 F5:1 Bb5:1  G5:2 C6:2")
    s.melody("bell", 0, mA, bell, transpose=12, vel=0.4)
    s.melody("lead", 8, mB, lead_soft, vel=0.85)
    s.melody("lead", 16, mA.rsplit("G5:2 F5:1 E5:1", 1)[0] + "G5:1 A5:1 G5:1 E5:1", lead_soft, vel=0.85)
    s.melody("lead2", 16, mA.rsplit("G5:2 F5:1 E5:1", 1)[0] + "G5:1 A5:1 G5:1 E5:1", lead_soft, transpose=-12, vel=0.35)
    s.bus["rain"] = rain_bed(s.n, 1.0, seed=62)
    out, lp = mix(s, {
        "piano": {"gain": 0.28, "lp": 4500, "verb": 0.3},
        "pad": {"gain": 0.18, "lp": 1800, "verb": 0.4},
        "bass": {"gain": 0.6, "lp": 800},
        "drums": {"gain": 0.45, "lp": 3000},
        "brush": {"gain": 0.3, "verb": 0.15},
        "shaker": {"gain": 0.09},
        "bell": {"gain": 0.3, "verb": 0.5, "echo": (0.75, 0.3, 0.25, 3500)},
        "lead": {"gain": 0.34, "verb": 0.4, "echo": (0.75, 0.25, 0.2, 2500)},
        "lead2": {"gain": 0.18, "verb": 0.3},
        "rain": {"gain": 0.05},
    }, reverb_cfg=(2.8, 5000.0), wow_cfg=(0.6, 3.1), lp=9000)
    return s, out, lp


def track_intro():
    """Intro cutscene: tense but curious. B minor ostinato, ticking, a music-box motif."""
    chords = ["Bm", "Bm", "G", "G", "Em", "Em", "F#", "F#",
              "Bm", "Bm", "Gmaj7", "Em7", "C", "C", "F#sus4", "F#",
              "Bm", "G", "Em", "F#7"]
    s = Song("intro", 84, chords, seed=71)
    allb = s.bar_range(0, s.bars)
    s.bass("pulse", allb, [(i * 0.5, 0.4, "R", 1.0 if i % 2 == 0 else 0.7) for i in range(8)], pulse_low, octave=2)
    s.bass("sub", allb, [(0, 3.9, "R", 1.0)], bass_sub, octave=1)
    s.pad("pad", allb, pad_organ, center=57, lo=48, hi=66, max_notes=3, overlap=0.3, vel=0.7)
    s.drums("tick", allb, [(i * 0.25, 0.9 if i % 4 == 0 else 0.45) for i in range(16)], lambda: hat(dec=0.012, hp=8000), jitter=0.0)
    s.drums("heart", s.bar_range(8, s.bars), [(0, 1.0), (0.3, 0.6)], lambda: kick(dec=0.15, hi=70, lo=38, click=0.0), jitter=0.0)
    m = ("F#5:1 B5:1 A5:1 F#5:1  D5:3 r:1  G5:1 B5:1 D6:1 B5:1  A5:3 r:1 "
         "G5:1 E5:1 B5:1 G5:1  F#5:3 r:1  A#5:1 C#6:1 F#5:2  C#5:3 r:1 "
         "r:4  r:2 D5:1 E5:1  F#5:2 B5:2  G5:1 F#5:1 E5:2 "
         "E5:1 G5:1 C6:2  B5:2 G5:2  B5:2 C#6:2  A#5:3 r:1 "
         "F#5:1 B5:1 A5:1 F#5:1  G5:2 D5:2  E5:1 G5:1 B5:2  A#5:1 C#6:1 E6:1 r:1")
    s.melody("box", 0, m, mallet, vel=0.7, legato=1.0)
    s.melody("box", 0, m, glass, transpose=12, vel=0.2, legato=1.0)
    s.melody("lead", 8, "r:4 r:2 D5:1 E5:1 F#5:2 B5:2 G5:1 F#5:1 E5:2", lead_soft, transpose=-12, vel=0.5)
    out, lp = mix(s, {
        "pulse": {"gain": 0.22, "lp": 700},
        "sub": {"gain": 0.3, "lp": 250},
        "pad": {"gain": 0.2, "lp": 1500, "verb": 0.4},
        "tick": {"gain": 0.05, "verb": 0.2},
        "heart": {"gain": 0.5, "lp": 300},
        "box": {"gain": 0.42, "verb": 0.45, "echo": (0.75, 0.3, 0.25, 3000)},
        "lead": {"gain": 0.22, "verb": 0.4, "lp": 2500},
    }, reverb_cfg=(3.0, 4000.0), lp=8000)
    return s, out, lp


def track_ending():
    """Ending / end screen: hopeful, warm, a bit triumphant. D major."""
    A = ["D", "A/C#", "Bm7", "Gmaj7", "D/F#", "Em7", "Gmaj7", "Asus4 A"]
    B = ["Gmaj7", "A", "F#m7", "Bm7", "Em7", "F#m7", "Gmaj7", "Gm6 A7"]
    s = Song("ending", 88, A + B + A, swing=0.03, seed=81)
    allb = s.bar_range(0, s.bars)
    s.arp("piano", allb, 0.5, piano, order="updown", center=64, lo=54, hi=78, notes=4, gate=1.5,
          accent=[1.0, 0.6, 0.7, 0.6])
    s.pad("pad", allb, pad_saw, center=62, lo=54, hi=72, max_notes=4, overlap=0.4, vel=0.75)
    s.bass("bass", allb, [(0, 1.5, "R", 1.0), (1.5, 0.5, "5", 0.6), (2.0, 1.5, "R", 0.8), (3.5, 0.5, "A", 0.55)],
           bass_round, octave=2)
    groove = s.bar_range(8, s.bars)
    s.drums("drums", groove, [(0, 0.9), (1.5, 0.4), (2.5, 0.6)], lambda: kick(dec=0.2, click=0.05))
    s.drums("snare", groove, [(1, 0.7), (3, 0.8)], lambda: snare(tone=180, dec=0.12, lp=6000, snap=0.6))
    s.drums("hats", allb, [(i * 0.5, 0.6 if i % 2 == 0 else 0.4) for i in range(8)], lambda: shaker(dec=0.04))
    mA = ("F#5:1 A5:1 D6:1.5 C#6:.5  C#6:1 B5:.5 A5:.5 E5:2  D5:1 F#5:1 B5:1.5 A5:.5  F#5:2 D5:1 B4:1 "
          "A4:1 D5:1 F#5:1 A5:1  G5:1.5 F#5:.5 E5:1 B4:1  D5:1 G5:1 B5:2  D5:2 C#5:1 E5:1")
    mB = ("B5:1.5 A5:.5 G5:1 F#5:1  E5:1 A5:1 C#6:2  C#6:1.5 B5:.5 A5:1 E5:1  F#5:3 r:1 "
          "G5:1 B5:1 E6:1.5 D6:.5  C#6:1 A5:1 F#5:2  D6:1 B5:1 G5:1 F#5:1  Bb5:1.5 G5:.5 A5:1 C#6:1")
    s.melody("bell", 0, mA, bell, transpose=0, vel=0.5)
    s.melody("lead", 8, mB, lead_soft, vel=0.85)
    s.melody("lead", 16, mA, lead_soft, vel=0.85)
    s.melody("bell", 16, mA, bell, transpose=12, vel=0.2)
    out, lp = mix(s, {
        "piano": {"gain": 0.28, "lp": 4500, "verb": 0.3},
        "pad": {"gain": 0.2, "lp": 2000, "verb": 0.4},
        "bass": {"gain": 0.6, "lp": 800},
        "drums": {"gain": 0.45, "lp": 3500},
        "snare": {"gain": 0.45, "verb": 0.2, "lp": 6000},
        "hats": {"gain": 0.1},
        "bell": {"gain": 0.32, "verb": 0.45, "echo": (0.75, 0.25, 0.2, 3500)},
        "lead": {"gain": 0.34, "verb": 0.35, "echo": (0.75, 0.25, 0.2, 2500)},
    }, reverb_cfg=(2.4, 5000.0), wow_cfg=(0.7, 3.0), lp=9000)
    return s, out, lp


TRACKS = {
    "menu": track_menu, "lab": track_lab, "cryo": track_cryo, "sewer": track_sewer,
    "boiler": track_boiler, "rooftop": track_rooftop, "intro": track_intro, "ending": track_ending,
}
# Per-track loudness trim (dB) on top of the shared target: still / ambient tracks sit
# a little lower so the busy ones don't feel louder.
TRIM = {"cryo": -1.0, "intro": -1.5, "boiler": -0.5}


# ----------------------------------------------------------------------------------
# Output
# ----------------------------------------------------------------------------------

def write_wav(path, x):
    pcm = np.round(np.clip(x, -1.0, 1.0) * 32767.0).astype("<i2")
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())


IMPORT_PARAMS = {
    "force/8_bit": "false", "force/mono": "false", "force/max_rate": "false",
    "force/max_rate_hz": "44100", "edit/trim": "false", "edit/normalize": "false",
    "edit/loop_mode": "2", "edit/loop_begin": "0", "edit/loop_end": None, "compress/mode": "2",
}


def write_import(wav_path, n):
    """Create or patch <wav>.import: QOA, forward loop over [0, n)."""
    imp = wav_path + ".import"
    params = dict(IMPORT_PARAMS)
    params["edit/loop_end"] = str(n)
    if os.path.exists(imp):
        with open(imp, "r", encoding="utf-8") as f:
            lines = f.read().split("\n")
        out, in_params, seen = [], False, set()
        for ln in lines:
            if ln.startswith("["):
                if in_params:
                    out.extend("%s=%s" % (k, v) for k, v in params.items() if k not in seen)
                in_params = ln.strip() == "[params]"
            elif in_params and "=" in ln:
                k = ln.split("=", 1)[0]
                if k in params:
                    ln = "%s=%s" % (k, params[k])
                    seen.add(k)
            out.append(ln)
        if in_params:
            while out and out[-1] == "":
                out.pop()
            out.extend("%s=%s" % (k, v) for k, v in params.items() if k not in seen)
            out.append("")
        text = "\n".join(out)
    else:
        rel = "res://" + os.path.relpath(wav_path, ROOT).replace("\\", "/")
        text = "[remap]\n\nimporter=\"wav\"\ntype=\"AudioStreamWAV\"\n\n[deps]\n\nsource_file=\"%s\"\n\n[params]\n\n" % rel
        text += "\n".join("%s=%s" % kv for kv in params.items()) + "\n"
    with open(imp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def main(names):
    os.makedirs(OUT_DIR, exist_ok=True)
    total = 0
    for name in names:
        song, out, lp = TRACKS[name]()
        x, peak_pre, reduced = master(out, lp=lp, gain_db=TRIM.get(name, 0.0))
        path = os.path.join(OUT_DIR, name + ".wav")
        write_wav(path, x)
        write_import(path, len(x))
        seam = abs(x[-1] - x[0])
        size = os.path.getsize(path)
        total += size
        print("%-8s %5.1f s  %3d bpm  %2d bars  peak(pre-limit) %+5.1f dBFS  limited %4.1f%%  "
              "rms %5.1f dB  seam jump %.3f  %6.0f KB wav (~%4.0f KB QOA)"
              % (name, song.length, song.bpm, song.bars, peak_pre, reduced * 100, weighted_rms_db(x),
                 seam, size / 1024, len(x) * 3.2 / 8 / 1024))
    print("total wav %.1f MB" % (total / 1048576))


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")] or list(TRACKS)
    bad = [a for a in args if a not in TRACKS]
    if bad:
        sys.exit("unknown track(s): %s (have %s)" % (", ".join(bad), ", ".join(TRACKS)))
    main(args)
