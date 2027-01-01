"""Act it out with a fresh reading: words and graph only, the slider, Stop and Resume, and saved deliveries."""
import hashlib
import io
import json
import shutil
import subprocess
import threading
import time
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf

from tests.test_app import AppCase, tone
from tests.test_delivery import RATE, hum, wav
from voiceapp import perform
from voiceapp.settings import APP

SAID = "Hello there my good old friend. This is the second sentence now."
FIRST, SECOND = "Hello there my good old friend.", "This is the second sentence now."
NOISE = wav(np.random.default_rng(5).normal(0, 0.2, 3 * RATE))


class Ears:
    """A pretend listener. Of the recording it hears `said`; of a fresh reading it hears what the model was asked to say."""

    def __init__(self, case):
        self.case, self.said, self.broken, self.wrong, self.asked = case, SAID, False, [], []
        self.gate = self.held = None  # the next question about the recording waits here
        self.progress = []

    def hear(self, path):
        if self.broken:
            return None
        seconds = sf.info(str(path)).duration
        self.asked.append(Path(path).name)
        if Path(path).name == "out.wav":
            text = [c for c in self.case.commands if c["do"] == "speak"][-1]["text"]
            if self.wrong:
                text = self.wrong.pop(0)
        else:
            if self.gate:
                self.held, self.gate = self.gate, None
                self.held.wait(10)
            text = self.said
            if isinstance(text, list):  # a long recording: what is heard in each part
                self.progress.append(tuple((work["done"], work["total"]) for work in self.case.jobs.performer.working.values()))
                text = text[int(Path(path).stem)]
        found = text.split()
        step = (seconds - 0.4) / max(1, len(found))
        return [{"word": word, "start": round(0.1 + n * step, 3), "end": round(0.05 + (n + 1) * step, 3)}
                for n, word in enumerate(found)]

    def pause(self):
        pass

    def close(self):
        if self.held:
            self.held.set()


class PerformCase(AppCase):
    def open(self):
        super().open()
        self.commands = getattr(self, "commands", [])
        self.voices_sent = getattr(self, "voices_sent", [])
        self.ears = self.jobs.delivery.listener = Ears(self)
        real = self.jobs.host._write

        def write(command):  # everything that really reaches the worker
            self.commands.append(dict(command))
            if command.get("voice"):
                self.voices_sent.append(Path(command["voice"]).read_bytes())
            real(command)
        self.jobs.host._write = write

    def call(self, method, path, code=200, **more):
        answer = self.client.request(method, path, **more)
        self.assertEqual(answer.status_code, code, f"{path}: {answer.text[:300]}")
        return answer.json()

    def spoken(self):
        return [c for c in self.commands if c["do"] == "speak"]

    def record(self, x=None, name="take.wav"):
        data = wav(hum(6, pauses=[(2.6, 3.1)]) if x is None else x)
        return self.call("post", "/api/recordings", files={"file": (name, data)}, data={"name": name})

    def listen(self, job, text=None, begin=0, end=999, code=200):
        answer = self.call("post", f"/api/jobs/{job['id']}/performance", code,
                           json={"begin": begin, "end": end, "text": text})
        if code != 200:
            return answer
        self.until(lambda: self.performance(job)["status"] != "listening")
        return self.performance(job)

    def performance(self, job):
        return self.call("get", f"/api/jobs/{job['id']}/performance")

    def draft(self, x=None):
        job = self.record(x)
        self.listen(job)
        return job

    def say(self, job, strength=50, voice="built-in", code=200, **more):
        body = {"begin": 0, "end": 999, "voice": voice, "keep_accent": False, "engine": "fake", "strength": strength, **more}
        answer = self.call("post", f"/api/jobs/{job['id']}/convert", code, json=body)
        return self.wait(job) if code == 200 else answer

    def again(self, job):
        return self.call("post", f"/api/jobs/{job['id']}/again")

    def folder(self, job):
        return self.settings.jobs / job["id"]

    def slide(self, job, strength):
        return self.call("post", f"/api/jobs/{job['id']}/strength", json={"strength": strength})

    def sound(self, path):
        answer = self.client.get(path)
        self.assertEqual(answer.status_code, 200, answer.text[:200])
        return sf.read(io.BytesIO(answer.content), dtype="int16")[0]

    def made(self, job):
        """A fingerprint of every sound a fresh reading left behind, and of its result."""
        files = {p.name: p.read_bytes() for p in self.folder(job).glob("*.wav") if p.name != "recording.wav"}
        files["graph"] = (self.folder(job) / "graph.json").read_bytes()
        files["result"] = Path(self.call("get", f"/api/jobs/{job['id']}")["file"]).read_bytes()
        return {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}


