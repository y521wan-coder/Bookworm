"""Launch the toolbox copy of the accessible Lanzou client on demand."""

import os
import subprocess
import sys
from pathlib import Path

import wx

from bookworm.paths import data_path


def client_executable():
    if getattr(sys, "frozen", False):
        directory = Path(sys._MEIPASS) / "lanzou_cloud"
    else:
        directory = Path(__file__).resolve().parents[1] / "lanzou_cloud" / "publish"
    return directory / "飞船蓝奏云.exe"


def open_lanzou_cloud(parent):
    executable = client_executable()
    try:
        env = os.environ.copy()
        env.pop("BOOKWORM_MAIN_WINDOW_HANDLE", None)
        env.pop("BOOKWORM_MAIN_PROCESS_ID", None)
        env["BOOKWORM_LANZOU_DATA"] = str(data_path("lanzou_cloud"))
        get_handle = getattr(parent, "GetHandle", None)
        if callable(get_handle) and (handle := get_handle()):
            env["BOOKWORM_MAIN_WINDOW_HANDLE"] = str(handle)
            env["BOOKWORM_MAIN_PROCESS_ID"] = str(os.getpid())
        subprocess.Popen(
            [str(executable)],
            cwd=executable.parent,
            env=env,
        )
    except OSError as error:
        wx.MessageBox(f"无法打开蓝奏云：{error}", "飞船蓝奏云", wx.OK | wx.ICON_ERROR, parent)
