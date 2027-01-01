"""How a line is said: drawings on finished sentences, and recordings to act out. Everything stays in the job's own folder.

    00001.wav            the plain sentence, never changed
    shapes.json          the drawing for each sentence
    words.json           where each word is
    shaped-00001-*.wav   the last shaped sound, made from the two above
    recording.wav        Act it out: what the user recorded, never changed

A fresh reading (see perform.py) keeps its sentences under other names; job.part gives the right one.
"""
import hashlib
import json
import logging
import shutil
import threading
import time
from collections import OrderedDict

import numpy as np

from . import shape, words
from .files import Problem, patiently, place_without_overwriting, read_json, write_json

log = logging.getLogger("voiceapp")
LONGEST = 600       # seconds of recording
SHORTEST = 1.0
PIECE = (6.0, 20.0)  # a recording is converted in parts of about this many seconds


def read_sound(path):
    import soundfile as sf
    sound, rate = sf.read(str(path), dtype="int16", always_2d=True)
    return (sound[:, 0] if sound.shape[1] == 1 else sound.mean(axis=1).astype("int16")), rate


def as_float(sound):
    return sound.astype("float64") / 32768


def as_int(sound):
    return np.clip(np.round(np.asarray(sound, "float64") * 32768), -32768, 32767).astype("int16")


def write_sound(path, sound, rate):
    import soundfile as sf
    new = path.with_name(path.name + ".new")
    sf.write(str(new), sound, rate, format="WAV", subtype="PCM_16")
    patiently(lambda: new.replace(path))


def tidy_drawing(drawn, seconds):
    """A drawing as it is kept: only what asks for something. None when it asks for nothing."""
    lines = shape.clean(drawn, seconds)
    kept = {name: [round(float(v), 3) for v in lines[name]] for name in shape.LINES if np.abs(lines[name]).max() > 0.004}
    kept["pauses"] = [{"at": round(at, 3), "seconds": round(length, 2)} for at, length in lines["pauses"]]
    return None if shape.is_plain(kept, seconds) else kept


