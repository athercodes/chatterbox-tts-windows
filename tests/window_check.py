"""Opens the real desktop shortcut twice, closes the window, and checks nothing is left behind.

python tests/window_check.py        (opens a window on the screen for a few seconds)
"""
import ctypes
import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from voiceapp import windows
from voiceapp.launcher import TITLE
from voiceapp.settings import Settings


def ours():
    """Python processes running this app, and Edge processes using its private profile."""
    text = subprocess.run(["powershell", "-NoProfile", "-Command",
        "Get-CimInstance Win32_Process | Where-Object { ($_.Name -eq 'pythonw.exe' -and $_.CommandLine -like '*start.pyw*') -or $_.CommandLine -like "
        "'*voiceapp.worker*' -or $_.CommandLine -like '*voiceapp\\listener.py*' -or $_.CommandLine -like '*" + str(Settings().data / "window") + "*' } | "
        "ForEach-Object { \"$($_.ProcessId) $($_.Name)\" }"], capture_output=True, text=True).stdout
    return [line for line in text.splitlines() if line.strip() and "powershell" not in line]


def windows_open():
    count = 0

    @windows.ENUM
    def look(handle, _):
        nonlocal count
        text = ctypes.create_unicode_buffer(200)
        windows.user32.GetWindowTextW(handle, text, 200)
        count += bool(text.value == TITLE and windows.user32.IsWindowVisible(handle))
        return True
    windows.user32.EnumWindows(look, 0)
    return count


def until(test, seconds):
    begun = time.time()
    while not test():
        if time.time() - begun > seconds:
            return None
        time.sleep(0.1)
    return round(time.time() - begun, 1)


link = next(p for p in (Path(os.environ["USERPROFILE"]) / d / "My Voice App.lnk" for d in ("Desktop", "OneDrive/Desktop"))
            if p.exists())
runtime = Settings().data / "running.json"
if windows.find_window(TITLE):
    sys.exit("The app is open. Close it first.")
os.startfile(link)
time.sleep(0.3)
os.startfile(link)  # an impatient double double-click
print("window appeared after", until(lambda: windows.find_window(TITLE), 40), "s")
time.sleep(6)
os.startfile(link)
time.sleep(4)
print("windows open:", windows_open(), "(should be 1)")
print("helpers:", [p for p in ours() if "python" in p], "(one pythonw plus its Windows stub = 2)")
port = json.loads(runtime.read_text())["port"]
lines = [l.split()[1] for l in subprocess.run(["netstat", "-ano"], capture_output=True, text=True).stdout.splitlines()
         if f":{port} " in l and "LISTENING" in l]
print("listening on", lines)
windows.user32.PostMessageW(windows.find_window(TITLE), 0x10, 0, 0)  # the same as clicking X
print("window closed after", until(lambda: not windows.find_window(TITLE), 10), "s")
print("everything gone after", until(lambda: not ours(), 25), "s; left:", ours())
print("running.json removed:", not runtime.exists())
