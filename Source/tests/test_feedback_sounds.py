"""The approved sound pack remains playable and audio faults stay nonfatal."""

import os
import wave
from pathlib import Path
from unittest.mock import Mock

import pytest
import wx

from bookworm import feedback_sounds


def test_approved_cues_are_short_pcm_wav_files():
    assert len(feedback_sounds.CUES) == 22
    for name in feedback_sounds.CUES:
        with wave.open(str(feedback_sounds.default_path(name)), "rb") as sound:
            assert sound.getcomptype() == "NONE"
            assert sound.getsampwidth() == 2
            assert 0 < sound.getnframes() / sound.getframerate() < 2


def test_audio_failure_does_not_escape_to_operation(monkeypatch):
    def unavailable(*_args):
        raise RuntimeError("no audio device")

    monkeypatch.setattr(feedback_sounds.winsound, "PlaySound", unavailable)
    feedback_sounds.play_cue("recording_saved", force=True)


def test_recording_cue_can_block_until_playback_finishes(monkeypatch):
    calls = []
    monkeypatch.setattr(feedback_sounds.winsound, "PlaySound", lambda path, flags: calls.append((path, flags)))
    feedback_sounds.play_cue("recording_start", wait=True, force=True)
    assert len(calls) == 1
    assert not calls[0][1] & feedback_sounds.winsound.SND_ASYNC


def test_catalog_covers_all_shipped_reading_and_feedback_sounds():
    assert set(feedback_sounds.READING_CUES) == {
        p.stem for p in feedback_sounds.app_path("resources", "soundfiles").glob("*.wav")
    }
    shipped = {
        p.name for p in feedback_sounds.app_path("resources", "feedback").glob("*.wav")
    }
    assert set(feedback_sounds.CUES.values()) == shipped
    assert all(
        feedback_sounds.default_path(name).is_file()
        for name in feedback_sounds.CUE_LABELS
    )
    assert len(feedback_sounds.CUE_LABELS) == 36


def test_cues_default_off_preview_ignores_switch_and_exit_uses_imported_sound(tmp_path, monkeypatch):
    monkeypatch.setattr(feedback_sounds, "data_path", tmp_path.joinpath)
    calls = []
    monkeypatch.setattr(feedback_sounds.winsound, "PlaySound", lambda path, flags: calls.append((path, flags)))

    assert all(not feedback_sounds.is_enabled(name) for name in feedback_sounds.CUE_LABELS)
    feedback_sounds.play_cue("application_exit", wait=True)
    assert calls == []
    feedback_sounds.play_cue("application_exit", force=True)
    assert calls == [(str(feedback_sounds.default_path("application_exit")), feedback_sounds._FLAGS)]
    calls.clear()

    feedback_sounds.set_enabled("application_exit", True)
    assert feedback_sounds.is_enabled("application_exit")
    feedback_sounds.play_cue("application_exit", wait=True)
    assert calls == [(str(feedback_sounds.default_path("application_exit")),
                      feedback_sounds._FLAGS & ~feedback_sounds.winsound.SND_ASYNC)]
    calls.clear()

    custom = feedback_sounds.custom_path("application_exit")
    custom.parent.mkdir(parents=True)
    custom.write_bytes(feedback_sounds.default_path("ai_sent").read_bytes())
    feedback_sounds.play_cue("application_exit", wait=True)
    assert calls == [(str(custom), feedback_sounds._FLAGS & ~feedback_sounds.winsound.SND_ASYNC)]
    feedback_sounds.set_enabled("application_exit", False)
    calls.clear()
    feedback_sounds.play_cue("application_exit", wait=True)
    assert calls == []


def test_reading_cues_follow_enable_switch_and_settings_preserve_invalid_file(tmp_path, monkeypatch):
    from bookworm.resources import sounds

    monkeypatch.setattr(feedback_sounds, "data_path", tmp_path.joinpath)
    calls = []
    monkeypatch.setattr(feedback_sounds.winsound, "PlaySound", lambda path, flags: calls.append(path))
    sounds.navigation.play()
    assert calls == []
    feedback_sounds.set_enabled("navigation", True)
    sounds.navigation.play()
    assert calls == [str(feedback_sounds.default_path("navigation"))]
    settings = feedback_sounds.enabled_settings_path()
    assert settings.is_file()
    settings.write_text("invalid", encoding="utf-8")
    assert not feedback_sounds.is_enabled("navigation")
    with pytest.raises(ValueError):
        feedback_sounds.set_enabled("navigation", False)
    assert settings.read_text(encoding="utf-8") == "invalid"


