from pathlib import Path
import os
from unittest.mock import Mock

from bookworm import lanzou_cloud


def test_source_launch_passes_toolbox_profile(monkeypatch):
    source = Path(lanzou_cloud.__file__).resolve().parents[1]
    client = source / "lanzou_cloud" / "publish" / "飞船蓝奏云.exe"
    launch = Mock()
    monkeypatch.setattr(lanzou_cloud.subprocess, "Popen", launch)
    monkeypatch.setenv("BOOKWORM_LANZOU_DATA", "unrelated-profile")
    lanzou_cloud.open_lanzou_cloud(None)
    args, kwargs = launch.call_args
    assert args == ([str(client)],)
    assert kwargs["cwd"] == client.parent
    assert Path(kwargs["env"]["BOOKWORM_LANZOU_DATA"]) == source / ".appdata" / "lanzou_cloud"


def test_source_launch_gives_client_the_toolbox_window(monkeypatch):
    launch = Mock()
    parent = Mock()
    parent.GetHandle.return_value = 12345
    monkeypatch.setattr(lanzou_cloud.subprocess, "Popen", launch)

    lanzou_cloud.open_lanzou_cloud(parent)

    env = launch.call_args.kwargs["env"]
    assert env["BOOKWORM_MAIN_WINDOW_HANDLE"] == "12345"
    assert env["BOOKWORM_MAIN_PROCESS_ID"] == str(os.getpid())


def test_failed_launch_reports_error_to_home_window(monkeypatch):
    dialog = Mock()
    parent = object()
    monkeypatch.setattr(lanzou_cloud.subprocess, "Popen", Mock(side_effect=FileNotFoundError("missing")))
    monkeypatch.setattr(lanzou_cloud.wx, "MessageBox", dialog)
    lanzou_cloud.open_lanzou_cloud(parent)
    assert "无法打开蓝奏云" in dialog.call_args.args[0]
    assert dialog.call_args.args[-1] is parent
