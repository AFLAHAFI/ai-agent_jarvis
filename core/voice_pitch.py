"""
Pitch shift for the assistant's spoken voice (Kuttichathan's "kid" voice).

Gemini Live only offers adult prebuilt voices. Raising the pitch of what it
sends back, while keeping the speed the same, makes any of them sound younger.

How, in two steps:
  1. Resample by `factor`. Pitch goes up, but the audio also gets shorter
     (the "chipmunk" effect).
  2. Stretch it back to the original length with WSOLA (waveform-similarity
     overlap-add). Each Hann-windowed frame is taken from near its nominal
     position, nudged by up to `_TOL` samples to the spot whose waveform best
     continues the previous frame. That alignment is what keeps the result
     smooth; plain overlap-add without it buzzes at the frame rate.

Pure numpy, no new dependency. A 200 ms batch takes a few milliseconds.
"""
from __future__ import annotations

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

_FRAME = 720           # 30 ms at 24 kHz
_HOP = _FRAME // 2     # 50% overlap: Hann windows sum to 1
_TOL = 240             # search ±10 ms for the best-matching frame
_WIN = np.hanning(_FRAME).astype(np.float32)


def _wsola(y: np.ndarray, out_len: int) -> np.ndarray:
    """Time-stretch `y` to `out_len` samples without changing its pitch."""
    if y.size < _FRAME + 2 * _TOL + _HOP:
        # Too short to stretch well: plain resample to length.
        return np.interp(np.linspace(0, y.size - 1, out_len),
                         np.arange(y.size), y).astype(np.float32)
    ha = _HOP * (y.size - _FRAME) / max(1, out_len - _FRAME)  # analysis hop
    pad = np.pad(y, (_TOL, _TOL + _FRAME + _HOP))
    out = np.zeros(out_len + _FRAME, dtype=np.float32)
    prev = _TOL                       # position in `pad` of the last frame used
    k = 0
    while k * _HOP < out_len:
        if k == 0:
            pos = _TOL
        else:
            target = pad[prev + _HOP: prev + _HOP + _FRAME]   # natural continuation
            nominal = int(round(k * ha)) + _TOL
            lo = max(0, nominal - _TOL)
            hi = min(pad.size - _FRAME, nominal + _TOL)
            if hi <= lo:
                pos = min(max(nominal, 0), pad.size - _FRAME)
            else:
                cand = sliding_window_view(pad[lo:hi + _FRAME], _FRAME)
                pos = lo + int(np.argmax(cand @ target))
        o = k * _HOP
        out[o:o + _FRAME] += pad[pos:pos + _FRAME] * _WIN
        prev = pos
        k += 1
    return out[:out_len]


def shift_pcm16(pcm: np.ndarray, factor: float) -> np.ndarray:
    """Return `pcm` (int16 mono) with pitch multiplied by `factor`, same length.

    factor within 1% of 1.0 returns the input unchanged. Values are clamped to
    [0.5, 2.0]. Never raises on short input.
    """
    if pcm.size == 0 or abs(factor - 1.0) < 0.01:
        return pcm
    factor = float(min(2.0, max(0.5, factor)))
    x = pcm.astype(np.float32)
    n = x.size
    short = max(2, int(round(n / factor)))
    y = np.interp(np.linspace(0, n - 1, short), np.arange(n), x).astype(np.float32)
    out = _wsola(y, n)
    return np.clip(out, -32768, 32767).astype(np.int16)