class Delivery:
    def __init__(self, settings, jobs):
        self.jobs = jobs
        listener = settings.listener or {}
        self.listener = words.Listener(listener.get("python"), listener.get("model", "small.en"), settings.data / "listener.log")
        self.lock = threading.RLock()
        self.pieces = OrderedDict()   # the last few opened sentences, already listened to
        self.rest = None

    def close(self):
        if self.rest:
            self.rest.cancel()
        self.listener.close()

    # ----- which sentences can be shaped -----
    def why_not(self, job):
        """An empty string, or a plain reason why this item has no graph."""
        if job.state["status"] != "done":
            return "The graph opens when everything is finished."
        if job.fresh:  # never cut up the result: the sentences are made again from the fresh readings
            try:
                self.jobs.performer.ensure(job)
                return ""
            except Problem as error:
                return str(error)
            except (OSError, ValueError) as error:
                log.warning("could not make the sentences of %s again: %s", job.id, error)
                return ("The sentences of this item could not be made again, so the graph can't be opened. "
                        "Close any program that is using its files and try again.")
        if all(job.part(n).is_file() for n in range(1, job.total + 1)):
            return ""
        try:
            with self.lock:
                self._recover(job)
            return ""
        except Exception as error:
            log.warning("no sentences for %s: %s", job.id, error)
            return ("This was made before the app kept each sentence, so it can't be reshaped. "
                    "Press “Use this text and settings again” to make a new one that can.")

    def _recover(self, job):
        """Version 1 kept only the joined file. Its joins are exact silences, so the sentences can be cut out again."""
        sound, rate = read_sound(job.state["file"])
        chunks, cuts = job.fixed["chunks"], [0]
        if len(chunks) > 1:
            zero = np.flatnonzero(np.diff(np.concatenate([[0], (sound == 0).view("int8"), [0]])))
            runs = [(a, b) for a, b in zip(zero[::2], zero[1::2]) if b - a >= int(rate * 0.25)]
            if len(runs) != len(chunks) - 1:
                raise ValueError(f"{len(runs)} joins for {len(chunks)} sentences")
            for (a, b), chunk in zip(runs, chunks[1:]):
                gap = int(rate * (0.6 if chunk["new_paragraph"] else 0.25))
                if not gap <= b - a <= gap + int(rate * 0.02):
                    raise ValueError("an unexpected silence")
                cuts += [a, a + gap]
        cuts.append(len(sound))
        for n in range(len(chunks)):
            write_sound(job.part(n + 1), sound[cuts[2 * n]:cuts[2 * n + 1]], rate)

    def _number(self, job, n):
        self.jobs.get(job.id)  # it may have been deleted a moment ago
        reason = self.why_not(job)
        if reason:
            raise Problem(reason)
        if not 1 <= n <= job.total:
            raise Problem("That sentence is not part of this item.")
        return n

    def _piece(self, job, n):
        with self.lock:
            key = (job.id, self._number(job, n), job.state.get("strength"))
            if key in self.pieces:
                self.pieces.move_to_end(key)
                return self.pieces[key]
            sound, rate = read_sound(job.part(n))
            x = as_float(sound)
            piece = {"sound": sound, "x": x, "rate": rate, "heard": shape.listen(x, rate), "melody": shape.melody(x, rate)}
            if job.fresh:
                piece["before"] = self.jobs.performer.before(job, n)
            elif job.act:
                chunk = job.fixed["chunks"][n - 1]
                piece["before"] = shape.melody(*self._cut(job, chunk["from"], chunk["to"]))
            self.pieces[key] = piece
            while len(self.pieces) > 6:
                self.pieces.popitem(last=False)
            return piece

    def forget(self, job):
        self.jobs.performer.forget(job)
        self.forget_pieces(job)

    def forget_pieces(self, job):
        with self.lock:
            for key in [key for key in self.pieces if key[0] == job.id]:
                del self.pieces[key]

    # ----- the graph -----
    def _shapes(self, job):
        found = read_json(self.jobs.performer.shapes_file(job), {})
        return found if isinstance(found, dict) else {}

    def shaped(self, job):
        """Numbers of the sentences with a drawing."""
        return sorted(int(n) for n, drawn in self._shapes(job).items() if n.isdigit() and 1 <= int(n) <= job.total
                      and not shape.is_plain(drawn))

    def open(self, job, n):
        with self.lock:  # the slider must not swap the sentences while one is being looked at
            return self._open(job, n)

    def _open(self, job, n):
        piece = self._piece(job, n)
        saved = (read_json(self.jobs.performer.words_file(job), {}) or {}).get(str(n))
        text = job.fixed["chunks"][n - 1]["text"]
        if saved:
            placed, sure = saved["words"], saved["sure"]  # not sure even after listening: don't ask again each time
        else:
            placed, sure = words.guess(words.split(text), piece["x"], piece["rate"]), False
        return {"n": n, "text": text, "words": placed, "words_sure": sure, "can_listen": not self.listener.broken and not saved,
                **piece["melody"], "before": piece.get("before"), "shape": self._shapes(job).get(str(n)) or {},
                "shaped": self._describe(job, n, piece)}

    def find_words(self, job, n):
        """Ask the offline listener where the words are. Takes a few seconds the first time."""
        piece = self._piece(job, n)
        file = self.jobs.performer.words_file(job)
        saved = (read_json(file, {}) or {}).get(str(n))
        if saved:
            return saved
        heard = self.listener.hear(job.part(n))
        self._rest_later()
        if heard is None:
            return {"words": words.guess(words.split(job.fixed["chunks"][n - 1]["text"]), piece["x"], piece["rate"]), "sure": False}
        text = [h["word"] for h in heard if words.split(h["word"])] if job.act else words.split(job.fixed["chunks"][n - 1]["text"])
        placed, sure = words.match(text, heard, piece["x"], piece["rate"]) if text else ([], True)
        with self.lock:
            everything = read_json(file, {}) or {}
            everything[str(n)] = {"words": placed, "sure": sure}
            write_json(file, everything)
        return everything[str(n)]

    def _rest_later(self):
        """The listener uses about half a gigabyte, so let it go when it has not been needed for a while."""
        if self.rest:
            self.rest.cancel()
        self.rest = threading.Timer(180, self.listener.pause)
        self.rest.daemon = True
        self.rest.start()

    def draw(self, job, n, drawn):
        """Save a drawing and make its sound."""
        with self.lock:
            piece = self._piece(job, n)
            kept = tidy_drawing(drawn, len(piece["x"]) / piece["rate"])
            everything = self._shapes(job)
            if not kept:
                everything.pop(str(n), None)
            else:
                everything[str(n)] = kept
            write_json(self.jobs.performer.shapes_file(job), everything)
            return self._describe(job, n, piece)

    def _render(self, job, n, piece):
        """(file, version, time map) of the shaped sentence, or None when it is plain."""
        drawn = self._shapes(job).get(str(n))
        if not drawn or shape.is_plain(drawn):
            return None
        made_from = [drawn, shape.PITCH, shape.LOUD, shape.PACE] + ([job.state["strength"]] if job.fresh else [])
        version = hashlib.sha256(json.dumps(made_from, sort_keys=True).encode()).hexdigest()[:12]
        path = job.folder / f"shaped-{n:05d}-{version}.wav"
        if piece.get("version") != version or not path.is_file():
            lines = shape.clean(drawn, len(piece["x"]) / piece["rate"])
            grid = np.arange(len(lines["line"])) * shape.STEP
            made, moved = shape.lay(piece["x"], piece["rate"], grid, *shape.curves(lines), lines["pauses"], piece["heard"])
            if not path.is_file():
                write_sound(path, as_int(made), piece["rate"])
            points = np.arange(len(piece["melody"]["notes"])) * shape.STEP
            piece.update(version=version, moved=[round(float(t), 3) for t in np.interp(points, *moved)], length=round(len(made) / piece["rate"], 3))
            others = [old for old in job.folder.glob(f"shaped-{n:05d}-*.wav") if old != path]
            if job.fresh:  # the one before may just have been given to a player
                others = sorted(others, key=lambda old: old.stat().st_mtime_ns)[:-1]
            for old in others:
                try:
                    old.unlink()
                except OSError:
                    pass  # still being played; removed next time
        return path, version, piece["moved"]

    def _describe(self, job, n, piece):
        made = self._render(job, n, piece)
        return {"version": made[1], "moved": made[2], "seconds": piece["length"]} if made else None

    def sound(self, job, n, plain):
        with self.lock:
            piece = self._piece(job, n)
            made = None if plain else self._render(job, n, piece)
        return made[0] if made else job.part(n)

    def _drawing(self, job):
        drawn = [self._shapes(job), job.state["strength"]] if job.fresh else self._shapes(job)
        return hashlib.sha256(json.dumps(drawn, sort_keys=True).encode()).hexdigest()[:16]

    def is_saved(self, job):
        """Was the newest shaped file made from the drawing as it is now?"""
        return bool(job.state.get("shaped_files")) and job.state.get("shaped_from") == self._drawing(job)

    def save_shaped(self, job):
        """Join the sentences as drawn into a new result. The first result is not touched."""
        with self.lock:  # nobody draws or deletes while the pieces are being joined
            self._number(job, 1)
            drawn = self.shaped(job)
            if not drawn:
                raise Problem("Nothing is drawn yet, so the shaped version would be the same as the plain one.")
            source = self._drawing(job)
            files = {n: self.sound(job, n, plain=False) for n in drawn}
            temporary = job.folder / "joined-shaped.new"
            seconds = self.jobs.join(job, temporary, job.total, lambda n: files.get(n) or job.part(n))
            path = place_without_overwriting(temporary, self.jobs.settings.results, self.jobs.stem(job) + " (shaped)",
                                             taken=self.jobs.names_in_history())
            job.state["shaped_files"] = job.state.get("shaped_files", []) + [str(path)]
            job.state["shaped_from"] = source
            job.save()
        return {"file": str(path), "seconds": seconds}

    # ----- recordings to act out -----
    def add_recording(self, upload, name):
        """Check a recording and return (sound, rate, notes)."""
        import soundfile as sf
        try:
            upload.seek(0)
            with sf.SoundFile(upload) as file:
                if file.format not in ("WAV", "WAVEX", "RF64", "MP3", "MPEG"):
                    raise Problem("This is not a WAV or MP3 file. Please choose one of those.")
                rate, total = file.samplerate, file.frames / file.samplerate
                sound = file.read(int(rate * LONGEST), dtype="float32", always_2d=True)
        except Problem:
            raise
        except Exception as error:
            raise Problem("This file can't be read as a WAV or MP3 recording. If it came from a phone it may be another "
                          "type, such as M4A. Please save it as WAV or MP3 and try again.") from error
        sound = np.nan_to_num(sound).mean(axis=1)
        if len(sound) < rate * SHORTEST:
            raise Problem("This recording is too short. Please record at least one second.")
        if np.abs(sound).max() < 0.004:
            raise Problem("This recording is silent. Check that the right microphone is chosen in Windows and that it is not muted.")
        notes = []
        if total > LONGEST + 0.5:
            notes.append(f"Only the first {LONGEST // 60} minutes were kept.")
        hop = max(1, int(rate * 0.05))
        level = 20 * np.log10(np.sqrt((sound[:len(sound) // hop * hop].reshape(-1, hop) ** 2).mean(axis=1)) + 1e-6)
        if np.percentile(level, 95) - np.percentile(level, 5) < 18 and len(level) > 30:
            notes.append("There is a lot of background noise, or no pauses. A quieter room will give a cleaner result.")
        if np.percentile(level, 95) < -42:
            notes.append("This recording is very quiet. Moving closer to the microphone will help.")
        if (np.abs(sound) > 0.995).mean() > 0.0005:
            notes.append("Parts of this recording are too loud and distorted. Move back a little and record it again.")
        return as_int(sound), rate, notes

    def _cut(self, job, begin, end):
        if not (job.folder / "recording.wav").is_file():
            raise Problem("There is no recording in this item.")
        sound, rate = read_sound(job.folder / "recording.wav")
        return as_float(sound[int(begin * rate):int(end * rate)]), rate

    def recording(self, job):
        """Melody and loudness of the whole recording, for the trim screen."""
        file = job.folder / "recording.json"
        found = read_json(file)
        if not found:
            found = shape.melody(*self._cut(job, 0, LONGEST + 1))
            write_json(file, found)
        return found

    def parts(self, job, begin, end):
        """Cut the chosen stretch at pauses, so that no word is split between two conversions."""
        x, rate = self._cut(job, begin, end)
        hop = max(1, int(rate * 0.02))
        level = np.convolve(np.pad((x[:len(x) // hop * hop].reshape(-1, hop) ** 2).mean(axis=1), 4, mode="edge"), np.ones(9) / 9, "valid")
        cuts, seconds = [0.0], end - begin
        while seconds - cuts[-1] > PIECE[1]:
            a, b = int((cuts[-1] + PIECE[0]) / 0.02), int((cuts[-1] + PIECE[1]) / 0.02)
            b = min(b, len(level) - int(1.5 / 0.02))
            cuts.append(round((a + int(np.argmin(level[a:b]))) * hop / rate, 3) if b > a else cuts[-1] + PIECE[1])
        edges = [begin + c for c in cuts] + [end]
        return [{"text": "", "mood": "", "new_paragraph": False, "from": round(a, 3), "to": round(b, 3)} for a, b in zip(edges, edges[1:])]

    def source(self, job, chunk, path):
        x, rate = self._cut(job, chunk["from"], chunk["to"])
        write_sound(path, as_int(x), rate)

    def finish(self, job, chunk, raw, path, close):
        """Give a converted part exactly the length of the performance and, if asked, follow its melody and loudness."""
        from math import gcd
        from scipy.signal import resample_poly
        made, rate = read_sound(raw)
        made = as_float(made)
        x, old = self._cut(job, chunk["from"], chunk["to"])
        k = gcd(old, rate)
        x = resample_poly(x, rate // k, old // k)
        length = int(round(chunk["to"] * rate)) - int(round(chunk["from"] * rate))
        made = np.pad(made[:length], (0, max(0, length - len(made))))
        x = np.pad(x[:length], (0, max(0, length - len(x))))
        if close:
            made = shape.follow(made, x, rate)[:length]
            made = np.pad(made, (0, max(0, length - len(made))))
        write_sound(path, as_int(made), rate)


def new_recording(jobs, delivery, upload, name):
    sound, rate, notes = delivery.add_recording(upload, name)
    folder = jobs.new_folder()
    try:
        write_sound(folder / "recording.wav", sound, rate)
        title = " ".join(str(name or "").rsplit(".", 1)[0].split())[:80] or time.strftime("Recording, %d %B %H:%M")
        return jobs.add_draft(folder, title, round(len(sound) / rate, 3), notes)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)  # only the folder made just above
        raise


def copy_recording(jobs, job):
    folder = jobs.new_folder()
    try:
        for name in ("recording.wav", "recording.json", "performance.json"):
            if (job.folder / name).is_file():
                shutil.copyfile(job.folder / name, folder / name)
        measured = read_json(folder / "performance.json")
        old_way = not job.fresh and job.state["status"] != "draft"  # its own stretch is what was converted
        trim = [measured["from"], measured["to"]] if measured and not old_way else job.fixed.get("trim")
        return jobs.add_draft(folder, job.state["title"], job.fixed["seconds"], job.fixed.get("notes", []),
                              trim, job.fixed.get("close", True), job.fixed.get("voice"))
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
