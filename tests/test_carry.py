"""Act it out with a fresh reading: the numbers. Made-up sounds only; no model and no recording is needed."""
import unittest

import numpy as np

from voiceapp import carry, shape, words

RATE = 24000
TEXT = "one two three four five six"


def speech(pitch, lengths, gaps, rate=RATE, loud=None):
    """Humming 'words' with the given pitch (Hz at 0..1 of the whole), lengths and gaps. Returns (sound, word times)."""
    out, placed, at = [np.zeros(int(0.1 * rate))], [], 0.1
    total, phase = sum(lengths), 0.0
    spoken = 0.0
    for n, (long, gap) in enumerate(zip(lengths, gaps)):
        t = np.arange(int(long * rate)) / rate
        f = np.array([pitch((spoken + v) / total) for v in t[::100]])
        f = np.interp(t, t[::100], f)
        turn = phase + 2 * np.pi * np.cumsum(f) / rate
        phase = turn[-1]
        hum = sum(np.sin(k * turn) / k for k in range(1, 12)) * 0.12 * (loud[n] if loud else 1)
        edge = np.minimum(1, np.minimum(t, t[::-1]) / 0.02)
        out += [hum * edge, np.zeros(int(gap * rate))]
        placed.append({"word": TEXT.split()[n], "start": round(at, 3), "end": round(at + long, 3), "sure": True})
        at += long + gap
        spoken += long
    return np.concatenate(out), placed


def me():
    return speech(lambda u: 190 * 2 ** (0.35 * np.sin(u * 7)), [0.3, 0.2, 0.45, 0.3, 0.25, 0.5], [0, 0, 0.5, 0, 0, 0.1],
                  loud=[1, 0.4, 1, 0.5, 1, 0.6])


def voice():
    return speech(lambda u: 110 - 12 * u, [0.25, 0.3, 0.3, 0.3, 0.3, 0.35], [0, 0, 0, 0, 0.2, 0.1])


