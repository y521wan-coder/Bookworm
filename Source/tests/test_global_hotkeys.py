from types import SimpleNamespace
from io import StringIO
from unittest.mock import Mock

import pytest

from bookworm import global_hotkeys as hotkeys


class Window:
    def __init__(self):
        self.registered = {}
        self.handlers = {}

    def Bind(self, event, handler, id):
        assert id not in self.handlers
        self.handlers[id] = handler

    def Unbind(self, event, handler, id):
        del self.handlers[id]

    def RegisterHotKey(self, id, mods, key):
        if (mods, key) in self.registered.values():
            return False
        self.registered[id] = (mods, key)
        return True

    def UnregisterHotKey(self, id):
        del self.registered[id]


def create(window, section, callback):
    return hotkeys.GlobalHotkeys(
        window, config_section=section, actions={"run": section},
        handlers={"run": callback}, title=section, reserved_provider=lambda: set(),
    )


def test_two_features_share_engine_without_sharing_ids_config_or_callbacks(monkeypatch):
    config = {}
    monkeypatch.setattr(hotkeys.config, "conf", config)
    monkeypatch.setattr(hotkeys.config, "save", lambda: None)
    window = Window()
    calls = []
    first = create(window, "feature_a", lambda: calls.append("a"))
    second = create(window, "feature_b", lambda: calls.append("b"))
    try:
        assert not set(first.ids.values()) & set(second.ids.values())
        first.apply("run", (11, "F1"))
        second.apply("run", (11, "F2"))
        original = window.registered.copy()
        with pytest.raises(ValueError, match="占用"):
            second.apply("run", (11, "F1"))
        assert window.registered == original
        assert config["feature_a"]["run_key"] == "F1"
        assert config["feature_b"]["run_key"] == "F2"
        for manager in (second, first):
            key_id = manager.ids["run"]
            window.handlers[key_id](SimpleNamespace(GetId=lambda: key_id))
        assert calls == ["b", "a"]
        first.close()
        assert second.ids["run"] in window.registered
        with pytest.raises(RuntimeError, match="关闭"):
            first.apply("run", (11, "F3"))
        third = create(window, "feature_c", lambda: None)
        try:
            first.close()  # A duplicate close must not release third's reused ID.
            fourth = create(window, "feature_d", lambda: None)
            try:
                assert not set(third.ids.values()) & set(fourth.ids.values())
            finally:
                fourth.close()
        finally:
            third.close()
    finally:
        first.close()
        second.close()


def test_new_feature_save_failure_removes_unsaved_keys(monkeypatch):
    config = {}
    monkeypatch.setattr(hotkeys.config, "conf", config)
    def fail():
        raise OSError("disk full")
    monkeypatch.setattr(hotkeys.config, "save", fail)
    window = Window()
    manager = create(window, "new_feature", lambda: None)
    try:
        with pytest.raises(OSError, match="disk full"):
            manager.apply("run", (11, "F1"))
        assert config == {"new_feature": {}}
        assert manager.current == {"run": None}
        assert not window.registered
    finally:
        manager.close()


def test_malformed_saved_modifiers_do_not_stop_application_startup(monkeypatch):
    monkeypatch.setattr(hotkeys.config, "conf", {
        "feature": {"run_key": "F1", "run_mods": "invalid"},
    })
    manager = create(Window(), "feature", lambda: None)
    try:
        assert manager.startup_errors
        assert not manager.registered
    finally:
        manager.close()


