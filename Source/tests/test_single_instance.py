import multiprocessing
import sys
import uuid
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows GUI ownership")


def _hold_instance(name, window_class, ready, stop, received):
    import win32gui
    from bookworm.platforms.win32.single_instance import claim_instance, receive_open_requests

    with claim_instance(name) as owned:
        assert owned
        with receive_open_requests(received.put, window_class):
            ready.set()
            while not stop.wait(0.01):
                win32gui.PumpWaitingMessages()


def test_windows_process_exclusion_and_file_delivery():
    from bookworm.platforms.win32.single_instance import claim_instance, forward_open_request

    ctx = multiprocessing.get_context("spawn")
    window_class = "Bookworm.Test." + uuid.uuid4().hex
    name = "Global\\" + window_class
    ready, stop, received = ctx.Event(), ctx.Event(), ctx.Queue()
    child = ctx.Process(target=_hold_instance, args=(name, window_class, ready, stop, received))
    child.start()
    try:
        assert ready.wait(15)
        with claim_instance(name) as owned:
            assert not owned
        filename = r"C:\测试目录\第二本书.epub"
        assert forward_open_request(filename, window_class)
        assert received.get(timeout=3) == filename
    finally:
        stop.set()
        child.join(5)
        if child.is_alive():
            child.kill()
            child.join()
    assert child.exitcode == 0
    with claim_instance(name) as owned:
        assert owned


@pytest.mark.parametrize("start_in_tray", [False, True])
def test_duplicate_shortcut_only_shows_notice_for_manual_launch(monkeypatch, start_in_tray):
    from contextlib import nullcontext
    from bookworm import bootstrap
    from bookworm.platforms.win32 import single_instance

    monkeypatch.setattr(bootstrap, "handle_app_commandline_args", lambda: None)
    monkeypatch.setattr(bootstrap.appinfo, "command_line_mode", None)
    monkeypatch.setattr(bootstrap.appinfo, "args", SimpleNamespace(subcommand_cls=None, start_in_tray=start_in_tray))
    monkeypatch.setattr(single_instance, "claim_instance", lambda **kw: nullcontext(False))
    notice, gui = Mock(), Mock()
    monkeypatch.setattr(single_instance, "notify_duplicate", notice)
    monkeypatch.setattr(bootstrap, "_run_gui", gui)
    bootstrap.init_app_and_run_main_loop()
    if start_in_tray:
        notice.assert_not_called()
    else:
        notice.assert_called_once_with(file_requested=False)
    gui.assert_not_called()
