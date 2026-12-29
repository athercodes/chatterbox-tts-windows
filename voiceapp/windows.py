"""Small pieces of Windows: window finding, Recycle Bin, power, memory, single copy."""
import ctypes
import os
import subprocess
from ctypes import wintypes
from pathlib import Path

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)

ENUM = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.EnumWindows.argtypes = [ENUM, wintypes.LPARAM]
user32.GetWindowTextW.argtypes = user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.IsWindowVisible.argtypes = user32.IsIconic.argtypes = [wintypes.HWND]
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.CreateMutexW.restype = wintypes.HANDLE
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]


def find_window(title):
    """The app's Edge window. In app mode its title is exactly the page title."""
    found = []

    @ENUM
    def look(handle, _):
        if user32.IsWindowVisible(handle):
            text, name = ctypes.create_unicode_buffer(200), ctypes.create_unicode_buffer(100)
            user32.GetWindowTextW(handle, text, 200)
            user32.GetClassNameW(handle, name, 100)
            if text.value == title and name.value.startswith("Chrome_WidgetWin"):
                found.append(handle)
                return False
        return True
    user32.EnumWindows(look, 0)
    return found[0] if found else None


def bring_to_front(title):
    handle = find_window(title)
    if handle is None:
        return False
    if user32.IsIconic(handle):
        user32.ShowWindow(handle, 9)  # restore from the taskbar
    user32.SetForegroundWindow(handle)
    return True


def claim(name):
    """Hold a system-wide name. Returns None if another copy already holds it."""
    ctypes.set_last_error(0)
    handle = kernel32.CreateMutexW(None, False, name)
    if ctypes.get_last_error() == 183 or not handle:  # ERROR_ALREADY_EXISTS
        if handle:
            kernel32.CloseHandle(handle)
        return None
    return handle


def message(text, title="My Voice App"):
    user32.MessageBoxW(None, text, title, 0x10 | 0x10000)


class _FileOperation(ctypes.Structure):
    _fields_ = [("hwnd", wintypes.HWND), ("func", wintypes.UINT), ("source", ctypes.c_void_p),
                ("target", ctypes.c_void_p), ("flags", ctypes.c_uint16), ("aborted", wintypes.BOOL),
                ("mappings", ctypes.c_void_p), ("title", ctypes.c_void_p)]


def recycle(*paths):
    """Move files or folders to the Recycle Bin."""
    paths = [str(Path(path).resolve()) for path in paths if Path(path).exists()]
    if not paths:
        return
    names = ctypes.create_unicode_buffer("\0".join(paths) + "\0")
    # undo allowed, no questions, no progress window, no error window, warn if it can't be undone
    job = _FileOperation(None, 3, ctypes.addressof(names), None, 0x40 | 0x10 | 0x4 | 0x400 | 0x4000,
                         False, None, None)
    code = shell32.SHFileOperationW(ctypes.byref(job))
    if code or job.aborted or any(Path(path).exists() for path in paths):
        raise OSError("Windows could not move the file to the Recycle Bin. It may be open in another program.")


class _Power(ctypes.Structure):
    _fields_ = [("ac", ctypes.c_ubyte), ("flag", ctypes.c_ubyte), ("percent", ctypes.c_ubyte),
                ("saver", ctypes.c_ubyte), ("left", wintypes.DWORD), ("full", wintypes.DWORD)]


def power():
    status = _Power()
    kernel32.GetSystemPowerStatus(ctypes.byref(status))
    return {"plugged_in": status.ac != 0, "percent": status.percent if status.percent <= 100 else None}


class _Memory(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("load", wintypes.DWORD)] + [
        (name, ctypes.c_ulonglong) for name in ("total", "free", "tp", "fp", "tv", "fv", "ev")]


def free_memory_gb():
    status = _Memory()
    status.size = ctypes.sizeof(status)
    kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
    return status.free / 1024 ** 3


def keep_awake(on):
    """Stop the laptop going to sleep by itself while a job runs (applies to the calling thread)."""
    kernel32.SetThreadExecutionState(0x80000000 | (0x1 if on else 0))


def show_in_folder(path):
    subprocess.Popen(f'explorer /select,"{path}"')


def edge():
    for base in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        path = Path(os.environ.get(base, "C:\\")) / "Microsoft/Edge/Application/msedge.exe"
        if path.is_file():
            return path
    return None
