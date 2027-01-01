"""Voice samples: list, check, save, rename, delete."""
import json
import logging
import os
import threading
import time

from . import windows
from .files import Problem, clean_name, patiently, place_without_overwriting, write_json

SOUND_FILES = (".wav", ".mp3")
KEEP_SECONDS = 30
BUILT_IN = "built-in"
DETAILS = "voices.json"  # optional details about the samples, kept beside them
TEXT_FIELDS = ("name", "category", "gender", "accent", "description", "sample_path", "source", "licence", "credit")

log = logging.getLogger("voiceapp")


def _text(value):
    return value.encode("utf-8", "replace").decode("utf-8").strip() if isinstance(value, str) else ""


def _clean(entry):
    """Only known fields of the right kind, or None. A hand-edited file must never break the list."""
    if not isinstance(entry, dict):
        return None
    info = {key: _text(entry.get(key)) for key in TEXT_FIELDS}
    if not info["category"] or not info["gender"]:
        return None
    tags, scores = entry.get("tags"), entry.get("scores")
    info["tags"] = [_text(tag) for tag in tags if _text(tag)] if isinstance(tags, list) else []
    info["scores"] = {_text(key): value for key, value in scores.items()
                      if type(value) in (int, float) and abs(value) < 1e9} if isinstance(scores, dict) else {}
    return info


def _without(entries, *names):
    """A copy without the entries for these file names, whatever their capitals."""
    gone = {name.lower() for name in names}
    return {key: value for key, value in entries.items() if key.lower() not in gone}


def _entry(entries, name):
    if name in entries:
        return entries[name]
    return next((value for key, value in entries.items() if key.lower() == name.lower()), None)


