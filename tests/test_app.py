"""Fast tests with a pretend engine and temporary folders. Run:  python -m unittest discover -s tests -t ."""
import json
import io
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import soundfile as sf
from fastapi.testclient import TestClient

from tests.fake_engine import Fake, FakePlain
from voiceapp import windows
from voiceapp.files import Problem, clean_name
from voiceapp.server import create_app
from voiceapp.settings import APP, Settings
from voiceapp.textplan import plan, spoken_text
from voiceapp.voices import Voices

TURBO, NONE = Fake("").tag_groups(), []
PORT = 5000


def tone(seconds, rate=24000, loud=0.3, format="WAV"):
    file = io.BytesIO()
    sf.write(file, np.sin(np.arange(int(rate * seconds)) * 0.05) * loud, rate, format=format)
    return file.getvalue()


class TextTests(unittest.TestCase):
    def said(self, text, groups=TURBO):
        return [spoken_text(chunk) for chunk in plan(text, groups)[0]]

    def test_delivery_tag_carries_until_blank_line(self):
        said = self.said("[whispering] I have a big secret here. Please keep it between us.\n\n"
                         "Right, back to normal now. [angry] I told you once before. I will not tell you again.")
        self.assertEqual([line.split()[0] for line in said],
                         ["[whispering]", "[whispering]", "Right,", "[angry]", "[angry]"])

    def test_words_ending_in_st_still_end_a_sentence(self):
        self.assertEqual(len(self.said("This one is the very best. That one is surely the worst. St. John agrees with that.")), 3)

    def test_tags_in_capitals_and_unknown_tags(self):
        chunks, warnings = plan("That is very funny [LAUGH] indeed [banana] it is.", TURBO)
        self.assertIn("[laugh]", chunks[0]["text"])
        self.assertIn("[banana]", warnings[0]["text"])

    def test_tags_removed_without_tag_support(self):
        chunks, warnings = plan("[angry] That is very funny [laugh], indeed.", NONE)
        self.assertEqual(chunks[0]["text"], "That is very funny, indeed.")
        self.assertEqual(warnings[0]["kind"], "removed")

    def test_nothing_to_say(self):
        for text in ("", "  \n ", "...!?", "\U0001f600"):
            self.assertEqual(plan(text, TURBO)[0], [])
        self.assertEqual(plan("[laugh]", NONE)[0], [])

    def test_huge_text_is_quick_and_complete(self):
        text = "This is sentence number one hundred. " * 30000 + "z" * 500000
        begun = time.time()
        chunks = plan(text, TURBO)[0]
        self.assertLess(time.time() - begun, 10)
        self.assertEqual("".join(c["text"] for c in chunks).replace(" ", ""), text.replace(" ", ""))

    def test_tag_is_not_cut_in_half(self):
        text = "w" * 5 + " word" * 57 + " [clear throat] and then more words follow after it without stopping"
        self.assertTrue(any("[clear throat]" in c["text"] for c in plan(text, TURBO)[0]))

    def test_names(self):
        self.assertEqual(clean_name('a/b\\c:*?"<>|d'), "a b c d")
        self.assertNotIn("\\", clean_name("..\\..\\evil"))
        for bad in ("CON", "nul.txt", "...", "   ", "com1"):
            self.assertEqual(clean_name(bad), "")
        self.assertEqual(clean_name("Zoë 李"), "Zoë 李")


