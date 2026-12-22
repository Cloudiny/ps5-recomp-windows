# ps5-recomp-windows — Obsidian Cosmic Lounge ambient music & console micro-SFX engine.
# SPDX-License-Identifier: GPL-3.0-or-later
"""Original procedurally synthesized console ambient BGM loop & subtle UI micro-SFX.

Generates and caches a seamless 32-second stereo "Obsidian Cosmic Lounge" ambient
loop plus three delicate console UI micro-SFX (carousel step, workspace open, and
build/deploy completion chime) using Python's standard library only. Playback uses
PyQt6.QtMultimedia with silent fallback when audio hardware is unavailable.
"""

from __future__ import annotations

import array
import math
import os
import sys
import time
import wave
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QEvent, QObject, QThread, QUrl, pyqtSignal

from hub import data_home

SAMPLE_RATE = 22050
SFX_SAMPLE_RATE = 48000
LOOP_SECONDS = 32
THEME_FILENAME = "obsidian_cosmic_v1.wav"
SFX_STEP_FILENAME = "sfx_step_v3.wav"
SFX_OPEN_FILENAME = "sfx_open_v3.wav"
SFX_BACK_FILENAME = "sfx_back_v3.wav"
SFX_POPUP_FILENAME = "sfx_popup_v2.wav"
SFX_START_FILENAME = "sfx_start_v1.wav"
SFX_COMPLETE_FILENAME = "sfx_complete_v2.wav"

_TBL_SIZE = 4096
_TBL_MASK = _TBL_SIZE - 1
_SINE_TBL = [math.sin(2.0 * math.pi * i / _TBL_SIZE) for i in range(_TBL_SIZE)]


def audio_cache_dir() -> Path:
    d = data_home() / "audio"
    d.mkdir(parents=True, exist_ok=True)
    return d


def find_custom_theme(audio_dir: Path | None = None) -> Path | None:
    """Allow power users to drop ``custom_theme.{ogg,mp3,wav}`` into the Hub audio folder."""
    base = audio_dir or audio_cache_dir()
    for ext in (".ogg", ".mp3", ".wav", ".flac"):
        cand = base / f"custom_theme{ext}"
        if cand.is_file() and cand.stat().st_size > 1024:
            return cand
    return None


def _write_stereo_wav(
    path: Path,
    left: list[float],
    right: list[float],
    sample_rate: int = SAMPLE_RATE,
    *,
    peak_ceiling: float = 0.50,
) -> Path:
    """Normalize safely with headroom and write a 16-bit stereo PCM WAV atomically."""
    n = min(len(left), len(right))
    peak = 1e-6
    for i in range(n):
        a = abs(left[i])
        b = abs(right[i])
        if a > peak:
            peak = a
        if b > peak:
            peak = b
    scale = (peak_ceiling / peak) * 32767.0
    pcm = array.array("h", [0]) * (n * 2)
    for i in range(n):
        lv = int(left[i] * scale)
        rv = int(right[i] * scale)
        if lv > 32767:
            lv = 32767
        elif lv < -32768:
            lv = -32768
        if rv > 32767:
            rv = 32767
        elif rv < -32768:
            rv = -32768
        pcm[i * 2] = lv
        pcm[i * 2 + 1] = rv
    if sys.byteorder != "little":
        pcm.byteswap()

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with wave.open(str(tmp), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())
    tmp.replace(path)
    return path


