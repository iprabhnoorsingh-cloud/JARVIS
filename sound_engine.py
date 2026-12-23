#!/usr/bin/env python3
"""
JARVIS Studio v2 Musical Sound Engine (Pure Python stdlib — ₹0, zero external deps).

Modeled directly after the viral Roblox-LitRPG / @tiktokstory421 & @raydantoons audio formula:
  1. Continuous catchy musical background track (NEVER a monotonous sine drone!):
     - `roblox_litrpg`:  128 BPM adventurous synth-RPG beat (warm bass Am-F-C-G, plucked arpeggio,
                         soft punchy kick & crisp hi-hat tick, subtle mood dip during setbacks).
     - `pixar_comedy`:   112 BPM playful cinematic comedy groove (bouncy staccato plucks + warm pad).
     - `blocky_relatable`: 118 BPM bright upbeat marimba-style quirky beat.
  2. Crisp viral RPG & comedy SFX synced to stat cards, power-ups, curses & punchlines:
     - `power_up` / `level_up`: sparkling bright ascending chime
     - `legendary`: wide golden chord sparkle
     - `debuff`: descending penalty/stat-down buzzer
     - `power_surge`: punchy sub-drop + shimmering electric rise
     - `vine_boom`: warm low sub-bass thump
     - `whoosh`: clean filtered air sweep
     - `chime` / `sparkle`: glassy notification ping
"""

from __future__ import annotations

import math
import random
import struct
import wave
from pathlib import Path

SR = 44100


def _clamp(v: float) -> float:
    if v > 0.98:
        return 0.98
    if v < -0.98:
        return -0.98
    return v


def _write_stereo_wav(path: Path, left: list[float], right: list[float], sample_rate: int = SR) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = min(len(left), len(right))
    buf = bytearray(n * 4)
    for i in range(n):
        lv = int(_clamp(left[i]) * 32767.0)
        rv = int(_clamp(right[i]) * 32767.0)
        struct.pack_into("<hh", buf, i * 4, lv, rv)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(buf)
    return path


def _mix_note(
    left: list[float],
    right: list[float],
    start_s: float,
    dur_s: float,
    freq: float,
    amp: float,
    *,
    kind: str = "pluck",
    pan: float = 0.0,
) -> None:
    i0 = max(0, int(start_s * SR))
    n = int(dur_s * SR)
    total = len(left)
    if i0 >= total or n <= 0:
        return
    i_end = min(total, i0 + n)
    pan_l = math.cos((pan + 1.0) * math.pi * 0.25)
    pan_r = math.sin((pan + 1.0) * math.pi * 0.25)
    two_pi_f = 2.0 * math.pi * freq

    for i in range(i0, i_end):
        t = (i - i0) / SR
        if kind == "pluck":
            env = math.exp(-t * 9.5) * min(1.0, t / 0.004)
            s = (
                0.68 * math.sin(two_pi_f * t)
                + 0.22 * math.sin(2.0 * two_pi_f * t) * math.exp(-t * 14.0)
                + 0.10 * math.sin(3.0 * two_pi_f * t) * math.exp(-t * 20.0)
            ) * env * amp
        elif kind == "bell":
            env = math.exp(-t * 4.8) * min(1.0, t / 0.003)
            s = (
                0.58 * math.sin(two_pi_f * t)
                + 0.26 * math.sin(2.0 * two_pi_f * t)
                + 0.16 * math.sin(3.0 * two_pi_f * t) * math.exp(-t * 8.0)
            ) * env * amp
        elif kind == "bass":
            env = min(1.0, t / 0.008) * math.exp(-t * 3.8)
            s = math.tanh(1.6 * (0.8 * math.sin(two_pi_f * t) + 0.35 * math.sin(2.0 * two_pi_f * t))) * env * amp
        elif kind == "pad":
            attack = min(1.0, t / 0.18)
            release = min(1.0, max(0.0, (dur_s - t) / 0.22))
            s = (0.75 * math.sin(two_pi_f * t) + 0.25 * math.sin(1.004 * two_pi_f * t)) * attack * release * amp
        elif kind == "kick":
            inst_f = 42.0 + 115.0 * math.exp(-t * 26.0)
            env = math.exp(-t * 10.5)
            s = math.tanh(1.5 * math.sin(2.0 * math.pi * (42.0 * t + (115.0 / 26.0) * (1.0 - math.exp(-t * 26.0))))) * env * amp
            _ = inst_f
        elif kind == "marimba":
            env = math.exp(-t * 13.0) * min(1.0, t / 0.003)
            s = (0.82 * math.sin(two_pi_f * t) + 0.18 * math.sin(4.0 * two_pi_f * t) * math.exp(-t * 28.0)) * env * amp
        else:
            env = math.exp(-t * 6.0)
            s = math.sin(two_pi_f * t) * env * amp
        left[i] += s * pan_l
        right[i] += s * pan_r


