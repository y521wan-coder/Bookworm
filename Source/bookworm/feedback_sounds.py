"""Short Windows sound scheme cues for completed actions and failures."""

import winsound


def play_success():
    _play("SystemAsterisk")


def play_failure():
    _play("SystemHand")


def _play(alias):
    try:
        winsound.PlaySound(alias, winsound.SND_ALIAS | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
    except RuntimeError:
        pass
