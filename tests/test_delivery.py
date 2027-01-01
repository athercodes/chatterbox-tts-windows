"""Drawing how a line is said, and acting it out."""
import io
import json
import shutil
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf

from tests.test_app import AppCase, tone
from voiceapp import shape, words

RATE = 24000


def hum(seconds=3.0, rate=RATE, low=120, pauses=()):
    """A buzzing voice-like sound with a slowly moving pitch."""
    t = np.arange(int(seconds * rate)) / rate
    f = low * 2 ** (np.sin(t * 2.1) * 2 / 12)
    phase = 2 * np.pi * np.cumsum(f) / rate
    x = sum(np.sin(phase * k) / k for k in range(1, 20)) * 0.12 * (0.7 + 0.3 * np.sin(t * 9))
    for a, b in pauses:
        x[int(a * rate):int(b * rate)] = 0
    return x


def wav(x, rate=RATE, subtype="PCM_16", format="WAV"):
    file = io.BytesIO()
    sf.write(file, x, rate, format=format, subtype=subtype if format == "WAV" else None)
    return file.getvalue()


def points(seconds):
    return int(round(seconds / shape.STEP)) + 1


class ShapeTests(unittest.TestCase):
    def test_straight_line_is_the_same_sound(self):
        x = hum()
        for drawn in ({}, {"line": [0] * 61}, {"line": [0.003] * 61, "pauses": []}, {"line": "x", "pauses": 4}, None):
            self.assertTrue(np.array_equal(shape.render(x, RATE, drawn), x.astype("float32")))

    def test_voice_follows_the_line(self):
        x, n = hum(), points(3)
        line = np.sin(np.linspace(0, 4 * np.pi, n))
        lines = shape.clean({"line": list(line)}, 3)
        semitones, decibels, longer = shape.curves(lines)
        y, (a, b) = shape.lay(x, RATE, np.arange(n) * shape.STEP, semitones, decibels, longer)
        f0, f1 = shape.track(x, RATE), shape.track(y, RATE)
        t = np.arange(20, len(f0) - 20) * shape.HOP
        there = (np.interp(t, a, b) / shape.HOP).round().astype(int).clip(0, len(f1) - 1)
        moved = 12 * np.log2(f1[there] / f0[20:len(f0) - 20])
        wanted = np.interp(t, np.arange(n) * shape.STEP, semitones)
        self.assertLess(np.median(np.abs(moved - wanted)), 0.4)
        self.assertAlmostEqual(len(y) / RATE, float(b[-1]), delta=0.01)

    def test_flat_part_stays_plain(self):
        x, n = hum(), points(3)
        line = np.zeros(n)
        line[n // 2:] = np.hanning(n - n // 2)
        y = shape.render(x, RATE, {"pitch": list(line)})
        half = int(1.4 * RATE)
        self.assertLess(np.abs(y[:half] - x[:half]).max(), 1e-6)

    def test_slower_quicker_and_pauses(self):
        x, n = hum(), points(3)
        self.assertGreater(len(shape.render(x, RATE, {"pace": [1] * n})), 1.3 * len(x))
        self.assertLess(len(shape.render(x, RATE, {"pace": [-1] * n})), 0.8 * len(x))
        y = shape.render(x, RATE, {"pauses": [{"at": 1.5, "seconds": 0.4}]})
        self.assertAlmostEqual(len(y) - len(x), 0.4 * RATE, delta=2)
        self.assertGreater(np.diff(np.flatnonzero(np.abs(y) > 1e-9)).max(), 0.38 * RATE)

    def test_wild_drawings_are_kept_within_limits(self):
        x = hum()
        for drawn in ({"line": [1e9, float("nan"), -float("inf")] * 40, "pitch": [5] * 9, "loud": [9] * 3, "pace": [-7] * 700},
                      {"pauses": [{"at": -1, "seconds": 2}, {"at": 1, "seconds": 1e9}, {"at": "x"}, 3, {"at": 99, "seconds": 1}]},
                      {"loud": [1] * 61}):
            y = shape.render(x, RATE, drawn)
            self.assertTrue(np.isfinite(y).all())
            self.assertLessEqual(np.abs(y).max(), 1.0)
            self.assertLess(len(y) / RATE, 3 * 1.6 + shape.LONGEST_PAUSE + 0.1)

    def test_silence_noise_and_very_short_sounds(self):
        noise = np.random.default_rng(1).normal(0, 0.1, RATE)
        for x in (np.zeros(RATE), noise, noise[:2000], noise[:900], np.zeros(3)):
            y = shape.render(x, RATE, {"line": [1, 0, -1, 0, 1]})
            self.assertTrue(np.isfinite(y).all())
            shape.melody(x, RATE)

    def test_following_a_performance(self):
        x = hum(4)
        flat = np.sin(2 * np.pi * np.cumsum(np.full(4 * RATE, 180.0)) / RATE) * 0.3
        flat += 0.1 * np.sin(4 * np.pi * np.cumsum(np.full(4 * RATE, 180.0)) / RATE)
        y = shape.follow(flat, x, RATE)
        fx, fy = shape.track(x, RATE), shape.track(y, RATE)
        n = min(len(fx), len(fy)) - 20
        both = (fx[20:n] > 0) & (fy[20:n] > 0)
        self.assertGreater(np.corrcoef(np.log(fx[20:n][both]), np.log(fy[20:n][both]))[0, 1], 0.95)
        self.assertAlmostEqual(np.median(fy[20:n][both]), 180, delta=12)  # the melody, not the performer's own height


    def test_late_pauses_and_narrow_strokes_count(self):
        self.assertFalse(shape.is_plain({"pauses": [{"at": 7.5, "seconds": 0.3}]}))
        line = [0.0] * 201
        line[52:59] = [0.5, 0.9, 1, 1, 1, 0.9, 0.5]
        self.assertFalse(shape.is_plain({"line": line, "pauses": []}))
        for plain in ({}, None, {"line": [0.0] * 201}, {"pauses": []}, {"line": "x"}, {"other": [1]}):
            self.assertTrue(shape.is_plain(plain))


class WordTests(unittest.TestCase):
    def test_guess_is_ordered_and_complete(self):
        x = hum(3, pauses=[(1.2, 1.6)])
        found = words.guess(words.split("[laugh] Hello there, my good friend - how are you?"), x, RATE)
        self.assertEqual([w["word"] for w in found], ["Hello", "there,", "my", "good", "friend-", "how", "are", "you?"])
        for a, b in zip(found, found[1:]):
            self.assertLessEqual(a["end"], b["start"] + 1e-6)
            self.assertLess(a["start"], b["start"])
        self.assertTrue(any(abs(a["end"] - 1.2) < 0.06 and abs(b["start"] - 1.6) < 0.06 for a, b in zip(found, found[1:])))

    def test_heard_words_are_matched_to_the_text(self):
        x = hum(3)
        heard = [{"word": w, "start": 0.4 * n, "end": 0.4 * n + 0.35} for n, w in enumerate(["The", "library", "opened", "at", "9", "o'clock"])]
        found, sure = words.match(words.split("The library opens at nine o'clock."), heard, x, RATE)
        self.assertTrue(sure)
        self.assertEqual(len(found), 6)
        self.assertTrue(all(a["start"] < b["start"] for a, b in zip(found, found[1:])))
        self.assertFalse(words.match(["Something", "else", "entirely"], heard, x, RATE)[1])

    def test_no_words_or_one_word(self):
        self.assertEqual(words.guess([], hum(1), RATE), [])
        for count in (1, 40):
            self.assertEqual(len(words.guess(["word"] * count, hum(1), RATE)), count)


class DeliveryTests(AppCase):
    TEXT = "This is the first sentence here. And this is the second one.\n\nThe third starts a new part."

    def done(self, text=None):
        return self.wait(self.make(text or self.TEXT))

    def draw(self, job, n, drawn, code=200):
        answer = self.client.post(f"/api/jobs/{job['id']}/pieces/{n}/shape", json=drawn)
        self.assertEqual(answer.status_code, code, answer.text)
        return answer.json()

    def sound(self, path):
        answer = self.client.get(path)
        self.assertEqual(answer.status_code, 200, answer.text[:200])
        return sf.read(io.BytesIO(answer.content), dtype="int16")[0]

    def test_draw_save_and_reopen(self):
        job = self.done()
        self.assertEqual((job["why_not_shape"], len(job["pieces"])), ("", 3))
        first = Path(job["file"]).read_bytes()
        opened = self.client.get(f"/api/jobs/{job['id']}/pieces/2").json()
        self.assertEqual([w["word"] for w in opened["words"]], "And this is the second one.".split())
        self.assertIsNone(opened["shaped"])
        n = len(opened["notes"])
        made = self.draw(job, 2, {"line": [1] * n, "pauses": [{"at": 0.5, "seconds": 0.5}]})["shaped"]
        self.assertEqual(len(made["moved"]), n)
        plain, shaped = (self.sound(f"/api/jobs/{job['id']}/pieces/2/sound?plain={p}") for p in ("true", "false"))
        self.assertAlmostEqual(len(shaped) / RATE, made["seconds"], delta=0.01)
        self.assertGreater(len(shaped), len(plain) + 0.5 * RATE)
        saved = self.client.post(f"/api/jobs/{job['id']}/shaped").json()
        again = self.client.post(f"/api/jobs/{job['id']}/shaped").json()
        self.assertNotEqual(saved["file"], again["file"])
        self.assertEqual(Path(job["file"]).read_bytes(), first)
        whole, old = sf.read(saved["file"], dtype="int16")[0], sf.read(job["file"], dtype="int16")[0]
        self.assertAlmostEqual(len(whole) - len(old), len(shaped) - len(plain), delta=2)
        part = self.sound(f"/api/jobs/{job['id']}/pieces/1/sound")
        self.assertTrue(np.array_equal(whole[:len(part)], old[:len(part)]))      # the other sentences are untouched
        self.assertTrue(np.array_equal(whole[-2000:], old[-2000:]))
        self.jobs.close()
        self.open()
        item = self.client.get(f"/api/jobs/{job['id']}").json()
        self.assertEqual([p["shaped"] for p in item["pieces"]], [False, True, False])
        self.assertEqual(len(item["shaped_files"]), 2)
        self.assertEqual(self.client.get(f"/api/jobs/{job['id']}/pieces/2").json()["shaped"]["version"], made["version"])
        self.assertIsNone(self.draw(job, 2, {"line": [0] * n})["shaped"])
        self.assertTrue(np.array_equal(self.sound(f"/api/jobs/{job['id']}/pieces/2/sound"), plain))
        self.assertEqual(self.client.post(f"/api/jobs/{job['id']}/shaped").status_code, 400)
        self.client.delete(f"/api/jobs/{job['id']}")
        self.assertFalse(Path(saved["file"]).exists() or Path(again["file"]).exists() or Path(job["file"]).exists())

    def test_straight_pieces_are_exact_copies(self):
        job = self.done()
        self.draw(job, 1, {"pitch": [0.5] * 20})
        self.draw(job, 1, {})
        self.assertEqual(self.client.get(f"/api/jobs/{job['id']}/pieces/1/sound").content,
                         (self.settings.jobs / job["id"] / "00001.wav").read_bytes())

    def test_items_from_version_one_are_cut_up_again(self):
        job = self.done()
        folder = self.settings.jobs / job["id"]
        parts = {p.name: p.read_bytes() for p in folder.glob("0*.wav")}
        for name in parts:
            (folder / name).unlink()
        item = self.client.get(f"/api/jobs/{job['id']}").json()
        self.assertEqual(item["why_not_shape"], "")
        for name, data in parts.items():
            a, b = (sf.read(io.BytesIO(d), dtype="int16")[0] for d in (data, (folder / name).read_bytes()))
            self.assertLess(abs(len(a) - len(b)), 8)   # the pretend voice may start or end on an exact zero
            size = min(len(a), len(b)) - 8
            self.assertTrue(any(np.array_equal(a[k:k + size], b[:size]) or np.array_equal(b[k:k + size], a[:size]) for k in range(8)))

    def test_old_item_that_cannot_be_cut_says_so(self):
        job = self.done()
        for path in (self.settings.jobs / job["id"]).glob("0*.wav"):
            path.unlink()
        sf.write(job["file"], np.full(RATE, 0.1), RATE)
        item = self.client.get(f"/api/jobs/{job['id']}").json()
        self.assertIn("before the app kept each sentence", item["why_not_shape"])
        self.assertEqual(self.client.get(f"/api/jobs/{job['id']}/pieces/1").status_code, 400)

    def test_bad_drawings(self):
        job = self.done("Just the one sentence in this item.")
        for drawn in ({"line": "abc"}, {"line": [None, {}, 1]}, {"pauses": {"a": 1}}, {"pauses": [{"at": 0.2}]}, {"other": 1}):
            self.assertIsNone(self.draw(job, 1, drawn)["shaped"])
        self.draw(job, 9, {}, code=400)
        self.draw(job, 0, {}, code=400)
        self.assertEqual(self.client.post(f"/api/jobs/{job['id']}/pieces/1/shape", json=[1]).status_code, 422)
        (self.settings.jobs / job["id"] / "shapes.json").write_text("{oops")
        self.assertEqual(self.client.get(f"/api/jobs/{job['id']}/pieces/1").status_code, 200)

    def test_words_without_a_listener(self):
        job = self.done("Just the one sentence in this item.")
        found = self.client.post(f"/api/jobs/{job['id']}/pieces/1/words").json()
        self.assertEqual((found["sure"], len(found["words"])), (False, 7))

    def test_late_pause_and_narrow_stroke_are_heard(self):
        job = self.done("This one sentence goes on for quite a while so that there is plenty of room late in it for a small change to be made")
        opened = self.client.get(f"/api/jobs/{job['id']}/pieces/1").json()
        self.assertGreater(opened["seconds"], 2)
        made = self.draw(job, 1, {"pauses": [{"at": 1.9, "seconds": 0.4}]})["shaped"]
        self.assertAlmostEqual(made["seconds"], opened["seconds"] + 0.4, delta=0.02)
        line = [0.0] * len(opened["notes"])
        line[34:39] = [0.5, 1, 1, 1, 0.5]
        self.assertIsNotNone(self.draw(job, 1, {"line": line})["shaped"])
        self.assertEqual(self.client.post(f"/api/jobs/{job['id']}/shaped").status_code, 200)

    def test_drawing_and_deleting_during_a_save(self):
        import threading
        job = self.done()
        for n in (1, 2, 3):
            self.draw(job, n, {"line": [0.5] * 20})
        codes, stop = [], threading.Event()

        def scribble():
            k = 0
            while not stop.is_set():
                k += 1
                self.draw(job, k % 3 + 1, {"line": [0.3 + 0.01 * (k % 50)] * 20})
        busy = threading.Thread(target=scribble)
        busy.start()
        for _ in range(8):
            codes.append(self.client.post(f"/api/jobs/{job['id']}/shaped").status_code)
        stop.set()
        busy.join()
        self.assertEqual(codes, [200] * 8)
        saver = threading.Thread(target=lambda: self.client.post(f"/api/jobs/{job['id']}/shaped"))
        saver.start()
        self.assertEqual(self.client.delete(f"/api/jobs/{job['id']}").status_code, 200)
        saver.join()
        self.assertEqual(list(self.settings.results.iterdir()), [])
        self.assertEqual(self.client.get(f"/api/jobs/{job['id']}/pieces/1").status_code, 400)

    def test_delete_checks_the_folder_before_moving_anything(self):
        job = self.done()
        with open(self.settings.jobs / job["id"] / "00001.wav", "rb"):
            self.assertEqual(self.client.delete(f"/api/jobs/{job['id']}").status_code, 400)
        self.assertTrue(Path(job["file"]).is_file())
        self.draw(job, 1, {"line": [0.5] * 20})
        shaped = self.client.post(f"/api/jobs/{job['id']}/shaped").json()["file"]
        with open(shaped, "rb"):   # open in another player
            self.assertEqual(self.client.delete(f"/api/jobs/{job['id']}").status_code, 400)
        self.assertTrue(Path(job["file"]).is_file() and Path(shaped).is_file())
        folder = self.settings.jobs / job["id"]
        self.jobs.close()
        folder.rename(folder.with_name(folder.name + ".leaving"))
        self.open()
        self.assertTrue(folder.is_dir())
        self.assertEqual(self.client.delete(f"/api/jobs/{job['id']}").status_code, 200)

    # ----- act it out -----
    def record(self, data, name="take.wav", code=200):
        answer = self.client.post("/api/recordings", files={"file": (name, data)}, data={"name": name})
        self.assertEqual(answer.status_code, code, answer.text)
        return answer.json()

    def convert(self, job, begin=0, end=999, voice="built-in", code=200, **more):
        answer = self.client.post(f"/api/jobs/{job['id']}/convert", json={"begin": begin, "end": end, "voice": voice, **more})
        self.assertEqual(answer.status_code, code, answer.text)
        return answer.json()

    def test_act_it_out(self):
        x = hum(6, rate=48000, pauses=[(2, 2.5)])
        draft = self.record(wav(x, 48000), "My take.wav")
        self.assertEqual((draft["status"], draft["title"], draft["kind"]), ("draft", "My take", "act"))
        graph = self.client.get(f"/api/jobs/{draft['id']}/recording").json()
        self.assertEqual(len(graph["notes"]), points(6))
        self.jobs.close()
        self.open()   # a recording is safe from the first moment
        self.assertEqual(self.client.get("/api/history").json()["history"][0]["status"], "draft")
        voice = self.add_voice(tone(12)).json()["voice"]
        self.convert(draft, 1, 5, voice)
        done = self.wait(draft)
        self.assertEqual((done["voice_name"], done["trim"]), ("Ann", [1, 5]))
        self.assertAlmostEqual(sf.info(done["file"]).duration, 4.0, delta=0.002)
        opened = self.client.get(f"/api/jobs/{draft['id']}/pieces/1").json()
        self.assertEqual(len(opened["before"]["notes"]), len(opened["notes"]))
        self.assertIsNotNone(self.draw(draft, 1, {"line": [0.8] * 81})["shaped"])
        self.assertEqual(self.client.post(f"/api/jobs/{draft['id']}/shaped").status_code, 200)
        self.convert(draft, code=400)
        kept = self.settings.jobs / draft["id"]
        self.assertEqual(sorted(p.name for p in kept.glob("*.wav") if not p.name.startswith("shaped-")), ["00001.wav", "recording.wav"])
        again = self.client.post(f"/api/jobs/{draft['id']}/again").json()
        self.assertEqual(again["status"], "draft")
        self.assertEqual((self.settings.jobs / again["id"] / "recording.wav").read_bytes(), (kept / "recording.wav").read_bytes())
        self.convert(again, 0, 6, close=False)
        self.wait(again)

    def test_long_recording_is_cut_at_pauses_and_can_stop_and_resume(self):
        x = hum(50, pauses=[(14, 14.6), (30, 30.6), (44, 44.6)])
        draft = self.record(wav(x))
        self.convert(draft)
        self.until(lambda: (self.jobs.progress() or {}).get("done") == 1)
        self.client.post("/api/stop")
        paused = self.wait(draft, "paused")
        chunks = self.jobs.get(draft["id"]).fixed["chunks"]
        self.assertTrue(all(1 <= c["to"] - c["from"] <= 20.1 for c in chunks))
        self.assertTrue(14 <= chunks[0]["to"] <= 14.6, chunks[0])
        self.assertLess(paused["done"], paused["total"])
        self.jobs.close()
        self.open()
        self.client.post(f"/api/jobs/{draft['id']}/resume")
        self.assertAlmostEqual(sf.info(self.wait(draft)["file"]).duration, 50, delta=0.01)

    def test_recording_problems(self):
        for data, word in ((wav(hum(0.5)), "too short"), (wav(np.zeros(RATE * 3)), "silent"), (b"hello", "can't be read"),
                           (wav(hum(3), format="FLAC"), "not a WAV or MP3")):
            self.assertIn(word, self.record(data, code=400)["problem"])
        self.assertEqual(self.client.get("/api/history").json()["history"], [])
        self.assertEqual(list(self.settings.jobs.iterdir()), [])
        noisy = self.record(wav(hum(3) * 0.3 + np.random.default_rng(2).normal(0, 0.05, 3 * RATE)))
        self.assertIn("noise", " ".join(self.client.get(f"/api/jobs/{noisy['id']}").json()["notes"]))
        self.record(wav(hum(3), format="MP3"), "a.mp3")
        self.convert(noisy, 1, 1.5, code=400)
        self.convert(noisy, voice="nobody.wav", code=400)
        self.assertEqual(self.client.delete(f"/api/jobs/{noisy['id']}").status_code, 200)

    def test_very_long_recording(self):
        x = np.tile(hum(5, rate=8000), 125)
        draft = self.record(wav(x, 8000))
        item = self.client.get(f"/api/jobs/{draft['id']}").json()
        self.assertEqual(item["seconds"], 600)
        self.assertIn("first 10 minutes", item["notes"][0])

    def test_acting_uses_one_model_at_a_time(self):
        self.done("Just the one sentence in this item.")
        worker = self.jobs.host.process
        draft = self.record(wav(hum(3)))
        self.convert(draft)
        self.wait(draft)
        self.assertIsNotNone(worker.poll())
        self.make("Read this with the voice changer.", code=400, engine="fake-change")


if __name__ == "__main__":
    unittest.main()
