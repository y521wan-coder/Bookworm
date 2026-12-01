"""Launch the current source tree for quick manual testing."""

import multiprocessing
import os
import sys
import traceback
from pathlib import Path


if __name__ == "__main__":
    source_dir = Path(__file__).resolve().parent
    os.chdir(source_dir)
    startup_log = source_dir / ".appdata" / "logs" / "source_startup.log"
    startup_log.parent.mkdir(parents=True, exist_ok=True)
    with startup_log.open("a", encoding="utf-8") as log:
        # pythonw.exe has no console streams. Several source-mode startup paths
        # expect them to exist, unlike the frozen executable's wx redirection.
        if sys.stdout is None:
            sys.stdout = log
        if sys.stderr is None:
            sys.stderr = log
        try:
            multiprocessing.freeze_support()
            from bookworm import bookworm

            bookworm.main()
        except BaseException as exc:
            if not isinstance(exc, SystemExit) or exc.code not in (None, 0):
                traceback.print_exc(file=log)
                log.flush()
                try:
                    import wx

                    wx.SafeShowMessage(
                        "飞船工具箱源码测试版启动失败",
                        f"错误详情已保存到：\n{startup_log}",
                    )
                except Exception:
                    pass
            raise
