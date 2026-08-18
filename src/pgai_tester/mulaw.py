"""G.711 mu-law codec.

`audioop` was removed from the standard library in Python 3.13, and pulling a
backport in for two table lookups is not worth the dependency. Both directions
are precomputed lookup tables built once at import, which is also considerably
faster than a per-sample Python loop on the 20 ms audio path.
"""

from __future__ import annotations

import numpy as np

SAMPLE_RATE = 8000
FRAME_MS = 20
SAMPLES_PER_FRAME = SAMPLE_RATE * FRAME_MS // 1000  # 160
BYTES_PER_FRAME = SAMPLES_PER_FRAME                 # mu-law is 1 byte/sample

#: mu-law byte that decodes to digital zero. Used to pad gaps in a track so the
#: two recorded channels stay sample-aligned.
SILENCE_BYTE = 0xFF
SILENCE_FRAME = bytes([SILENCE_BYTE]) * BYTES_PER_FRAME

_BIAS = 0x84
_CLIP = 8159


def _build_decode_table() -> np.ndarray:
    table = np.zeros(256, dtype=np.int16)
    for byte in range(256):
        u = ~byte & 0xFF
        t = ((u & 0x0F) << 3) + _BIAS
        t <<= (u & 0x70) >> 4
        table[byte] = (_BIAS - t) if (u & 0x80) else (t - _BIAS)
    return table


def _build_encode_table() -> np.ndarray:
    seg_end = (0x3F, 0x7F, 0xFF, 0x1FF, 0x3FF, 0x7FF, 0xFFF, 0x1FFF)
    table = np.zeros(65536, dtype=np.uint8)
    for i in range(65536):
        pcm = i - 65536 if i >= 32768 else i  # int16 view of the index
        pcm >>= 2  # 14-bit
        if pcm < 0:
            pcm, mask = -pcm, 0x7F
        else:
            mask = 0xFF
        pcm = min(pcm, _CLIP) + (_BIAS >> 2)
        seg = next((s for s, end in enumerate(seg_end) if pcm <= end), 8)
        if seg >= 8:
            table[i] = 0x7F ^ mask
        else:
            table[i] = ((seg << 4) | ((pcm >> (seg + 1)) & 0x0F)) ^ mask
    return table


_DECODE = _build_decode_table()
_ENCODE = _build_encode_table()


def decode(payload: bytes) -> np.ndarray:
    """mu-law bytes -> int16 PCM samples."""
    return _DECODE[np.frombuffer(payload, dtype=np.uint8)]


def encode(pcm: np.ndarray) -> bytes:
    """int16 PCM samples -> mu-law bytes."""
    return _ENCODE[pcm.astype(np.int16).view(np.uint16)].tobytes()


def rms(payload: bytes) -> float:
    """Root-mean-square level of a mu-law buffer, normalized to 0.0-1.0.

    Used by the offline detectors to find speech onsets and talk-over without
    needing a real VAD -- on an isolated channel a simple energy gate is enough.
    """
    if not payload:
        return 0.0
    samples = decode(payload).astype(np.float32) / 32768.0
    return float(np.sqrt(np.mean(samples * samples)))
