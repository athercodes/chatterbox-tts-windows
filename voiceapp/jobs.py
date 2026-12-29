"""Speech jobs. Each has its own folder, so nothing is lost if the app or laptop stops.

    data/jobs/<id>/job.json     text, settings and the list of sentences (never changes)
                   state.json   status, title, time used, where the result is
                   voice.wav    a copy of the voice sample, so Resume works even if the voice is deleted
                   00001.wav    one file per finished sentence (removed after joining)
"""
import logging
import math
import re
import secrets
import shutil
import threading
import time
from pathlib import Path

from . import windows
from .engine_host import EngineHost, Stopped
from .files import Problem, clean_name, patiently, place_without_overwriting, read_json, write_json
from .textplan import ANY_TAG, letters, plan, spoken_text

log = logging.getLogger("voiceapp")
PAUSE, PARAGRAPH_PAUSE = 0.25, 0.6  # seconds of silence


class Job:
    def __init__(self, folder, fixed, state):
        self.folder, self.fixed, self.state = folder, fixed, state
        self.id = folder.name
        self.total = len(fixed["chunks"])
        self.done = self.total if state["status"] == "done" else self._count()
        self.started = None   # clock time when the current run began
        self.step = None      # clock time when the current sentence, or loading, began
        self.saving = threading.Lock()
        self.phase = ""

    def part(self, number):
        return self.folder / f"{number:05d}.wav"

    def _count(self):
        number = 0
        while number < self.total and self.part(number + 1).is_file():
            number += 1
        return number

    def save(self):
        with self.saving:  # renaming can happen while a sentence is being saved
            write_json(self.folder / "state.json", dict(self.state))

    def time_used(self):
        return self.state["seconds_used"] + (time.monotonic() - self.started if self.started else 0)

    def summary(self):
        state = self.state
        return {"id": self.id, "title": state["title"], "status": state["status"], "created": self.fixed["created"],
                "engine": self.fixed["engine"], "engine_name": self.fixed["engine_name"],
                "voice_name": self.fixed["voice_name"], "done": self.done, "total": self.total,
                "problem": state.get("problem", ""), "audio_seconds": state.get("audio_seconds"),
                "seconds_used": round(self.time_used(), 1), "file": state.get("file"),
                "file_exists": state["status"] != "done" or Path(state["file"]).is_file()}