def test_home_feature_and_recorder_hotkeys_restore_together_from_existing_profile(tmp_path, monkeypatch):
    from bookworm import config
    from bookworm.config.spec import config_spec
    from bookworm import wechat_reader
    from bookworm.gui.book_viewer import BookViewerWindow

    monkeypatch.setattr(config, "config_path", lambda name: tmp_path / name)
    monkeypatch.setattr(config, "config_spec", StringIO(config_spec.getvalue()))
    monkeypatch.setattr(config, "conf", None)
    config.setup_config()
    assert "home_hotkeys" not in config.conf.config
    recorder_settings = dict(config.conf["recorder_hotkeys"])
    window = Window()
    calls = []
    window._on_home_hotkey = calls.append
    window._on_ebook_feature_hotkey = Mock()
    replay = Mock()
    monkeypatch.setattr(wechat_reader, "repeat_latest_message", replay)

    BookViewerWindow._setup_global_hotkeys(window)
    home = window._home_hotkeys
    feature = window._feature_hotkeys
    try:
        assert not home.registered
        assert not feature.registered
        assert feature.actions == (
            "wechat_repeat_latest", "open_local_ebook", "open_chapter_folder",
            "search_download_ebooks",
        )
        assert tuple(feature.action_labels[action] for action in feature.actions[1:]) == (
            "打开本地电子书", "打开分张电子书文件夹", "搜索并下载电子书...",
        )
        assert all(feature.current[action] is None for action in feature.actions[1:])
        assert not calls
        # Built-in services reload the profile after the main window creates the managers.
        config.conf.validate_and_write()
        forum_key = (hotkeys.wx.MOD_CONTROL | hotkeys.wx.MOD_ALT | hotkeys.wx.MOD_WIN, "Down")
        home.apply_all({**home.current, "forum": forum_key})
        home.apply("music", (11, "F9"))
        feature.apply("wechat_repeat_latest", (11, "F8"))
        feature.apply("open_local_ebook", (11, "F11"))
        with pytest.raises(ValueError, match="另一个操作"):
            feature.apply("open_chapter_folder", feature.current["open_local_ebook"])
        with pytest.raises(ValueError, match="占用"):
            home.apply("exit", feature.current["wechat_repeat_latest"])
        with pytest.raises(ValueError, match="占用"):
            feature.apply("wechat_repeat_latest", forum_key)
        with pytest.raises(ValueError, match="占用"):
            home.apply("exit", window._recorder_hotkeys.current["start"])
        with pytest.raises(ValueError, match="其他功能"):
            home.apply("exit", (hotkeys.wx.MOD_ALT, "F4"))
        with pytest.raises(ValueError, match="占用"):
            window._recorder_hotkeys.apply("start", forum_key)
        assert config.conf["recorder_hotkeys"] == recorder_settings
    finally:
        feature.close()
        home.close()
        window._recorder_hotkeys.close()

    config.setup_config()
    BookViewerWindow._setup_global_hotkeys(window)
    home = window._home_hotkeys
    feature = window._feature_hotkeys
    try:
        assert home.registered == {"forum", "music"}
        assert feature.registered == {"wechat_repeat_latest", "open_local_ebook"}
        assert feature.current["wechat_repeat_latest"] == (11, "F8")
        assert feature.current["open_local_ebook"] == (11, "F11")
        assert home.current["forum"] == forum_key
        assert window._recorder_hotkeys.registered == set(window._recorder_hotkeys.actions)
        for action in ("music", "forum"):
            key_id = home.ids[action]
            window.handlers[key_id](SimpleNamespace(GetId=lambda: key_id))
        assert calls == ["music", "forum"]
        key_id = feature.ids["wechat_repeat_latest"]
        window.handlers[key_id](SimpleNamespace(GetId=lambda: key_id))
        replay.assert_called_once_with()
        key_id = feature.ids["open_local_ebook"]
        window.handlers[key_id](SimpleNamespace(GetId=lambda: key_id))
        window._on_ebook_feature_hotkey.assert_called_once_with(0)
        home.apply("forum", None)
        assert home.registered == {"music"}
        assert config.conf["home_hotkeys"]["forum_key"] == ""
    finally:
        feature.close()
        home.close()
        window._recorder_hotkeys.close()
    assert not window.handlers
    assert not window.registered
