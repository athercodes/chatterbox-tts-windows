"""Act it out with a fresh reading: the chosen voice says the words again, bent towards a graph of the user's delivery.

Only words and the graph go from the recording to the result. The recording is listened to and measured here, and after
the Say button nothing opens it for the result: the model gets text and the chosen voice's sample, nothing else.

    data/jobs/<id>/performance.json    words and graph of the recording, drawings, smoothing (the draft)
                   graph.json          the edited graph, frozen when generation starts
                   fresh-00001.wav     the sentence as the voice read it; fresh.json says where its words are
                   carried-050-*.wav   the sentence bent to the graph at strength 50; words-050.json, whole-050.wav
                   shapes-050.json     drawings by hand on the finished sentences, their pauses placed for strength 50
    data/deliveries/<id>.json          a saved delivery: words and numbers, no sound
"""
import difflib
import logging
import re
import secrets
import shutil
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from . import carry, shape, words
from .delivery import as_float, as_int, read_sound, tidy_drawing, write_sound
from .engine_host import Stopped
from .files import Problem, patiently, place_without_overwriting, read_json, write_json
from .textplan import ANY_TAG, letters, plan, spoken_text

log = logging.getLogger("voiceapp")
START_STRENGTH = 50
TAKES = 3                 # a sentence with very wrong words is made again at most twice, with a small mistake once
LISTENING = 0.3           # seconds of listening for each second of speech
CARRYING = 0.5 / 12       # seconds of preparing and bending for each second of speech
SPOKEN = 14               # letters in a second of speech, for an estimate before the words are known
CLOSE = 0.05              # seconds: trim markers this close are the same

NUMBERS = set("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
              "seventeen eighteen nineteen twenty thirty forty fifty sixty seventy eighty ninety hundred thousand "
              "million billion first second third fourth fifth sixth seventh eighth ninth tenth".split())
SHORTENED = (("can't", "can not"), ("won't", "will not"), ("cannot", "can not"), ("n't", " not"), ("'re", " are"),
             ("'m", " am"), ("'ll", " will"), ("'ve", " have"), ("'d", " would"))


# ---------- words ----------
def _comparable(text):
    """Words as they sound: no capitals or marks, hyphens apart, short forms written out, any number as one sign."""
    text = ANY_TAG.sub(" ", text).lower().replace("\u2019", "'").replace("%", " percent ")
    for short, full in SHORTENED:
        text = text.replace(short, full)
    text = re.sub(r"\b(it|that|he|she|there|what|here|who|where)'s\b", r"\1 is", text).replace("'", "")
    out = []
    for word in re.findall(r"[^\W_]+", text):
        word = "#" if word in NUMBERS or any(c.isdigit() for c in word) else word
        if word == "#" and out[-1:] == ["#"]:
            continue
        if word == "#" and out[-2:] == ["#", "and"]:
            out.pop()
            continue
        out.append(word)
    return out


def word_errors(expected, heard):
    """How many words are wrong, missing or extra (edit distance)."""
    a, b = _comparable(expected), _comparable(heard)
    row = list(range(len(b) + 1))
    for i, word in enumerate(a, 1):
        previous, row[0] = row[0], i
        for j, other in enumerate(b, 1):
            previous, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, previous + (word != other))
    return row[-1]


def mismatches(expected, heard):
    """Which words differ, so that two takes can be compared."""
    a, b = _comparable(expected), _comparable(heard)
    found = difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
    return [(a[i:j], b[k:m]) for kind, i, j, k, m in found if kind != "equal"]


def too_wrong(errors, count):
    return errors >= 2 and errors > count / 5


