"""Open the bundled WeChat reader without starting monitoring at Bookworm startup."""

import ctypes
import os
import subprocess
import sys
from pathlib import Path

import wx

from bookworm import speech
from bookworm.feedback_sounds import play_cue


WINDOW_TITLE = "飞船消息朗读助手"
REPEAT_LATEST_MESSAGE_NAME = "Feichuan.WeChatReader.RepeatLatest.v1"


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


def repeat_latest_message():
    """Ask the already running assistant to replay its latest WeChat message without moving focus."""
    user32 = ctypes.windll.user32
    user32.FindWindowW.argtypes = (ctypes.c_wchar_p, ctypes.c_wchar_p)
    user32.FindWindowW.restype = ctypes.c_void_p
    user32.RegisterWindowMessageW.argtypes = (ctypes.c_wchar_p,)
    user32.RegisterWindowMessageW.restype = ctypes.c_uint
    user32.PostMessageW.argtypes = (ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t)
    user32.PostMessageW.restype = ctypes.c_int
    window = user32.FindWindowW(None, WINDOW_TITLE)
    if not window:
        speech.announce("微信消息朗读助手尚未启动。")
        return False
    message = user32.RegisterWindowMessageW(REPEAT_LATEST_MESSAGE_NAME)
    if not message or not user32.PostMessageW(window, message, 0, 0):
        speech.announce("未能请求重新朗读微信消息。")
        return False
    return True
