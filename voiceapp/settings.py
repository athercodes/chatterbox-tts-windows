"""Every personal path lives in settings.json. Nothing else in the code knows where things are."""
import importlib
import json
import os
from pathlib import Path

APP = Path(__file__).resolve().parent.parent


class Settings:
    def __init__(self, file=None):
        chosen = file or os.environ.get("VOICEAPP_SETTINGS") or APP / "settings.json"
        self.file = Path(chosen).resolve()
        source = self.file if self.file.exists() else APP / "settings.example.json"
        try:
            values = json.loads(source.read_text(encoding="utf-8-sig"))
        except ValueError as error:
            raise ValueError(f"{source} has a typing mistake in it: {error}") from error
        base = source.parent
        self.voices = (base / values["voices_folder"]).resolve()
        self.results = (base / values["results_folder"]).resolve()
        self.data = (base / values["data_folder"]).resolve()
        self.jobs = self.data / "jobs"
        self.engines = {}
        for entry in values["engines"]:
            engine = load_connector(entry["connector"], (base / entry["folder"]).resolve())
            self.engines[engine.id] = engine
        self.changer = next((load_connector(e.changer, e.folder) for e in self.engines.values() if e.changer), None)
        # Optional: a Python with faster-whisper, used offline to find where each word is. Without it, positions are estimated.
        listener = values.get("listener")
        self.listener = None
        if isinstance(listener, dict) and listener.get("python"):
            self.listener = {**listener, "python": str((base / os.path.expandvars(listener["python"])).resolve())}
        for folder in (self.voices, self.results, self.jobs):
            folder.mkdir(parents=True, exist_ok=True)


def load_connector(name, folder):
    """'package.module:Class' -> an engine object. This does not load the model."""
    module, cls = name.split(":")
    engine = getattr(importlib.import_module(module), cls)(folder)
    engine.connector = name
    return engine
