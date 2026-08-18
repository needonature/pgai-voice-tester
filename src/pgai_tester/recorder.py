"""Dual-track call recorder.

We record locally from both directions of the Twilio WebSocket rather than
relying on carrier recording. That gives perfect speaker isolation (channel 0 is
the agent, channel 1 is our patient) with no diarization step, and it captures
exactly what each side put on the wire -- so when audio is broken, the recording
shows which side broke it.

Sync model
----------
Inbound frames are the master clock: Twilio delivers them at a steady 20 ms
cadence, so each one advances the timeline by exactly 160 samples. For every
inbound frame we pop 160 bytes of our own outbound audio off a FIFO, padding
with mu-law silence when we are not speaking. Because the FIFO drains at exactly
8 kHz, that models Twilio's playout buffer rather than the (much faster) rate at
which the Realtime API hands us audio -- which is why the two channels stay
aligned for the whole call instead of drifting apart.

On barge-in we tell Twilio to `clear` its buffer, so `flush_outbound()` must
drop ours at the same instant or the recording would claim we said things the
callee never heard.
"""

from __future__ import annotations

import subprocess
import wave
from collections import deque
from pathlib import Path

import numpy as np

from . import mulaw


class DualTrackRecorder:
    def __init__(self, call_dir: Path, call_id: str) -> None:
        self.call_dir = call_dir
        self.call_id = call_id
        self.call_dir.mkdir(parents=True, exist_ok=True)
        self._agent = bytearray()    # channel 0: audio received from the callee
        self._patient = bytearray()  # channel 1: audio we actually played
        self._outbound: deque[int] = deque()
        self.dropped_on_barge_in = 0

    # -- capture -----------------------------------------------------------
    def write_inbound(self, payload: bytes) -> None:
        """Record one frame from the callee and advance the timeline."""
        self._agent.extend(payload)
        needed = len(payload)
        taken = bytearray()
        while len(taken) < needed and self._outbound:
            taken.append(self._outbound.popleft())
        if len(taken) < needed:
            taken.extend(bytes([mulaw.SILENCE_BYTE]) * (needed - len(taken)))
        self._patient.extend(taken)

    def queue_outbound(self, payload: bytes) -> None:
        """Register audio handed to Twilio; it will be laid down as it plays."""
        self._outbound.extend(payload)

    def flush_outbound(self) -> int:
        """Discard un-played audio, mirroring Twilio's `clear` on barge-in."""
        dropped = len(self._outbound)
        self._outbound.clear()
        self.dropped_on_barge_in += dropped
        return dropped

    @property
    def duration_seconds(self) -> float:
        return len(self._agent) / mulaw.SAMPLE_RATE

    # -- output ------------------------------------------------------------
    def _stereo_pcm(self) -> np.ndarray:
        n = min(len(self._agent), len(self._patient))
        agent = mulaw.decode(bytes(self._agent[:n]))
        patient = mulaw.decode(bytes(self._patient[:n]))
        return np.stack([agent, patient], axis=1)

    def write_wav(self) -> Path:
        path = self.call_dir / f"{self.call_id}.wav"
        stereo = self._stereo_pcm()
        with wave.open(str(path), "wb") as fh:
            fh.setnchannels(2)
            fh.setsampwidth(2)
            fh.setframerate(mulaw.SAMPLE_RATE)
            fh.writeframes(stereo.astype("<i2").tobytes())
        return path

    def write_channel_wavs(self) -> tuple[Path, Path]:
        """Isolated per-speaker WAVs, fed to the post-call transcription pass."""
        stereo = self._stereo_pcm()
        paths = []
        for idx, name in ((0, "agent"), (1, "patient")):
            path = self.call_dir / f"{self.call_id}.{name}.wav"
            with wave.open(str(path), "wb") as fh:
                fh.setnchannels(1)
                fh.setsampwidth(2)
                fh.setframerate(mulaw.SAMPLE_RATE)
                fh.writeframes(stereo[:, idx].astype("<i2").tobytes())
            paths.append(path)
        return paths[0], paths[1]

    def finalize(self) -> dict[str, Path]:
        """Write every artifact and return the paths.

        Two MP3s ship: a mono mixdown that anyone can just press play on, and a
        stereo file with the speakers hard-separated for scrubbing to a
        timestamp cited in the bug report.
        """
        wav = self.write_wav()
        agent_wav, patient_wav = self.write_channel_wavs()
        mono = self.call_dir / f"{self.call_id}.mp3"
        stereo = self.call_dir / f"{self.call_id}.stereo.mp3"
        _ffmpeg(["-i", str(wav), "-ac", "1", "-ar", "16000", "-b:a", "48k", str(mono)])
        _ffmpeg(["-i", str(wav), "-ac", "2", "-ar", "16000", "-b:a", "64k", str(stereo)])
        return {
            "wav": wav,
            "mp3": mono,
            "stereo_mp3": stereo,
            "agent_wav": agent_wav,
            "patient_wav": patient_wav,
        }


def _ffmpeg(args: list[str]) -> None:
    result = subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", *args],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {result.stderr.strip()}")
