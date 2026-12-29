"""Voice samples: list, check, save, rename, delete."""
import threading

from . import windows
from .files import Problem, clean_name, patiently, place_without_overwriting

SOUND_FILES = (".wav", ".mp3")
KEEP_SECONDS = 30
BUILT_IN = "built-in"


class Voices:
    def __init__(self, settings):
        self.folder = settings.voices
        self.engines = settings.engines
        self.checked = {}
        self.lock = threading.Lock()

    def list(self):
        import soundfile as sf
        found = []
        for path in sorted(self.folder.iterdir(), key=lambda p: p.name.lower()):
            if path.suffix.lower() not in SOUND_FILES or not path.is_file():
                continue
            info = path.stat()
            key = (path.name, info.st_mtime_ns, info.st_size)
            if key not in self.checked:
                try:
                    self.checked[key] = sf.info(str(path)).duration
                except Exception:
                    self.checked[key] = 0
            found.append({"id": path.name, "name": path.stem, "seconds": self.checked[key]})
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
            return path.name, notes

    def rename(self, voice_id, wanted):
        with self.lock:
            old = self.path(voice_id)
            new = old.with_name(self._new_name(wanted, ignore=old.name) + old.suffix)
            if new.name != old.name:
                patiently(lambda: old.rename(new))
            return new.name

    def delete(self, voice_id):
        with self.lock:
            windows.recycle(self.path(voice_id))
