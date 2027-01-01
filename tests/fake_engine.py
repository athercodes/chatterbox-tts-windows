"""A pretend engine that beeps. Lets the app be tested in seconds, without the big models."""
import time

from voiceapp.engines.base import Engine

TAGS = {"sound": ["[laugh]", "[clear throat]"], "delivery": ["[angry]", "[whispering]"]}


class Fake(Engine):
    id = "fake"
    name = "Practice Turbo"
    summary = "Beeps instead of talking."
    controls = [{"id": "temperature", "name": "Temperature", "min": 0.05, "max": 2.0, "step": 0.05,
                 "default": 0.8, "help": "Does nothing here."}]
    min_sample_seconds = 5
    seconds_per_letter = 0.01
    load_seconds = 1
    changer = "tests.fake_engine:FakeChange"

    def tag_groups(self):
        return [{"id": "sound", "name": "Sound tags", "badge": "official", "applies": "here",
                 "help": "Makes the sound exactly where you put it.", "tags": TAGS["sound"]},
                {"id": "delivery", "name": "Delivery tags", "badge": "unofficial, subtle", "applies": "following",
                 "help": "Changes every sentence after it, until another delivery tag or a blank line.",
                 "tags": TAGS["delivery"]}]

    def load(self, check_stop):
        self.check_stop = check_stop
        time.sleep(0.5)

    def speak(self, text, settings, voice):
        import numpy as np
        if "please fail" in text.lower():
            raise ValueError("asked to fail")
        if "please crash" in text.lower():
            import os
            os._exit(3)
        for _ in range(100 if "slowly" in text.lower() else 5):
            self.check_stop()
            time.sleep(0.05)
        seconds = 0.5 + len(text) / 60
        return np.sin(np.arange(int(24000 * seconds)) * 0.06) * 0.2, 24000


class FakeChange(Fake):
    id = "fake-change"
    name = "Practice Act it out"
    kind = "change"
    changer = ""
    min_sample_seconds = 2

    def tag_groups(self):
        return []

    def change(self, recording, voice):
        """The recording itself, a little lower."""
        import soundfile as sf
        import numpy as np
        for _ in range(8):
            self.check_stop()
            time.sleep(0.05)
        sound, rate = sf.read(recording)
        return np.interp(np.arange(0, len(sound) / rate, 1 / 24000), np.arange(len(sound)) / rate, sound) * 0.8, 24000


class FakePlain(Fake):
    changer = ""
    id = "fake-plain"
    name = "Practice Original"
    summary = "Beeps, and has no tags."
    min_sample_seconds = 1
    controls = Fake.controls + [{"id": "exaggeration", "name": "Exaggeration", "min": 0.25, "max": 2.0,
                                 "step": 0.05, "default": 0.5, "help": "Does nothing here."}]

    def tag_groups(self):
        return []