def _mix_hat(
    left: list[float],
    right: list[float],
    start_s: float,
    dur_s: float,
    amp: float,
    rng: random.Random,
    *,
    pan: float = 0.2,
) -> None:
    i0 = max(0, int(start_s * SR))
    n = int(dur_s * SR)
    i_end = min(len(left), i0 + n)
    prev = 0.0
    pl = 0.7 - pan * 0.25
    pr = 0.7 + pan * 0.25
    for i in range(i0, i_end):
        t = (i - i0) / SR
        w = rng.uniform(-1.0, 1.0)
        hp = w - prev * 0.82  # Crisp bright hi-hat high-pass
        prev = w
        env = math.exp(-t * 48.0)
        s = hp * env * amp
        left[i] += s * pl
        right[i] += s * pr


def _apply_simple_reverb(left: list[float], right: list[float], delay_ms: float = 95.0, decay: float = 0.24) -> None:
    d = max(1, int(SR * delay_ms / 1000.0))
    d2 = int(d * 1.47)
    n = len(left)
    for i in range(d2, n):
        left[i] += right[i - d] * decay + left[i - d2] * (decay * 0.45)
        right[i] += left[i - d] * decay + right[i - d2] * (decay * 0.45)


def generate_background_music(style: str, duration_sec: float, out_wav: Path) -> Path:
    """
    Generate a genuine, catchy, upbeat viral Reels background music track tailored to the preset:
      - `roblox_litrpg`: 128 BPM Am-F-C-G electronic RPG synth progression with arp, bass & crisp percussion
      - `pixar_comedy`: 112 BPM playful warm comedy groove (staccato plucks, light bass, gentle groove)
      - `blocky_relatable`: 118 BPM bouncy marimba-style quirky comedy beat
    """
    dur = max(3.0, float(duration_sec))
    total_samples = int(dur * SR)
    left = [0.0] * total_samples
    right = [0.0] * total_samples
    rng = random.Random(42)

    if style == "roblox_litrpg":
        bpm = 128.0
        beat = 60.0 / bpm
        bar = beat * 4.0
        # Catchy heroic/mysterious electronic RPG progression: Am - F - C - G
        chords = [
            (110.00, [220.00, 261.63, 329.63, 440.00, 523.25]),  # Am
            (87.31,  [174.61, 220.00, 261.63, 349.23, 440.00]),  # F
            (130.81, [261.63, 329.63, 392.00, 523.25, 659.25]),  # C
            (98.00,  [196.00, 246.94, 293.66, 392.00, 493.88]),  # G
        ]
        arp_pattern = [0, 1, 2, 3, 4, 3, 2, 1]
        t_bar = 0.0
        b_idx = 0
        while t_bar < dur:
            bass_f, notes = chords[b_idx % len(chords)]
            # Warm background chord pad
            _mix_note(left, right, t_bar, bar, notes[0], 0.045, kind="pad", pan=-0.25)
            _mix_note(left, right, t_bar, bar, notes[2], 0.038, kind="pad", pan=0.25)
            # Punchy driving eighth-note synth bass
            for step in range(8):
                ts = t_bar + step * (beat * 0.5)
                if ts >= dur:
                    break
                b_amp = 0.14 if step % 2 == 0 else 0.09
                _mix_note(left, right, ts, beat * 0.42, bass_f, b_amp, kind="bass", pan=0.0)
                # Bright sparkling RPG arpeggio pluck
                nf = notes[arp_pattern[step]] * (2.0 if step % 4 == 3 else 1.0)
                _mix_note(left, right, ts, beat * 0.45, nf, 0.085, kind="pluck", pan=-0.35 if step % 2 == 0 else 0.35)
                # Crisp hi-hat tick
                _mix_hat(left, right, ts, 0.045, 0.055 if step % 2 == 1 else 0.025, rng, pan=0.28)
            # Clean soft electronic kick on beats 0 and 2 (+ pickup on 3.5 every other bar)
            for kb in (0.0, 2.0):
                _mix_note(left, right, t_bar + kb * beat, 0.18, 60.0, 0.19, kind="kick")
            if b_idx % 2 == 1:
                _mix_note(left, right, t_bar + 3.5 * beat, 0.16, 60.0, 0.12, kind="kick")
            t_bar += bar
            b_idx += 1
        _apply_simple_reverb(left, right, delay_ms=110.0, decay=0.20)

    elif style == "blocky_relatable":
        bpm = 118.0
        beat = 60.0 / bpm
        bar = beat * 4.0
        chords = [
            (130.81, [261.63, 329.63, 392.00, 523.25]),  # C
            (110.00, [220.00, 261.63, 329.63, 440.00]),  # Am
            (87.31,  [174.61, 220.00, 261.63, 349.23]),  # F
            (98.00,  [196.00, 246.94, 293.66, 392.00]),  # G
        ]
        t_bar = 0.0
        b_idx = 0
        while t_bar < dur:
            bass_f, notes = chords[b_idx % len(chords)]
            for step in range(8):
                ts = t_bar + step * (beat * 0.5)
                if ts >= dur:
                    break
                nf = notes[(step * 3) % len(notes)]
                _mix_note(left, right, ts, 0.24, nf, 0.095, kind="marimba", pan=-0.3 if step % 2 == 0 else 0.3)
                if step % 2 == 0:
                    _mix_note(left, right, ts, beat * 0.7, bass_f, 0.10, kind="bass")
                if step in (2, 6):
                    _mix_hat(left, right, ts, 0.05, 0.05, rng, pan=-0.2)
            for kb in (0.0, 2.0):
                _mix_note(left, right, t_bar + kb * beat, 0.15, 65.0, 0.14, kind="kick")
            t_bar += bar
            b_idx += 1
        _apply_simple_reverb(left, right, delay_ms=85.0, decay=0.16)

    else:  # pixar_comedy: warm, bouncy, lighthearted groove
        bpm = 112.0
        beat = 60.0 / bpm
        bar = beat * 4.0
        chords = [
            (130.81, [261.63, 329.63, 392.00, 493.88]),  # Cmaj7
            (110.00, [220.00, 261.63, 329.63, 392.00]),  # Am7
            (146.83, [293.66, 349.23, 440.00, 523.25]),  # Dm7
            (98.00,  [196.00, 246.94, 293.66, 349.23]),  # G7
        ]
        t_bar = 0.0
        b_idx = 0
        while t_bar < dur:
            bass_f, notes = chords[b_idx % len(chords)]
            _mix_note(left, right, t_bar, bar, notes[0], 0.036, kind="pad", pan=-0.2)
            _mix_note(left, right, t_bar, bar, notes[2], 0.032, kind="pad", pan=0.2)
            for q in range(4):
                ts = t_bar + q * beat
                if ts >= dur:
                    break
                _mix_note(left, right, ts, 0.28, bass_f if q % 2 == 0 else bass_f * 1.5, 0.095, kind="bass")
                _mix_note(left, right, ts + beat * 0.5, 0.20, notes[q % len(notes)], 0.075, kind="pluck", pan=-0.25 if q % 2 == 0 else 0.25)
                _mix_hat(left, right, ts + beat * 0.5, 0.04, 0.035, rng, pan=0.18)
            t_bar += bar
            b_idx += 1
        _apply_simple_reverb(left, right, delay_ms=105.0, decay=0.18)

    # Smooth fade-in and fade-out
    fade_in = int(0.35 * SR)
    fade_out = int(1.2 * SR)
    for i in range(min(fade_in, total_samples)):
        g = i / max(1, fade_in)
        left[i] *= g
        right[i] *= g
    for i in range(max(0, total_samples - fade_out), total_samples):
        g = (total_samples - i) / max(1, fade_out)
        left[i] *= g
        right[i] *= g

    return _write_stereo_wav(out_wav, left, right)