def _add_pad_voice(
    left: list[float],
    right: list[float],
    *,
    start_s: float,
    dur_s: float,
    fade_s: float,
    freq: float,
    amp: float,
    detune_hz: float = 0.14,
    harm2: float = 0.18,
    harm3: float = 0.05,
    pan: float = 0.0,
) -> None:
    """Mix a warm stereo detuned pad voice with wrap-around crossfade for seamless looping."""
    total = len(left)
    sr = SAMPLE_RATE
    tbl = _SINE_TBL
    mask = _TBL_MASK
    t_scale = _TBL_SIZE / float(sr)

    start_i = int(start_s * sr)
    dur_n = int(dur_s * sr)
    fade_n = max(1, int(fade_s * sr))

    # Quantize frequencies to exact cycles over the full 32s loop so wrap-around has zero phase jump
    q_l = round((freq - detune_hz) * LOOP_SECONDS) / float(LOOP_SECONDS)
    q_r = round((freq + detune_hz) * LOOP_SECONDS) / float(LOOP_SECONDS)
    inc_l = q_l * t_scale
    inc_r = q_r * t_scale
    inc_l2 = inc_l * 2.0
    inc_r2 = inc_r * 2.0
    inc_l3 = inc_l * 3.0
    inc_r3 = inc_r * 3.0

    # Gentle stereo balance
    gain_l = amp * (0.72 - 0.28 * pan)
    gain_r = amp * (0.72 + 0.28 * pan)

    # Slow breathing LFO (exact 4 breaths across 32s -> 0.125 Hz)
    lfo_inc = (4.0 / float(LOOP_SECONDS)) * t_scale
    inv_fade = math.pi / float(fade_n)
    fade_tbl = [0.5 * (1.0 - math.cos(k * inv_fade)) for k in range(fade_n)]
    fade_out_start = dur_n - fade_n

    ph_l = 0.0
    ph_r = 0.0
    ph_l2 = 0.0
    ph_r2 = 0.0
    lfo_ph = (start_i * lfo_inc) % _TBL_SIZE
    h2 = harm2

    for k in range(dur_n):
        if k < fade_n:
            env = fade_tbl[k]
        elif k >= fade_out_start:
            env = fade_tbl[dur_n - 1 - k]
        else:
            env = 1.0

        e = env * (0.88 + 0.12 * tbl[int(lfo_ph) & mask])
        idx = (start_i + k) % total
        left[idx] += (tbl[int(ph_l) & mask] + h2 * tbl[int(ph_l2) & mask]) * e * gain_l
        right[idx] += (tbl[int(ph_r) & mask] + h2 * tbl[int(ph_r2) & mask]) * e * gain_r

        ph_l += inc_l
        ph_r += inc_r
        ph_l2 += inc_l2
        ph_r2 += inc_r2
        lfo_ph += lfo_inc


def _add_cosmic_chime(
    left: list[float],
    right: list[float],
    *,
    start_s: float,
    freq: float,
    amp: float,
    decay_s: float = 2.4,
    pan: float = 0.0,
    echo_delay_s: float = 0.55,
    echo_amp: float = 0.30,
) -> None:
    """Mix a delicate crystalline glass-bell note with soft opposite-channel cosmic echo."""
    total = len(left)
    sr = SAMPLE_RATE
    tbl = _SINE_TBL
    mask = _TBL_MASK
    t_scale = _TBL_SIZE / float(sr)

    dur_n = int((decay_s * 3.2) * sr)
    atk_n = max(1, int(0.018 * sr))
    start_i = int(start_s * sr)
    echo_off = int(echo_delay_s * sr)

    inc_c = freq * t_scale
    inc_m = (freq * 2.003) * t_scale  # subtle crystalline overtone
    inc_h = (freq * 3.0) * t_scale
    dec_rate = -1.0 / (decay_s * sr)

    gl = amp * (0.55 - 0.42 * pan)
    gr = amp * (0.55 + 0.42 * pan)
    # Echo pans softly to the opposite side
    egl = amp * echo_amp * (0.55 + 0.42 * pan)
    egr = amp * echo_amp * (0.55 - 0.42 * pan)

    ph_c = 0.0
    ph_m = 0.0
    ph_h = 0.0

    for k in range(dur_n):
        if k < atk_n:
            env = k / float(atk_n)
        else:
            env = math.exp((k - atk_n) * dec_rate)
        if env < 1e-4:
            break
        # Light FM shimmer that fades rapidly after the initial attack
        mod_depth = 0.45 * env * env * tbl[int(ph_m) & mask]
        sig = tbl[int(ph_c + mod_depth * 650.0) & mask] + 0.14 * env * tbl[int(ph_h) & mask]
        s = sig * env

        idx = (start_i + k) % total
        left[idx] += s * gl
        right[idx] += s * gr

        if echo_amp > 0.0:
            eidx = (idx + echo_off) % total
            left[eidx] += s * egl
            right[eidx] += s * egr

        ph_c += inc_c
        ph_m += inc_m
        ph_h += inc_h


