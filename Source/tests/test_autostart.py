import sys
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows login startup")


def test_source_shortcut_settings_and_removal(tmp_path, monkeypatch):
    import pythoncom
    from win32com.shell import shell
    from win32api import CommandLineToArgv
    from bookworm import config
    from bookworm.config.spec import config_spec
    from bookworm.platforms.win32 import autostart

    monkeypatch.setattr(shell, "SHGetFolderPath", lambda *args: str(tmp_path))
    monkeypatch.setattr(config, "config_path", lambda name: tmp_path / name)
    monkeypatch.setattr(config, "config_spec", StringIO(config_spec.getvalue()))
    monkeypatch.setattr(config, "conf", config.ConfigProvider())
    shortcut = autostart.shortcut_path()
    assert not shortcut.exists()
    assert not config.conf["general"]["start_on_login"]
    autostart.set_enabled(True)
    link = pythoncom.CoCreateInstance(shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER,
                                      shell.IID_IShellLink)
    link.QueryInterface(pythoncom.IID_IPersistFile).Load(str(shortcut))
    launcher = Path(__file__).resolve().parents[1] / "run_source_test.pyw"
    assert Path(link.GetPath(shell.SLGP_RAWPATH)[0]) == Path(sys.executable).with_name("pythonw.exe")
    assert CommandLineToArgv("app " + link.GetArguments())[1:] == [str(launcher), "--start-in-tray"]
    assert Path(link.GetWorkingDirectory()) == launcher.parent
    config.conf.validate_and_write()
    assert config.conf["general"]["start_on_login"]

    with monkeypatch.context() as patch:
        patch.setattr(config, "save", Mock(side_effect=OSError("disk full")))
        old_link = shortcut.read_bytes()
        with pytest.raises(OSError, match="disk full"):
            autostart.set_enabled(False)
        assert shortcut.read_bytes() == old_link
        assert config.conf["general"]["start_on_login"]
    autostart.set_enabled(False)
    assert not shortcut.exists()
    config.conf.validate_and_write()
    assert not config.conf["general"]["start_on_login"]


def test_general_settings_only_change_startup_when_applied(monkeypatch, tmp_path):
    from bookworm.gui import settings

    panel = settings.GeneralPanel.__new__(settings.GeneralPanel)
    panel.startup_checkbox = Mock()
    panel.languageChoice = Mock()
    panel.languageChoice.GetSelection.return_value = settings.wx.NOT_FOUND
    panel.config = {"start_on_login": False}
    change = Mock()
    monkeypatch.setattr(settings.autostart, "shortcut_path", lambda: tmp_path / "startup.lnk")
    monkeypatch.setattr(settings.autostart, "set_enabled", change)
    monkeypatch.setattr(settings.SettingsPanel, "reconcile", Mock())
    reconcile = settings.GeneralPanel.reconcile
    reconcile(panel, settings.ReconciliationStrategies.load)
    panel.startup_checkbox.SetValue.assert_called_once_with(False)
    change.assert_not_called()
    panel.startup_checkbox.GetValue.return_value = True
    reconcile(panel, settings.ReconciliationStrategies.save)
    reconcile(panel, settings.ReconciliationStrategies.save)
    change.assert_called_once_with(True)
    panel.startup_checkbox.GetValue.return_value = False
    reconcile(panel, settings.ReconciliationStrategies.save)
    change.assert_called_with(False)


@pytest.mark.parametrize("background", [False, True])
def test_startup_initializes_services_and_chooses_window_visibility(monkeypatch, background):
    from contextlib import nullcontext
    from bookworm import bootstrap
    from bookworm.platforms.win32 import single_instance

    app = Mock()
    frame = Mock()
    monkeypatch.setattr(bootstrap.appinfo, "args", SimpleNamespace(debug=False, start_in_tray=background))
    monkeypatch.setattr(bootstrap.appinfo, "debug", False)
    monkeypatch.setattr(bootstrap, "BookwormApp", Mock(return_value=app))
    monkeypatch.setattr(bootstrap, "BookViewerWindow", Mock(return_value=frame))
    for name in ("configure_logger", "log_diagnostic_info", "setupSubsystems", "ServiceHandler",
                 "app_starting", "app_started", "app_window_shown", "app_shuttingdown", "logs_path"):
        monkeypatch.setattr(bootstrap, name, Mock())
    bootstrap.logs_path.return_value = "test.log"
    monkeypatch.setattr(single_instance, "receive_open_requests", lambda callback: nullcontext())
    bootstrap._run_gui()
    app.service_handler.register_builtin_services.assert_called_once_with()
    app.MainLoop.assert_called_once_with()
    if background:
        frame.hide_to_tray.assert_called_once_with()
        frame.show_main_window.assert_not_called()
        bootstrap.app_window_shown.send.assert_not_called()
    else:
        frame.show_main_window.assert_called_once_with()
        frame.hide_to_tray.assert_not_called()
        bootstrap.app_window_shown.send.assert_called_once_with(frame)