def test_sound_dialog_switch_is_off_by_default_and_preview_still_plays(tmp_path, monkeypatch):
    from bookworm.feedback_sounds_gui import SoundEffectsDialog

    app = wx.GetApp() or wx.App(False)
    monkeypatch.setattr(feedback_sounds, "data_path", tmp_path.joinpath)
    calls = []
    monkeypatch.setattr(feedback_sounds.winsound, "PlaySound", lambda path, flags: calls.append(path))
    with SoundEffectsDialog(None) as dialog:
        dialog.Show()
        assert dialog.names[0] == "ebook_success"
        assert not dialog.enabled.GetValue()
        assert "已关闭" in dialog.listbox.GetString(0)
        dialog._preview(None)
        assert calls == [str(feedback_sounds.default_path("ebook_success"))]
        dialog.enabled.SetValue(True)
        dialog._toggle(None)
        assert feedback_sounds.is_enabled("ebook_success")
        assert "已开启" in dialog.listbox.GetString(0)
    app.ProcessPendingEvents()


def test_import_failure_and_restore_resolve_live_reading_sound(tmp_path, monkeypatch):
    from bookworm import recorder
    from bookworm.resources import sounds

    monkeypatch.setattr(feedback_sounds, "data_path", tmp_path.joinpath)
    try:
        recorder.ffmpeg_path()
    except FileNotFoundError:
        pytest.skip("Bundled FFmpeg is required for the audio import integration test")
    default = Path(sounds.section_end.path)
    feedback_sounds.import_cue("section_end", feedback_sounds.default_path("ai_sent"))
    custom = Path(sounds.section_end.path)
    assert custom == feedback_sounds.custom_path("section_end")
    with wave.open(str(custom)) as sound:
        assert sound.getnframes() > 0
    previous = custom.read_bytes()
    broken = tmp_path / "损坏的文件.ogg"
    broken.write_bytes(b"invalid")
    with pytest.raises(ValueError):
        feedback_sounds.import_cue("section_end", broken)
    assert custom.read_bytes() == previous
    assert list(custom.parent.iterdir()) == [custom]
    custom.unlink()
    assert Path(sounds.section_end.path) == default


def test_downloader_receives_override_paths_before_any_import(tmp_path, monkeypatch):
    from bookworm import download_converter

    executable = tmp_path / "downloader.exe"
    executable.touch()
    monkeypatch.setattr(feedback_sounds, "data_path", tmp_path.joinpath)
    monkeypatch.setattr(download_converter, "downloader_executable", lambda: executable)
    launch = Mock()
    monkeypatch.setattr(download_converter.subprocess, "Popen", launch)
    download_converter.open_download_converter(None)
    env = launch.call_args.kwargs["env"]
    assert env["BOOKWORM_DOWNLOAD_COMPLETE_WAV"] == str(feedback_sounds.custom_path("downloader_complete"))
    assert env["BOOKWORM_DOWNLOAD_FAILURE_WAV"] == str(feedback_sounds.custom_path("downloader_failure"))
    assert env["BOOKWORM_SOUND_SETTINGS"] == str(feedback_sounds.enabled_settings_path())


def test_downloader_receives_toolbox_window_handle(tmp_path, monkeypatch):
    from bookworm import download_converter

    executable = tmp_path / "downloader.exe"
    executable.touch()
    monkeypatch.setattr(download_converter, "downloader_executable", lambda: executable)
    launch = Mock()
    monkeypatch.setattr(download_converter.subprocess, "Popen", launch)
    parent = Mock()
    parent.GetHandle.return_value = 12345

    download_converter.open_download_converter(parent)

    env = launch.call_args.kwargs["env"]
    assert env["BOOKWORM_MAIN_WINDOW_HANDLE"] == "12345"
    assert env["BOOKWORM_MAIN_PROCESS_ID"] == str(os.getpid())