class Jobs:
    def __init__(self, settings, voices, on_change):
        self.settings, self.voices, self.on_change = settings, voices, on_change
        self.host = EngineHost(settings.data / "worker.log")
        self.lock = threading.RLock()
        self.active = None
        self.thread = None
        self.stop_flag = threading.Event()
        self.closing = False
        self.speed_file = settings.data / "speed.json"
        speeds = read_json(self.speed_file, {})
        self.speeds = speeds if isinstance(speeds, dict) else {}
        self.jobs = {}
        for folder in sorted(settings.jobs.iterdir()):
            job = self._open(folder)
            if job:
                self.jobs[job.id] = job

    def _open(self, folder):
        fixed = read_json(folder / "job.json")
        if not isinstance(fixed, dict) or not fixed.get("chunks"):
            return None
        state = read_json(folder / "state.json") or {
            "status": "paused", "title": make_title(fixed["text"]), "seconds_used": 0}
        if state["status"] == "running":  # the app or laptop stopped in the middle
            state.update(status="paused", problem="The app was closed before this finished. "
                                                  "The finished sentences are safe.")
        return Job(folder, fixed, state)

    # ----- estimates -----
    def _speed(self, engine):
        speed = self.speeds.get(engine.id)
        if not isinstance(speed, dict) or not all(
                isinstance(speed.get(k), (int, float)) and speed[k] > 0 for k in ("letter", "load")):
            speed = self.speeds[engine.id] = {"letter": engine.seconds_per_letter, "load": engine.load_seconds}
        return speed

    def estimate(self, engine, chunks):
        speed = self._speed(engine)
        load = 0 if self.host.is_ready(engine.id) else speed["load"]
        return load + speed["letter"] * sum(letters(chunk["text"]) for chunk in chunks)

    # ----- actions -----
    def engine(self, engine_id):
        engine = self.settings.engines.get(engine_id)
        if not engine:
            raise Problem("That model is not set up on this computer.")
        if engine.problem():
            raise Problem(engine.problem())
        return engine

    def get(self, job_id):
        job = self.jobs.get(job_id)
        if not job:
            raise Problem("That item is no longer in your history.")
        return job

    def create(self, engine_id, text, voice_id, values):
        engine = self.engine(engine_id)
        chunks, _ = plan(text, engine.tag_groups())
        if not chunks:
            raise Problem("There are no words to speak. Please type or paste some text first.")
        sample = self.voices.check_for(voice_id, engine)
        settings = {}
        for control in engine.controls:
            value = values.get(control["id"], control["default"])
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                value = control["default"]
            settings[control["id"]] = min(max(float(value), control["min"]), control["max"])
        with self.lock:
            self._must_be_free()
            folder = self.settings.jobs / f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
            folder.mkdir()
            try:
                copied = None
                if sample:
                    copied = "voice" + sample.suffix.lower()
                    shutil.copyfile(sample, folder / copied)
                fixed = {"created": time.time(), "engine": engine.id, "engine_name": engine.name, "text": text,
                         "voice": voice_id, "voice_name": sample.stem if sample else "Built-in voice",
                         "voice_file": copied, "settings": settings, "chunks": chunks}
                write_json(folder / "job.json", fixed)
                job = Job(folder, fixed, {"status": "paused", "title": make_title(text), "seconds_used": 0})
                job.save()
            except BaseException:
                shutil.rmtree(folder, ignore_errors=True)  # only the folder made just above
                raise
            self.jobs[job.id] = job
            self._run(job)
        return job

    def resume(self, job_id):
        with self.lock:
            job = self.get(job_id)
            self._must_be_free()
            if job.state["status"] != "paused":
                raise Problem("This one is already finished.")
            self.engine(job.fixed["engine"])
            self._run(job)

    def _must_be_free(self):
        if self.closing:
            raise Problem("The app is closing.")
        if self.active:
            raise Problem("Something is still being made. Wait for it to finish, or press Stop first.")

    def _run(self, job):
        self.stop_flag.clear()
        job.done = job._count()
        job.state.update(status="running", problem="")
        job.save()
        job.phase, job.started, self.active = "loading", time.monotonic(), job
        job.step = job.started
        self.thread = threading.Thread(target=self._work, args=(job,), daemon=True)
        self.thread.start()
        self.on_change("history")

    def stop(self):
        self.stop_flag.set()
        job = self.active  # it may finish and become None at any moment
        if job:
            job.phase = "stopping"
        self.on_change("progress")

    def close(self):
        """The app is closing: pause whatever is running and let the model go."""
        with self.lock:
            self.closing = True
        self.stop()
        if self.thread:
            self.thread.join(20)
        self.host.close()

    # ----- the work itself, in its own thread -----
    def _work(self, job):
        windows.keep_awake(True)
        status, problem = "paused", ""
        try:
            engine = self.settings.engines[job.fixed["engine"]]
            speed = self._speed(engine)
            if job.done < job.total:
                was_ready, begun = self.host.is_ready(engine.id), time.monotonic()
                self.host.ensure(engine, self.stop_flag)
                if not was_ready:
                    speed["load"] = round((speed["load"] + time.monotonic() - begun) / 2, 2)
            voice = job.fixed["voice_file"] and str(job.folder / job.fixed["voice_file"])
            while job.done < job.total:
                if self.stop_flag.is_set():
                    raise Stopped
                job.phase = "speaking"
                self.on_change("progress")
                chunk, begun = job.fixed["chunks"][job.done], time.monotonic()
                job.step = begun
                self._speak(chunk, job, voice)
                job.done += 1
                rate = (time.monotonic() - begun) / letters(chunk["text"])
                speed["letter"] = round(speed["letter"] * 0.8 + rate * 0.2, 4)
                write_json(self.speed_file, self.speeds)
                job.state["seconds_used"], job.started = job.time_used(), time.monotonic()
                job.save()
            job.phase = "joining"
            self.on_change("progress")
            job.state["audio_seconds"] = self._join(job, job.folder / "joined.new", job.total)
            path = place_without_overwriting(job.folder / "joined.new", self.settings.results, file_stem(job),
                                             taken=self._names_in_history())
            job.state["file"] = str(path)
            status = "done"
        except Stopped:
            pass
        except Problem as error:
            problem = str(error)
        except OSError as error:
            log.exception("job failed")
            full = getattr(error, "winerror", None) in (39, 112) or error.errno == 28
            problem = ("The disk is full. Free some space, then press Resume." if full else
                       f"A file could not be saved. Press Resume to try again. Details: {error}")
        except Exception as error:
            log.exception("job failed")
            problem = f"Something went wrong with sentence {job.done + 1}. Press Resume to try again. Details: {error}"
        finally:
            windows.keep_awake(False)
            with self.lock:
                job.state["seconds_used"], job.started = job.time_used(), None
                job.state.update(status=status, problem=problem)
                try:
                    job.save()
                    if status == "done":
                        self._tidy(job)
                except OSError:
                    log.exception("could not save the job state")
                job.phase, self.active = "", None
            self.on_change("history")

    def _speak(self, chunk, job, voice):
        for attempt in (1, 2):  # now and then a take fails; the next one usually works
            try:
                return self.host.speak(spoken_text(chunk), job.fixed["settings"], voice,
                                       job.part(job.done + 1), self.stop_flag)
            except RuntimeError:
                if attempt == 2:
                    raise
                log.warning("sentence failed once, trying again")

    def _join(self, job, target, count):
        """Join the first `count` sentences. Reads one at a time, so length does not matter."""
        import numpy as np
        import soundfile as sf
        length = 0
        rate = sf.info(str(job.part(1))).samplerate
        with sf.SoundFile(str(target), "w", rate, 1, format="WAV", subtype="PCM_16") as out:
            for number in range(1, count + 1):
                if number > 1:
                    gap = PARAGRAPH_PAUSE if job.fixed["chunks"][number - 1]["new_paragraph"] else PAUSE
                    out.write(np.zeros(int(rate * gap), dtype="int16"))
                    length += gap
                audio, _ = sf.read(str(job.part(number)), dtype="int16")
                out.write(audio)
                length += len(audio) / rate
        return round(length, 1)

    def _tidy(self, job):
        """Remove the app's own working pieces after the finished file is safely in place."""
        for path in job.folder.iterdir():
            if path.suffix in (".wav", ".mp3", ".new"):
                try:
                    path.unlink()
                except OSError:
                    pass

    # ----- results -----
    def _names_in_history(self):
        """Names belonging to history items. If one was moved away, a newer result must not take its
        name, or the old item would play, and delete, the wrong file."""
        with self.lock:
            return {Path(job.state["file"]).name.lower() for job in self.jobs.values() if job.state.get("file")}

    def sound(self, job_id):
        """The finished file, or everything made so far."""
        job = self.get(job_id)
        if job.state["status"] == "done":
            path = Path(job.state["file"])
            if not path.is_file():
                raise Problem("The sound file has been moved or deleted, so it can't be played from here.")
            return path
        with self.lock:
            count = job.done
            if job.state["status"] == "done":
                return self.sound(job_id)
            if not count:
                raise Problem("No sentences are finished yet.")
            path = job.folder / f"so-far-{count}.wav"
            if not path.is_file():
                temporary = job.folder / "so-far.new"
                self._join(job, temporary, count)
                patiently(lambda: temporary.replace(path))
            return path

    def keep(self, job_id):
        """Save the finished part of a paused job as an ordinary result."""
        job, path = self.get(job_id), self.sound(job_id)
        temporary = job.folder / "keep.new"
        shutil.copyfile(path, temporary)
        return place_without_overwriting(temporary, self.settings.results, file_stem(job) + " (part)",
                                         taken=self._names_in_history())

    def rename(self, job_id, title):
        title = " ".join(str(title).split())[:120]
        if not title:
            raise Problem("Please type a name.")
        with self.lock:
            job = self.get(job_id)
            job.state["title"] = title
            job.save()
        self.on_change("history")

    def delete(self, job_id):
        with self.lock:
            job = self.get(job_id)
            if job is self.active:
                raise Problem("This is still being made. Press Stop first.")
            # The sound goes first: if another program holds it, nothing has been lost yet.
            if job.state.get("file"):
                windows.recycle(job.state["file"])
            windows.recycle(job.folder)
            del self.jobs[job_id]
        self.on_change("history")

    def voice_renamed(self, old, new):
        """Keep "use again" working for things made with a voice that now has another name."""
        with self.lock:
            for job in self.jobs.values():
                if job.fixed["voice"] == old:
                    job.fixed.update(voice=new, voice_name=Path(new).stem)
                    write_json(job.folder / "job.json", job.fixed)
        self.on_change("history")

    def time_left(self, job):
        """Estimate for what remains, counting the time already spent on the current step."""
        engine = self.settings.engines.get(job.fixed["engine"])
        rest = job.fixed["chunks"][job.done:]  # read once: the worker thread moves it on
        if not engine or not rest:
            return 0
        speed = self._speed(engine)
        spent = time.monotonic() - job.step if job is self.active and job.step else 0
        letter = speed["letter"]
        sentences = letter * sum(letters(chunk["text"]) for chunk in rest)
        if job is self.active and job.phase == "speaking":
            now = letter * letters(rest[0]["text"])
            return sentences - now + max(now - spent, 2)
        load = 0 if self.host.is_ready(engine.id) else max(speed["load"] - spent, 3)
        return load + sentences

    def progress(self):
        job = self.active
        if not job:
            return None
        done = job.done
        now = spoken_text(job.fixed["chunks"][done]) if done < job.total else ""
        return {**job.summary(), "phase": job.phase, "seconds_left": round(self.time_left(job)), "now": now}

    def history(self):
        return [job.summary() for job in sorted(self.jobs.values(), key=lambda j: j.fixed["created"], reverse=True)]


def make_title(text):
    words = " ".join(ANY_TAG.sub(" ", text).split()) or " ".join(text.split())
    if len(words) <= 60:
        return words
    return words[:60].rsplit(" ", 1)[0].rstrip(",;:- ") + "…"


def file_stem(job):
    stamp = time.strftime("%Y-%m-%d", time.localtime(job.fixed["created"]))
    words = re.sub(r"[.…]", "", clean_name(job.state["title"], 200))
    if len(words) > 45:
        words = words[:46].rsplit(" ", 1)[0][:45].strip()
    return f"{stamp} {words}".strip()