def synthesize_obsidian_cosmic_loop(out_path: Path) -> Path:
    """Generate the original 32s seamless 'Obsidian Cosmic Lounge' ambient WAV loop."""
    total = SAMPLE_RATE * LOOP_SECONDS
    left = [0.0] * total
    right = [0.0] * total

    # 4-bar nocturnal D-flat Lydian progression (8.0s per bar, 1.8s smooth overlapping crossfades)
    # Completely original harmony: DbMaj9(#11) -> Bbm11 -> GbMaj9 -> Ab6/9sus4
    chords: list[tuple[float, list[tuple[float, float, float]]]] = [
        # (bar_start_s, [(freq_hz, amp, pan), ...])
        (
            0.0,
            [
                (69.30, 0.34, 0.0),    # Db2 warm sub
                (103.83, 0.24, -0.25), # Ab2
                (155.56, 0.20, 0.22),  # Eb3 (9th)
                (174.61, 0.22, -0.18), # F3 (3rd)
                (261.63, 0.16, 0.30),  # C4 (maj7)
                (392.00, 0.08, -0.35), # G4 (Lydian #11 shimmer)
            ],
        ),
        (
            8.0,
            [
                (58.27, 0.34, 0.0),    # Bb1 deep sub
                (116.54, 0.22, 0.20),  # Bb2
                (130.81, 0.20, -0.25), # C3 (9th)
                (138.59, 0.21, 0.25),  # Db3 (min3)
                (207.65, 0.17, -0.20), # Ab3 (min7)
                (311.13, 0.10, 0.35),  # Eb4 (11th)
            ],
        ),
        (
            16.0,
            [
                (92.50, 0.34, 0.0),    # Gb2 sub
                (138.59, 0.23, -0.20), # Db3
                (207.65, 0.20, 0.25),  # Ab3 (9th)
                (233.08, 0.21, -0.22), # Bb3 (3rd)
                (349.23, 0.14, 0.28),  # F4 (maj7)
                (523.25, 0.06, -0.32), # C5 (#11 halo)
            ],
        ),
        (
            24.0,
            [
                (51.91, 0.33, 0.0),    # Ab1 sub
                (103.83, 0.23, 0.18),  # Ab2
                (155.56, 0.21, -0.22), # Eb3
                (174.61, 0.19, 0.24),  # F3 (6th)
                (233.08, 0.16, -0.26), # Bb3 (9th)
                (311.13, 0.11, 0.30),  # Eb4
            ],
        ),
    ]

    for bar_start, voices in chords:
        for freq, amp, pan in voices:
            is_sub = freq < 100.0
            _add_pad_voice(
                left,
                right,
                start_s=(bar_start - 0.9) % LOOP_SECONDS,
                dur_s=9.8,
                fade_s=1.8,
                freq=freq,
                amp=amp,
                detune_hz=0.06 if is_sub else 0.14,
                harm2=0.08 if is_sub else 0.18,
                harm3=0.01 if is_sub else 0.04,
                pan=pan,
            )

    # Sparse cosmic glass sparkles across the 32s space (non-intrusive, wide stereo echo)
    chimes = [
        (1.6, 523.25, 0.10, -0.45),   # C5
        (4.8, 622.25, 0.08, 0.40),    # Eb5
        (9.8, 698.46, 0.09, -0.35),   # F5
        (13.2, 554.37, 0.08, 0.50),   # Db5
        (17.5, 783.99, 0.075, -0.50), # G5 (Lydian sparkle)
        (21.4, 622.25, 0.085, 0.35),  # Eb5
        (25.8, 830.61, 0.07, -0.40),  # Ab5
        (29.2, 523.25, 0.085, 0.45),  # C5 resolving back to DbMaj9
    ]
    for start_s, freq, amp, pan in chimes:
        _add_cosmic_chime(left, right, start_s=start_s, freq=freq, amp=amp, decay_s=2.2, pan=pan)

    return _write_stereo_wav(out_path, left, right, SAMPLE_RATE)


