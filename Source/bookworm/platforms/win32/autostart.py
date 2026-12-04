"""Current-user Windows Startup shortcut for this edition of the toolbox."""
import sys
from pathlib import Path
from subprocess import list2cmdline
from tempfile import TemporaryDirectory

import pythoncom
from win32com.shell import shell, shellcon

from bookworm import config
from bookworm.runtime import CURRENT_PACKAGING_MODE, PackagingMode


def shortcut_path():
    names = {
        PackagingMode.Source: "飞船工具箱（源码测试版后台启动）.lnk",
        PackagingMode.Portable: "飞船工具箱（绿色版后台启动）.lnk",
        PackagingMode.Installed: "飞船工具箱（后台启动）.lnk",
    }
    folder = shell.SHGetFolderPath(0, shellcon.CSIDL_STARTUP, None, 0)
    return Path(folder) / names[CURRENT_PACKAGING_MODE]


def _write_shortcut(path):
    executable = Path(sys.executable)
    arguments = ["--start-in-tray"]
    directory = executable.parent
    if CURRENT_PACKAGING_MODE is PackagingMode.Source:
        executable = executable.with_name("pythonw.exe")
        launcher = Path(__file__).resolve().parents[3] / "run_source_test.pyw"
        arguments.insert(0, str(launcher))
        directory = launcher.parent
        if not launcher.is_file():
            raise FileNotFoundError(str(launcher))
    if not executable.is_file():
        raise FileNotFoundError(str(executable))
    link = pythoncom.CoCreateInstance(shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER,
                                      shell.IID_IShellLink)
    link.SetPath(str(executable))
    link.SetArguments(list2cmdline(arguments))
    link.SetWorkingDirectory(str(directory))
    link.SetDescription("登录 Windows 后在通知区域运行飞船工具箱")
    with TemporaryDirectory(dir=path.parent) as temporary:
        staged = Path(temporary) / path.name
        link.QueryInterface(pythoncom.IID_IPersistFile).Save(str(staged), True)
        staged.replace(path)


def set_enabled(enabled):
    path = shortcut_path()
    previous_link = path.read_bytes() if path.exists() else None
    section = config.conf["general"]
    previous_setting = section["start_on_login"]
    if enabled:
        _write_shortcut(path)
    else:
        path.unlink(missing_ok=True)
    section["start_on_login"] = enabled
    try:
        config.save()
    except Exception:
        section["start_on_login"] = previous_setting
        if previous_link is None:
            path.unlink(missing_ok=True)
        else:
            path.write_bytes(previous_link)
        raise
