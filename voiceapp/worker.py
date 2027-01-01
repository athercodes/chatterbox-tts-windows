"""The worker process. It holds one model and turns one sentence at a time into a sound file.

It talks to the helper in lines of JSON. When the helper goes away, so does the worker.
"""
import ctypes
import json
import logging
import msvcrt
import os
import sys
import threading
import warnings
from pathlib import Path


def main():
    # Libraries print to stdout, so keep a private copy for messages and send the rest to the log.
    out = os.fdopen(os.dup(1), "w", encoding="utf-8", buffering=1)
    os.dup2(2, 1)
    # Same for stdin. If a library looks at it while listen() is waiting on it, Windows blocks forever.
    commands_in = os.fdopen(os.dup(0), "r", encoding="utf-8")
    os.dup2(os.open(os.devnull, os.O_RDONLY), 0)
    ctypes.windll.kernel32.SetStdHandle(ctypes.c_ulong(-10), ctypes.c_void_p(msvcrt.get_osfhandle(0)))
    sys.stdout = sys.stderr
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", TQDM_DISABLE="1")
    warnings.filterwarnings("ignore")
    logging.getLogger("transformers").setLevel(logging.ERROR)
    from .engines.base import Stopped
    from .settings import load_connector

    commands, ready = [], threading.Condition()
    state = {"current": 0, "stop": 0}

    def listen():
        for line in commands_in:
            command = json.loads(line)
            if command["do"] == "stop":
                state["stop"] = max(state["stop"], command["id"])
                continue
            with ready:
                commands.append(command)
                ready.notify()
        os._exit(0)  # the helper has gone

    threading.Thread(target=listen, daemon=True).start()

    def check_stop():
        if state["current"] <= state["stop"]:
            raise Stopped

    engine = None
    while True:
        with ready:
            while not commands:
                ready.wait()
            command = commands.pop(0)
        answer = {"id": command["id"]}
        state["current"] = command["id"]
        try:
            if command["do"] == "load":
                import soundfile  # noqa: F401  (load everything slow now)
                engine = load_connector(command["connector"], Path(command["folder"]))
                engine.load(check_stop)
            else:
                import numpy as np
                import soundfile as sf
                check_stop()
                if command.get("recording"):
                    audio, rate = engine.change(command["recording"], command["voice"])
                else:
                    audio, rate = engine.speak(command["text"], command["settings"], command["voice"])
                check_stop()
                audio = np.clip(np.nan_to_num(np.asarray(audio, dtype="float32")), -1, 1)
                if not len(audio):
                    raise RuntimeError("The model returned no sound.")
                # Complete the file under another name first; a half-written one is never used.
                temporary = command["out"] + ".new"
                with open(temporary, "wb") as file:
                    sf.write(file, audio, rate, format="WAV", subtype="PCM_16")
                    file.flush()
                    os.fsync(file.fileno())
                os.replace(temporary, command["out"])
                answer["seconds"] = len(audio) / rate
        except Stopped:
            answer["stopped"] = True
        except BaseException as error:  # report everything, keep the worker alive
            logging.exception("worker problem")
            answer["error"] = f"{type(error).__name__}: {error}"[:500]
        out.write(json.dumps(answer) + "\n")


if __name__ == "__main__":
    main()