def synthesize_sfx_step(out_path: Path) -> Path:
    """Subtle velvet-glass console tick in Db Lydian (65 ms + 120 ms pad @ 48 kHz) — zero pitch chirp."""
    sr = SFX_SAMPLE_RATE
    body_n = int(0.065 * sr)
    pad_n = int(0.120 * sr)
    left = [0.0] * (body_n + pad_n)
    right = [0.0] * (body_n + pad_n)
    atk_n = int(0.004 * sr)  # soft 4 ms velvet attack (no harsh click)
    for i in range(body_n):
        t = i / float(sr)
        atk = 0.5 * (1.0 - math.cos(math.pi * i / atk_n)) if i < atk_n else 1.0
        # Soft low-mid glass body (Db4 277.18 Hz) + delicate air shimmer (Ab5 830.61 Hz)
        body = math.sin(2.0 * math.pi * 277.18 * t) * math.exp(-t * 58.0)
        air = 0.36 * math.sin(2.0 * math.pi * 830.61 * t) * math.exp(-t * 82.0)
        s = (body + air) * atk
        left[i] = s * 0.96
        right[i] = s * 1.00
    tail_fade = max(1, int(0.015 * sr))
    for i in range(body_n - tail_fade, body_n):
        g = (body_n - 1 - i) / float(tail_fade)
        left[i] *= g
        right[i] *= g
    return _write_stereo_wav(out_path, left, right, sr, peak_ceiling=0.72)


def synthesize_sfx_open(out_path: Path) -> Path:
    """Modern soft-attack Obsidian DbMaj9 glass chord bloom (280 ms + 120 ms pad @ 48 kHz)."""
    sr = SFX_SAMPLE_RATE
    body_n = int(0.280 * sr)
    pad_n = int(0.120 * sr)
    left = [0.0] * (body_n + pad_n)
    right = [0.0] * (body_n + pad_n)
    # Soft simultaneous lush bloom (NOT an 8-bit stepped arpeggio)
    voices = [
        (0.000, 277.18, 0.42, -0.15, 0.018, 12.0),  # Db4 warm core
        (0.006, 415.30, 0.34, 0.18, 0.020, 12.5),   # Ab4 fifth
        (0.014, 622.25, 0.28, -0.28, 0.024, 13.5),  # Eb5 9th shimmer
        (0.022, 698.46, 0.22, 0.30, 0.028, 14.5),   # F5 warm major 3rd halo
    ]
    for start_s, freq, amp, pan, atk_s, dec in voices:
        s0 = int(start_s * sr)
        atk_n = max(1, int(atk_s * sr))
        for i in range(s0, body_n):
            k = i - s0
            t = k / float(sr)
            atk = 0.5 * (1.0 - math.cos(math.pi * k / atk_n)) if k < atk_n else 1.0
            env = atk * math.exp(-t * dec)
            # Gentle detuned stereo sheen for glassy console polish
            sl = math.sin(2.0 * math.pi * (freq - 0.6) * t) * env * amp
            sr_v = math.sin(2.0 * math.pi * (freq + 0.6) * t) * env * amp
            left[i] += sl * (0.62 - 0.30 * pan)
            right[i] += sr_v * (0.62 + 0.30 * pan)
    tail_fade = max(1, int(0.040 * sr))
    for i in range(body_n - tail_fade, body_n):
        g = (body_n - 1 - i) / float(tail_fade)
        left[i] *= g
        right[i] *= g
    return _write_stereo_wav(out_path, left, right, sr, peak_ceiling=0.78)