class IsolationTests(PerformCase):
    def test_only_words_and_graph_reach_the_result(self):
        """The recording is swapped or removed the moment the performance is frozen. Nothing that is made may change."""
        sample = tone(12)
        voice = self.add_voice(sample).json()["voice"]
        first = self.draft()
        copies = [self.again(first), self.again(first), self.again(first), self.again(first)]

        def meddle(job, change):
            real = self.jobs._run

            def run(found):
                change(found.folder / "recording.wav")
                self.jobs._run = real
                real(found)
            self.jobs._run = run
            self.say(job, 70, voice)

        self.say(first, 70, voice)
        meddle(copies[0], lambda path: path.write_bytes(NOISE))
        meddle(copies[1], lambda path: path.unlink())
        (self.folder(copies[2]) / "recording.wav").write_bytes(NOISE)  # swapped before the Say button
        self.say(copies[2], 70, voice)
        (self.folder(copies[3]) / "recording.wav").unlink()
        self.say(copies[3], 70, voice)
        self.assertEqual((self.folder(copies[0]) / "recording.wav").read_bytes(), NOISE)
        self.assertFalse((self.folder(copies[1]) / "recording.wav").exists())
        jobs = [first, *copies]
        for strength in (70, 100):
            for job in jobs:
                self.slide(job, strength)
            results = [self.made(job) for job in jobs]
            self.assertIn(f"carried-{strength:03d}-00001.wav", results[0])
            for other in results[1:]:
                self.assertEqual(results[0], other)
        graph = json.loads((self.folder(first) / "graph.json").read_text(encoding="utf-8"))
        self.assertEqual(set(graph), {"step", "seconds", "pitch", "hums", "loud", "words"})
        self.assertEqual((graph["step"], type(graph["seconds"])), (0.05, float))  # 20 a second: no sound fits in that
        for name, kinds in (("pitch", (int, float)), ("loud", (int, float)), ("hums", (bool,))):
            self.assertAlmostEqual(len(graph[name]), graph["seconds"] / 0.05 + 1, delta=1)
            self.assertTrue(all(type(value) in kinds for value in graph[name]), name)
        for word in graph["words"]:
            self.assertEqual(set(word) - {"pace"}, {"word", "start", "end", "sure"})
            self.assertEqual([type(word[key]) for key in ("word", "sure")], [str, bool])
            self.assertTrue(all(type(word[key]) in (int, float) for key in ("start", "end", "pace") if key in word))
        self.assertEqual(len(self.spoken()), 10)
        stored = (self.settings.voices / voice).read_bytes()
        self.assertEqual(self.voices_sent, [stored] * 10)
        for command in self.spoken():
            self.assertIsNone(command["recording"])
            self.assertEqual(Path(command["voice"]).name, "voice.wav")
            self.assertNotIn("recording", json.dumps(command).replace('"recording": null', ""))


class WordTests(unittest.TestCase):
    def test_word_check(self):
        for expected, heard in (("I pre-read ten books.", "i pre read 10 books"), ("You're sure it's fine?", "you are sure it is fine"),
                                ("In nineteen ninety nine, then.", "in 1999 then"), ("One hundred and five.", "105"),
                                ('"Well" \u2014 she said.', "well she said"), ("We can't go.", "we cannot go")):
            self.assertEqual(perform.word_errors(expected, heard), 0, expected)
        self.assertEqual(perform.word_errors("one two three", ""), 1)  # numbers in a row count as one
        self.assertEqual(perform.word_errors(FIRST, "Hello there my good new friend"), 1)
        self.assertFalse(perform.too_wrong(1, 2))
        self.assertFalse(perform.too_wrong(2, 10))
        self.assertTrue(perform.too_wrong(3, 10))
        self.assertEqual(perform.clean_text("[a[laugh]] Hi [angry] there. "), "Hi there.")
        self.assertEqual(perform.clean_text("Very funny [laugh], indeed."), "Very funny, indeed.")
        self.assertEqual([c["text"] for c in perform.sentences_of("Here is the first one. \u2014\n\n... ")], ["Here is the first one. \u2014"])


