"""Opens the app: one helper, one window, and everything ends when the window closes."""
import asyncio
import hashlib
import http.client
import json
import logging
import os
import socket
import subprocess
import sys
import threading
import time
from logging.handlers import RotatingFileHandler

from . import windows
from .files import read_json, write_json
from .settings import Settings

TITLE = "My Voice App"
NEVER = {8880, 17493}  # often used by other local speech servers
GRACE = 6              # seconds without a window before closing, so a page refresh is harmless


def main():
    show = "--no-window" not in sys.argv
    try:
        settings = Settings()
    except Exception as error:
        windows.message(f"The app could not read its settings.\n\n{error}")
        return
    # pythonw has no output at all, which would crash libraries that print.
    log_file = settings.data / "helper.log"
    if sys.stdout is None or sys.stderr is None:
        sys.stdout = sys.stderr = open(settings.data / "helper-output.log", "w", encoding="utf-8", buffering=1)
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(message)s", handlers=[
        RotatingFileHandler(log_file, maxBytes=500_000, backupCount=1, encoding="utf-8")])

    runtime = settings.data / "running.json"
    name = "Local\\MyVoiceApp-" + hashlib.sha256(str(settings.data).lower().encode()).hexdigest()[:16]
    end = time.monotonic() + 45
    while True:
        claim = windows.claim(name)
        if claim:
            break
        if ask_running_copy(runtime):  # already open: show that window and leave
            windows.bring_to_front(TITLE)
            return
        if time.monotonic() > end:
            windows.message("The app is already running but is not answering. Restart the laptop and try again.")
            return
        time.sleep(0.4)
    try:
        run(settings, runtime, show)
    except Exception as error:
        logging.getLogger("voiceapp").exception("the helper failed")
        windows.message(f"The app could not start.\n\n{error}\n\nDetails are in {log_file}")
    os._exit(0)  # never leave a hidden process behind


def ask_running_copy(runtime):
    """True if a healthy copy answered and is showing its window."""
    known = read_json(runtime)
    if not isinstance(known, dict):
        return False
    try:
        headers = {"X-Voice-App": known["token"], "Content-Length": "0"}
        connection = http.client.HTTPConnection("127.0.0.1", known["port"], timeout=5)
        connection.request("GET", "/api/ping", headers=headers)
        answer = connection.getresponse()
        if answer.status != 200 or json.loads(answer.read())["closing"]:
            return False
        windows.user32.AllowSetForegroundWindow(-1)
        connection.request("POST", "/api/show", headers=headers)
        return connection.getresponse().status == 200
    except (OSError, ValueError, KeyError, http.client.HTTPException):
        return False


def free_socket(wanted=0):
    """The same port as last time if it is free, so Edge remembers that the microphone is allowed. Otherwise any free one.
    Reachable from this computer only."""
    kept = []
    try:
        while True:
            listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            try:
                listener.bind(("127.0.0.1", wanted))
            except OSError:
                listener.close()
                if not wanted:
                    raise
                wanted = 0
                continue
            if listener.getsockname()[1] not in NEVER:
                return listener
            kept.append(listener)
            wanted = 0
    finally:
        for listener in kept:
            listener.close()


class Window:
    def __init__(self, url, profile):
        self.url, self.profile = url, profile
        self.lock = threading.Lock()
        self.opened = -100

    def show(self):
        with self.lock:
            if windows.bring_to_front(TITLE) or time.monotonic() - self.opened < 12:
                return True
            browser = windows.edge()
            if not browser:
                raise RuntimeError("Microsoft Edge was not found on this computer.")
            subprocess.Popen([
                str(browser), f"--app={self.url}", f"--user-data-dir={self.profile}", "--window-size=1240,860",
                "--no-first-run", "--no-default-browser-check", "--disable-background-mode", "--disable-sync",
                "--disable-extensions", "--disable-background-networking", "--disable-component-update"],
                creationflags=subprocess.CREATE_NO_WINDOW)
            self.opened = time.monotonic()
            return True


def run(settings, runtime, show):
    import uvicorn
    from .server import create_app

    port_file = settings.data / "port.json"
    before = read_json(port_file, 0)
    listener = free_socket(before if type(before) is int and 1024 <= before <= 65535 else 0)
    port = listener.getsockname()[1]
    write_json(port_file, port)
    window = Window(f"http://127.0.0.1:{port}/", settings.data / "window")
    app = create_app(settings, port, window.show if show else lambda: False)
    server = uvicorn.Server(uvicorn.Config(app, log_config=None, access_log=False, timeout_graceful_shutdown=2))

    failure = []

    async def watch():
        try:
            await look_after_window()
        except Exception as error:  # for example Edge is missing: say so instead of staying hidden
            failure.append(error)
            app.state.closing = True
            server.should_exit = True

    async def look_after_window():
        """Close when the window has gone. A held-open connection is used because timers sleep when minimised."""
        while not server.started:
            await asyncio.sleep(0.05)
        app.state.loop = asyncio.get_running_loop()
        write_json(runtime, {"port": port, "token": app.state.token})
        if show:
            await asyncio.to_thread(window.show)
        begun, gone = time.monotonic(), None
        while not server.should_exit:
            await asyncio.sleep(1)
            present = bool(app.state.listeners) or (show and windows.find_window(TITLE) is not None)
            if present or (app.state.last_seen is None and time.monotonic() - begun < 90):
                gone = None
                continue
            gone = gone or time.monotonic()
            if time.monotonic() - gone >= GRACE:
                app.state.closing = True
                await asyncio.to_thread(app.state.jobs.close)
                server.should_exit = True

    async def serve():
        watcher = asyncio.create_task(watch())
        await server.serve(sockets=[listener])
        watcher.cancel()

    try:
        asyncio.run(serve())
    finally:
        app.state.jobs.close()
        runtime.unlink(missing_ok=True)
    if failure:
        raise failure[0]
