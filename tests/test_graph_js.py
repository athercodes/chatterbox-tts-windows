"""The maths behind the graph and the recorder, run with node."""
import shutil
import subprocess
import unittest

from voiceapp.settings import APP


def pure(name, start, end):
    source = (APP / "web" / name).read_text(encoding="utf-8")
    return source.split(f"/* ---------- {start} ---------- */")[1].split(f"/* ---------- {end} ---------- */")[0]


class GraphTests(unittest.TestCase):
    def node(self, script):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        result = subprocess.run([node, "-"], input='const assert = require("assert");\n' + script, capture_output=True,
                                text=True, encoding="utf-8", timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)

    def graph(self, script):
        self.node(pure("graph.js", "drawing maths: pure functions", "end of drawing maths") + script)

    def test_a_stroke_changes_only_what_it_covers(self):
        self.graph("""
const old = new Array(101).fill(0.5);
const out = mergeStroke(old, [{ t: 1, v: -0.8 }, { t: 3, v: -0.8 }], 0.05);
assert.strictEqual(out.length, 101);
assert.ok(out.slice(21, 60).every((v) => Math.abs(v + 0.8) < 1e-9));
assert.ok(out.slice(0, 17).every((v) => v === 0.5) && out.slice(64).every((v) => v === 0.5));
for (let i = 1; i < out.length; i++) assert.ok(Math.abs(out[i] - out[i - 1]) < 0.5, "a step at " + i);
assert.ok(old.every((v) => v === 0.5), "the old line is not touched");
const back = mergeStroke(old, [{ t: 3, v: -0.8 }, { t: 1, v: -0.8 }], 0.05);
assert.deepStrictEqual(back, out);
""")

    def test_shaky_strokes_are_smoothed_snapped_and_kept_in_range(self):
        self.graph("""
const shaky = Array.from({ length: 81 }, (_, i) => ({ t: i * 0.025, v: 0.5 + (i % 4 < 2 ? 0.2 : -0.2) }));
const out = mergeStroke(new Array(41).fill(0), shaky, 0.05);
assert.ok(out.slice(3, 38).every((v) => Math.abs(v - 0.5) < 0.12));
const nearly = mergeStroke(new Array(41).fill(0.4), [{ t: 0, v: 0.04 }, { t: 2, v: -0.05 }], 0.05);
assert.ok(nearly.every((v) => v === 0));
const tall = mergeStroke(new Array(41).fill(0), [{ t: -3, v: 9 }, { t: 9, v: 9 }], 0.05);
assert.ok(tall.every((v) => v === 1));
assert.deepStrictEqual(mergeStroke([0, 0], [{ t: 0, v: 1 }], 0.05), [0, 0]);
""")

    def test_bump_strength_and_fit(self):
        self.graph("""
const flat = new Array(41).fill(0);
const up = bumpLine(flat, 0.05, 0.5, 1, 0.1);
assert.ok(Math.max(...up) > 0.09 && Math.max(...up) <= 0.1 + 1e-9);
assert.ok(up.slice(0, 8).every((v) => v === 0) && up.slice(23).every((v) => v === 0));
assert.deepStrictEqual(scaleLine([0.5, -0.8, 0], 1.5), [0.75, -1, 0]);
assert.deepStrictEqual(scaleLine([0.5, -0.8], 0), [0, -0]);
assert.deepStrictEqual(fitLine([0, 1], 3), [0, 0.5, 1]);
assert.deepStrictEqual(fitLine(undefined, 2), [0, 0]);
const shape = fitShape({ line: [0, 1], pauses: [{ at: 1, seconds: 0.3 }] }, 3);
assert.deepStrictEqual(shape.pitch, [0, 0, 0]);
assert.ok(!plainShape(shape) && plainShape(fitShape({}, 3)));
const copy = copyShape(shape);
copy.pauses[0].seconds = 2; copy.line[0] = 1;
assert.strictEqual(shape.pauses[0].seconds, 0.3);
assert.strictEqual(shape.line[0], 0);
""")

    def test_ready_made_shapes(self):
        self.graph("""
const words = [["a", 0.1, 0.3], ["wonderful", 0.4, 1.4], ["and", 1.5, 1.7], ["marvellous", 2.0, 3.1], ["day", 3.2, 3.6]]
  .map(([word, start, end]) => ({ word, start, end }));
for (const [name] of SHAPES) for (const list of [words, []]) {
  const line = shapeLine(name, 81, 0.05, list);
  assert.strictEqual(line.length, 81);
  assert.ok(line.every((v) => Number.isFinite(v) && Math.abs(v) <= 1), name);
  assert.ok(line.some((v) => Math.abs(v) > 0.3), name);
}
const rising = shapeLine("rising", 81, 0.05), falling = shapeLine("falling", 81, 0.05);
assert.ok(rising[80] > rising[0] && falling[80] < falling[0]);
assert.ok(shapeLine("question", 81, 0.05, words)[80] > 0.8);
assert.ok(shapeLine("two", 81, 0.05).slice(37, 44).every((v) => Math.abs(v) < 0.05), "a flat gap");
const peaks = wavePeaks(words, 4, 0.6);
assert.ok(peaks.includes((2.0 + 3.1) / 2) && peaks.includes((0.4 + 1.4) / 2), "tops sit on the long words");
assert.ok(wavePeaks(words, 4, 2.2).length < peaks.length);
""")

    def test_time_maps(self):
        self.graph("""
const moved = [0, 1, 2, 2.0001, 3, 4];  // a pause or a squeeze in the middle
assert.strictEqual(shapedTimeOf(moved, 1, 1.5), 1.5);
assert.strictEqual(plainTimeOf(moved, 1, 1.5), 1.5);
assert.strictEqual(plainTimeOf(moved, 1, 99), 5);
const paused = [0, 0.5, 1.0, 2.0, 2.5]; // one second added after 1.0
for (const t of [0, 0.3, 0.75, 1.2, 1.7]) assert.ok(Math.abs(plainTimeOf(paused, 0.5, shapedTimeOf(paused, 0.5, t)) - t) < 1e-9);
""")

    def test_pauses_follow_the_nearest_gap(self):
        self.graph("""
const words = [{ start: 0, end: 0.5 }, { start: 0.7, end: 1 }, { start: 1, end: 2 }];
const gaps = wordGaps(words);
assert.deepStrictEqual(gaps, [0.6, 1]);
let pauses = changePause([], gaps, 0, 0.3);
assert.deepStrictEqual(pauses, [{ at: 0.6, seconds: 0.3 }]);
assert.deepStrictEqual(pauseLengths(pauses, [0.65, 1.1]), [0.3, 0]);  // the words moved a little
pauses = changePause(pauses, gaps, 0, 0.1);
assert.strictEqual(pauses[0].seconds, 0.4);
assert.deepStrictEqual(changePause(pauses, gaps, 0, -0.4), []);
assert.strictEqual(changePause(pauses, gaps, 0, 99)[0].seconds, 3);
assert.deepStrictEqual(pauseLengths(pauses, []), []);
""")

    def test_words_never_overlap(self):
        self.graph("""
const crowded = twoRows([{ centre: 5, width: 40 }, { centre: 30, width: 40 }, { centre: 80, width: 40 }], 400);
assert.ok(crowded.fits);
assert.deepStrictEqual(crowded.places.map((p) => p.row), [0, 1, 0]);
assert.strictEqual(crowded.places[0].left, 0);
assert.ok(!twoRows([{ centre: 20, width: 40 }, { centre: 22, width: 40 }, { centre: 24, width: 40 }], 400).fits);
""")

    def test_wav_and_trim_markers(self):
        self.node(pure("act.js", "recording: pure functions", "end of recording functions") + """
const bytes = Buffer.from(wavBytes([Float32Array.from([0, 0.5]), Float32Array.from([-1, 2])], 48000));
assert.strictEqual(bytes.length, 44 + 8);
assert.strictEqual(bytes.toString("ascii", 0, 4) + bytes.toString("ascii", 8, 16), "RIFFWAVEfmt ");
assert.strictEqual(bytes.readUInt32LE(4), bytes.length - 8);
assert.deepStrictEqual([bytes.readUInt16LE(20), bytes.readUInt16LE(22), bytes.readUInt32LE(24), bytes.readUInt16LE(34)], [1, 1, 48000, 16]);
assert.deepStrictEqual([44, 46, 48, 50].map((at) => bytes.readInt16LE(at)), [0, 16384, -32768, 32767]);
assert.deepStrictEqual(moveEnd([0, 10], 0, 4.123, 10), [4.12, 10]);
assert.deepStrictEqual(moveEnd([2, 10], 0, 99, 10), [8.95, 10]);
assert.deepStrictEqual(moveEnd([2, 8], 1, 0, 10), [2, 3.05]);
const [from, to] = moveEnd([0, 2.356], 0, 99, 2.356);
assert.ok(to - from >= 1, "the app refuses anything shorter than a second");
assert.deepStrictEqual(moveEnd([2, 8], 1, 99, 10), [2, 10]);
assert.deepStrictEqual(moveEnd([2, 8], 0, -5, 10), [0, 8]);
assert.ok(microphoneProblem("NotAllowedError").includes("Privacy"));
""")


    def acting(self, script):
        self.node(pure("act.js", "acting: pure functions", "end of acting functions") + script)

    def test_moved_markers_and_the_listening_line(self):
        self.acting("""
const ready = { status: "ready", from: 0.5, to: 8.125 };
assert.ok(!markersMoved([0.5, 8.13], ready), "rounding is not a move");
assert.ok(!markersMoved([0.53, 8.125], ready), "the app sees the same stretch");
assert.ok(markersMoved([0.6, 8.13], ready) && markersMoved([0.5, 7], ready));
assert.ok(!markersMoved([0, 1], null) && !markersMoved([0, 1], { status: "none", from: 0, to: 9 }));
assert.strictEqual(listeningText(2, 12), "Listening to your recording, part 3 of 12");
assert.strictEqual(listeningText(12, 12), "Listening to your recording, part 12 of 12");
assert.strictEqual(listeningText(0, 0), "Listening to your recording…");
assert.strictEqual(listeningText(0, 0, true), "Placing your words…");
""")

    def test_why_say_it_is_not_ready(self):
        self.acting("""
const perf = { status: "ready", sentences: [{ n: 1, text: "Hello." }] };
const base = { running: false, problem: "", perf, moved: false, unapplied: false, busy: false, canListen: true };
const why = (more) => whyNotSay({ ...base, ...more });
assert.strictEqual(why({}), "");
assert.ok(why({ running: true }).includes("Stop"));
assert.strictEqual(why({ problem: "The model is missing." }), "The model is missing.");
assert.ok(why({ perf: null }) && why({ busy: true }));
assert.ok(why({ perf: { status: "listening", sentences: [] } }).includes("written down"));
assert.ok(why({ perf: { status: "none", sentences: [] } }).includes("Write down"));
assert.ok(why({ perf: { status: "ready", sentences: [] }, canListen: false }).includes("Type your words"));
assert.ok(why({ moved: true }).includes("markers") && why({ moved: true, canListen: false }).includes("Use these words"));
assert.ok(why({ unapplied: true }).includes("Use these words"));
""")

    def test_only_the_newest_value_is_sent(self):
        self.acting("""
(async () => {
  const sent = [], news = [];
  let busy = 0, most = 0, free;
  const slider = latestOnly(async (value, newer) => {
    most = Math.max(most, ++busy);
    sent.push(value);
    await new Promise((resolve) => { free = resolve; });
    news.push(newer());
    busy--;
    if (value === 70) throw new Error("the app said no");
  });
  assert.strictEqual(slider.wanted(), undefined);
  slider.push(10);
  slider.push(20);
  slider.push(30);
  assert.strictEqual(slider.wanted(), 30);
  free();
  await new Promise((resolve) => setImmediate(resolve));
  free();
  await slider.idle();
  assert.deepStrictEqual(sent, [10, 30]);
  assert.deepStrictEqual(news, [true, false]);
  assert.strictEqual(most, 1);
  slider.push(70);
  free();
  await slider.idle();           // a failure does not stop the next one
  slider.push(40);
  free();
  await slider.idle();
  assert.deepStrictEqual(sent, [10, 30, 70, 40]);
})().catch((error) => { console.error(error); process.exit(1); });
""")

    def test_model_dials_and_refitted_drawings(self):
        self.acting("""
const engine = { id: "turbo", controls: [{ id: "a", default: 0.8 }, { id: "b", default: 1 }] };
assert.deepStrictEqual(engineSettings(engine, { turbo: { a: 0 } }), { a: 0, b: 1 });
assert.deepStrictEqual(engineSettings(engine, undefined), { a: 0.8, b: 1 });
""")
        self.graph("""
const old = { line: [0, 1], pauses: [{ at: 2, seconds: 0.3 }] };
const fitted = refitShape(old, 3, 1.5);
assert.deepStrictEqual(fitted.line, [0, 0.5, 1]);
assert.deepStrictEqual(fitted.pauses, [{ at: 3, seconds: 0.3 }]);
assert.strictEqual(old.pauses[0].at, 2);
""")


if __name__ == "__main__":
    unittest.main()
