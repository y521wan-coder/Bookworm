"""Open the bundled downloader on demand."""

import subprocess
import sys
from pathlib import Path

import wx


def downloader_executable():
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "download_converter" / "飞船下载转换工具.exe"
    return Path(__file__).resolve().parents[1] / "download_converter" / "publish" / "飞船下载转换工具.exe"


def open_download_converter(parent):
    executable = downloader_executable()
    if not executable.is_file():
        wx.MessageBox("飞船下载工具组件缺失。请使用完整的飞船阅读绿色版文件夹。", "飞船下载工具", wx.OK | wx.ICON_ERROR, parent)
        return
    try:
        subprocess.Popen([str(executable)], cwd=str(executable.parent))
    except OSError as error:
        wx.MessageBox(f"无法打开飞船下载工具：{error}", "飞船下载工具", wx.OK | wx.ICON_ERROR, parent)
