"""Act it out: carry the delivery of a recording over to speech that another voice has said fresh.

measure() turns a recording into a graph: words with their times, pitch as steps from the speaker's own normal pitch, and
loudness compared with the speaker's own average. apply() bends fresh speech towards such a graph, word by word. It is given
the graph and never the recording, so nothing else of the speaker can reach the result.
"""
import numpy as np

from . import shape

STEP = shape.STEP
HOP = shape.HOP
# What still sounded like the chosen voice in the comparison of January 2027. Large differences are rounded off towards these.
LIMIT_PITCH = (4.0, 7.0)   # semitones, at the lowest and at the highest strength
LIMIT_LOUD = (5.0, 8.0)    # decibels
LIMIT_PACE = (0.72, 1.42)  # how many times as long a word may last
UNSURE = 0.6               # how much melody and loudness to carry where a word's place is only a guess (its length stays the voice's own)
PAUSE = 0.12               # seconds; a shorter gap is often only the stop in a “t” or “p”
LONGEST_PAUSE = 2.0


# ---------- measuring ----------
def _smooth(values, seconds):
    width = max(3, int(round(seconds / HOP)) | 1)
    window = np.hanning(width + 2)[1:-1]
    return np.convolve(np.pad(values, width // 2, mode="edge"), window / window.sum(), "valid")


def normal_pitch(x, rate):
    """(the middle of a voice in Hz or 0, its pitch track)"""
    f = shape.track(x, rate)
    return (float(np.median(f[f > 0])) if (f > 0).sum() > 20 else 0.0), f


def _notes(f, middle):
    """Smooth steps from `middle`, filled in where the voice does not hum. Misreadings and tiny wobbles are left out."""
    hum = f > 0
    if not middle or hum.sum() < 12:
        return np.zeros(len(f)), np.zeros(len(f), bool)
    steps = np.zeros(len(f))
    steps[hum] = 12 * np.log2(f[hum] / middle)
    spots = np.flatnonzero(hum & (np.abs(steps) < 14))
    if len(spots) < 12:
        return np.zeros(len(f)), np.zeros(len(f), bool)
    wide = min(61, len(spots) // 2 * 2 - 1)
    around = np.median(np.lib.stride_tricks.sliding_window_view(np.pad(steps[spots], wide // 2, mode="edge"), wide), axis=1)
    good = np.abs(steps[spots] - around) < 7            # further away is an octave mistake, not a melody
    spots = spots[good]
    filled = np.interp(np.arange(len(f)), spots, shape._middle(steps[spots]))
    known = np.zeros(len(f), bool)
    known[spots] = True
    return _smooth(filled, 0.14), known


def _loud(x, rate, count):
    """Decibels around the average of the talking parts, every HOP seconds."""
    size = max(1, int(rate * 0.04))
    power = np.convolve(np.asarray(x, float) ** 2, np.ones(size) / size, "same")
    db = 10 * np.log10(np.interp(np.arange(count) * HOP * rate, np.arange(len(x)), power) + 1e-9)
    talk = db > np.percentile(db, 95) - 25
    db = np.maximum(db, np.percentile(db, 95) - 35)
    return _smooth(db - (db[talk].mean() if talk.any() else db.mean()), 0.16)


def measure(x, rate, words):
    """The graph of a recording. Everything in it is a word or a number of this kind: when, how far up, how loud."""
    middle, f = normal_pitch(x, rate)
    steps, known = _notes(f, middle)
    loud = _loud(x, rate, len(f))
    at = np.arange(max(2, int(round(len(x) / rate / STEP)) + 1)) * STEP
    times = np.arange(len(f)) * HOP
    near = np.interp(at, times, _smooth(known.astype(float), 0.1)) > 0.2
    return {"step": STEP, "seconds": round(len(x) / rate, 3),
            "pitch": [round(float(v), 2) for v in np.interp(at, times, steps)], "hums": [bool(v) for v in near],
            "loud": [round(float(v), 1) for v in np.interp(at, times, loud)],
            "words": [{"word": w["word"], "start": w["start"], "end": w["end"], "sure": bool(w.get("sure", True))} for w in words]}


# ---------- changing the graph by hand, before anything is made ----------
def spans(graph, counts):
    """[(begin, end)] in seconds for each sentence, when the sentences have these numbers of words. They meet in the pauses."""
    words, edges, first = graph["words"], [0.0], 0
    for count in counts[:-1]:
        first += count
        edges.append((words[first - 1]["end"] + words[first]["start"]) / 2)
    return list(zip(edges, [*edges[1:], graph["seconds"]]))


def edit(graph, sentences=(), smooth=0.0):
    """The graph with its melody smoothed (0 to 1) and with drawings added. sentences: [(begin, end, drawing)], the drawing as
    shape.py knows it, over that stretch of time. A drawing adds to the measured delivery; a straight line changes nothing."""
    at = np.arange(len(graph["pitch"])) * graph["step"]
    pitch, loud = np.array(graph["pitch"], float), np.array(graph["loud"], float)
    smooth = float(np.clip(smooth, 0, 1))
    if smooth:
        width = int(0.9 / graph["step"]) | 1
        window = np.hanning(width + 2)[1:-1]
        calm = np.convolve(np.pad(pitch, width // 2, mode="edge"), window / window.sum(), "valid")
        pitch = (1 - smooth) * pitch + smooth * calm
    pace, pauses = np.ones(len(at)), []
    for begin, end, drawn in sentences:
        if not drawn or end - begin < STEP:
            continue
        lines = shape.clean(drawn, end - begin)
        points = begin + np.arange(len(lines["line"])) * STEP
        up, louder, longer = shape.curves(lines)
        inside = (at >= begin) & (at < end)
        pitch[inside] += np.interp(at[inside], points, up)
        loud[inside] += np.interp(at[inside], points, louder)
        pace[inside] = np.interp(at[inside], points, longer)
        pauses += [(begin + where, length) for where, length in lines["pauses"]]
    words = [dict(word) for word in graph["words"]]
    if pauses or np.abs(pace - 1).max(initial=0) > 1e-3:          # lay the words down again with their new lengths
        old, new, now, last = [0.0], [0.0], 0.0, 0.0
        for n, word in enumerate(words):
            gap = word["start"] - last
            extra = sum(length for where, length in pauses if last - 1e-6 <= where < (word["start"] + word["end"]) / 2
                        and (n == 0 or where >= (words[n - 1]["middle"]))) if n else 0.0
            word["middle"] = (word["start"] + word["end"]) / 2
            by = float(np.interp(word["middle"], at, pace))
            long = (word["end"] - word["start"]) * by
            if abs(by - 1) > 0.01:
                word["pace"] = round(by, 3)
            start = now + gap + extra
            old += [word["start"], word["end"]]
            new += [start, start + long]
            last, now = word["end"], start + long
            word["start"], word["end"] = round(start, 3), round(now, 3)
        for word in words:
            word.pop("middle")
        seconds = now + graph["seconds"] - last
        old, new = np.array([*old, graph["seconds"]]), np.array([*new, seconds])
        grid = np.arange(max(2, int(round(seconds / STEP)) + 1)) * STEP
        back = np.interp(grid, np.maximum.accumulate(new + np.arange(len(new)) * 1e-7), old)
        hums = np.interp(back, at, np.asarray(graph["hums"], float)) > 0.5
        pitch, loud = np.interp(back, at, pitch), np.interp(back, at, loud)
    else:
        seconds, hums = graph["seconds"], graph["hums"]
    return {"step": graph["step"], "seconds": round(float(seconds), 3), "pitch": [round(float(v), 2) for v in pitch],
            "hums": [bool(v) for v in hums], "loud": [round(float(v), 1) for v in loud], "words": words}


# ---------- carrying over ----------
def _gaps(words):
    return [max(0.0, b["start"] - a["end"]) for a, b in zip(words, words[1:])]


def _round_off(values, limits, strength):
    limit = limits[0] + strength * (limits[1] - limits[0])
    return limit * np.tanh(strength * values / limit)


def _word_loudness(times, loud, words):
    """One loudness for each word: its stronger half, so that soft consonants don't count."""
    out = []
    for word in words:
        part = loud[(times >= word["start"] - HOP) & (times <= word["end"] + HOP)]
        out.append(float(np.mean(np.sort(part)[len(part) // 2:])) if len(part) else 0.0)
    return np.array(out)


def _pace(own, mine):
    """How many times as long each word should last, before the strength is applied. Short words are hard to time, so they count less."""
    ratio = np.array([(m["end"] - m["start"] + 0.08) / (o["end"] - o["start"] + 0.08) for o, m in zip(own, mine)])
    # Where a word's place is only a guess its length says nothing, but a speed that was drawn by hand still counts.
    drawn = np.array([m.get("pace", 1.0) for m in mine])
    return np.where([o["sure"] and m["sure"] for o, m in zip(own, mine)], ratio, drawn)


def plan(y, rate, own, graph, mine, middle, heard=None):
    """Compare fresh speech with the graph. `own` are its words, `mine` the same words in the graph, in the same order."""
    f = heard[0] if heard else shape.track(y, rate)
    times = np.arange(len(f)) * HOP
    here = np.array([t for w in own for t in (w["start"], w["end"])])
    there = np.array([t for w in mine for t in (w["start"], w["end"])])
    here = np.maximum.accumulate(here + np.arange(len(here)) * 1e-6)
    source = np.interp(times, here, there)
    points = np.arange(len(graph["pitch"])) * graph["step"]
    steps, known = _notes(f, middle)
    hums = np.interp(source, points, np.asarray(graph["hums"], float))
    sure, inside = np.zeros(len(f)), np.zeros(len(f))
    for o, m in zip(own, mine):
        a, b = int(o["start"] / HOP), int(o["end"] / HOP) + 1
        inside[a:b] = 1
        sure[a:b] = 1 if o["sure"] and m["sure"] else UNSURE
    trust = _smooth(sure * np.clip(hums * 1.5, 0, 1), 0.06)
    semitones = (np.interp(source, points, graph["pitch"]) - steps) * trust
    # Loudness goes word by word. Comparing it moment by moment would push and pull at single consonants.
    louder = _word_loudness(points, np.asarray(graph["loud"], float), mine) - _word_loudness(times, _loud(y, rate, len(f)), own)
    louder = np.where([o["sure"] and m["sure"] for o, m in zip(own, mine)], louder, UNSURE * louder)
    middles = np.array([(o["start"] + o["end"]) / 2 for o in own]) + np.arange(len(own)) * 1e-6
    decibels = _smooth(np.interp(times, middles, louder), 0.1) if len(own) else np.zeros(len(f))
    return {"times": times, "semitones": semitones, "decibels": decibels, "known": known, "inside": inside > 0,
            "pace": _pace(own, mine), "gaps": [(a, b) for a, b in zip(_gaps(own), _gaps(mine))], "own": own}


def distance(found):
    """How far fresh speech is from the graph. Used to choose between takes: smaller needs less bending."""
    spoken = found["known"] & found["inside"]
    pitch = np.abs(found["semitones"][spoken]).mean() if spoken.any() else 0
    loud = np.abs(found["decibels"][found["inside"]]).mean() if found["inside"].any() else 0
    pause = np.mean([min(abs(a - b), 0.6) for a, b in found["gaps"]]) if found["gaps"] else 0
    return float(pitch / 2 + np.abs(np.log(found["pace"])).mean() / 0.25 + loud / 4 + pause / 0.1)


def apply(y, rate, found, strength, heard=None):
    """Bend fresh speech. strength 0 returns it as it was; 1 follows as closely as the limits allow. Returns (sound, time map)."""
    y = np.asarray(y, "float64")
    strength = float(np.clip(strength, 0, 1))
    if strength == 0 or not found["own"]:
        return y.astype("float32"), (np.array([0, len(y) / rate]), np.array([0, len(y) / rate]))
    times, own = found["times"], found["own"]
    semitones = _round_off(found["semitones"], LIMIT_PITCH, strength)
    decibels = _round_off(found["decibels"], LIMIT_LOUD, strength)
    pace = np.clip(found["pace"] ** strength, *LIMIT_PACE)
    longer, pauses = np.ones(len(times)), []
    for word, by in zip(own, pace):
        longer[int(word["start"] / HOP):int(word["end"] / HOP) + 1] = by
    follow = min(1.0, 1.5 * strength)                       # pauses may follow more closely: changing them harms nothing
    for (now, wanted), a, b in zip(found["gaps"], own, own[1:]):
        wanted = 0.0 if wanted < PAUSE else min(wanted, LONGEST_PAUSE)
        change = follow * (wanted - now)
        if change > 0.04:
            pauses.append(((a["end"] + b["start"]) / 2, change))
        elif change < -0.04 and now > 0.1:
            left, right = a["end"] + 0.03, b["start"] - 0.03
            longer[int(left / HOP):int(right / HOP)] = max(0.1, 1 + change / (right - left))
    return shape.lay(y, rate, times, semitones, decibels, longer, pauses, heard, reach=0.025)


# ---------- a whole recording, sentence by sentence ----------
def part(x, rate, words):
    """Fresh speech that has been listened to once, so that the strength can be changed quickly."""
    x = np.asarray(x, "float64")
    return {"x": x, "rate": rate, "words": words, "heard": shape.listen(x, rate)}


def normal(parts):
    """The normal pitch of the voice, over everything it has said."""
    f = np.concatenate([p["heard"][0] for p in parts]) if parts else np.zeros(0)
    return float(np.median(f[f > 0])) if (f > 0).sum() > 20 else 0.0


def sentence(parts, graph, n, strength, between=0.25):
    """Sentence n as it should be said, with the silence that follows it. Returns (sound, time map)."""
    one, first = parts[n], sum(len(p["words"]) for p in parts[:n])
    if sum(len(p["words"]) for p in parts) != len(graph["words"]):
        raise ValueError("the graph and the speech do not have the same words")
    mine = graph["words"][first:first + len(one["words"])]
    x, rate = one["x"], one["rate"]
    found = plan(x, rate, one["words"], graph, mine, normal(parts), one["heard"])
    y, (times, lands) = apply(x, rate, found, strength, one["heard"])
    after = graph["words"][first + len(mine):first + len(mine) + 1]
    follow = min(1.0, 1.5 * float(strength))
    begin, end = 0.0, len(y) / rate
    if one["words"] and strength > 0:
        begin = max(0.0, float(np.interp(one["words"][0]["start"], times, lands)) - 0.06)
        end = min(end, float(np.interp(one["words"][-1]["end"], times, lands)) + 0.12)
    gap = between if n + 1 < len(parts) else 0.0
    if after and mine and strength > 0:
        wanted = min(LONGEST_PAUSE, max(0.0, after[0]["start"] - mine[-1]["end"]))
        own = between + 0.18
        gap = max(0.0, own + follow * (wanted - own) - 0.18)
    y = np.array(y[int(begin * rate):int(end * rate)], "float64")
    fade = min(int(rate * 0.01), len(y) // 2)
    if fade and strength > 0:
        ramp = 0.5 - 0.5 * np.cos(np.pi * np.arange(fade) / fade)
        y[:fade] *= ramp
        y[-fade:] *= ramp[::-1]
    return np.concatenate([y, np.zeros(int(gap * rate))]).astype("float32"), (times, np.maximum(lands - begin, 0))
