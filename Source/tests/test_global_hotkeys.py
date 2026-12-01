from types import SimpleNamespace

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