class AppCase(unittest.TestCase):
    """Opens the app on temporary folders with the pretend engine."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        (self.root / "settings.json").write_text(json.dumps({
            "voices_folder": "voices", "results_folder": "results", "data_folder": "data",
            "engines": [{"connector": "tests.fake_engine:Fake", "folder": "."},
                        {"connector": "tests.fake_engine:FakePlain", "folder": "."}]}))
        self.open()
        self.bin, self.real = [], windows.recycle
        windows.recycle = self.fake_recycle  # tests stay out of the real Recycle Bin

    def fake_recycle(self, *paths):
        for path in map(Path, paths):
            self.bin.append(path.name)
            shutil.rmtree(path) if path.is_dir() else path.unlink(missing_ok=True)

    def open(self):
        self.settings = Settings(self.root / "settings.json")
        self.app = create_app(self.settings, PORT)
        self.jobs = self.app.state.jobs
        self.client = TestClient(self.app, base_url=f"http://127.0.0.1:{PORT}",
                                 headers={"X-Voice-App": self.app.state.token}, raise_server_exceptions=False)

    def tearDown(self):
        self.jobs.close()
        windows.recycle = self.real
        shutil.rmtree(self.root, ignore_errors=True)

    def make(self, text, code=200, **more):
        answer = self.client.post("/api/jobs", json={"engine": "fake", "text": text, "voice": "built-in", **more})
        self.assertEqual(answer.status_code, code, answer.text)
        return answer.json()

    def wait(self, job, status="done", seconds=30):
        end = time.time() + seconds
        while time.time() < end:
            now = self.client.get(f"/api/jobs/{job['id']}").json()
            if now["status"] == status:
                return now
            time.sleep(0.05)
        self.fail(f"still {now['status']}: {now}")

    def until(self, test, seconds=20):
        end = time.time() + seconds
        while not test():
            self.assertLess(time.time(), end, "took too long")
            time.sleep(0.02)

    def add_voice(self, data, name="Ann", file="a.wav"):
        return self.client.post("/api/voices", files={"file": (file, data)}, data={"name": name})


class AppTests(AppCase):
    def test_make_twice_never_overwrites_and_keeps_model(self):
        first = self.wait(self.make("Hello there, this is a first test."))
        worker = self.jobs.host.process.pid
        second = self.wait(self.make("Hello there, this is a first test."))
        self.assertNotEqual(first["file"], second["file"])
        self.assertTrue(Path(first["file"]).is_file() and Path(second["file"]).is_file())
        self.assertEqual(worker, self.jobs.host.process.pid)
        third = self.wait(self.make("Another engine now, please.", engine="fake-plain"))
        self.assertNotEqual(worker, self.jobs.host.process.pid)
        self.assertEqual(third["engine"], "fake-plain")
        self.assertEqual([p.suffix for p in (self.settings.jobs / first["id"]).iterdir()], [".wav", ".json", ".json"])  # the sentence is kept for its graph
        ranged = self.client.get(f"/api/jobs/{first['id']}/sound", headers={"Range": "bytes=0-99"})
        self.assertEqual((ranged.status_code, len(ranged.content)), (206, 100))
        saved = self.client.get(f"/api/jobs/{first['id']}/sound?download=true")
        self.assertIn("attachment", saved.headers["content-disposition"])

    def test_stop_resume_and_reopen(self):
        text = "Quick opening sentence for this. Then slowly we say the second one. And here is the third one.\n\nNew part starts here."
        job = self.make(text)
        self.until(lambda: (self.jobs.progress() or {}).get("done") == 1)
        self.make("Another one at the same time.", code=400)
        begun = time.time()
        self.client.post("/api/stop")
        now = self.wait(job, "paused")
        self.assertLess(time.time() - begun, 3)  # stops in the middle of a sentence
        self.assertEqual(now["done"], 1)
        self.assertEqual(self.client.get(f"/api/jobs/{job['id']}/sound").status_code, 200)
        kept = Path(self.client.post(f"/api/jobs/{job['id']}/keep").json()["file"])
        self.assertTrue(kept.is_file() and kept.parent == self.settings.results)
        self.jobs.close()
        self.open()
        self.assertEqual(self.client.get("/api/history").json()["history"][0]["status"], "paused")
        self.assertEqual(self.client.post(f"/api/jobs/{job['id']}/resume").status_code, 200)
        done = self.wait(job)
        lengths = sum(0.5 + len(c["text"]) / 60 for c in plan(text, TURBO)[0]) + 0.25 * 2 + 0.6
        self.assertAlmostEqual(sf.info(done["file"]).duration, lengths, delta=0.1)

    def test_shutdown_in_the_middle(self):
        job = self.make("Quick opening sentence for this. Then slowly we say the second one.")
        self.until(lambda: (self.jobs.progress() or {}).get("done") == 1)
        copy = self.root / "copy"
        self.until(lambda: json.loads((self.settings.jobs / job["id"] / "state.json").read_text())["seconds_used"] > 0)
        # what the disk holds at this moment, apart from files being written
        shutil.copytree(self.settings.jobs / job["id"], copy, ignore=shutil.ignore_patterns("*.new"))
        self.jobs.close()
        shutil.rmtree(self.settings.jobs / job["id"])
        shutil.copytree(copy, self.settings.jobs / job["id"])
        (self.settings.jobs / job["id"] / "00002.wav.new").write_bytes(b"half a file")
        self.open()
        item = self.client.get("/api/history").json()["history"][0]
        self.assertEqual((item["status"], item["done"]), ("paused", 1))
        self.assertIn("safe", item["problem"])
        self.client.post(f"/api/jobs/{job['id']}/resume")
        self.wait(job)

    def test_problems_pause_and_keep_finished_sentences(self):
        job = self.make("Quick opening sentence for this. Now please fail on this one.")
        self.assertIn("sentence 2", self.wait(job, "paused")["problem"])
        job = self.make("Quick opening sentence for this. Now please crash on this one.")
        now = self.wait(job, "paused")
        self.assertIn("memory", now["problem"])
        self.assertEqual(now["done"], 1)
        self.wait(self.make("It still works after a crash."))

    def test_voice_copy_survives_deleting_the_voice(self):
        voice = self.add_voice(tone(12)).json()["voice"]
        job = self.make("Quick opening sentence for this. Then slowly we say the second one.", voice=voice)
        self.until(lambda: (self.jobs.progress() or {}).get("done") == 1)
        self.client.post("/api/stop")
        self.wait(job, "paused")
        self.assertEqual(self.client.delete(f"/api/voices/{voice}").status_code, 200)
        self.client.post(f"/api/jobs/{job['id']}/resume")
        self.wait(job)
        self.make("Quick opening sentence for this.", code=400, voice=voice)

    def test_bad_text_and_settings(self):
        for text in ("", "   ", "?!"):
            self.make(text, code=400)
        job = self.wait(self.make("Odd settings are put right.", settings={"temperature": 99, "other": "x"}))
        self.assertEqual(job["settings"], {"temperature": 2.0})
        self.make("Which engine is this one?", code=400, engine="nope")
        self.make("A voice from elsewhere.", code=400, voice="..\\settings.json")

    def test_clone_checks(self):
        good = self.add_voice(tone(12), "Zoë: my/voice")
        self.assertEqual(good.json()["voice"], "Zoë my voice.wav")
        self.assertIn("characters", good.json()["notes"][0])
        self.assertEqual(self.add_voice(tone(12), "zoë my VOICE").status_code, 400)
        mp3 = self.add_voice(tone(12, format="MP3"), "From mp3", "x.mp3")
        self.assertEqual(mp3.status_code, 200, mp3.text)
        long = self.add_voice(tone(45), "Long").json()
        self.assertIn("first 30", long["notes"][-1])
        for data, name, word in ((tone(3), "Short", "too short"), (b"hello", "Text", "can't be read"),
                                 (b"", "Empty", "can't be read"), (tone(12, loud=0.0001), "Quiet", "silent"),
                                 (tone(12, format="FLAC"), "Flac", "not a WAV or MP3"),
                                 (tone(12), "CON", "different name"), (tone(12), "", "different name")):
            answer = self.add_voice(data, name)
            self.assertEqual(answer.status_code, 400, name)
            self.assertIn(word, answer.json()["problem"])
        self.assertEqual(sorted(p.name for p in self.settings.voices.iterdir()),
                         ["From mp3.wav", "Long.wav", "Zoë my voice.wav"])
        renamed = self.client.post("/api/voices/Long.wav/rename", json={"name": "LONG"}).json()
        self.assertEqual(renamed["voice"], "LONG.wav")
        self.assertEqual(self.client.post("/api/voices/LONG.wav/rename", json={"name": "from MP3"}).status_code, 400)
        self.assertEqual(self.client.get("/api/voices/LONG.wav/sound").status_code, 200)

    def test_short_sample_in_folder_only_blocks_turbo(self):
        (self.settings.voices / "short.wav").write_bytes(tone(3))
        self.make("Quick opening sentence for this.", code=400, voice="short.wav")
        self.wait(self.make("Quick opening sentence for this.", voice="short.wav", engine="fake-plain"))

    def test_history_rename_and_delete(self):
        job = self.wait(self.make("Hello there, this is a first test."))
        self.client.post(f"/api/jobs/{job['id']}/rename", json={"name": "<b>New</b>"})
        self.assertEqual(self.client.get("/api/history").json()["history"][0]["title"], "<b>New</b>")
        self.assertEqual(self.client.delete(f"/api/jobs/{job['id']}").status_code, 200)
        self.assertFalse(Path(job["file"]).exists())
        self.assertEqual(self.bin, [Path(job["file"]).name, job["id"]])
        self.assertEqual(self.client.get(f"/api/jobs/{job['id']}").status_code, 400)

    # ----- problems found by the independent review -----
    def test_moved_result_name_is_not_reused(self):
        text = "The library opens at nine today."
        old = self.wait(self.make(text))
        Path(old["file"]).rename(self.root / "moved.wav")
        new = self.wait(self.make(text))
        self.assertNotEqual(old["file"], new["file"])
        self.assertFalse(self.client.get(f"/api/jobs/{old['id']}").json()["file_exists"])
        self.client.delete(f"/api/jobs/{old['id']}")
        self.assertTrue(Path(new["file"]).is_file())

    def test_history_and_item_agree_about_the_file(self):
        job = self.wait(self.make("Hello there, this is a first test."))
        listed = self.client.get("/api/history").json()["history"][0]
        self.assertEqual({key: job[key] for key in listed}, listed)  # or the player is redrawn while playing

    def test_failed_delete_keeps_everything(self):
        job = self.wait(self.make("Hello there, this is a first test."))
        windows.recycle = self.real
        with open(job["file"], "rb"):
            answer = self.client.delete(f"/api/jobs/{job['id']}")
        self.assertEqual(answer.status_code, 400)
        self.assertIn("in use", answer.json()["problem"])
        self.assertTrue((self.settings.jobs / job["id"] / "job.json").is_file())
        self.assertTrue(Path(job["file"]).is_file())

    def test_sample_just_over_five_seconds(self):
        voice = self.add_voice(tone(5.03)).json()["voice"]
        self.wait(self.make("Quick opening sentence for this.", voice=voice))

    def test_results_on_another_drive(self):
        from unittest import mock
        from voiceapp import files
        source, target, real = self.root / "x.new", self.root / "other", files.os.rename
        target.mkdir()
        source.write_bytes(b"sound")
        (target / "a.wav").write_bytes(b"older")

        def rename(old, new):
            if Path(old).parent != Path(new).parent:
                raise OSError(18, "other drive", str(old), 17)
            real(old, new)
        with mock.patch.object(files.os, "rename", rename):
            path = files.place_without_overwriting(source, target, "a")
        self.assertEqual((path.name, path.read_bytes()), ("a_2.wav", b"sound"))
        self.assertEqual(len(list(target.iterdir())), 2)

    def test_renaming_while_working(self):
        job = self.make("Quick opening sentence for this one. " * 8)
        while self.jobs.active:
            self.assertEqual(self.client.post(f"/api/jobs/{job['id']}/rename", json={"name": "New name"}).status_code, 200)
        self.assertEqual(self.wait(job)["title"], "New name")

    def test_renamed_voice_can_be_reused(self):
        voice = self.add_voice(tone(12)).json()["voice"]
        job = self.wait(self.make("Quick opening sentence for this.", voice=voice))
        self.client.post(f"/api/voices/{voice}/rename", json={"name": "Beth"})
        self.assertEqual(self.client.get(f"/api/jobs/{job['id']}").json()["voice"], "Beth.wav")

    def test_time_left_counts_down_within_a_sentence(self):
        self.jobs.speeds["fake"] = {"letter": 0.3, "load": 1}
        self.make("Then slowly we say the only one.")
        self.until(lambda: (self.jobs.progress() or {}).get("phase") == "speaking")
        first = self.jobs.progress()["seconds_left"]
        time.sleep(2.2)
        self.assertLessEqual(self.jobs.progress()["seconds_left"], first - 2)

    def test_broken_values_in_details_harm_nothing(self):
        for name in ("Ann", "Bob"):
            self.add_voice(tone(12), name)
        details = self.settings.voices / "voices.json"
        details.write_text('{"version": 1, "voices": {"Ann.wav": {"category": "Comedy", "gender": "Female", "scores": {"a": 1'
                           + "0" * 400 + ', "b": 7}}, "Bob.wav": {"category": "Comedy", "gender": "Male", "description": "\\ud800"}, '
                           '"bob.wav": 5}}', encoding="utf-8")
        listed = {voice["id"]: voice["info"] for voice in self.client.get("/api/voices").json()}
        self.assertEqual(listed["Ann.wav"]["scores"], {"b": 7})
        self.assertEqual(listed["Bob.wav"]["gender"], "Male")
        self.assertEqual(self.client.post("/api/voices/Ann.wav/rename", json={"name": "Cat"}).status_code, 200)
        self.assertEqual(self.client.delete("/api/voices/Bob.wav").status_code, 200)
        saved = json.loads(details.read_text(encoding="utf-8"))["voices"]
        self.assertEqual(list(saved), ["Cat.wav"])

    def test_other_pages_are_refused(self):
        from fastapi.testclient import TestClient as Client
        bare = Client(self.app, base_url=f"http://127.0.0.1:{PORT}")
        self.assertEqual(bare.get("/api/history").status_code, 401)
        self.assertEqual(bare.post("/api/stop").status_code, 401)
        for headers in ({"Origin": "http://evil.example"}, {"Host": "evil.example"}, {"Sec-Fetch-Site": "cross-site"},
                        {"Sec-Fetch-Site": "same-site"}, {"Origin": "null"}):
            self.assertEqual(self.client.get("/api/history", headers=headers).status_code, 403, headers)
        self.assertEqual(self.client.get("/").status_code, 200)
        cookie_only = Client(self.app, base_url=f"http://127.0.0.1:{PORT}")
        cookie_only.get("/")
        self.assertEqual(cookie_only.get("/api/history").status_code, 200)
        self.assertEqual(cookie_only.post("/api/stop").status_code, 401)  # changes need the header too
        self.assertEqual(self.client.get("/web/../settings.json").status_code, 404)
        self.assertEqual(self.client.get("/web/%2e%2e/settings.json").status_code, 404)

    def test_damaged_files_do_not_stop_the_app(self):
        (self.settings.jobs / "junk").mkdir()
        (self.settings.jobs / "junk" / "job.json").write_text("{half")
        (self.settings.data / "speed.json").write_text("[]")
        (self.settings.data / "preferences.json").write_text("oops")
        self.open()
        self.assertEqual(self.client.get("/api/start").json()["history"], [])
        self.assertEqual(self.client.get("/").status_code, 200)


DETAILS = {"category": "Comedy", "gender": "Female", "accent": "British", "description": "Dry and playful.",
           "tags": ["deadpan"], "scores": {"prosody_and_pitch_range": 8}, "source": "A test", "licence": "CC0",
           "credit": "Nobody"}


class VoiceDetailTests(unittest.TestCase):
    setUp, tearDown = AppTests.setUp, AppTests.tearDown
    fake_recycle, open, add_voice = AppTests.fake_recycle, AppTests.open, AppTests.add_voice
    make, wait = AppTests.make, AppTests.wait

    def voices(self):
        return Voices(self.settings)

    def listed(self):
        answer = self.client.get("/api/start")
        self.assertEqual(answer.status_code, 200, answer.text)
        return {voice["id"]: voice["info"] for voice in answer.json()["voices"]}

    def saved(self):
        return json.loads((self.settings.voices / "voices.json").read_text(encoding="utf-8"))["voices"]

    def with_details(self, name="Ann"):
        voice = self.add_voice(tone(12), name).json()["voice"]
        self.voices().set_info(voice, {**DETAILS, "name": name})
        return voice

    def rename(self, voice, name, code=200):
        answer = self.client.post(f"/api/voices/{voice}/rename", json={"name": name})
        self.assertEqual(answer.status_code, code, answer.text)

    def test_details_are_listed_and_others_still_work(self):
        self.add_voice(tone(12), "Plain")
        self.assertEqual(self.listed(), {"Plain.wav": None})
        self.assertFalse((self.settings.voices / "voices.json").exists())
        self.with_details()
        info = self.listed()["Ann.wav"]
        self.assertEqual({key: info[key] for key in DETAILS}, DETAILS)
        self.assertEqual(info["sample_path"], "Ann.wav")
        self.assertIsNone(self.listed()["Plain.wav"])
        self.rename("Plain.wav", "Still plain")
        self.assertEqual(list(self.saved()), ["Ann.wav"])
        self.assertRaises(Problem, self.voices().set_info, "Gone.wav", DETAILS)
        self.assertRaises(Problem, self.voices().set_info, "Ann.wav", {"gender": "Male"})

    def test_rename_moves_details_and_delete_removes_them(self):
        self.with_details()
        self.rename("Ann.wav", "Beth")
        self.assertEqual(list(self.saved()), ["Beth.wav"])
        self.assertEqual((self.saved()["Beth.wav"]["name"], self.saved()["Beth.wav"]["sample_path"]), ("Beth", "Beth.wav"))
        self.rename("Beth.wav", "BETH")  # only the capitals change
        self.assertEqual(list(self.saved()), ["BETH.wav"])
        self.assertEqual(self.listed()["BETH.wav"]["credit"], "Nobody")
        self.client.delete("/api/voices/BETH.wav")
        self.assertEqual(self.saved(), {})

    def test_capitals_do_not_matter_and_missing_files_are_left_alone(self):
        self.add_voice(tone(12), "Ann")
        (self.settings.voices / "voices.json").write_text(json.dumps(
            {"version": 1, "voices": {"ANN.WAV": DETAILS, "gone.wav": DETAILS}}), encoding="utf-8-sig")
        self.assertEqual(self.listed()["Ann.wav"]["category"], "Comedy")
        self.rename("Ann.wav", "Beth")
        self.assertEqual(sorted(self.saved()), ["Beth.wav", "gone.wav"])

    def test_new_or_renamed_voice_does_not_inherit_old_details(self):
        (self.settings.voices / "voices.json").write_text(json.dumps(
            {"version": 1, "voices": {"new.wav": DETAILS, "other.wav": DETAILS}}))
        self.add_voice(tone(12), "New")
        self.assertIsNone(self.listed()["New.wav"])
        self.rename("New.wav", "Other")
        self.assertIsNone(self.listed()["Other.wav"])
        self.assertEqual(self.saved(), {})

    def test_damaged_details_are_kept_aside(self):
        self.add_voice(tone(12), "Ann")
        file = self.settings.voices / "voices.json"
        for text in ("{half", "[]", '{"version": 1, "voices": []}', '"words"'):
            file.write_text(text)
            self.assertEqual(self.listed(), {"Ann.wav": None}, text)
            self.voices().set_info("Ann.wav", DETAILS)
            aside = list(self.settings.voices.glob("voices.damaged-*.json"))
            self.assertEqual([path.read_text() for path in aside], [text])
            self.assertEqual(self.listed()["Ann.wav"]["category"], "Comedy")
            aside[0].unlink()

    def test_odd_entries_do_not_break_the_list(self):
        self.add_voice(tone(12), "Ann")
        self.add_voice(tone(12), "Bob")
        (self.settings.voices / "voices.json").write_text(
            '{"voices": {"Ann.wav": {"category": "Comedy", "gender": "Male", "tags": "x", "accent": 5, '
            '"description": "\\ud800", "scores": {"a": NaN, "b": "high", "c": 7}}, "Bob.wav": [1]}}')
        listed = self.listed()
        self.assertIsNone(listed["Bob.wav"])
        self.assertEqual((listed["Ann.wav"]["tags"], listed["Ann.wav"]["accent"], listed["Ann.wav"]["scores"]),
                         ([], "", {"c": 7}))

    def test_locked_details_are_not_overwritten(self):
        self.with_details()
        before = (self.settings.voices / "voices.json").read_bytes()
        real = Path.read_text

        def locked(path, *args, **more):
            if path.name == "voices.json":
                raise PermissionError("in use")
            return real(path, *args, **more)
        with mock.patch.object(Path, "read_text", locked):
            self.rename("Ann.wav", "Beth", code=500)
            self.assertRaises(PermissionError, self.voices().set_info, "Ann.wav", DETAILS)
        self.assertEqual((self.settings.voices / "voices.json").read_bytes(), before)
        self.assertTrue((self.settings.voices / "Ann.wav").is_file())

    def test_failed_save_during_rename_changes_nothing(self):
        self.with_details()
        before = (self.settings.voices / "voices.json").read_bytes()
        with mock.patch("voiceapp.voices.write_json", side_effect=OSError("disk full")):
            self.rename("Ann.wav", "Beth", code=500)
        self.assertEqual(sorted(p.name for p in self.settings.voices.iterdir()), ["Ann.wav", "voices.json"])
        self.assertEqual((self.settings.voices / "voices.json").read_bytes(), before)

    def test_generation_with_a_described_voice(self):
        voice = self.with_details()
        self.wait(self.make("Quick opening sentence for this.", voice=voice))


class FilterTests(unittest.TestCase):
    def test_filter_functions(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        source = (APP / "web" / "app.js").read_text(encoding="utf-8")
        pure = source.split("voice details and filters: pure functions ---------- */")[1]
        pure = pure.split("/* ---------- end of pure functions")[0]
        script = pure + """
