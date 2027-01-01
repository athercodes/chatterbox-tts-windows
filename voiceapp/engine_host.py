"""Runs the worker process. At most one exists, so at most one model is ever in memory."""
import json
import logging
import os
import subprocess
import sys
import threading
import time

from .files import Problem
from .settings import APP

log = logging.getLogger("voiceapp")


class Stopped(Exception):
    pass


class EngineHost:
    def __init__(self, log_file):
        self.log_file = log_file
        self.process = None
        self.engine_id = None
        self.loaded = False
        self.last_id = 0
        self.answers = {}
        self.news = threading.Condition()

    def is_ready(self, engine_id):
        return self.loaded and self.engine_id == engine_id and self._alive()

    def _alive(self):
        return self.process is not None and self.process.poll() is None

    def close(self):
        process, self.process = self.process, None
        self.engine_id, self.loaded = None, False
        if process:
            try:
                process.stdin.close()  # the worker leaves by itself when its input closes
            except OSError:
                pass
            try:
                process.wait(3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(10)

    def _start(self, engine):
        self.close()
        python = sys.executable.replace("pythonw.exe", "python.exe")
        with open(self.log_file, "ab") as errors:
            self.process = subprocess.Popen(
                [python, "-u", "-m", "voiceapp.worker"], cwd=APP, stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=errors, text=True, encoding="utf-8",
                env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"},
                # no console window; slightly lower priority so the laptop stays usable
                creationflags=subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS)
        self.engine_id = engine.id
        self.answers = {}
        threading.Thread(target=self._listen, args=(self.process,), daemon=True).start()
        self.load_id = self._send(do="load", connector=engine.connector, folder=str(engine.folder))

    def _listen(self, process):
        try:
            for line in process.stdout:
                answer = json.loads(line)
                with self.news:
                    if process is self.process:
                        self.answers[answer["id"]] = answer
                    self.news.notify_all()
        except (OSError, ValueError):
            log.exception("lost the worker")
        finally:
            process.stdout.close()
        with self.news:
            self.news.notify_all()

    def _send(self, **command):
        self.last_id += 1
        command["id"] = self.last_id
        self._write(command)
        return self.last_id

    def _write(self, command):
        try:
            self.process.stdin.write(json.dumps(command) + "\n")
            self.process.stdin.flush()
        except (OSError, ValueError):
            pass  # noticed by _wait

    def _wait(self, number, stop, can_leave):
        """Wait for an answer. When stopping, loading may be left to finish; speaking is cut short."""
        asked = None
        while True:
            with self.news:
                if number not in self.answers and self._alive():
                    self.news.wait(0.25)
                answer = self.answers.pop(number, None)
            if answer:
                return answer
            if not self._alive():
                self.close()
                raise Problem("The voice model stopped unexpectedly. This usually means the laptop ran "
                              "out of memory. Close some other programs, then press Resume.")
            if stop.is_set():
                if can_leave:
                    raise Stopped
                if asked is None:
                    asked = time.monotonic()
                    self._write({"do": "stop", "id": number})
                elif time.monotonic() - asked > 15:
                    self.close()
                    raise Stopped

    def ensure(self, engine, stop):
        if not self._alive() or self.engine_id != engine.id:
            self._start(engine)
        if not self.loaded:
            answer = self._wait(self.load_id, stop, can_leave=True)
            if "error" in answer:
                self.close()
                if "memory" in answer["error"].lower() or "1455" in answer["error"]:
                    raise Problem("There was not enough free memory to load this model. Close some other "
                                  "programs, then press Resume.")
                raise Problem(f"The model could not be loaded. Details: {answer['error']}")
            self.loaded = True

    def speak(self, text, settings, voice, out, stop, recording=None):
        number = self._send(do="speak", text=text, settings=settings, voice=voice, out=str(out),
                            recording=recording and str(recording))
        answer = self._wait(number, stop, can_leave=False)
        if answer.get("stopped"):
            raise Stopped
        if "error" in answer:
            raise RuntimeError(answer["error"])
        return answer["seconds"]
