"""Where each word is in a recording. Uses the offline listener when there is one, and a careful guess when there isn't."""
import difflib
import json
import logging
import re
import subprocess
import threading
from pathlib import Path

import numpy as np

from .textplan import ANY_TAG

log = logging.getLogger("voiceapp")
EARLY = 0.13  # seconds: faster-whisper marks words this much too early (0.16 on made-up sentences, 0.12 on natural speech)
LISTENER = Path(__file__).with_name("listener.py")


def split(text):
    """The spoken words of a sentence, without tags. Lone punctuation stays with the word before it."""
    out = []
    for word in ANY_TAG.sub(" ", text).split():
        if out and not re.search(r"\w", word):
            out[-1] += word
        elif re.search(r"\w", word):
            out.append(word)
    return out


def _size(word):
    """Roughly how long a word takes to say."""
    letters = re.sub(r"[^a-z0-9]", "", word.lower())
    groups = len(re.findall(r"[aeiouy]+", re.sub(r"e$", "", letters))) or 1
    groups += 2 * len(re.findall(r"\d", letters))
    return 0.55 * groups + 0.09 * len(letters) + 0.12


def _level(x, rate):
    hop = max(1, int(rate * 0.01))
    frames = np.asarray(x[:len(x) // hop * hop], float).reshape(-1, hop)
    db = 10 * np.log10((frames ** 2).mean(axis=1) + 1e-10) if len(frames) else np.zeros(1) - 100
    return np.convolve(np.pad(db, 1, mode="edge"), [0.25, 0.5, 0.25], "valid")


def guess(words, x, rate):
    """Share the talking time between the words by their length, then move each border to a nearby quiet moment."""
    if not words:
        return []
    db = _level(x, rate)
    talk = db > db.max() - 32
    if not talk.any():
        talk[:] = True
    first, last = np.flatnonzero(talk)[[0, -1]]
    quiet = ~talk
    pauses, start = [], None
    for i in range(first, last + 2):
        silent = i <= last and quiet[i]
        if silent and start is None:
            start = i
        if not silent and start is not None:
            if i - start >= 9:
                pauses.append((start, i))
            start = None
    spoken = talk.astype(float)
    for a, b in pauses:
        spoken[a:b] = 0
    clock = np.concatenate([[0], np.cumsum(np.where((np.arange(len(db)) >= first) & (np.arange(len(db)) <= last), np.maximum(spoken, 0.25), 0))])
    for a, b in pauses:
        clock[a + 1:] -= clock[b] - clock[a] if b < len(clock) else 0
        clock[a + 1:b + 1] = clock[a]
    clock = np.maximum.accumulate(np.maximum(clock, 0))
    sizes = np.array([_size(word) for word in words])
    wanted = np.concatenate([[0], np.cumsum(sizes)]) / sizes.sum() * clock[-1]
    borders = [first]
    free = list(pauses)
    for n in range(1, len(words)):
        spot = int(np.searchsorted(clock, wanted[n]))
        reach = 22 if re.search(r"[,.;:!?\u2014-]\W*$", words[n - 1]) else 12
        before = borders[-1][1] if isinstance(borders[-1], tuple) else borders[-1]
        near = [p for p in free if p[0] - reach <= spot <= p[1] + reach and p[0] > before]
        if near:
            pause = min(near, key=lambda p: abs((p[0] + p[1]) / 2 - spot))
            free.remove(pause)
            borders.append(pause)
            continue
        floor = before + 4
        lo, hi = max(floor, spot - 7), min(last, spot + 8)
        if hi > lo:
            spot = lo + int(np.argmin(db[lo:hi] + 0.6 * np.abs(np.arange(lo, hi) - spot)))
        borders.append(max(floor, min(spot, last)))
    borders.append(last + 1)
    out = []
    for n, word in enumerate(words):
        a, b = borders[n], borders[n + 1]
        start = a[1] if isinstance(a, tuple) else a
        end = b[0] if isinstance(b, tuple) else b
        out.append({"word": word, "start": round(start * 0.01, 3), "end": round(max(end, start + 2) * 0.01, 3)})
    return out


def _plain(word):
    return re.sub(r"[^a-z0-9]", "", word.lower())


def match(words, heard, x, rate):
    """Put the listener's timings on the words of the text. Words it heard differently are placed by the guess."""
    placed, known, _ = _match(words, heard, x, rate)
    return placed, known is not None


def place(words, heard, x, rate):
    """Like match, but every word also says whether the listener really heard it there ("sure")."""
    placed, known, raw = _match(words, heard or [], x, rate) if words else ([], None, [])
    return [{**word, "sure": known is not None and n in known} for n, word in enumerate(_together(placed, raw, x, rate))]


def place_parts(words, parts):
    """Like place, for a long recording that was listened to in parts: [(begin, x, rate, heard or None)], cut at pauses.
    Times count from the start of the recording."""
    if not words or not parts:
        return []
    said = [(_plain(h["word"]), k) for k, (_, _, _, heard) in enumerate(parts) for h in heard or [] if _plain(h["word"])]
    where = [None] * len(words)                        # which part each word belongs to
    for block in difflib.SequenceMatcher(None, [_plain(w) for w in words], [w for w, _ in said], autojunk=False).get_matching_blocks():
        for k in range(block.size):
            where[block.a + k] = said[block.b + k][1]
    if sum(k is not None for k in where) < 0.5 * len(words):
        sizes = np.cumsum([_size(word) for word in words])   # nothing to go by: share the words out by talking time
        talk = np.cumsum([max(1, int((_level(x, rate) > _level(x, rate).max() - 32).sum())) for _, x, rate, _ in parts])
        where = [int(np.searchsorted(talk / talk[-1], (size - 0.5 * _size(word)) / sizes[-1])) for size, word in zip(sizes, words)]
    last = 0
    for n, k in enumerate(where):                      # words that were not recognised stay with the word before them
        last = where[n] = last if k is None else max(last, min(k, len(parts) - 1))
    out = []
    for k, (begin, x, rate, heard) in enumerate(parts):
        mine = [word for word, part in zip(words, where) if part == k]
        out += [{**w, "start": round(w["start"] + begin, 3), "end": round(w["end"] + begin, 3)} for w in place(mine, heard, x, rate)]
    return out


def _together(words, raw, x, rate):
    """Settle all borders at once. The listener now and then puts a word on the wrong side of a pause, or makes it far too
    short; carried over to another voice, that would stretch the wrong word. A border costs more the further it is from where
    the listener put it, a word the more unlikely its length is, and every real pause has to fall between two words."""
    db = _level(x, rate)
    found, first, last = _pauses(db, 10)
    inner = [(a, b) for a, b in found if a > first and b < last]
    if len(words) < 2 or last - first < 2 * len(words) or last - first > 6000:
        return words
    sizes = np.array([_size(word["word"]) for word in words])
    talking = last - first - sum(b - a for a, b in inner)
    sizes = np.maximum(sizes / sizes.sum() * talking, 4)
    spots = np.arange(first, last + 1)
    silent = np.zeros(len(spots), bool)               # no border inside a pause: it starts where the pause starts
    after = spots.copy()                              # where the next word starts when a word ends here
    for a, b in inner:
        silent[a - first + 1:b - first + 1] = True
        after[a - first] = b
    passed = np.cumsum(np.isin(spots, [a for a, _ in inner]))  # how many pauses have begun by each spot
    quiet = np.clip((np.interp(spots, np.arange(len(db)), db) - np.percentile(db, 95)) / 30, -1, 0)
    most = int(min(last - first, max(90, 3.5 * sizes.max())))
    best = np.full(len(spots), np.inf)
    best[0] = 0
    start_of, back = np.arange(len(spots)), []
    for n, size in enumerate(sizes):
        final = n == len(words) - 1
        cost, came = np.full(len(spots), np.inf), np.zeros(len(spots), int)
        for long in range(3, most + 1):               # from every start: a word of this length
            ends = start_of + long
            ok = (ends < len(spots)) & np.isfinite(best)
            if final:
                ok &= ends == len(spots) - 1
            at = np.flatnonzero(ok)
            at = at[~silent[ends[at]]]
            if not len(at):
                continue
            end = ends[at]
            inside = passed[end - 1] - passed[np.maximum(start_of[at] - 1, 0)]
            total = best[at] + 2.2 * np.log((long + 3) / (size + 3)) ** 2 + 6.0 * np.maximum(inside, 0)
            better = total < cost[end]
            cost[end[better]], came[end[better]] = total[better], at[better]
        if not final:
            early, late = sorted((raw[n][1] / 0.01, raw[n + 1][0] / 0.01))  # anywhere in between agrees with the listener
            off = np.maximum(0, np.maximum(spots - late, early - after))
            stops = bool(re.search(r"[,.;:!?\u2014-]\W*$", words[n]["word"]))
            cost += np.minimum(off / 7.0, 6) + 0.6 * quiet + np.where(after > spots, -1.2 if stops else 0.0, 0.5 if stops else 0.0)
        back.append(came)
        best, start_of = cost, after - first
    if not np.isfinite(best[-1]):
        return words
    ends, at = [], len(spots) - 1
    for came in reversed(back):
        ends.append(at)
        at = came[at]
    ends = ends[::-1]
    out, start = [], first
    for word, end in zip(words, ends):
        out.append({**word, "start": round(float(start * 0.01), 3), "end": round(float(spots[end] * 0.01), 3)})
        start = after[end]
    return out


def _match(words, heard, x, rate):
    seconds = len(x) / rate
    base = guess(words, x, rate)
    heard = [h for h in heard if _plain(h["word"]) and 0 <= h["start"] < h["end"] <= seconds + 0.3]
    pairs = difflib.SequenceMatcher(None, [_plain(w) for w in words], [_plain(h["word"]) for h in heard], autojunk=False)
    known = {}
    for block in pairs.get_matching_blocks():
        for k in range(block.size):
            known[block.a + k] = heard[block.b + k]
    if len(known) < max(1, 0.5 * len(words)):
        return base, None, [(w["start"], w["end"]) for w in base]
    out = [None] * len(words)
    for n, found in known.items():
        start = found["start"] + (EARLY if found["start"] > 0.05 else 0)
        out[n] = {"word": words[n], "start": min(seconds, start), "end": min(seconds, found["end"] + EARLY)}
    n = 0
    while n < len(words):  # share the time between known neighbours among the others
        if out[n]:
            n += 1
            continue
        stop = n
        while stop < len(words) and not out[stop]:
            stop += 1
        a = out[n - 1]["end"] if n else base[0]["start"]
        b = out[stop]["start"] if stop < len(words) else base[-1]["end"]
        b = max(b, a + 0.02 * (stop - n))
        sizes = np.array([_size(word) for word in words[n:stop]])
        ends = a + (b - a) * np.concatenate([[0], np.cumsum(sizes) / sizes.sum()])
        for k in range(n, stop):
            out[k] = {"word": words[k], "start": round(float(ends[k - n]), 3), "end": round(float(ends[k - n + 1]), 3)}
        n = stop
    raw = [(w["start"], w["end"]) for w in out]  # before borders are moved to pauses
    return _settle(out, x, rate, sorted(known)), set(known), raw


def _pauses(db, least=8):
    talk = db > db.max() - 32
    if not talk.any():
        return [], 0, len(db)
    first, last = np.flatnonzero(talk)[[0, -1]]
    edges = np.flatnonzero(np.diff(np.concatenate([[1], talk[first:last + 1].view("int8"), [1]])))
    return [(first + a, first + b) for a, b in zip(edges[::2], edges[1::2]) if b - a >= least], first, last + 1


def _settle(out, x, rate, known):
    """Move borders to real pauses, or to the quietest moment close by. Words never overlap or run backwards."""
    db = _level(x, rate)
    pauses, first, last = _pauses(db)
    out[0]["start"] = max(0.0, first * 0.01)
    out[-1]["end"] = last * 0.01
    for a, b in zip(out, out[1:]):
        border = (a["end"] + b["start"]) / 2 / 0.01 if b["start"] - a["end"] > 0 else b["start"] / 0.01
        near = [p for p in pauses if p[0] - 13 <= border <= p[1] + 13]
        if near:
            pause = min(near, key=lambda p: max(0, p[0] - border, border - p[1]))
            a["end"], b["start"] = pause[0] * 0.01, pause[1] * 0.01
            continue
        lo, hi = max(0, int(border) - 5), min(len(db), int(border) + 6)
        if hi > lo:
            border = lo + int(np.argmin(db[lo:hi] + 0.8 * np.abs(np.arange(lo, hi) - border)))
        a["end"] = b["start"] = border * 0.01
    for a, b in zip(out, out[1:]):
        b["start"] = max(b["start"], a["start"] + 0.03)
        a["end"] = min(max(a["end"], a["start"] + 0.03), b["start"])
    out[-1]["end"] = max(out[-1]["end"], out[-1]["start"] + 0.03)
    return [{"word": w["word"], "start": round(float(w["start"]), 3), "end": round(float(w["end"]), 3)} for w in out]


class Listener:
    """A small helper process with an offline speech recogniser. Optional: set "listener" in settings.json."""

    def __init__(self, python, model, log_file):
        self.python, self.model, self.log_file = python, model, log_file
        self.process, self.lock, self.broken = None, threading.Lock(), not python or not Path(python).is_file()

    def hear(self, path, timeout=90):
        """[{word, start, end}] or None when it can't be used."""
        with self.lock:
            if self.broken:
                return None
            try:
                if self.process is None or self.process.poll() is not None:
                    self._start()
                self.process.stdin.write(json.dumps({"path": str(path)}) + "\n")
                self.process.stdin.flush()
                timer = threading.Timer(timeout, self.process.kill)
                timer.start()
                try:
                    line = self.process.stdout.readline()
                finally:
                    timer.cancel()
                if not line:
                    raise OSError("the listener stopped")
                answer = json.loads(line)
                if "error" in answer:
                    log.warning("listener: %s", answer["error"])
                    return None
                return answer["words"]
            except (OSError, ValueError, KeyError):
                log.exception("the listener could not be used")
                self._stop()
                self.failures = getattr(self, "failures", 0) + 1
                self.broken = self.failures >= 2
                return None

    def _start(self):
        with open(self.log_file, "ab") as errors:
            self.process = subprocess.Popen(
                [str(self.python), "-u", str(LISTENER), self.model], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=errors, text=True, encoding="utf-8",
                creationflags=subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS)

    def _stop(self):
        process, self.process = self.process, None
        if process:
            try:
                process.stdin.close()
                process.wait(3)
            except (OSError, subprocess.TimeoutExpired):
                process.kill()
            process.stdout.close()

    def pause(self):
        """Give the memory back. The next question starts it again."""
        with self.lock:
            self._stop()

    def close(self):
        process = self.process
        if process and self.lock.locked():
            process.kill()  # don't wait for an answer nobody needs
        with self.lock:
            self.broken = True
            self._stop()