def synthesize_sfx_back(out_path: Path) -> Path:
    """Muted warm Obsidian glass release chord (210 ms + 120 ms pad @ 48 kHz) for returning Home."""
    sr = SFX_SAMPLE_RATE
    body_n = int(0.210 * sr)
    pad_n = int(0.120 * sr)
    left = [0.0] * (body_n + pad_n)
    right = [0.0] * (body_n + pad_n)
    voices = [
        (0.000, 415.30, 0.32, 0.20, 0.014, 18.0),   # Ab4 soft top
        (0.012, 311.13, 0.34, -0.18, 0.016, 16.5),  # Eb4
        (0.022, 207.65, 0.40, 0.00, 0.018, 15.0),   # Ab3 warm settle
    ]
    for start_s, freq, amp, pan, atk_s, dec in voices:
        s0 = int(start_s * sr)
        atk_n = max(1, int(atk_s * sr))
        for i in range(s0, body_n):
            k = i - s0
            t = k / float(sr)
            atk = 0.5 * (1.0 - math.cos(math.pi * k / atk_n)) if k < atk_n else 1.0
            env = atk * math.exp(-t * dec)
            sig = math.sin(2.0 * math.pi * freq * t) * env * amp
            left[i] += sig * (0.62 - 0.28 * pan)
            right[i] += sig * (0.62 + 0.28 * pan)
    tail_fade = max(1, int(0.032 * sr))
    for i in range(body_n - tail_fade, body_n):
        g = (body_n - 1 - i) / float(tail_fade)
        left[i] *= g
        right[i] *= g
    return _write_stereo_wav(out_path, left, right, sr, peak_ceiling=0.76)


def synthesize_sfx_popup(out_path: Path) -> Path:
    """Luminous dual-tone crystalline glass chime (230 ms + 120 ms pad @ 48 kHz) for modal notices & popups."""
    sr = SFX_SAMPLE_RATE
    body_n = int(0.230 * sr)
    pad_n = int(0.120 * sr)
    left = [0.0] * (body_n + pad_n)
    right = [0.0] * (body_n + pad_n)
    notes = [
        (0.00, 622.25, -0.25),   # Eb5
        (0.040, 932.33, 0.25),   # Bb5 crystalline bell
    ]
    for start_s, freq, pan in notes:
        s0 = int(start_s * sr)
        for i in range(s0, body_n):
            t = (i - s0) / float(sr)
            env = math.exp(-t * 13.5) * min(1.0, (i - s0) / 60.0)
            sig = (
                math.sin(2.0 * math.pi * freq * t)
                + 0.30 * math.sin(2.0 * math.pi * freq * 2.002 * t) * math.exp(-t * 18.0)
            ) * env
            left[i] += sig * (0.58 - 0.32 * pan)
            right[i] += sig * (0.58 + 0.32 * pan)
    tail_fade = max(1, int(0.028 * sr))
    for i in range(body_n - tail_fade, body_n):
        g = (body_n - 1 - i) / float(tail_fade)
        left[i] *= g
        right[i] *= g
    return _write_stereo_wav(out_path, left, right, sr, peak_ceiling=0.85)


