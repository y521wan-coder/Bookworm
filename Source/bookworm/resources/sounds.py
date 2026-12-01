# coding: utf-8

from bookworm.feedback_sounds import READING_CUES, cue_path
from bookworm.runtime import SoundFile


def __getattr__(sound):
    if sound not in READING_CUES:
        raise AttributeError(sound)
    return SoundFile(str(cue_path(sound)))