const assert = require("assert");
const voice = (id, category, gender) => ({ id, info: category ? { category, gender } : null });
const list = [voice("mine"), voice("a", "News", "female"), voice("b", "Comedy", "Male")];
const all = { category: "", gender: "" };
assert.deepStrictEqual(categoriesOf(list), ["My own voices", "Comedy", "News"]);
assert.deepStrictEqual(categoriesOf(list.slice(1)), ["Comedy", "News"]);
assert.deepStrictEqual(usableFilter(undefined, list), all);
assert.deepStrictEqual(usableFilter("junk", list), all);
assert.deepStrictEqual(usableFilter({ category: "Gone", gender: "Male" }, list), { category: "", gender: "Male" });
assert.deepStrictEqual(usableFilter({ category: "News", gender: "Male" }, [voice("mine")]), all);
const ids = (filter) => list.filter((one) => matches(one, { ...all, ...filter })).map((one) => one.id);
assert.deepStrictEqual(ids({}), ["mine", "a", "b"]);
assert.deepStrictEqual(ids({ gender: "Female" }), ["a"]);
assert.deepStrictEqual(ids({ category: "My own voices" }), ["mine"]);
assert.deepStrictEqual(ids({ category: "Comedy", gender: "Female" }), []);
const shown = pickerList(list, { category: "News", gender: "" }, "b");
assert.strictEqual(shown.pinned.id, "b");
assert.deepStrictEqual(shown.groups.map((group) => group.label), ["News"]);
assert.strictEqual(pickerList(list, all, "b").pinned, null);
assert.strictEqual(pickerList(list, all, "built-in").pinned, null);
assert.strictEqual(pickerList([voice("mine")], all, "mine").groups, null);
"""
        result = subprocess.run([node, "-"], input=script, capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