class Voices:
    def __init__(self, settings):
        self.folder = settings.voices
        self.engines = settings.engines
        self.checked = {}
        self.lock = threading.Lock()
        self.details = self.folder / DETAILS
        self.read = (None, {})  # the file's time and size, and the cleaned details by lower-case name

    def _load(self):
        """The details file as (entries, damaged). Raises OSError if it is there but can't be opened."""
        try:
            document = json.loads(patiently(lambda: self.details.read_text(encoding="utf-8-sig"), tries=5))
            if document.get("version", 1) != 1 or not isinstance(document["voices"], dict):
                return {}, True
        except FileNotFoundError:
            return {}, False
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            return {}, True
        return document["voices"], False

    def _infos(self):
        """Cleaned details for list(), read again only when the file changes. Never raises, never locks."""
        try:
            stat = self.details.stat()
            key = (stat.st_mtime_ns, stat.st_size)
            if key == self.read[0]:
                return self.read[1]
            entries = self._load()[0]
        except OSError:
            return {}
        infos = {}
        for name, entry in entries.items():
            infos[name.lower()] = _clean(entry) or infos.get(name.lower())
        self.read = (key, infos)
        return infos

    def _save(self, entries, damaged=False):
        if damaged:  # keep what was there; os.rename never replaces an earlier copy
            stamp, number = time.strftime("%Y%m%d-%H%M%S"), 1
            while True:
                aside = self.folder / f"voices.damaged-{stamp}{'' if number == 1 else f'_{number}'}.json"
                try:
                    patiently(lambda: os.rename(self.details, aside))
                    break
                except FileExistsError:
                    number += 1
        # A broken character in one hand-edited entry must not stop the others from being saved.
        entries = json.loads(json.dumps(entries, ensure_ascii=False).encode("utf-8", "replace"))
        write_json(self.details, {"version": 1, "voices": entries})
        self.read = (None, {})

    def set_info(self, voice_id, info):
        """Save details for a voice that is already in the folder."""
        with self.lock:
            name = next((voice["id"] for voice in self.list() if voice["id"].lower() == voice_id.lower()), None)
            if name is None:
                self.path(voice_id)  # explains that the voice is gone
            entry = _clean({**info, "sample_path": name})
            if entry is None:
                raise Problem("A voice's details need a category and a gender.")
            entries, damaged = self._load()
            self._save({**_without(entries, name), name: entry}, damaged)

    def list(self):
        import soundfile as sf
        found, infos = [], self._infos()
        for path in sorted(self.folder.iterdir(), key=lambda p: p.name.lower()):
            if path.suffix.lower() not in SOUND_FILES or not path.is_file():
                continue
            stat = path.stat()
            key = (path.name, stat.st_mtime_ns, stat.st_size)
            if key not in self.checked:
                try:
                    self.checked[key] = sf.info(str(path)).duration
                except Exception:
                    self.checked[key] = 0
            found.append({"id": path.name, "name": path.stem, "seconds": self.checked[key],
                          "info": infos.get(path.name.lower())})
        names = [voice["name"].lower() for voice in found]
        for voice in found:  # anna.wav and anna.mp3 need telling apart
            if names.count(voice["name"].lower()) > 1:
                voice["name"] = voice["id"]
        return found

    def path(self, voice_id):
        """Only names that are really in the folder are accepted, so a path can't be smuggled in."""
        for voice in self.list():
            if voice["id"] == voice_id:
                return self.folder / voice["id"]
        raise Problem("That voice is no longer in your voices folder. Please choose another one.")

    def check_for(self, voice_id, engine):
        if voice_id == BUILT_IN:
            return None
        path = self.path(voice_id)
        seconds = next(voice["seconds"] for voice in self.list() if voice["id"] == voice_id)
        if seconds == 0:
            raise Problem(f"The sample “{path.stem}” can't be read. It may be damaged. Please choose another voice.")
        if seconds <= engine.min_sample_seconds:
            raise Problem(f"The sample “{path.stem}” is {seconds:.1f} seconds long. {engine.name} needs more "
                          f"than {engine.min_sample_seconds} seconds.")
        return path

    def _new_name(self, wanted, ignore=None):
        name = clean_name(wanted)
        if not name or name.lower() == BUILT_IN:
            raise Problem("Please type a different name. Use ordinary letters and numbers.")
        for path in self.folder.iterdir():
            if path.stem.lower() == name.lower() and path.suffix.lower() in SOUND_FILES and path.name != ignore:
                raise Problem(f"You already have a voice called “{path.stem}”. Please choose another name.")
        return name

    def add(self, upload, wanted, temporary):
        """Check an uploaded recording and save it as a WAV. Returns (voice id, notes)."""
        import numpy as np
        import soundfile as sf
        with self.lock:
            name = self._new_name(wanted)
            notes = []
            if name != " ".join(wanted.split()):
                notes.append(f"Some characters can't be used in a file name, so it was saved as “{name}”.")
            try:
                upload.seek(0)
                with sf.SoundFile(upload) as sound:
                    if sound.format not in ("WAV", "WAVEX", "RF64", "MP3", "MPEG"):
                        raise Problem("This is not a WAV or MP3 file. Please choose one of those.")
                    rate, total = sound.samplerate, sound.frames / sound.samplerate
                    audio = sound.read(int(rate * KEEP_SECONDS), dtype="float32", always_2d=True)
            except Problem:
                raise
            except Exception as error:
                raise Problem("This file can't be read as a WAV or MP3 recording. If it came from a phone it "
                              "may be another type, such as M4A. Please save it as WAV or MP3 and try again.") from error
            audio = np.nan_to_num(audio).mean(axis=1)
            seconds = len(audio) / rate
            needed = max(engine.min_sample_seconds for engine in self.engines.values())
            if seconds <= needed:
                raise Problem(f"This recording is {seconds:.1f} seconds long, which is too short. It must be "
                              f"longer than {needed} seconds, and 10 to 15 seconds is best.")
            loudest = float(np.abs(audio).max())
            if loudest < 0.01:
                raise Problem("This recording is almost silent. Please record it again, closer to the microphone.")
            block = max(1, int(rate * 0.05))
            blocks = audio[:len(audio) // block * block].reshape(-1, block)
            talking = float((np.sqrt((blocks ** 2).mean(axis=1)) > loudest * 0.02).sum()) * 0.05
            if talking <= needed:
                notes.append("There is a lot of silence in this recording. The copy may be better with a "
                             "recording that has more talking in it.")
            if (np.abs(audio) > 0.995).mean() > 0.001:
                notes.append("The recording is very loud and may be distorted. A quieter one could copy better.")
            if total > KEEP_SECONDS + 0.5:
                notes.append(f"Only the first {KEEP_SECONDS} seconds were kept. The opening matters most.")
            elif seconds < 10:
                notes.append(f"It is {seconds:.0f} seconds long. That works, but 10 to 15 seconds is best.")
            sf.write(str(temporary), audio, rate, format="WAV", subtype="PCM_16")
            path = place_without_overwriting(temporary, self.folder, name)
            try:  # details left by a file that was removed outside the app don't belong to this recording
                entries = self._load()[0]
                if _entry(entries, path.name) is not None:
                    self._save(_without(entries, path.name))
            except (OSError, ValueError):
                log.warning("could not tidy %s", DETAILS, exc_info=True)
            return path.name, notes

    def rename(self, voice_id, wanted):
        with self.lock:
            old = self.path(voice_id)
            new = old.with_name(self._new_name(wanted, ignore=old.name) + old.suffix)
            if new.name == old.name:
                return new.name
            entries = self._load()[0]  # before touching the sample, so a locked file stops the rename
            patiently(lambda: old.rename(new))
            entry = _entry(entries, old.name)
            if entry is None and _entry(entries, new.name) is None:
                return new.name
            entries = _without(entries, old.name, new.name)
            if isinstance(entry, dict):
                entries[new.name] = {**entry, "name": new.stem, "sample_path": new.name}
            elif entry is not None:
                entries[new.name] = entry
            try:
                self._save(entries)
            except BaseException:
                patiently(lambda: new.rename(old))
                raise
            return new.name

    def delete(self, voice_id):
        with self.lock:
            path = self.path(voice_id)
            windows.recycle(path)
            try:
                entries = self._load()[0]
                if _entry(entries, path.name) is not None:
                    self._save(_without(entries, path.name))
            except (OSError, ValueError):  # the sample is gone; details without a file are ignored
                log.warning("could not tidy %s", DETAILS, exc_info=True)
