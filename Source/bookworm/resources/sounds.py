# coding: utf-8

from bookworm.feedback_sounds import READING_CUES, cue_path, play_cue


class ReadingCue:
    def __init__(self, name):
        self.name = name

    @property
    def path(self):
        return str(cue_path(self.name))

    def play(self):
        play_cue(self.name)


def __getattr__(sound):
    if sound not in READING_CUES:
        raise AttributeError(sound)
    return ReadingCue(sound)
