from pathlib import Path
from random import Random

import pytest

from bookworm.local_music import list_local_tracks, play_order, schedule_minutes


def test_local_tracks_use_first_level_and_natural_order(tmp_path):
    for name in ("第10首.wav", "第2首.WAV", "第1首.mp3", "备注.txt"):
        (tmp_path / name).write_bytes(b"sample")
    (tmp_path / "子目录").mkdir()
    (tmp_path / "子目录" / "第3首.wav").write_bytes(b"sample")
    assert [path.name for path in list_local_tracks(tmp_path)] == [
        "第1首.mp3", "第2首.WAV", "第10首.wav",
    ]


def test_sequential_and_random_start_with_selected_track():
    assert play_order(5, 2, "sequential") == [2, 3, 4]
    assert play_order(5, 2, "single") == [2]
    random_order = play_order(5, 2, "random", Random(7))
    assert random_order[0] == 2
    assert sorted(random_order) == list(range(5))


def test_scheduled_playback_minutes_are_relative_to_start():
    assert schedule_minutes("100", "120") == (100, 120)
    assert schedule_minutes("", "12") == (0, 12)
    assert schedule_minutes("0", "") == (0, None)
    with pytest.raises(ValueError):
        schedule_minutes("-1", "12")
    with pytest.raises(ValueError):
        schedule_minutes("100", "0")