def generate_sfx_wav(sfx_kind: str, out_wav: Path) -> bool:
    """Synthesize crisp, studio-shaped RPG & comedy SFX matching viral Instagram Reels."""
    kind = str(sfx_kind or "none").lower()
    if kind == "none":
        return False
    rng = random.Random(7)

    if kind in ("level_up", "power_up"):
        # Bright sparkling RPG stat-up chime (ascending C5 -> E5 -> G5 -> C6)
        dur = 0.72
        n = int(dur * SR)
        L, R = [0.0] * n, [0.0] * n
        for idx, (t0, f, amp) in enumerate([
            (0.00, 523.25, 0.34),
            (0.06, 659.25, 0.36),
            (0.12, 783.99, 0.38),
            (0.19, 1046.50, 0.42),
            (0.24, 1567.98, 0.24),
        ]):
            _mix_note(L, R, t0, 0.48, f, amp, kind="bell", pan=-0.25 + idx * 0.14)
        _apply_simple_reverb(L, R, delay_ms=68.0, decay=0.28)
        _write_stereo_wav(out_wav, L, R)
        return True

    if kind == "legendary":
        # Golden legendary ring/drop sparkle chord
        dur = 1.05
        n = int(dur * SR)
        L, R = [0.0] * n, [0.0] * n
        for idx, f in enumerate((523.25, 659.25, 783.99, 987.77, 1318.51, 1567.98)):
            _mix_note(L, R, idx * 0.045, 0.72, f, 0.26, kind="bell", pan=-0.4 + idx * 0.16)
        _apply_simple_reverb(L, R, delay_ms=92.0, decay=0.34)
        _write_stereo_wav(out_wav, L, R)
        return True

    if kind == "debuff":
        # Descending RPG stat-penalty / "became weaker" tone
        dur = 0.58
        n = int(dur * SR)
        L, R = [0.0] * n, [0.0] * n
        for i in range(n):
            t = i / SR
            f = 340.0 * math.exp(-t * 2.4) + 120.0
            env = math.exp(-t * 4.2) * min(1.0, t / 0.01)
            s = math.tanh(1.8 * math.sin(2.0 * math.pi * f * t)) * env * 0.34
            L[i] = R[i] = s
        _apply_simple_reverb(L, R, delay_ms=60.0, decay=0.18)
        _write_stereo_wav(out_wav, L, R)
        return True

    if kind == "power_surge":
        # Big sub-drop + electric shimmer burst (like "Strength +500!")
        dur = 0.95
        n = int(dur * SR)
        L, R = [0.0] * n, [0.0] * n
        _mix_note(L, R, 0.0, 0.85, 52.0, 0.52, kind="kick")
        for idx, (t0, f) in enumerate([(0.04, 440.0), (0.09, 659.25), (0.14, 880.0), (0.20, 1318.5)]):
            _mix_note(L, R, t0, 0.65, f, 0.24, kind="bell", pan=-0.3 + idx * 0.2)
        for i in range(int(0.45 * SR)):
            t = i / SR
            s = rng.uniform(-1.0, 1.0) * math.sin(math.pi * t / 0.45) * 0.14
            L[i] += s * 0.8
            R[i] += s * 1.1
        _apply_simple_reverb(L, R, delay_ms=85.0, decay=0.30)
        _write_stereo_wav(out_wav, L, R)
        return True

    if kind == "vine_boom":
        dur = 0.88
        n = int(dur * SR)
        L, R = [0.0] * n, [0.0] * n
        for i in range(n):
            t = i / SR
            phase = 2.0 * math.pi * (34.0 * t + (95.0 / 12.0) * (1.0 - math.exp(-12.0 * t)))
            env = math.exp(-t * 3.4) * min(1.0, t / 0.005)
            s = math.tanh(1.9 * (0.88 * math.sin(phase) + 0.22 * math.sin(phase * 0.5))) * env * 0.62
            L[i] = R[i] = s
        _apply_simple_reverb(L, R, delay_ms=72.0, decay=0.22)
        _write_stereo_wav(out_wav, L, R)
        return True

    if kind == "whoosh":
        dur = 0.36
        n = int(dur * SR)
        L, R = [0.0] * n, [0.0] * n
        lp_l = lp_r = 0.0
        for i in range(n):
            t = i / SR
            env = math.sin(math.pi * t / dur) ** 2
            alpha = 0.08 + 0.45 * env
            nl = rng.uniform(-1.0, 1.0)
            nr = rng.uniform(-1.0, 1.0)
            lp_l = lp_l + alpha * (nl - lp_l)
            lp_r = lp_r + alpha * (nr - lp_r)
            pan = (t / dur) * 2.0 - 1.0
            L[i] = lp_l * env * 0.36 * (0.65 - pan * 0.3)
            R[i] = lp_r * env * 0.36 * (0.65 + pan * 0.3)
        _write_stereo_wav(out_wav, L, R)
        return True

    if kind in ("chime", "gasp", "sparkle"):
        dur = 0.52
        n = int(dur * SR)
        L, R = [0.0] * n, [0.0] * n
        _mix_note(L, R, 0.0, 0.42, 880.0, 0.26, kind="bell", pan=-0.15)
        _mix_note(L, R, 0.05, 0.45, 1318.51, 0.24, kind="bell", pan=0.15)
        _apply_simple_reverb(L, R, delay_ms=65.0, decay=0.22)
        _write_stereo_wav(out_wav, L, R)
        return True

    return False