def clean_text(text):
    """Words from a recording can't hold tags, so everything in [brackets] is taken out."""
    text = str(text)
    if ANY_TAG.search(text):
        while ANY_TAG.search(text):
            text = ANY_TAG.sub(" ", text)
        text = re.sub(r"[ \t]+([,.!?;:])", r"\1", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    return re.sub(r"[ \t]+", " ", text).strip()


def sentences_of(text):
    """The sentences exactly as they will be spoken, so the word lists always agree."""
    return [chunk for chunk in plan(text, [])[0] if words.split(chunk["text"])]


def _spans(saved):
    counts = [len(words.split(text)) for text in saved["sentences"]]
    return carry.spans(saved["graph"], counts) if counts else []


def _kept_drawings(old_sentences, drawings, new_sentences):
    """Drawings stay with the sentences whose text did not change."""
    out = {}
    for block in difflib.SequenceMatcher(None, old_sentences, new_sentences, autojunk=False).get_matching_blocks():
        for k in range(block.size):
            drawn = drawings.get(str(block.a + k + 1))
            if drawn:
                out[str(block.b + k + 1)] = drawn
    return out


class Performer:
    def __init__(self, settings, jobs):
        self.settings, self.jobs = settings, jobs
        self.folder = settings.data / "deliveries"
        self.folder.mkdir(exist_ok=True)
        self.working = {}     # job id -> the listening that is going on, or the problem it met
        self.threads = []
        self.prepared = None  # (job id, sentences) listened to once, so the slider is quick
        self.closing = False
        for left in settings.data.glob("hear-*"):  # our own temporary copies, if the app was stopped while listening
            shutil.rmtree(left, ignore_errors=True)

    @property
    def delivery(self):
        return self.jobs.delivery

    @property
    def can_listen(self):
        return not self.delivery.listener.broken

    def close(self):
        self.closing = True
        self.working = {}

    def wait(self):
        """Give listening threads a moment to leave, after the listener has been closed."""
        for thread in self.threads:
            thread.join(5)

    def forget(self, job):
        self.working.pop(job.id, None)
        if self.prepared and self.prepared[0] == job.id:
            self.prepared = None

    def has_recording(self, job):
        return (job.folder / "recording.wav").is_file()

    # ----- the draft: words and graph of the recording -----
    def _saved(self, job):
        found = read_json(job.folder / "performance.json")
        return found if isinstance(found, dict) and "graph" in found else None

    def _ready(self, job):
        saved = self._saved(job)
        if not saved or not saved["sentences"]:
            raise Problem("There are no words yet. Press “Write down my words”, or type them.")
        return saved

    def _draft(self, job):
        self.jobs.get(job.id)
        if not job.act or job.state["status"] != "draft":
            raise Problem("This recording was already used. Press “Use this recording again” to try another voice.")

    def start(self, job, begin, end, text):
        """Listen to the chosen stretch (or take typed words) and measure it, in a thread."""
        text = None if text is None else clean_text(text)
        with self.delivery.lock:
            self._draft(job)
            saved = self._saved(job)
            if not self.has_recording(job):
                if saved and (text is None or text == saved["text"]):
                    return self.get(job)
                raise Problem("This is a saved delivery without a recording, so its words can't be changed.")
            begin, end = max(0.0, float(begin)), min(float(end), job.fixed["seconds"])
            if not end - begin >= 1:
                raise Problem("Please keep at least one second of the recording.")
            same = bool(saved) and abs(saved["from"] - begin) < CLOSE and abs(saved["to"] - end) < CLOSE
            if same:
                begin, end = saved["from"], saved["to"]
                if text is None and saved["heard"] is not None:
                    unchanged = saved["text"] == self._heard_text(saved["heard"])
                else:
                    unchanged = text == saved["text"] if text is not None else bool(saved["text"]) and not self.can_listen
                if unchanged:
                    self.working.pop(job.id, None)
                    return self.get(job)
            work = {"status": "listening", "done": 0, "total": 0, "problem": ""}
            self.working[job.id] = work
            thread = threading.Thread(target=self._measure, args=(job, work, begin, end, text, saved if same else None),
                                      daemon=True)
            self.threads = [t for t in self.threads if t.is_alive()] + [thread]
            thread.start()
        return self.get(job)

    def _current(self, job, work):
        """False once a newer request arrived, the item was deleted or used, or the app is closing."""
        return not self.closing and self.working.get(job.id) is work and self.jobs.jobs.get(job.id) is job

    def _heard_text(self, heard):
        return clean_text(" ".join(word["word"] for part in heard for word in part))

    def _listen(self, job, work, parts):
        """What the offline listener hears in each part, or None when it can't be used."""
        listener, heard = self.delivery.listener, []
        work["total"] = len(parts)
        with tempfile.TemporaryDirectory(prefix="hear-", dir=self.settings.data, ignore_cleanup_errors=True) as folder:
            for number, (_, x, rate) in enumerate(parts):
                if not self._current(job, work):
                    return None
                if listener.broken:
                    return None
                path = Path(folder) / f"{number}.wav"
                write_sound(path, as_int(x), rate)
                found = listener.hear(path)
                if found is None and not listener.broken and self._current(job, work):
                    found = listener.hear(path)  # once more, before everything heard so far is given up
                self.delivery._rest_later()
                if found is None:
                    return None
                heard.append(found)
                work["done"] = number + 1
        return heard

    def _measure(self, job, work, begin, end, text, same):
        try:
            x, rate = self.delivery._cut(job, begin, end)
            parts = []
            for chunk in self.delivery.parts(job, begin, end):
                a, b = chunk["from"] - begin, chunk["to"] - begin
                parts.append((a, x[int(round(a * rate)):int(round(b * rate))], rate))
            heard = same["heard"] if same and (text is not None or same["heard"] is not None) else None
            if heard is None and not (same and text is not None):
                heard = self._listen(job, work, parts)
            if not self._current(job, work):
                return
            if text is None:
                if heard is None and (self._saved(job) or {}).get("text"):  # never wipe words because of the listener
                    work.update(status="problem", problem="The recording could not be listened to this time, so your words "
                                "and drawings were not changed. Press “Write down my words” to try again, or type them.")
                    return
                text = self._heard_text(heard or [])
            sentences = [chunk["text"] for chunk in sentences_of(text)]
            said = [word for sentence in sentences for word in words.split(sentence)]
            placed = words.place_parts(said, [(at, part, r, heard[n] if heard is not None and n < len(heard) else None)
                                              for n, (at, part, r) in enumerate(parts)])
            kept = [{"word": w["word"], "start": w["start"], "end": w["end"], "sure": bool(w["sure"])} for w in placed]
            # Melody and loudness don't depend on the words, so a corrected word needs no new measuring.
            graph = {**same["graph"], "words": kept} if same else carry.measure(x, rate, placed)
            sure = heard is not None and (not kept or sum(w["sure"] for w in kept) >= 0.5 * len(kept))
            with self.delivery.lock:
                if not self._current(job, work) or job.state["status"] != "draft":
                    return
                newest = self._saved(job) or {}
                write_json(job.folder / "performance.json", {
                    "from": round(begin, 3), "to": round(end, 3), "heard": heard, "text": text, "sentences": sentences,
                    "graph": graph, "smooth": newest.get("smooth", 0), "sure": bool(sure),
                    "drawings": _kept_drawings(newest.get("sentences", []), newest.get("drawings", {}), sentences)})
                _remove(job.folder.glob("mine-*.wav"))
                del self.working[job.id]
        except Exception as error:
            log.exception("could not write down the words")
            if self._current(job, work):
                work.update(status="problem", problem=f"The recording could not be listened to. Please try again. "
                                                      f"Details: {error}")

    def get(self, job):
        # In this order: if the listening has just ended, what it saved is already there to be read.
        work = self.working.get(job.id)
        saved = self._saved(job)
        status = work["status"] if work else "ready" if saved else "none"
        if status == "problem" and saved and saved["sentences"]:
            status = "ready"  # the words from before are still good; "problem" says what went wrong
        found = saved or {"from": job.fixed["trim"][0], "to": job.fixed["trim"][1], "text": "", "sentences": [],
                          "drawings": {}, "smooth": 0, "sure": False}
        return {"status": status, "done": work["done"] if work else 0, "total": work["total"] if work else 0,
                "problem": work["problem"] if work else "", "from": found["from"], "to": found["to"], "text": found["text"],
                "sentences": [{"n": n, "text": text, "shaped": str(n) in found["drawings"]}
                              for n, text in enumerate(found["sentences"], 1)],
                "smooth": int(round(found["smooth"] * 100)), "sure": found["sure"], "can_listen": self.can_listen}

    def _sentence(self, job, n):
        saved = self._ready(job)
        if not 1 <= n <= len(saved["sentences"]):
            raise Problem("That sentence is not part of this item.")
        return saved, _spans(saved)[n - 1]

    def piece(self, job, n):
        """One sentence of my delivery, for the graph. The same shape as a finished sentence."""
        saved, (begin, end) = self._sentence(job, n)
        graph = carry.edit(saved["graph"], smooth=saved["smooth"])
        counts = [len(words.split(text)) for text in saved["sentences"]]
        first = sum(counts[:n - 1])
        said = [{**w, "start": round(max(0.0, w["start"] - begin), 3), "end": round(max(0.0, w["end"] - begin), 3)}
                for w in graph["words"][first:first + counts[n - 1]]]
        at = begin + np.arange(max(2, int(round((end - begin) / carry.STEP)) + 1)) * carry.STEP
        pitch, loud, hums = self._sampled(graph, at)
        drawn = saved["drawings"].get(str(n))
        return {"n": n, "text": saved["sentences"][n - 1], "words": said, "words_sure": True, "can_listen": False,
                "step": carry.STEP, "seconds": round(end - begin, 3),
                "notes": [round(float(p), 2) if h else None for p, h in zip(pitch, hums)],
                "loud": [round(float(10 ** (v / 20)), 5) for v in loud], "before": None,
                "shape": drawn or {}, "shaped": bool(drawn)}

    @staticmethod
    def _sampled(graph, at):
        """Pitch, loudness and whether the voice hums, at these moments of the graph."""
        points = np.arange(len(graph["pitch"])) * graph["step"]
        return (np.interp(at, points, graph["pitch"]), np.interp(at, points, graph["loud"]),
                np.interp(at, points, np.asarray(graph["hums"], float)) > 0.5)

    def draw(self, job, n, drawn):
        with self.delivery.lock:
            self._draft(job)
            saved, (begin, end) = self._sentence(job, n)
            kept = tidy_drawing(drawn, end - begin)
            if kept:
                saved["drawings"][str(n)] = kept
            else:
                saved["drawings"].pop(str(n), None)
            write_json(job.folder / "performance.json", saved)
        return bool(kept)

    def smooth(self, job, value):
        with self.delivery.lock:
            self._draft(job)
            saved = self._ready(job)
            saved["smooth"] = _percent(value) / 100
            write_json(job.folder / "performance.json", saved)
        return self.get(job)

    def sound(self, job, n):
        """That stretch of my recording, to hear what was measured. It is only for the page."""
        if not self.has_recording(job):
            raise Problem("There is no recording for this delivery.")
        saved, (begin, end) = self._sentence(job, n)
        begin, end = saved["from"] + begin, saved["from"] + end
        path = job.folder / f"mine-{round(begin * 1000)}-{round(end * 1000)}.wav"  # a file, so that a player can seek in it
        with self.delivery.lock:
            if not path.is_file():
                x, rate = self.delivery._cut(job, begin, end)
                write_sound(path, as_int(x), rate)
        return path

    def estimate(self, job, engine):
        saved = self._saved(job)
        if saved and saved["sentences"]:
            chunks, seconds = sentences_of(saved["text"]), saved["graph"]["seconds"]
        else:
            seconds = job.fixed["trim"][1] - job.fixed["trim"][0]
            chunks = [{"text": "x" * int(seconds * SPOKEN)}]
        return self.jobs.estimate(engine, chunks) + seconds * (CARRYING + (LISTENING if self.can_listen else 0))

    # ----- starting to speak -----
    def convert(self, job_id, begin, end, voice_id, engine_id, values, strength):
        """Freeze the edited graph and start the fresh reading. The recording is not opened from here on."""
        jobs = self.jobs
        job = jobs.get(job_id)
        self._draft(job)
        engine = jobs.engine(engine_id)
        if engine.kind != "voice":
            raise Problem("Please choose a model that can read text.")
        sample = jobs.voices.check_for(voice_id, engine)
        strength = _percent(strength)
        with self.delivery.lock:
            work = self.working.get(job.id)
            if work and work["status"] == "listening":
                raise Problem("The words are still being written down. Please wait a moment.")
            saved = self._ready(job)
            if self.has_recording(job) and (abs(saved["from"] - max(0.0, begin)) >= CLOSE
                                            or abs(saved["to"] - min(end, job.fixed["seconds"])) >= CLOSE):
                raise Problem("You moved the trim markers. Press “Write down my words” again first.")
            chunks = sentences_of(saved["text"])
            drawn = [(a, b, saved["drawings"].get(str(n))) for n, (a, b) in enumerate(_spans(saved), 1)]
            graph = carry.edit(saved["graph"], drawn, saved["smooth"])
            with jobs.lock:
                jobs._must_be_free()
                self._draft(job)
                copied = None
                if sample:
                    copied = "voice" + sample.suffix.lower()
                    shutil.copyfile(sample, job.folder / copied)
                write_json(job.folder / "graph.json", graph)
                fixed = {**job.fixed, "mode": "fresh", "engine": engine.id, "engine_name": engine.name,
                         "text": saved["text"], "chunks": chunks, "settings": jobs.clamped(engine, values),
                         "voice": voice_id, "voice_name": sample.stem if sample else "Built-in voice",
                         "voice_file": copied, "trim": [saved["from"], saved["to"]], "speech": graph["seconds"],
                         "strength": strength}  # where the slider started; state.json has where it is now
                write_json(job.folder / "job.json", fixed)
                job.fixed, job.total, job.fresh = fixed, len(chunks), True
                job.state.update(strength=strength, first_strength=strength)
                job.state.pop("doubtful", None)
                self.forget(job)
                jobs._run(job)
        return job

    # ----- the fresh reading -----
    def _hear(self, path, stop):
        """Listen without making Stop wait."""
        found = []
        thread = threading.Thread(target=lambda: found.append(self.delivery.listener.hear(path)), daemon=True)
        thread.start()
        while thread.is_alive() and not stop.is_set():
            thread.join(0.1)
        if stop.is_set():  # also when the app is closing, so that no guessed words are saved for good
            raise Stopped
        self.delivery._rest_later()
        return found[0] if found else None

    def speak(self, job, number, voice):
        """Say one sentence fresh. If a word comes out wrong, missing or extra it is made again, and the best take is kept.
        A mistake that comes out the same twice is a name or a spelling that the listener can't get. Returns how long the model took for one take."""
        text = spoken_text(job.fixed["chunks"][number - 1])
        expected, stop = words.split(text), self.jobs.stop_flag
        take, kept = job.folder / "out.wav", job.folder / "best.new"
        best, first, took = None, None, 0
        for attempt in range(TAKES):
            begun = time.monotonic()
            self.jobs.host.speak(text, job.fixed["settings"], voice, take, stop)
            took = took or time.monotonic() - begun
            heard = self._hear(take, stop)
            if heard is None:  # it can't be checked, so a take that was checked is the better one to keep
                if best is None:
                    patiently(lambda: take.replace(kept))
                    best = (0, None, "")
                break
            said = " ".join(w["word"] for w in heard)
            errors, wrong = word_errors(text, said), mismatches(text, said)
            if best is None or errors < best[0]:
                patiently(lambda: take.replace(kept))
                best = (errors, heard, said)
            if not errors or wrong == first:
                break
            log.warning("sentence %s had %s wrong words", number, errors)
            first = wrong if first is None else first
            if attempt and not too_wrong(best[0], len(expected)):
                break
        doubtful = [one for one in job.state.get("doubtful", []) if one["n"] != number]
        if best[0]:
            doubtful.append({"n": number, "heard": best[2]})
        job.state["doubtful"] = sorted(doubtful, key=lambda one: one["n"])
        job.save()  # before the sentence counts as done
        fresh = job.folder / f"fresh-{number:05d}.wav"
        patiently(lambda: kept.replace(fresh))
        sound, rate = read_sound(fresh)
        everything = read_json(job.folder / "fresh.json", {})
        everything[str(number)] = words.place(expected, best[1], as_float(sound), rate)
        write_json(job.folder / "fresh.json", everything)
        return took

    def time_left(self, job, speaking, spent):
        """Seconds of listening and bending still to come, on top of the speaking itself."""
        chunks = job.fixed["chunks"]
        all_letters = sum(letters(chunk["text"]) for chunk in chunks) or 1
        seconds = job.fixed.get("speech", 0)
        rest = sum(letters(chunk["text"]) for chunk in chunks[job.done:]) / all_letters
        listening = LISTENING * seconds * rest if self.can_listen else 0
        bending = CARRYING * seconds
        return listening + (bending if speaking else max(bending - spent, 1))

    # ----- bending to the graph -----
    def carried(self, job, number, strength=None):
        strength = job.state.get("strength", START_STRENGTH) if strength is None else strength
        return job.folder / f"carried-{strength:03d}-{number:05d}.wav"

    def whole(self, job, strength=None):
        strength = job.state.get("strength", START_STRENGTH) if strength is None else strength
        return job.folder / f"whole-{strength:03d}.wav"

    def words_file(self, job, strength=None):
        """Where the words of a finished item's sentences are. There is one file for each strength."""
        if not job.fresh:
            return job.folder / "words.json"
        return job.folder / f"words-{job.state['strength'] if strength is None else strength:03d}.json"

    def shapes_file(self, job, strength=None):
        """Drawings by hand. Their pauses sit at times in the sentences, so a fresh item has them for each strength."""
        if not job.fresh:
            return job.folder / "shapes.json"
        return job.folder / f"shapes-{job.state['strength'] if strength is None else strength:03d}.json"

    def _parts(self, job, pool):
        if self.prepared and self.prepared[0] == job.id:
            return self.prepared[1]
        said = read_json(job.folder / "fresh.json", {})

        def one(number):
            sound, rate = read_sound(job.folder / f"fresh-{number:05d}.wav")
            return carry.part(as_float(sound), rate, said[str(number)])
        try:
            parts = list(pool.map(one, range(1, job.total + 1)))
        except (OSError, KeyError, RuntimeError) as error:
            raise Problem("The sentences of this item are missing, so it can't be changed. Make it again.") from error
        self.prepared = (job.id, parts)
        return parts

    def carry(self, job, strength, stop=None):
        """Write the sentences, their words and the whole sound for one strength. Files that exist are left alone,
        because the same strength always gives the same sound and one of them may be playing."""
        graph = read_json(job.folder / "graph.json")
        if not graph:
            raise Problem("The delivery of this item is missing, so it can't be changed. Make it again.")
        chunks = job.fixed["chunks"]
        with ThreadPoolExecutor(3) as pool:
            parts = self._parts(job, pool)

            def one(n):
                if stop and stop.is_set():
                    raise Stopped
                between = 0.6 if n + 1 < len(chunks) and chunks[n + 1]["new_paragraph"] else 0.25
                sound, (times, lands) = carry.sentence(parts, graph, n, strength / 100, between)
                target = self.carried(job, n + 1, strength)
                if not target.is_file():
                    write_sound(target, as_int(sound), parts[n]["rate"])
                placed = []
                for word in parts[n]["words"]:
                    start = float(np.interp(word["start"] + 0.02, times, lands)) - 0.02
                    end = float(np.interp(word["end"] - 0.02, times, lands)) + 0.02
                    placed.append({"word": word["word"], "start": round(max(0.0, start), 3), "end": round(max(0.0, end), 3),
                                   "sure": word["sure"]})
                return placed, len(sound) / parts[n]["rate"]
            made = list(pool.map(one, range(len(parts))))
        write_json(self.words_file(job, strength),
                   {str(n): {"words": placed, "sure": True} for n, (placed, _) in enumerate(made, 1)})
        whole = self.whole(job, strength)
        if not whole.is_file():
            new = job.folder / "whole.new"
            self.jobs.join(job, new, job.total, lambda n: self.carried(job, n, strength), gaps=False)
            patiently(lambda: new.replace(whole))
        return round(sum(seconds for _, seconds in made), 1)

    def ensure(self, job):
        """Make the current files again if one of them is missing."""
        needed = [self.whole(job), self.words_file(job), *(self.carried(job, n) for n in range(1, job.total + 1))]
        if all(path.is_file() for path in needed):
            return
        with self.delivery.lock:
            self.jobs.get(job.id)
            self.carry(job, job.state["strength"])

    def _finished(self, job):
        self.jobs.get(job.id)
        if not job.fresh or job.state["status"] != "done":
            raise Problem("This can only be changed for a finished Act it out reading.")

    def strength(self, job, value):
        """Move the slider: bend the speech that was already made. No model is needed."""
        strength = _percent(value)
        with self.delivery.lock:
            self._finished(job)
            self.ensure(job)
            old = job.state["strength"]
            if strength != old:
                import soundfile as sf
                drawings = self.delivery._shapes(job)
                paused = [n for n, drawn in drawings.items() if drawn.get("pauses")]
                before = {n: sf.info(str(self.carried(job, int(n), old))).duration for n in paused}
                seconds = self.carry(job, strength)
                for n in paused:  # pauses keep their place in a sentence that became longer or shorter
                    ratio = sf.info(str(self.carried(job, int(n), strength))).duration / before[n]
                    drawings[n]["pauses"] = [{**p, "at": round(p["at"] * ratio, 3)} for p in drawings[n]["pauses"]]
                # Everything for the new strength is on disk under its own names. Saving the state is the one switch,
                # so closing the app at any moment leaves sound, words and drawings that belong together.
                write_json(self.shapes_file(job, strength), drawings)
                with self.jobs.lock:
                    job.state.update(strength=strength, audio_seconds=seconds)
                    job.save()
                self.delivery.forget_pieces(job)
                self._remove_others(job, strength, old)
        return strength

    def _remove_others(self, job, strength, before):
        """The sound of the strength before stays until the next move: a player may have just been given its name."""
        keep = {f"{strength:03d}", f"{before:03d}"}
        for pattern in ("carried-*.wav", "words-*.json", "whole-*.wav"):
            _remove(path for path in job.folder.glob(pattern) if path.stem.split("-")[1] not in keep)
        _remove(path for path in job.folder.glob("shapes-*.json") if path != self.shapes_file(job, strength))

    def before(self, job, n):
        """My delivery laid on the new sentence's clock, word by word, to show behind the graph."""
        graph = read_json(job.folder / "graph.json")
        placed = read_json(self.words_file(job), {}).get(str(n), {}).get("words")
        if not graph or not placed:
            return None
        import soundfile as sf
        seconds = sf.info(str(job.part(n))).duration
        first = sum(len(words.split(chunk["text"])) for chunk in job.fixed["chunks"][:n - 1])
        mine = graph["words"][first:first + len(placed)]
        new = np.array([t for w in placed for t in (w["start"], w["end"])])
        old = np.array([t for w in mine for t in (w["start"], w["end"])])
        new = np.concatenate([[0], new, [max(seconds, new[-1])]])
        old = np.concatenate([[max(0.0, old[0] - new[1])], old, [old[-1] + new[-1] - new[-2]]])
        at = np.arange(max(2, int(round(seconds / carry.STEP)) + 1)) * carry.STEP
        there = np.interp(at, np.maximum.accumulate(new + np.arange(len(new)) * 1e-6), old)
        pitch, loud, hums = self._sampled(graph, there)
        return {"step": carry.STEP, "seconds": round(seconds, 3), "middle_hz": 0.0,
                "notes": [round(float(p), 2) if h else None for p, h in zip(pitch, hums)],
                "loud": [round(float(10 ** (v / 20)), 5) for v in loud]}

    # ----- results -----
    def version_saved(self, job):
        """Is the current strength already in the results folder?"""
        state = job.state
        if state["strength"] == state.get("first_strength") and state.get("file") and Path(state["file"]).is_file():
            return True
        return any(v["strength"] == state["strength"] and Path(v["file"]).is_file() for v in state.get("versions", []))

    def result_file(self, job):
        """The file in the results folder that matches the slider, or the first result."""
        for version in reversed(job.state.get("versions", [])):
            if version["strength"] == job.state["strength"] and Path(version["file"]).is_file():
                return Path(version["file"])
        path = Path(job.state["file"])
        if not path.is_file():
            raise Problem("The sound file has been moved or deleted, so it can't be shown here.")
        return path

    def download_name(self, job):
        if self.version_saved(job):
            return self.result_file(job).name
        return f"{self.jobs.stem(job)} ({job.state['strength']}%).wav"

    def save_version(self, job):
        """Save the current strength as a new result. Nothing is ever written over."""
        with self.delivery.lock:
            self._finished(job)
            self.ensure(job)
            new = job.folder / "version.new"
            shutil.copyfile(self.whole(job), new)
            stem = f"{self.jobs.stem(job)} ({job.state['strength']}%)"
            with self.jobs.lock:
                path = place_without_overwriting(new, self.settings.results, stem, taken=self.jobs.names_in_history())
                job.state["versions"] = job.state.get("versions", []) + [{"file": str(path), "strength": job.state["strength"]}]
                job.save()
        return path

    # ----- saved deliveries -----
    def _file(self, delivery_id):
        """Only files that are really there are accepted, so a path can't be smuggled in."""
        for path in self.folder.glob("*.json"):
            if path.stem == delivery_id:
                return path
        raise Problem("That saved delivery is no longer there.")

    def _read(self, delivery_id):
        path = self._file(delivery_id)
        found = read_json(path)
        if not isinstance(found, dict) or "graph" not in found:
            raise Problem("That saved delivery is damaged and can't be read.")
        return path, found

    def _entry(self, path, found):
        return {"id": path.stem, "name": found.get("name", path.stem), "created": found.get("created", 0),
                "text": found.get("text", ""), "seconds": found["graph"]["seconds"]}

    def deliveries(self):
        out = []
        for path in self.folder.glob("*.json"):
            found = read_json(path)
            if isinstance(found, dict) and "graph" in found:
                out.append(self._entry(path, found))
        return sorted(out, key=lambda one: one["created"], reverse=True)

    def save_delivery(self, job_id, name):
        name = _name(name)
        with self.delivery.lock:
            job = self.jobs.get(job_id)
            saved = self._ready(job)
            path = self.folder / f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}.json"
            found = {"name": name, "created": time.time(),
                     **{key: saved[key] for key in ("text", "sentences", "drawings", "smooth", "graph", "sure")}}
            write_json(path, found)
        return self._entry(path, found)

    def use_delivery(self, delivery_id):
        """A new draft with these words and this delivery, and no recording."""
        with self.delivery.lock:
            _, found = self._read(delivery_id)
            folder = self.jobs.new_folder()
            try:
                seconds = found["graph"]["seconds"]
                write_json(folder / "performance.json", {
                    "from": 0.0, "to": seconds, "heard": None,
                    **{key: found[key] for key in ("text", "sentences", "drawings", "smooth", "graph", "sure")}})
                return self.jobs.add_draft(folder, found["name"], seconds, [])
            except BaseException:
                shutil.rmtree(folder, ignore_errors=True)  # only the folder made just above
                raise

    def rename_delivery(self, delivery_id, name):
        name = _name(name)
        with self.delivery.lock:
            path, found = self._read(delivery_id)
            write_json(path, {**found, "name": name})

    def delete_delivery(self, delivery_id):
        from . import windows
        with self.delivery.lock:
            windows.recycle(self._file(delivery_id))


def _remove(paths):
    for path in paths:
        try:
            path.unlink()
        except OSError:
            pass  # still being played; removed another time


def _percent(value):
    value = float(value)
    return int(round(min(max(value, 0), 100))) if np.isfinite(value) else START_STRENGTH


def _name(name):
    name = " ".join(str(name).split())[:120]
    if not name:
        raise Problem("Please type a name.")
    return name