def synthesize_sfx_start(out_path: Path) -> Path:
    """Obsidian engine engage swell (270 ms + 120 ms pad @ 48 kHz) when starting Build / Deploy / Fast Update."""
    sr = SFX_SAMPLE_RATE
    body_n = int(0.270 * sr)
    pad_n = int(0.120 * sr)
    left = [0.0] * (body_n + pad_n)
    right = [0.0] * (body_n + pad_n)
    # Warm low-to-mid Db Lydian engage swell: feels purposeful and futuristic
    voices = [
        (0.000, 138.59, 0.44, 0.00, 0.024, 9.0),   # Db3 warm foundation
        (0.015, 207.65, 0.36, -0.18, 0.024, 9.5),  # Ab3 fifth
        (0.035, 277.18, 0.34, 0.18, 0.026, 10.5),  # Db4 octave lock
        (0.058, 349.23, 0.28, -0.25, 0.028, 11.5), # F4 major lift
        (0.080, 523.25, 0.20, 0.28, 0.030, 13.0),  # C5 crystalline sheen
    ]
    for start_s, freq, amp, pan, atk_s, dec in voices:
        s0 = int(start_s * sr)
        atk_n = max(1, int(atk_s * sr))
        for i in range(s0, body_n):
            k = i - s0
            t = k / float(sr)
            atk = 0.5 * (1.0 - math.cos(math.pi * k / atk_n)) if k < atk_n else 1.0
            env = atk * math.exp(-t * dec)
            sl = math.sin(2.0 * math.pi * (freq - 0.5) * t) * env * amp
            sr_v = math.sin(2.0 * math.pi * (freq + 0.5) * t) * env * amp
            left[i] += sl * (0.62 - 0.30 * pan)
            right[i] += sr_v * (0.62 + 0.30 * pan)
    tail_fade = max(1, int(0.042 * sr))
    for i in range(body_n - tail_fade, body_n):
        g = (body_n - 1 - i) / float(tail_fade)
        left[i] *= g
        right[i] *= g
    return _write_stereo_wav(out_path, left, right, sr, peak_ceiling=0.84)


def synthesize_sfx_complete(out_path: Path) -> Path:
    """Warm 4-note Obsidian Lydian chime (700 ms + 120 ms pad @ 48 kHz) when a build or PS5 deploy finishes."""
    sr = SFX_SAMPLE_RATE
    body_n = int(0.700 * sr)
    pad_n = int(0.120 * sr)
    left = [0.0] * (body_n + pad_n)
    right = [0.0] * (body_n + pad_n)
    notes = [
        (0.00, 554.37, -0.30),  # Db5
        (0.085, 698.46, -0.10), # F5
        (0.170, 830.61, 0.15),  # Ab5
        (0.265, 1046.50, 0.35), # C6
    ]
    for start_s, freq, pan in notes:
        s0 = int(start_s * sr)
        for i in range(s0, body_n):
            t = (i - s0) / float(sr)
            env = math.exp(-t * 5.8) * min(1.0, (i - s0) / 96.0)
            sig = (
                math.sin(2.0 * math.pi * freq * t)
                + 0.24 * math.sin(2.0 * math.pi * freq * 2.0 * t) * math.exp(-t * 9.0)
            ) * env
            left[i] += sig * (0.55 - 0.35 * pan)
            right[i] += sig * (0.55 + 0.35 * pan)
    tail_fade = max(1, int(0.036 * sr))
    for i in range(body_n - tail_fade, body_n):
        g = (body_n - 1 - i) / float(tail_fade)
        left[i] *= g
        right[i] *= g
    return _write_stereo_wav(out_path, left, right, sr, peak_ceiling=0.85)


def ensure_audio_assets(audio_dir: Path | None = None) -> dict[str, Path]:
    """Generate and cache all Hub audio assets if missing, returning their paths."""
    base = audio_dir or audio_cache_dir()
    base.mkdir(parents=True, exist_ok=True)
    custom = find_custom_theme(base)
    theme_path = custom or (base / THEME_FILENAME)
    if custom is None and (not theme_path.is_file() or theme_path.stat().st_size < 4096):
        synthesize_obsidian_cosmic_loop(theme_path)

    step_path = base / SFX_STEP_FILENAME
    if not step_path.is_file() or step_path.stat().st_size < 256:
        synthesize_sfx_step(step_path)

    open_path = base / SFX_OPEN_FILENAME
    if not open_path.is_file() or open_path.stat().st_size < 256:
        synthesize_sfx_open(open_path)

    back_path = base / SFX_BACK_FILENAME
    if not back_path.is_file() or back_path.stat().st_size < 256:
        synthesize_sfx_back(back_path)

    popup_path = base / SFX_POPUP_FILENAME
    if not popup_path.is_file() or popup_path.stat().st_size < 256:
        synthesize_sfx_popup(popup_path)

    start_path = base / SFX_START_FILENAME
    if not start_path.is_file() or start_path.stat().st_size < 256:
        synthesize_sfx_start(start_path)

    done_path = base / SFX_COMPLETE_FILENAME
    if not done_path.is_file() or done_path.stat().st_size < 256:
        synthesize_sfx_complete(done_path)

    return {
        "theme": theme_path,
        "step": step_path,
        "open": open_path,
        "back": back_path,
        "popup": popup_path,
        "start": start_path,
        "complete": done_path,
    }


