"""Machine-wide GUI ownership and same-desktop file association delivery."""

import ctypes
import time
from contextlib import contextmanager

import pywintypes
import win32api
import win32con
import win32event
import win32gui
import winerror


MUTEX_NAME = r"Global\bookworm.a11y.reader.main"
WINDOW_CLASS = "Bookworm.FileLauncher.1"
MAX_ARGUMENT_BYTES = 128 * 1024


@contextmanager
def claim_instance(name=MUTEX_NAME, timeout_ms=0):
    try:
        mutex = win32event.CreateMutex(None, False, name)
    except pywintypes.error as error:
        if error.winerror != winerror.ERROR_ACCESS_DENIED:
            raise
        # An instance in another Windows account may deny access to its mutex.
        yield False
        return

    owned = False
    try:
        result = win32event.WaitForSingleObject(mutex, timeout_ms)
        owned = result in (win32event.WAIT_OBJECT_0, win32event.WAIT_ABANDONED)
        yield owned
    finally:
        if owned:
            win32event.ReleaseMutex(mutex)
        mutex.Close()


class CopyData(ctypes.Structure):
    _fields_ = [
        ("tag", ctypes.c_size_t),
        ("size", ctypes.c_uint32),
        ("data", ctypes.c_void_p),
    ]


@contextmanager
def receive_open_requests(on_open, window_class=WINDOW_CLASS):
    def receive(hwnd, message, wparam, lparam):
        if message != win32con.WM_COPYDATA:
            return win32gui.DefWindowProc(hwnd, message, wparam, lparam)
        if not lparam:
            return 0
        packet = CopyData.from_address(lparam)
        if packet.tag != 1 or not packet.data or not 0 < packet.size <= MAX_ARGUMENT_BYTES:
            return 0
        try:
            argument = ctypes.string_at(packet.data, packet.size).decode("utf-16-le")
        except UnicodeDecodeError:
            return 0
        if "\0" in argument:
            return 0
        on_open(argument)
        return 1

    instance = win32api.GetModuleHandle(None)
    wc = win32gui.WNDCLASS()
    wc.lpszClassName = window_class
    wc.hInstance = instance
    wc.lpfnWndProc = receive
    atom = win32gui.RegisterClass(wc)
    try:
        hwnd = win32gui.CreateWindow(
            atom, "", 0, 0, 0, 0, 0, win32con.HWND_MESSAGE, 0, instance, None
        )
        try:
            yield
        finally:
            win32gui.DestroyWindow(hwnd)
    finally:
        win32gui.UnregisterClass(atom, instance)


def forward_open_request(argument, window_class=WINDOW_CLASS, timeout=15):
    payload = argument.encode("utf-16-le")
    if not 0 < len(payload) <= MAX_ARGUMENT_BYTES:
        return False
    buffer = ctypes.create_string_buffer(payload)
    packet = CopyData(1, len(payload), ctypes.addressof(buffer))
    deadline = time.monotonic() + timeout
    while True:
        hwnd = win32gui.FindWindowEx(win32con.HWND_MESSAGE, 0, window_class, None)
        if hwnd:
            try:
                _, accepted = win32gui.SendMessageTimeout(
                    hwnd, win32con.WM_COPYDATA, 0, ctypes.addressof(packet),
                    win32con.SMTO_ABORTIFHUNG, max(1, int((deadline - time.monotonic()) * 1000)),
                )
            except pywintypes.error:
                return False
            return bool(accepted)
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)


def notify_duplicate(file_requested=False):
    message = "飞船工具箱已在运行。"
    if file_requested:
        message += "请在已打开的工具箱中打开文件。"
    else:
        message += "按确定关闭此提示。"
    flags = win32con.MB_OK | win32con.MB_ICONINFORMATION | win32con.MB_SETFOREGROUND
    win32api.MessageBox(0, message, "飞船工具箱", flags)
