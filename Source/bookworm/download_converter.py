"""Open the bundled downloader on demand."""

import os
import subprocess
import sys
from pathlib import Path

import wx

from bookworm.feedback_sounds import custom_path, enabled_settings_path

def downloader_executable():
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "download_converter" / "飞船下载转换工具.exe"
    return Path(__file__).resolve().parents[1] / "download_converter" / "publish" / "飞船下载转换工具.exe"


def open_download_converter(parent):
    executable = downloader_executable()
    if not executable.is_file():
        wx.MessageBox("飞船下载工具组件缺失。请使用完整的飞船工具箱绿色版文件夹。", "飞船下载工具", wx.OK | wx.ICON_ERROR, parent)
        return
    try:
        env = os.environ.copy()
        env["BOOKWORM_DOWNLOAD_COMPLETE_WAV"] = str(custom_path("downloader_complete"))
        env["BOOKWORM_DOWNLOAD_FAILURE_WAV"] = str(custom_path("downloader_failure"))
        env["BOOKWORM_SOUND_SETTINGS"] = str(enabled_settings_path())
        env.pop("BOOKWORM_MAIN_WINDOW_HANDLE", None)
        env.pop("BOOKWORM_MAIN_PROCESS_ID", None)
        get_handle = getattr(parent, "GetHandle", None)
        if callable(get_handle) and (handle := get_handle()):
            env["BOOKWORM_MAIN_WINDOW_HANDLE"] = str(handle)
            env["BOOKWORM_MAIN_PROCESS_ID"] = str(os.getpid())
        subprocess.Popen([str(executable)], cwd=str(executable.parent), env=env)
    except OSError as error:
        wx.MessageBox(f"无法打开飞船下载工具：{error}", "飞船下载工具", wx.OK | wx.ICON_ERROR, parent)