class _AudioSynthWorker(QThread):
    ready = pyqtSignal(dict)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)

    def run(self) -> None:
        try:
            assets = ensure_audio_assets()
            self.ready.emit(assets)
        except Exception:
            self.ready.emit({})


def _audio_disabled_by_env() -> bool:
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return True
    if os.environ.get("PS5_HUB_NO_AUDIO") == "1":
        return True
    if (os.environ.get("QT_QPA_PLATFORM") or "").strip().lower() in ("offscreen", "minimal"):
        return True
    return False


class HubAudioController(QObject):
    """Manages looping Obsidian Cosmic ambient BGM + micro-SFX with auto-pause on focus loss/video."""

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        enabled: bool = True,
        bgm_volume: float = 0.36,
        sfx_volume: float = 0.62,
    ) -> None:
        super().__init__(parent)
        self._enabled = bool(enabled)
        self._bgm_volume = max(0.0, min(1.0, float(bgm_volume)))
        self._sfx_volume = max(0.0, min(1.0, float(sfx_volume)))
        self._window_active = True
        self._video_paused = False
        self._ready = False
        self._available = False
        self._player: Any = None
        self._audio_out: Any = None
        self._sfx: dict[str, tuple[Any, Any]] = {}
        self._last_sfx_ts: dict[str, float] = {}
        self._filter_installed = False
        self._worker: _AudioSynthWorker | None = None

        if _audio_disabled_by_env():
            return
        try:
            from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer  # noqa: F401
        except Exception:
            return

        self._available = True
        try:
            from PyQt6.QtWidgets import QApplication

            app = QApplication.instance()
            if app is not None:
                app.installEventFilter(self)
                self._filter_installed = True
        except Exception:
            pass
        self._worker = _AudioSynthWorker(self)
        self._worker.ready.connect(self._on_assets_ready)
        self._worker.start()

    @staticmethod
    def _classify_button_sfx(text: str) -> str:
        """Map any QPushButton label to its semantic Obsidian console SFX."""
        low = (text or "").strip().lower()
        if not low:
            return "step"
        if any(
            tok in low
            for tok in ("close", "cancel", "← home", "clear", "back", "uninstall", "delete", "remove")
        ):
            return "back"
        if any(
            tok in low
            for tok in (
                "build ps5",
                "deploy to ps5",
                "send eboot",
                "install to ps5",
                "install",
                "extract logs",
                "upload",
                "apply",
                "send to ps5",
                "restore",
            )
        ):
            return "start"
        if any(
            tok in low
            for tok in (
                "open",
                "what's new",
                "setup",
                "doctor",
                "browse",
                "folder",
                "file",
                "import",
                "export",
                "attach",
                "expand",
                "github",
                "gameplay",
                "report error",
                "save",
            )
        ):
            return "open"
        return "step"

    def eventFilter(self, obj: QObject | None, event: QEvent | None) -> bool:
        if self._enabled and self._ready and obj is not None and event is not None:
            etype = event.type()
            if etype == QEvent.Type.Show and not event.spontaneous():
                try:
                    from PyQt6.QtWidgets import QDialog

                    if isinstance(obj, QDialog) and not obj.property("_hub_no_open_sfx"):
                        self.play_open()
                except Exception:
                    pass
            elif etype == QEvent.Type.MouseButtonRelease:
                try:
                    from PyQt6.QtCore import Qt
                    from PyQt6.QtWidgets import QPushButton

                    if (
                        isinstance(obj, QPushButton)
                        and obj.isEnabled()
                        and not obj.property("_hub_no_click_sfx")
                        and event.button() == Qt.MouseButton.LeftButton
                        and obj.rect().contains(event.position().toPoint())
                    ):
                        kind = self._classify_button_sfx(obj.text())
                        if kind == "back":
                            self.play_back()
                        elif kind == "start":
                            self.play_start()
                        elif kind == "open":
                            self.play_open()
                        else:
                            self.play_step()
                except Exception:
                    pass
        return super().eventFilter(obj, event)

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def available(self) -> bool:
        return self._available

    def _on_assets_ready(self, assets: dict[str, Path]) -> None:
        if not assets or not self._available:
            return
        try:
            from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer

            self._audio_out = QAudioOutput(self)
            self._audio_out.setVolume(self._bgm_volume)
            self._player = QMediaPlayer(self)
            self._player.setAudioOutput(self._audio_out)
            self._player.setLoops(QMediaPlayer.Loops.Infinite)
            self._player.setSource(QUrl.fromLocalFile(str(assets["theme"])))

            # Use pre-loaded QMediaPlayer + QAudioOutput per SFX instead of QSoundEffect so
            # short clips play reliably through PipeWire/PulseAudio (Linux) and WASAPI (Windows).
            for key in ("step", "open", "back", "popup", "start", "complete"):
                p = assets.get(key)
                if p and p.is_file():
                    out = QAudioOutput(self)
                    out.setVolume(self._sfx_volume)
                    pl = QMediaPlayer(self)
                    pl.setAudioOutput(out)
                    pl.setSource(QUrl.fromLocalFile(str(p)))
                    self._sfx[key] = (pl, out)

            self._ready = True
            self._sync_bgm_playback()
        except Exception:
            self._available = False
            self._ready = False

    def _sync_bgm_playback(self) -> None:
        if not self._ready or self._player is None:
            return
        should_play = self._enabled and self._window_active and not self._video_paused
        try:
            from PyQt6.QtMultimedia import QMediaPlayer

            st = self._player.playbackState()
            if should_play:
                if st != QMediaPlayer.PlaybackState.PlayingState:
                    self._player.play()
            else:
                if st == QMediaPlayer.PlaybackState.PlayingState:
                    self._player.pause()
        except Exception:
            pass

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = bool(enabled)
        self._sync_bgm_playback()

    def set_window_active(self, active: bool) -> None:
        self._window_active = bool(active)
        self._sync_bgm_playback()

    def set_video_paused(self, paused: bool) -> None:
        self._video_paused = bool(paused)
        self._sync_bgm_playback()

    def _play_sfx(self, key: str, *, min_interval: float = 0.04) -> None:
        if not self._enabled or not self._ready:
            return
        slot = self._sfx.get(key)
        if slot is None:
            return
        now = time.monotonic()
        if (now - self._last_sfx_ts.get(key, 0.0)) < min_interval:
            return
        self._last_sfx_ts[key] = now
        pl, _out = slot
        try:
            pl.setPosition(0)
            pl.play()
        except Exception:
            pass

    def play_step(self) -> None:
        self._play_sfx("step", min_interval=0.035)

    def play_open(self) -> None:
        self._play_sfx("open", min_interval=0.12)

    def play_back(self) -> None:
        self._play_sfx("back", min_interval=0.10)

    def play_popup(self) -> None:
        self._play_sfx("open", min_interval=0.12)

    def play_start(self) -> None:
        self._play_sfx("start", min_interval=0.15)

    def play_complete(self) -> None:
        self._play_sfx("complete", min_interval=0.20)

    def shutdown(self) -> None:
        if self._filter_installed:
            try:
                from PyQt6.QtWidgets import QApplication

                app = QApplication.instance()
                if app is not None:
                    app.removeEventFilter(self)
            except Exception:
                pass
            self._filter_installed = False
        try:
            if self._worker is not None and self._worker.isRunning():
                self._worker.wait(1500)
        except Exception:
            pass
        try:
            if self._player is not None:
                self._player.stop()
        except Exception:
            pass
        for pl, _out in self._sfx.values():
            try:
                pl.stop()
            except Exception:
                pass