class DraftTests(PerformCase):
    def test_words_and_graph_can_be_changed_before_anything_is_made(self):
        job = self.record()
        base = f"/api/jobs/{job['id']}/performance"
        self.assertEqual(self.performance(job)["status"], "none")
        self.call("get", f"{base}/1", 400)
        self.say(job, code=400)
        found = self.listen(job)
        self.assertEqual((found["status"], found["text"], found["sure"], found["can_listen"], found["smooth"]),
                         ("ready", SAID, True, True, 0))
        self.assertEqual([s["text"] for s in found["sentences"]], [FIRST, SECOND])
        piece = self.call("get", f"{base}/1")
        self.assertEqual(set(piece), {"n", "text", "words", "words_sure", "can_listen", "step", "seconds", "notes", "loud",
                                      "before", "shape", "shaped"})
        self.assertEqual(len(piece["notes"]), len(piece["loud"]))
        self.assertAlmostEqual((len(piece["loud"]) - 1) * piece["step"], piece["seconds"], delta=0.05)
        self.assertTrue(all(v > 0 for v in piece["loud"]))
        self.assertEqual([w["word"] for w in piece["words"]], FIRST.split())
        self.assertLess(piece["words"][0]["start"], 0.5)
        mine = self.sound(f"{base}/1/sound")
        self.assertAlmostEqual(len(mine) / RATE, piece["seconds"], delta=0.02)
        part = self.client.get(f"{base}/1/sound", headers={"Range": "bytes=0-99"})
        self.assertEqual((part.status_code, len(part.content)), (206, 100))
        self.assertEqual(self.client.get(f"{base}/3").status_code, 400)
        self.assertGreater(self.call("get", f"/api/jobs/{job['id']}/estimate?engine=fake")["seconds"], 0)
        self.assertGreater(self.call("get", f"/api/jobs/{job['id']}/estimate?begin=0&end=6")["seconds"], 0)
        start = self.call("get", "/api/start")["act"]
        self.assertEqual((start["can_listen"], start["start_strength"]), (True, 50))

        plain = self.again(job)
        n = len(piece["notes"])
        self.assertTrue(self.call("post", f"{base}/1/shape", json={"pitch": [0.8] * n})["shaped"])
        self.assertTrue(self.call("post", f"{base}/2/shape", json={"loud": [0.5] * 40})["shaped"])
        self.assertFalse(self.call("post", f"{base}/2/shape", json={"loud": [0] * 40})["shaped"])
        self.call("post", f"{base}/2/shape", json={"loud": [0.5] * 40})
        self.assertEqual(self.call("post", f"{base}/smooth", json={"smooth": 100})["smooth"], 100)
        self.assertNotEqual(self.call("get", f"{base}/1")["notes"], piece["notes"])
        # a corrected word: nothing is listened to again, and only the changed sentence loses its drawing
        asked, graph = len(self.ears.asked), json.loads((self.folder(job) / "performance.json").read_text(encoding="utf-8"))["graph"]
        fixed = self.listen(job, SAID.replace("second", "[laugh] third"))
        self.assertEqual(len(self.ears.asked), asked)
        self.assertEqual(fixed["text"], SAID.replace("second", "third"))
        self.assertEqual([s["shaped"] for s in fixed["sentences"]], [True, False])
        self.assertEqual(fixed["smooth"], 100)
        saved = json.loads((self.folder(job) / "performance.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["graph"]["pitch"], graph["pitch"])
        self.assertEqual(self.listen(job, fixed["text"])["sentences"], fixed["sentences"])   # the same again: nothing redone
        self.assertEqual(self.listen(job)["text"], SAID)                                    # "write down my words" again
        self.say(job, code=400, begin=1.0)          # the markers moved since the words were written down
        self.say(job, code=400, engine="fake-change")
        self.say(job, code=400, engine="")

        drawn, bare = self.say(job), self.say(plain)
        self.assertNotEqual(Path(drawn["file"]).read_bytes(), Path(bare["file"]).read_bytes())
        self.assertEqual((self.folder(job) / "fresh-00001.wav").read_bytes(), (self.folder(plain) / "fresh-00001.wav").read_bytes())
        self.listen(job, code=400)
        self.call("post", f"{base}/smooth", 400, json={"smooth": 1})
        self.call("post", f"{base}/1/shape", 400, json={})

    def test_without_a_listener_the_words_are_typed(self):
        self.ears.broken = True
        job = self.record()
        found = self.listen(job)
        self.assertEqual((found["status"], found["text"], found["sentences"], found["can_listen"]), ("ready", "", [], False))
        self.say(job, code=400)
        typed = 'She said \u201cten books\u201d \u2014 not 12. [angry] Then - quietly - she left the room.'
        found = self.listen(job, typed)
        self.assertEqual((found["sure"], len(found["sentences"])), (False, 2))
        self.assertNotIn("[", found["text"])
        self.assertEqual(self.listen(job)["text"], found["text"])  # no listener: typed words are never wiped
        done = self.say(job)
        self.assertEqual((done["mode"], done["strength"], done["text"]), ("fresh", 50, found["text"]))
        self.assertEqual(self.ears.asked, [])
        words = json.loads((self.folder(job) / "words-050.json").read_text(encoding="utf-8"))
        self.assertEqual(words["1"]["words"][-1]["word"], "12.")

    def test_silence_and_noise(self):
        self.ears.said = ""
        job = self.record(np.random.default_rng(1).normal(0, 0.05, 4 * RATE))
        found = self.listen(job)
        self.assertEqual((found["status"], found["sentences"]), ("ready", []))
        self.say(job, code=400)
        self.listen(job, "...", code=200)
        self.assertEqual(self.performance(job)["sentences"], [])
        x = hum(6, pauses=[(0, 5)])  # nearly all silence, with words typed
        quiet = self.record(x)
        self.listen(quiet, FIRST)
        self.assertEqual(self.say(quiet, 100)["status"], "done")
        noisy = self.record(np.random.default_rng(2).normal(0, 0.05, 4 * RATE))
        self.listen(noisy, FIRST)
        self.assertEqual(self.say(noisy, 100)["status"], "done")

    def test_long_recording_is_listened_to_in_parts(self):
        job = self.record(hum(50, pauses=[(14, 14.6), (30, 30.6), (44, 44.6)]))
        parts = len(self.jobs.delivery.parts(self.jobs.get(job["id"]), 0, 50))
        self.assertGreater(parts, 2)
        self.ears.said = [f"Part number {n} begins here and then it goes" for n in range(parts)]
        self.ears.said = [text if n == 0 else "on over the cut. " + text for n, text in enumerate(self.ears.said)]
        found = self.listen(job)
        self.assertEqual(self.ears.progress, [((n, parts),) for n in range(parts)])
        self.assertEqual((found["status"], found["sure"], len(found["sentences"])), ("ready", True, parts))
        saved = json.loads((self.folder(job) / "performance.json").read_text(encoding="utf-8"))
        starts = [w["start"] for w in saved["graph"]["words"]]
        self.assertEqual(starts, sorted(starts))
        self.assertGreater(starts[-1], 40)
        spanning = self.call("get", f"/api/jobs/{job['id']}/performance/2")  # begins in one part and ends in the next
        self.assertTrue(8 < spanning["seconds"] < 25, spanning["seconds"])
        self.assertEqual([spanning["words"][n]["word"] for n in (0, -1)], ["Part", "cut."])
        self.assertLess(spanning["words"][-1]["end"], spanning["seconds"] + 0.01)

    def test_listening_that_ends_while_it_is_asked_about(self):
        job = self.record()
        gate = self.ears.gate = threading.Event()
        self.call("post", f"/api/jobs/{job['id']}/performance", json={"begin": 0, "end": 999, "text": None})
        self.until(lambda: self.ears.asked)
        performer, real = self.jobs.performer, self.jobs.performer._saved

        def finish_during_the_read(found):
            saved = real(found)
            performer._saved = real
            gate.set()
            performer.wait()
            return saved
        performer._saved = finish_during_the_read
        answer = self.performance(job)
        self.assertTrue(answer["status"] == "listening" or answer["text"] == SAID, answer)

    def test_closed_just_as_the_reading_started(self):
        job = self.draft()
        folder = self.folder(job)
        before = json.loads((folder / "job.json").read_text(encoding="utf-8"))
        self.jobs.close()
        (folder / "job.json").write_text(json.dumps({**before, "mode": "fresh", "engine": "fake", "strength": 70,
                                                    "chunks": [{"text": FIRST, "new_paragraph": False}]}), encoding="utf-8")
        self.open()
        item = self.call("get", f"/api/jobs/{job['id']}")
        self.assertEqual((item["status"], item["mode"], item["total"], item["engine"]), ("draft", "", 0, "fake-change"))
        self.assertEqual(self.performance(job)["text"], SAID)
        self.assertEqual(self.say(job, 70)["strength"], 70)
        self.jobs.close()
        (folder / "state.json").unlink()  # lost: the item still opens, at the strength it was started with
        self.open()
        self.assertEqual(self.call("get", f"/api/jobs/{job['id']}")["strength"], 70)

    def test_keeping_my_accent_while_words_are_being_written_down(self):
        job = self.record()
        gate = self.ears.gate = threading.Event()
        self.call("post", f"/api/jobs/{job['id']}/performance", json={"begin": 0, "end": 999, "text": None})
        self.until(lambda: self.ears.asked)
        self.call("post", f"/api/jobs/{job['id']}/convert", json={"begin": 0, "end": 999, "voice": "built-in"})
        self.assertEqual(self.performance(job)["status"], "none")
        gate.set()
        self.wait(job)

    def test_delete_or_a_newer_request_while_listening(self):
        job = self.record()
        gate = self.ears.gate = threading.Event()
        self.ears.said = "This answer is out of date."
        begin = {"begin": 0, "end": 999, "text": None}
        answer = self.call("post", f"/api/jobs/{job['id']}/performance", json=begin)
        self.assertEqual(answer["status"], "listening")
        self.say(job, code=400)
        self.until(lambda: self.ears.asked)
        self.assertEqual(self.call("post", f"/api/jobs/{job['id']}/performance", json={**begin, "text": FIRST})["status"], "listening")
        self.until(lambda: self.performance(job)["status"] == "ready")
        gate.set()
        time.sleep(0.3)
        self.assertEqual(self.performance(job)["text"], FIRST)  # the older request did not write over it
        gate = self.ears.gate = threading.Event()
        other = self.record()
        self.call("post", f"/api/jobs/{other['id']}/performance", json=begin)
        self.until(lambda: len(self.ears.asked) > 2)
        self.assertEqual(self.client.delete(f"/api/jobs/{other['id']}").status_code, 200)
        gate.set()
        self.jobs.performer.wait()
        self.assertFalse(self.folder(other).exists())
        self.assertEqual(list(self.settings.data.glob("hear-*")), [])


class FinishedTests(PerformCase):
    def test_slider_graph_and_versions(self):
        job = self.draft()
        done = self.say(job)
        for key, value in (("mode", "fresh"), ("strength", 50), ("version", "050"), ("version_saved", True),
                           ("has_recording", True), ("text", SAID), ("why_not_shape", "")):
            self.assertEqual(done[key], value, key)
        self.assertEqual([p["text"] for p in done["pieces"]], [FIRST, SECOND])
        first, calls, asked = Path(done["file"]).read_bytes(), len(self.commands), len(self.ears.asked)
        url = f"/api/jobs/{job['id']}"
        opened = self.call("get", f"{url}/pieces/1")
        self.assertEqual((opened["words_sure"], opened["can_listen"]), (True, False))
        self.assertEqual(len(opened["before"]["notes"]), len(opened["notes"]))
        self.assertEqual(self.call("post", f"{url}/pieces/1/words")["words"], opened["words"])

        answer = self.slide(job, 0)
        self.assertEqual((answer["strength"], answer["version"], len(answer["pieces"])), (0, "000", 2))
        fresh = [sf.read(self.folder(job) / f"fresh-{n:05d}.wav", dtype="int16")[0] for n in (1, 2)]
        plain = np.concatenate([fresh[0], np.zeros(RATE // 4, "int16"), fresh[1]])
        self.assertTrue(np.array_equal(self.sound(f"{url}/sound"), plain))
        self.assertFalse(answer["version_saved"])
        self.assertFalse(self.call("get", url)["version_saved"])
        self.assertTrue(self.slide(job, 50)["version_saved"])  # the first result is at this strength
        self.slide(job, 0)
        self.assertEqual(sorted({p.name.split("-")[1] for p in self.folder(job).glob("carried-*")}), ["000", "050"])

        made = self.call("post", f"{url}/pieces/1/shape",
                         json={"pitch": [0.5] * 20, "pauses": [{"at": 1.0, "seconds": 0.3}]})["shaped"]
        self.call("post", f"{url}/shaped")
        self.assertTrue(self.call("get", url)["shaped_current"])
        before = self.sound(f"{url}/pieces/1/sound")
        length = len(self.sound(f"{url}/pieces/1/sound?plain=true"))
        self.slide(job, 100)
        self.assertFalse(self.call("get", url)["shaped_current"])
        after = self.call("get", f"{url}/pieces/1")
        self.assertNotEqual(after["shaped"]["version"], made["version"])
        self.assertFalse(np.array_equal(self.sound(f"{url}/pieces/1/sound"), before))
        longer = len(self.sound(f"{url}/pieces/1/sound?plain=true")) / length
        self.assertAlmostEqual(after["shape"]["pauses"][0]["at"], longer, delta=0.002)

        version = self.call("post", f"{url}/version")["file"]
        self.assertTrue(version.endswith("(100%).wav"), version)
        self.assertEqual(Path(version).read_bytes(), self.client.get(f"{url}/sound").content)
        self.assertEqual(Path(done["file"]).read_bytes(), first)
        self.assertNotEqual(self.call("post", f"{url}/version")["file"], version)
        self.assertTrue(self.call("get", url)["version_saved"])
        self.assertIn("100", self.client.get(f"{url}/sound?download=true").headers["content-disposition"])
        self.assertEqual((len(self.commands), len(self.ears.asked)), (calls, asked))  # the slider needs no model

        answers = []
        threads = [threading.Thread(target=lambda s=s: answers.append(self.slide(job, s)["strength"])) for s in (25, 75)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(answers), [25, 75])
        now = self.call("get", url)
        s = now["strength"]
        self.assertEqual(len({p.name.split("-")[1] for p in self.folder(job).glob("carried-*")}), 2)  # and the one before
        self.assertTrue((self.folder(job) / f"whole-{s:03d}.wav").is_file())
        (self.folder(job) / f"carried-{s:03d}-00001.wav").unlink()  # a lost file is made again
        self.assertEqual(self.call("get", url)["why_not_shape"], "")
        self.assertTrue((self.folder(job) / f"carried-{s:03d}-00001.wav").is_file())

        copy = self.again(job)
        self.assertEqual(self.performance(copy)["text"], SAID)
        self.assertEqual(self.client.delete(url).status_code, 200)
        self.assertEqual(len(self.bin), 5)  # first result, shaped, two versions and the folder
        self.assertEqual(list(self.settings.results.iterdir()), [])

    def test_wrong_words_are_made_again(self):
        self.ears.wrong = ["nothing like it", "Hello there my bad new dog", FIRST, "This is the second sentence today."]
        job = self.draft()
        self.say(job)
        self.assertEqual([c["text"] for c in self.spoken()], [FIRST] * 3 + [SECOND] * 2)
        self.commands.clear()
        self.ears.wrong = ["no", "Hello there", "nope", "This is the second sentence now."]
        other = self.again(job)
        self.say(other)
        self.assertEqual(len(self.spoken()), 4)
        placed = json.loads((self.folder(other) / "fresh.json").read_text(encoding="utf-8"))["1"]
        self.assertEqual([w["sure"] for w in placed], [False] * 6)  # the best take heard two words of six

    def test_stop_resume_close_and_reopen(self):
        self.ears.said = "Hello there my good old friend. Then slowly we say this one now."
        job = self.draft()
        self.call("post", f"/api/jobs/{job['id']}/convert",
                  json={"begin": 0, "end": 999, "voice": "built-in", "keep_accent": False, "engine": "fake"})
        self.until(lambda: (self.jobs.progress() or {}).get("done") == 1)
        self.assertIn("slowly", self.jobs.progress()["now"])
        self.assertGreater(self.jobs.progress()["seconds_left"], 0)
        self.call("post", "/api/stop")
        paused = self.wait(job, "paused")
        self.assertEqual((paused["done"], paused["total"], paused["mode"]), (1, 2, "fresh"))
        self.assertTrue(np.array_equal(self.sound(f"/api/jobs/{job['id']}/sound"),
                                       sf.read(self.folder(job) / "fresh-00001.wav", dtype="int16")[0]))
        self.jobs.close()
        self.open()
        self.commands.clear()
        real = self.jobs.performer.carry

        def stopped(found, strength, stop=None):  # Stop pressed while joining
            stop.set()
            return real(found, strength, stop)
        self.jobs.performer.carry = stopped
        self.call("post", f"/api/jobs/{job['id']}/resume")
        paused = self.wait(job, "paused")
        self.assertEqual((paused["done"], len(self.spoken())), (2, 1))
        self.jobs.close()
        self.open()
        self.commands.clear()
        self.call("post", f"/api/jobs/{job['id']}/resume")
        done = self.wait(job)
        self.assertEqual(self.commands, [])  # joining needs no model
        self.jobs.close()
        self.open()
        self.slide(job, 80)
        self.assertEqual(self.call("get", f"/api/jobs/{job['id']}")["strength"], 80)
        self.assertEqual(self.commands, [])
        self.assertTrue(Path(done["file"]).is_file())


class ReviewTests(PerformCase):
    def test_a_failing_listener_never_wipes_typed_words(self):
        job = self.draft()
        url = f"/api/jobs/{job['id']}/performance"
        self.listen(job, SAID.replace("old", "dear"))
        self.call("post", f"{url}/1/shape", json={"pitch": [0.8] * 40})
        kept = (self.folder(job) / "performance.json").read_bytes()
        self.ears.hear = lambda path: None  # fails, but is not yet given up on
        for begin in (0.5, 1.0):
            found = self.listen(job, None, begin=begin)
            self.assertEqual(found["status"], "ready")
            self.assertIn("not changed", found["problem"])
            self.assertEqual((found["text"], found["sentences"][0]["shaped"]), (SAID.replace("old", "dear"), True))
            self.assertEqual((self.folder(job) / "performance.json").read_bytes(), kept)

    def test_any_wrong_word_is_made_again(self):
        short = "Hello there my good friend."
        self.ears.wrong = [short, FIRST]  # one word missing, then right
        job = self.draft()
        self.say(job)
        self.assertEqual([c["text"] for c in self.spoken()], [FIRST] * 2 + [SECOND])
        self.assertEqual(self.call("get", f"/api/jobs/{job['id']}")["doubtful"], [])
        self.commands.clear()
        self.ears.wrong = [short, short]  # the same twice: the listener can't get that word
        other = self.again(job)
        self.assertEqual(self.say(other)["doubtful"], [{"n": 1, "heard": short}])
        self.assertEqual(len(self.spoken()), 3)
        self.commands.clear()
        self.ears.wrong = [short, "Hello there my good old dog."]  # two small mistakes: two takes, no third
        third = self.again(job)
        self.assertEqual([one["n"] for one in self.say(third)["doubtful"]], [1])
        self.assertEqual(len(self.spoken()), 3)
        self.jobs.close()
        self.open()
        self.assertEqual(self.call("get", f"/api/jobs/{other['id']}")["doubtful"], [{"n": 1, "heard": short}])

    def test_again_after_keeping_my_accent_uses_that_stretch(self):
        job = self.record()
        self.listen(job)
        self.call("post", f"/api/jobs/{job['id']}/convert", json={"begin": 1, "end": 4, "voice": "built-in"})
        self.wait(job)
        self.assertEqual(self.call("get", f"/api/jobs/{self.again(job)['id']}")["trim"], [1, 4])

    def test_closing_in_the_middle_of_a_slider_move(self):
        job = self.draft()
        self.say(job, 0)
        url = f"/api/jobs/{job['id']}"
        self.call("post", f"{url}/pieces/1/shape", json={"pauses": [{"at": 0.8, "seconds": 0.5}]})

        def now():
            opened = self.call("get", f"{url}/pieces/1")
            strength = self.call("get", url)["strength"]
            words = json.loads((self.folder(job) / f"words-{strength:03d}.json").read_text(encoding="utf-8"))
            self.assertEqual(opened["words"], words["1"]["words"])
            return strength, opened["shape"]["pauses"][0]["at"]
        start = now()
        self.slide(job, 100)
        moved = now()
        self.assertGreater(abs(start[1] - moved[1]), 0.05)
        self.slide(job, 0)
        start = now()
        for stop_at in ("switch", "tidy"):  # before and after the one thing that switches the strength
            found = self.jobs.get(job["id"])

            def closed(*args):
                raise RuntimeError("the app was closed here")
            if stop_at == "switch":
                found.save = closed
            else:
                self.jobs.delivery.forget_pieces = closed
            with self.assertRaises(RuntimeError):
                self.jobs.performer.strength(found, 100)
            self.jobs.close()
            self.open()
            after = now()
            self.assertEqual(after[0], 0 if stop_at == "switch" else 100)
            self.assertAlmostEqual(after[1], (start if stop_at == "switch" else moved)[1], delta=0.005)
            self.slide(job, 100)
            self.assertAlmostEqual(now()[1], moved[1], delta=0.005)
            self.slide(job, 0)

    def test_a_sound_just_handed_out_is_still_there(self):
        job = self.draft()
        self.say(job)
        url = f"/api/jobs/{job['id']}"
        found = self.jobs.get(job["id"])

        def handed_out():
            return [Path(self.jobs.sound(job["id"])), self.jobs.delivery.sound(found, 2, False),
                    self.jobs.delivery.sound(found, 1, False)]
        self.call("post", f"{url}/pieces/1/shape", json={"pitch": [0.8] * 30})
        old = handed_out()
        self.slide(job, 60)
        self.call("get", f"{url}/pieces/1")  # the graph fetches the sentence again and shapes it anew
        self.assertEqual([path.is_file() for path in old], [True] * 3)
        self.slide(job, 70)
        self.assertEqual([path.is_file() for path in old[:2]], [False] * 2)

    def test_saved_versions_and_drawings(self):
        job = self.draft()
        self.say(job)
        url = f"/api/jobs/{job['id']}"
        self.call("post", f"{url}/pieces/1/shape", json={"pitch": [0.8] * 30})
        self.slide(job, 80)
        version = self.call("post", f"{url}/version")["file"]
        # the slider's sound without drawings: what the main player, Download and "Save this version" all mean
        plain = self.client.get(f"{url}/sound").content
        self.assertEqual(Path(version).read_bytes(), plain)
        self.assertEqual(self.client.get(f"{url}/sound?download=true").content, plain)
        listed = self.call("get", "/api/history")["history"][0]
        self.assertEqual(listed["versions"], [version])

    def test_files_in_use_give_a_plain_reason(self):
        job = self.draft()
        self.say(job)
        (self.folder(job) / "carried-050-00001.wav").unlink()
        for error in (PermissionError("in use"), ValueError("odd")):
            def broken(*args, error=error):
                raise error
            self.jobs.performer.carry = broken
            item = self.call("get", f"/api/jobs/{job['id']}")
            self.assertIn("could not be made again", item["why_not_shape"])


class PageTests(unittest.TestCase):
    """The few words on the page that depend on what is saved."""

    def node(self, script):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        script = ('const assert = require("assert");\n'
                  'const source = (name) => require("fs").readFileSync(name, "utf8").replace(/\\r/g, "");\n'
                  'const take = (name, start) => source(name).match(new RegExp("^" + start + "[^]*?^}$", "m"))[0];\n'
                  'const h = (tag, props, ...inside) => ({ tag, ...props, inside });\n' + script)
        result = subprocess.run([node, "-"], input=script, cwd=APP, capture_output=True, text=True, encoding="utf-8",
                                timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_deleting_says_what_goes(self):
        self.node("""
const hasRecording = () => false;
eval(take("web/app.js", "function deletedText"));
const job = { status: "done", kind: "act" };
assert.ok(deletedText(job).includes("its sound file moves"));
assert.ok(deletedText({ ...job, versions: ["a"] }).includes("also the saved versions,"));
assert.ok(deletedText({ ...job, versions: ["a"], shaped_files: ["b"] }).includes("also the shaped ones and the saved versions,"));
""")

    def test_note_about_wrong_words_and_drawings(self):
        self.node("""
eval(take("web/act.js", "function doubtNote"));
assert.deepStrictEqual(doubtNote({ doubtful: [] }), []);
const many = [2, 3, 5, 6, 8].map((n) => ({ n, heard: "words " + n }));
const lines = doubtNote({ doubtful: many })[0].inside.map((line) => line.inside[0]);
assert.deepStrictEqual(lines, ["Please check sentence 2. The app heard: words 2", "Please check sentence 3. The app heard: words 3",
  "Please check sentence 5. The app heard: words 5", "and 2 more"]);
assert.ok(source("web/act.js").includes("keeps the slider’s sound without your drawing; “Save shaped version” includes it."));
""")


class OldAndSavedTests(PerformCase):
    def test_old_drafts_work_with_both_methods(self):
        job = self.record()  # no performance.json
        other = self.again(job)
        self.call("post", f"/api/jobs/{job['id']}/convert", json={"begin": 0, "end": 999, "voice": "built-in"})
        done = self.wait(job)
        self.assertEqual((done["mode"], done["has_recording"]), ("", True))
        self.assertNotIn("mode", json.loads((self.folder(job) / "job.json").read_text(encoding="utf-8")))
        self.assertEqual(Path(self.spoken()[-1]["recording"]).name, "in.wav")
        self.call("post", f"/api/jobs/{job['id']}/strength", 400, json={"strength": 10})
        third = self.again(job)
        self.listen(other)
        self.assertEqual(self.say(other)["mode"], "fresh")
        self.call("post", f"/api/jobs/{third['id']}/convert",
                  json={"begin": 0, "end": 999, "voice": "built-in", "keep_accent": True})
        self.assertEqual(Path(self.wait(third)["file"]).read_bytes(), Path(done["file"]).read_bytes())

    def test_saved_deliveries(self):
        job = self.record()
        self.call("post", "/api/deliveries", 400, json={"job": job["id"], "name": "Too soon"})
        self.listen(job)
        self.call("post", f"/api/jobs/{job['id']}/performance/1/shape", json={"pitch": [0.5] * 30})
        self.call("post", "/api/deliveries", 400, json={"job": job["id"], "name": "  "})
        saved = self.call("post", "/api/deliveries", json={"job": job["id"], "name": "My toast"})
        self.assertEqual(self.call("get", "/api/deliveries"), [saved])
        self.assertEqual((saved["name"], saved["text"]), ("My toast", SAID))
        kept = next((self.settings.data / "deliveries").glob("*.json"))
        self.assertLess(kept.stat().st_size, 20000)  # words and numbers only: no sound fits in that
        self.client.delete(f"/api/jobs/{job['id']}")

        draft = self.call("post", f"/api/deliveries/{saved['id']}/use")
        self.assertEqual((draft["status"], draft["title"]), ("draft", "My toast"))
        url = f"/api/jobs/{draft['id']}"
        self.assertFalse(self.call("get", url)["has_recording"])
        listed = self.call("get", "/api/history")["history"][0]
        self.assertEqual((listed["mode"], listed["has_recording"]), ("", False))
        found = self.performance(draft)
        self.assertEqual((found["status"], found["text"], found["sentences"][0]["shaped"]), ("ready", SAID, True))
        for path in (f"{url}/sound", f"{url}/recording", f"{url}/recording/sound", f"{url}/performance/1/sound"):
            self.assertIn("recording", self.call("get", path, 400)["problem"])
        self.listen(draft, "Other words entirely.", code=400)
        self.assertEqual(self.listen(draft, SAID)["status"], "ready")
        self.call("post", f"{url}/convert", 400, json={"begin": 0, "end": 6, "voice": "built-in"})
        copy = self.again(draft)
        done = self.say(draft)
        self.assertEqual((done["mode"], done["has_recording"]), ("fresh", False))
        listed = next(one for one in self.call("get", "/api/start")["history"] if one["id"] == draft["id"])
        self.assertEqual({key: done[key] for key in listed}, listed)
        self.slide(draft, 90)
        self.assertEqual(self.say(copy)["status"], "done")
        again = self.call("post", "/api/deliveries", json={"job": draft["id"], "name": "From a finished item"})

        self.call("post", f"/api/deliveries/{saved['id']}/rename", json={"name": "Best man"})
        self.assertEqual(sorted(d["name"] for d in self.call("get", "/api/deliveries")), ["Best man", "From a finished item"])
        self.call("post", "/api/deliveries/..%5C..%5Csettings/use", 400)
        self.call("delete", f"/api/deliveries/{saved['id']}")
        self.call("delete", f"/api/deliveries/{saved['id']}", 400)
        self.assertEqual([d["id"] for d in self.call("get", "/api/deliveries")], [again["id"]])


if __name__ == "__main__":
    unittest.main()
