"""The approved sound pack remains playable and audio faults stay nonfatal."""

import wave

from bookworm import feedback_sounds


def test_approved_cues_are_short_pcm_wav_files():
    assert len(feedback_sounds.CUES) == 21
    for name in feedback_sounds.CUES:
        with wave.open(str(feedback_sounds.cue_path(name)), "rb") as sound:
            assert sound.getcomptype() == "NONE"
            assert sound.getsampwidth() == 2
            assert 0 < sound.getnframes() / sound.getframerate() < 2


def test_audio_failure_does_not_escape_to_operation(monkeypatch):
    def unavailable(*_args):
        raise RuntimeError("no audio device")

    monkeypatch.setattr(feedback_sounds.winsound, "PlaySound", unavailable)
    feedback_sounds.play_cue("recording_saved")


def test_recording_cue_can_block_until_playback_finishes(monkeypatch):
    calls = []
    monkeypatch.setattr(feedback_sounds.winsound, "PlaySound", lambda path, flags: calls.append((path, flags)))
    feedback_sounds.play_cue("recording_start", wait=True)
    assert len(calls) == 1
    assert not calls[0][1] & feedback_sounds.winsound.SND_ASYNC
