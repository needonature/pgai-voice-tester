"""The recorder's sync model is the thing most likely to silently produce a
misleading deliverable, so it gets real tests: a drifting timeline would make
every timestamp in the bug report wrong without anything looking broken.
"""

import numpy as np

from pgai_tester import mulaw
from pgai_tester.recorder import DualTrackRecorder

TONE = mulaw.encode((np.sin(np.arange(160) / 8.0) * 10000).astype(np.int16))


def _rec(tmp_path):
    return DualTrackRecorder(tmp_path, "call-test")


def test_channels_stay_equal_length(tmp_path):
    rec = _rec(tmp_path)
    for i in range(100):
        if i == 20:
            rec.queue_outbound(TONE * 30)  # model bursts far faster than realtime
        rec.write_inbound(mulaw.SILENCE_FRAME)
    assert len(rec._agent) == len(rec._patient) == 100 * 160
    assert rec.duration_seconds == 2.0


def test_outbound_is_laid_down_at_playout_rate_not_arrival_rate(tmp_path):
    rec = _rec(tmp_path)
    for i in range(100):
        if i == 20:
            rec.queue_outbound(TONE * 30)
        rec.write_inbound(mulaw.SILENCE_FRAME)
    patient = bytes(rec._patient)
    # Silent before we spoke...
    assert patient[: 20 * 160] == mulaw.SILENCE_FRAME * 20
    # ...30 frames of audio starting exactly at frame 20, one frame per tick...
    assert patient[20 * 160 : 50 * 160] == TONE * 30
    # ...and silent again after, rather than all 30 frames landing on one tick.
    assert patient[50 * 160 :] == mulaw.SILENCE_FRAME * 50


def test_barge_in_flush_drops_unplayed_audio(tmp_path):
    rec = _rec(tmp_path)
    rec.queue_outbound(TONE * 30)
    for _ in range(5):
        rec.write_inbound(mulaw.SILENCE_FRAME)
    dropped = rec.flush_outbound()
    assert dropped == 25 * 160  # 5 frames played, 25 discarded
    for _ in range(5):
        rec.write_inbound(mulaw.SILENCE_FRAME)
    # Nothing plays after the flush -- the callee never heard it.
    assert bytes(rec._patient[5 * 160 :]) == mulaw.SILENCE_FRAME * 5


def test_finalize_writes_playable_artifacts(tmp_path):
    rec = _rec(tmp_path)
    for i in range(200):
        rec.queue_outbound(TONE)
        rec.write_inbound(TONE if i % 2 else mulaw.SILENCE_FRAME)
    paths = rec.finalize()
    assert paths["mp3"].exists() and paths["mp3"].stat().st_size > 0
    assert paths["stereo_mp3"].exists()
    assert paths["agent_wav"].exists() and paths["patient_wav"].exists()
