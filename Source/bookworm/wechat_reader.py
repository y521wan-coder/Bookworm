"""Open the bundled WeChat reader without starting monitoring at Bookworm startup."""

import ctypes
import os
import subprocess
import sys
from pathlib import Path

import wx

from bookworm.feedback_sounds import play_cue


WINDOW_TITLE = "飞船消息朗读助手"


def reader_executable():
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "wechat_reader" / "WeChatMessageReaderAssistant.exe"
    return Path(__file__).resolve().parents[1] / "wechat_reader" / "publish" / "WeChatMessageReaderAssistant.exe"


def open_wechat_reader(parent):
    user32 = ctypes.windll.user32
    window = user32.FindWindowW(None, WINDOW_TITLE)
    if window:
        # It is already monitoring in the tray; keep the reader in the foreground.
        return
    executable = reader_executable()
    if not executable.is_file():
        wx.MessageBox(
            "飞船消息朗读助手组件缺失。请使用完整的飞船工具箱绿色版文件夹重新构建或解压。",
            WINDOW_TITLE,
            wx.OK | wx.ICON_ERROR,
            parent,
        )
        return
    try:
        subprocess.Popen(
            [
                str(executable),
                f"--bookworm-parent-pid={os.getpid()}",
                f"--bookworm-window={parent.GetHandle()}",
                "--bookworm-background",
            ],
            cwd=str(executable.parent),
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        play_cue("wechat_started")
    except OSError as error:
        wx.MessageBox(f"无法打开飞船消息朗读助手：{error}", WINDOW_TITLE, wx.OK | wx.ICON_ERROR, parent)