class CarryTests(unittest.TestCase):
    def setUp(self):
        x, self.mine = me()
        self.graph = carry.measure(x, RATE, self.mine)
        y, self.own = voice()
        self.part = carry.part(y, RATE, self.own)
        self.y = y

    def bent(self, strength, graph=None):
        y, moved = carry.sentence([self.part], graph or self.graph, 0, strength)
        placed = [{**w, "start": float(np.interp(w["start"] + 0.02, *moved)) - 0.02,
                   "end": float(np.interp(w["end"] - 0.02, *moved)) + 0.02} for w in self.own]
        return y.astype(float), placed

    def melody_error(self, y, placed):
        middle, f = carry.normal_pitch(y, RATE)
        found = carry.plan(y, RATE, placed, self.graph, self.mine, middle)
        return np.abs(found["semitones"][found["known"] & found["inside"]]).mean()

    def test_lowest_is_the_voices_own_reading(self):
        y, _ = self.bent(0)
        self.assertTrue(np.array_equal(y.astype("float32"), self.y.astype("float32")))

    def test_follows_more_closely_as_strength_goes_up(self):
        errors = [self.melody_error(*self.bent(s)) for s in (0, 0.5, 1)]
        self.assertGreater(errors[0], errors[1])
        self.assertGreater(errors[1], errors[2])
        self.assertLess(errors[2], errors[0] * 0.45)
        y, placed = self.bent(1)
        self.assertAlmostEqual(placed[3]["start"] - placed[2]["end"], 0.5, delta=0.08)          # my pause appears
        self.assertLess(placed[5]["start"] - placed[4]["end"], 0.1)                              # the voice's own goes
        self.assertGreater(placed[2]["end"] - placed[2]["start"], 0.36)                          # my long word is longer
        loud = carry._word_loudness(np.arange(len(shape.track(y, RATE))) * 0.005, carry._loud(y, RATE, len(shape.track(y, RATE))), placed)
        self.assertGreater(loud[0] - loud[1], 3)

    def test_normal_pitch_stays_the_voices(self):
        own = carry.normal_pitch(self.y, RATE)[0]
        for strength in (0.5, 1):
            self.assertLess(abs(12 * np.log2(carry.normal_pitch(self.bent(strength)[0], RATE)[0] / own)), 1.5)

    def test_microphone_level_does_not_matter(self):
        x, mine = me()
        quiet = carry.measure(x * 0.05, RATE, mine)
        self.assertLess(np.abs(np.array(quiet["loud"]) - self.graph["loud"]).max(), 0.3)
        self.assertEqual(quiet["pitch"], self.graph["pitch"])

    def test_the_graph_holds_only_words_and_plain_numbers(self):
        self.assertEqual(set(self.graph), {"step", "seconds", "pitch", "hums", "loud", "words"})
        self.assertLess(len(self.graph["pitch"]), self.graph["seconds"] * 21 + 2)  # 20 points a second: no sound fits in that
        for word in self.graph["words"]:
            self.assertEqual(set(word), {"word", "start", "end", "sure"})

    def test_word_counts_must_agree(self):
        with self.assertRaises(ValueError):
            carry.sentence([self.part], {**self.graph, "words": self.graph["words"][:-1]}, 0, 0.5)

    def test_edit_with_nothing_drawn_changes_nothing(self):
        self.assertEqual(carry.edit(self.graph), self.graph)
        self.assertEqual(carry.edit(self.graph, [(0, self.graph["seconds"], {"line": [0, 0, 0]})]), self.graph)

    def test_edit_moves_pitch_loudness_pace_and_pauses(self):
        whole = self.graph["seconds"]
        higher = carry.edit(self.graph, [(0, whole, {"pitch": [0.5] * 20})])
        self.assertAlmostEqual(np.mean(np.array(higher["pitch"])[2:-2] - np.array(self.graph["pitch"])[2:-2]), 2, delta=0.05)
        slower = carry.edit(self.graph, [(0, whole, {"pace": [0.8] * 20})])
        self.assertGreater(slower["seconds"], whole * 1.15)
        self.assertEqual(len(slower["pitch"]), round(slower["seconds"] / 0.05) + 1)
        border = (self.mine[0]["end"] + self.mine[1]["start"]) / 2
        paused = carry.edit(self.graph, [(0, whole, {"pauses": [{"at": border, "seconds": 0.4}]})])
        self.assertAlmostEqual(paused["words"][1]["start"] - paused["words"][0]["end"], 0.4, delta=0.01)
        self.assertAlmostEqual(paused["seconds"], whole + 0.4, delta=0.01)
        calm = carry.edit(self.graph, smooth=1)
        self.assertLess(np.std(calm["pitch"]), np.std(self.graph["pitch"]))

    def test_drawn_speed_counts_where_word_places_are_guesses(self):
        guessed = {**self.graph, "words": [{**w, "sure": False} for w in self.graph["words"]]}
        slower = carry.edit(guessed, [(0, guessed["seconds"], {"pace": [0.8] * 20})])
        size = lambda graph: (lambda placed: placed[2]["end"] - placed[2]["start"])(self.bent(1, graph)[1])
        self.assertGreater(size(slower), size(guessed) * 1.25)

    def test_silence_and_noise_do_no_harm(self):
        for x in (np.zeros(RATE * 2), np.random.default_rng(1).normal(0, 0.01, RATE * 2)):
            placed = words.place(TEXT.split(), None, x, RATE)
            graph = carry.measure(x, RATE, placed)
            y, _ = self.bent(1, graph)
            self.assertTrue(np.isfinite(y).all())

    def test_long_recordings_are_placed_part_by_part(self):
        x, mine = me()
        heard = [{"word": w["word"], "start": max(0.0, w["start"] - 0.13), "end": w["end"] - 0.13} for w in mine]
        long = len(x) / RATE
        twice = words.place_parts((TEXT + " " + TEXT.replace("four", "forty")).split(), [(0, x, RATE, heard), (long, x, RATE, heard)])
        self.assertEqual(len(twice), 12)
        self.assertEqual([w["sure"] for w in twice].count(False), 1)
        for a, b in zip(twice, [*mine, *[{**w, "start": w["start"] + long} for w in mine]]):
            self.assertAlmostEqual(a["start"], b["start"], delta=0.07)
        typed = words.place_parts((TEXT + " " + TEXT).split(), [(0, x, RATE, None), (long, x, RATE, None)])
        self.assertEqual(len(typed), 12)
        self.assertFalse(any(w["sure"] for w in typed))
        self.assertTrue(all(b["start"] >= a["start"] for a, b in zip(typed, typed[1:])))


if __name__ == "__main__":
    unittest.main()
