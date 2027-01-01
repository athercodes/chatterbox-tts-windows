"""Change how a finished recording is said: higher or lower, louder or softer, slower or quicker, longer pauses.

Method: pitch-synchronous overlap-add (TD-PSOLA). The voice is cut into tiny pieces, one for each vibration of the vocal
cords, and the pieces are laid down again closer together (higher), further apart (lower), or repeated (slower). Because the
pieces themselves don't change, the voice keeps its character. Where nothing is asked for, the samples stay as they were.

Only numpy is used, so it needs no other program.
"""
import numpy as np

STEP = 0.05            # seconds between two points of a drawn line
HOP = 0.005            # seconds between two pitch readings
LOWEST, HIGHEST = 60.0, 500.0
PITCH = 4.0            # semitones at the top of the graph
LOUD = 5.0             # decibels at the top of the graph
PACE = 0.42            # at the top of the graph a word lasts 2 ** 0.42 = 1.34 times as long
LONGEST_PAUSE = 3.0
LINES = ("line", "pitch", "loud", "pace")


# ---------- listening: pitch and the moments of each vibration ----------
def track(x, rate):
    """Pitch in Hz every HOP seconds, 0 where the voice does not hum (s, f, silence)."""
    down = max(1, int(rate // 11000))
    kernel = np.hanning(4 * down + 1)
    y = np.convolve(x, kernel / kernel.sum(), "same")[::down] if down > 1 else np.asarray(x, float)
    sr = rate / down
    low, high, size = int(sr / HIGHEST), int(np.ceil(sr / LOWEST)), int(sr * 0.03)
    count = max(1, int(len(x) / rate / HOP) + 1)
    padded = np.concatenate([np.zeros(size), y, np.zeros(size + high + 2)])
    centres = (np.arange(count) * HOP * sr).astype(int) + size
    scores = np.empty((count, high - low + 1), "float32")
    power = np.empty(count)
    fft = 2 ** int(np.ceil(np.log2(2 * size + high)))
    for start in range(0, count, 1000):
        at = centres[start:start + 1000]
        wide = padded[(at - size // 2)[:, None] + np.arange(size + high)]
        wide = wide - wide.mean(axis=1, keepdims=True)
        first = wide[:, :size]
        cross = np.fft.irfft(np.conj(np.fft.rfft(first, fft)) * np.fft.rfft(wide, fft))[:, low:high + 1]
        total = np.concatenate([np.zeros((len(at), 1)), np.cumsum(wide ** 2, axis=1)], axis=1)
        energy = total[:, low + size:high + size + 1] - total[:, low:high + 1]
        own = (first ** 2).sum(axis=1)
        scores[start:start + 1000] = cross / np.sqrt(own[:, None] * energy + 1e-9)
        power[start:start + 1000] = own / size
    lags = np.arange(low, high + 1)
    value = scores - 0.04 * np.log2(lags / low)          # prefer the true pitch over half of it
    jump = 2.2 * np.abs(np.log2(lags[:, None] / lags[None, :]))
    best, back = value[0].copy(), np.zeros((count, len(lags)), "int16")
    weight = np.clip(value.max(axis=1), 0.05, 1)
    for i in range(1, count):                             # the smoothest path through the scores
        moves = best[None, :] - jump * weight[i]
        back[i] = moves.argmax(axis=1)
        best = moves[np.arange(len(lags)), back[i]] + value[i]
    path = np.empty(count, int)
    path[-1] = best.argmax()
    for i in range(count - 1, 0, -1):
        path[i - 1] = back[i, path[i]]
    score = scores[np.arange(count), path]
    loud = 10 * np.log10(power + 1e-10)
    hum = (score > 0.5) & (loud > np.percentile(loud, 97) - 38)
    hum = _close(hum, 3)
    hum = ~_close(~hum, 5)
    f = np.where(hum, sr / lags[path], 0.0)
    return f


def _close(flags, width):
    """Fill gaps shorter than `width`."""
    out, edges = flags.copy(), np.flatnonzero(np.diff(np.concatenate([[1], flags.view("int8"), [1]])))
    for start, end in zip(edges[::2], edges[1::2]):
        if end - start < width:
            out[start:end] = True
    return out


def marks(x, rate, f):
    """One position for each vibration while the voice hums, and evenly spaced positions elsewhere."""
    n, found, periods, hums = len(x), [], [], []
    wide = max(3, int(rate / 900) | 1)
    smooth = np.convolve(x, np.hanning(wide + 2)[1:-1] / np.hanning(wide + 2).sum(), "same")
    side = 1 if abs(smooth.max(initial=0)) >= abs(smooth.min(initial=0)) else -1
    smooth = smooth * side
    hum = f > 0
    edges = np.flatnonzero(np.diff(np.concatenate([[0], hum.view("int8"), [0]])))
    plain = int(rate * 0.006)

    def fill(start, end):
        gap = end - start
        if gap > plain // 2:
            for place in np.linspace(start, end, max(2, round(gap / plain) + 1))[1:-1]:
                found.append(int(place)); hums.append(False)

    last = 0
    for begin, finish in zip(edges[::2], edges[1::2]):
        a, b = int(begin * HOP * rate), min(n, int(finish * HOP * rate))
        period = lambda at: rate / max(LOWEST, f[min(max(int(at / rate / HOP), begin), finish - 1)])
        if b - a < 2 * period(a):
            continue
        middle = a + int(np.argmax(smooth[a:b]))
        run = [middle]
        for way in (1, -1):
            at = middle
            while True:
                size = period(at)
                guess = at + way * size
                if guess < a or guess >= b:
                    break
                reach, half = max(2, int(size * 0.18)), int(size * 0.5)
                lo, hi = int(guess) - reach, int(guess) + reach + 1
                if lo - half < 0 or hi + half >= n or at - half < 0 or at + half >= n:
                    break
                own = smooth[at - half:at + half]
                around = np.lib.stride_tricks.sliding_window_view(smooth[lo - half:hi + half - 1], 2 * half)
                match = around @ own / np.sqrt((around ** 2).sum(axis=1) * (own @ own) + 1e-12)
                match -= 0.15 * np.abs(np.arange(len(match)) - (guess - lo)) / reach
                at = lo + int(match.argmax())
                run.append(at)
        run = sorted(set(run))
        fill(last, run[0])
        for place in run:
            found.append(place); hums.append(True)
        last = run[-1]
    fill(last, n)
    found, hums = [0, *found, n], [False, *hums, False]   # anchored, so nothing fades in or out at the ends
    order = np.argsort(found, kind="stable")
    found, hums = np.asarray(found)[order], np.asarray(hums)[order]
    keep = np.concatenate([[True], np.diff(found) > max(2, rate // 1200)])
    found, hums = found[keep], hums[keep]
    if found[-1] != n:
        found[-1] = n
    return found, hums


# ---------- the drawing ----------
def clean(shape, seconds):
    """Make sure a drawing is safe to use: right length, within the graph, smooth. Returns numpy lines and pauses."""
    count = max(2, int(round(seconds / STEP)) + 1)
    out = {}
    shape = shape if isinstance(shape, dict) else {}
    for name in LINES:
        values = shape.get(name)
        try:
            values = np.asarray(values if isinstance(values, list) else [], float).ravel()[:20000]
        except (TypeError, ValueError):
            values = np.zeros(0)
        values = np.clip(np.nan_to_num(values, nan=0, posinf=1, neginf=-1), -1, 1)
        if not len(values) or not np.any(values):
            out[name] = np.zeros(count)
            continue
        if len(values) != count:
            values = np.interp(np.linspace(0, 1, count), np.linspace(0, 1, len(values)), values)
        out[name] = values
    pauses = []
    for pause in shape.get("pauses") or [] if isinstance(shape.get("pauses"), list) else []:
        try:
            at, length = float(pause["at"]), float(pause["seconds"])
        except (TypeError, KeyError, ValueError):
            continue
        if np.isfinite(at) and np.isfinite(length) and 0 < at < seconds and length >= 0.02:
            pauses.append((at, min(length, LONGEST_PAUSE)))
    out["pauses"] = sorted(pauses)[:200]
    return out


def is_plain(shape, seconds=None):
    """True when a drawing asks for nothing. Without `seconds`, a drawing that `clean` made is judged at its own length."""
    if seconds is None:
        sizes = [len(shape[name]) for name in LINES if isinstance(shape.get(name), list)] if isinstance(shape, dict) else []
        seconds = max([(size - 1) * STEP for size in sizes] + [STEP]) if sizes else 1e4
        if isinstance(shape, dict) and clean({"pauses": shape.get("pauses")}, 1e4)["pauses"]:
            return False
        shape = {name: shape.get(name) for name in LINES} if isinstance(shape, dict) else {}
        if not sizes:
            return True
    lines = clean(shape, seconds)
    return not lines["pauses"] and not any(np.abs(lines[name]).max() > 0.004 for name in LINES)


def curves(lines):
    """What each point of the graph asks for: (semitones, decibels, how many times as long)."""
    main = lines["line"]
    semitones = np.clip(PITCH * (main + lines["pitch"]), -1.5 * PITCH, 1.5 * PITCH)
    decibels = np.clip(LOUD * (0.7 * main + lines["loud"]), -2.5 * LOUD, 1.3 * LOUD)
    # A raised word lasts longer; a lowered one is only a little quicker, because rushed words get swallowed.
    pace = np.clip(np.where(main > 0, 0.75 * main, 0.35 * main) + 1.25 * lines["pace"], -1.2, 1.5)
    return semitones, decibels, 2.0 ** (PACE * pace)


def render(x, rate, shape, heard=None):
    """Return the recording as drawn. A straight line returns exactly the same samples."""
    x = np.asarray(x, "float64")
    seconds = len(x) / rate
    if len(x) < rate * 0.05 or is_plain(shape, seconds):
        return x.astype("float32")
    lines = clean(shape, seconds)
    grid = np.arange(len(lines["line"])) * STEP
    out, _ = lay(x, rate, grid, *curves(lines), lines["pauses"], heard)
    return out


def lay(x, rate, grid, semitones, decibels, longer, pauses=(), heard=None, reach=0.06):
    """Lay the pieces down again. Curves are given at the times in `grid`. Returns the sound and its time map:
    (moments in the original, the same moments in the result), in seconds, pauses included."""
    x = np.asarray(x, "float64")
    f, places, hums = heard or listen(x, rate)
    at = np.arange(0, len(x), 32)
    fine = [_soften(np.interp(at / rate, grid, values)) for values in (semitones, decibels, longer)]
    fine[2][np.abs(fine[2] - 1) < 1e-3] = 1
    edges = np.concatenate([at, [at[-1] + 32]])
    moved = np.concatenate([[0], np.cumsum(fine[2] * 32)])     # where each moment of the original lands
    length = int(round(np.interp(len(x), edges, moved)))
    out, weight = np.zeros(length + rate // 10), np.zeros(length + rate // 10)
    gaps = np.diff(places)
    limit = int(rate / LOWEST * 1.6)
    before = np.clip(np.concatenate([gaps[:1], gaps]), 2, limit)
    after = np.clip(np.concatenate([gaps, gaps[-1:]]), 2, limit)
    landing = np.interp(places, edges, moved)
    asked, stretch = np.interp(places, at, fine[0]), np.interp(places, at, fine[2])
    still = (np.abs(asked) < 0.02) & (np.abs(stretch - 1) < 2e-3)
    ratio = 2.0 ** (asked / 12)
    here, i, last, used, flip = float(landing[0]), 0, len(places) - 1, -1, False
    while here <= length:
        while i < last and abs(landing[i + 1] - here) <= abs(landing[i] - here):
            i += 1
        middle, left, right = places[i], before[i], after[i]
        spot = int(round(landing[i])) if still[i] else int(round(here))
        lo, hi = max(0, middle - left), min(len(x), middle + right)
        window = np.concatenate([0.5 - 0.5 * np.cos(np.pi * np.arange(left) / left),
                                 0.5 + 0.5 * np.cos(np.pi * np.arange(right) / right)])[lo - middle + left:hi - middle + left]
        piece = x[lo:hi]
        flip = i == used and not hums[i] and not flip
        if flip:  # a hiss repeated the same way round starts to buzz
            piece, window = piece[::-1], window[::-1]
        used = i
        start = spot + (lo - middle if not flip else middle - hi)
        skip, end = max(0, -start), min(len(out), start + hi - lo)
        if end > start + skip:
            out[start + skip:end] += (piece * window)[skip:end - start]
            weight[start + skip:end] += window[skip:end - start]
        if i == last and here >= landing[last]:
            break
        if still[i] and i < last:
            i += 1
            here = landing[i]
            continue
        here = max(spot, here) + max(2.0, after[i] / ratio[i] if hums[i] else after[i])
    out = out[:length] / np.maximum(weight[:length], 1.0)
    louder = np.interp(np.interp(np.arange(length), moved, edges), at, fine[1])
    out = _limit(out * 10.0 ** (louder / 20))
    times, lands = edges / rate, moved / rate
    for place, gap in reversed(list(pauses)):
        out, cut = _open(out, rate, int(np.interp(place * rate, edges, moved)), gap, reach)
        spot = np.interp(cut / rate, lands, times)
        k = np.searchsorted(times, spot)
        times = np.concatenate([times[:k], [spot, spot + 1e-6], times[k:]])
        lands = np.concatenate([lands[:k], [cut / rate, cut / rate + gap], lands[k:] + gap])
    return out.astype("float32"), (times, lands)


def _soften(values, width=41):
    window = np.hanning(width + 2)[1:-1]
    padded = np.pad(values, width // 2, mode="edge")
    return np.convolve(padded, window / window.sum(), "valid")


def _limit(x, ceiling=0.97):
    """Round off peaks that would distort. Quiet recordings pass unchanged."""
    size, knee = np.abs(x), 0.85
    over = size > knee
    if size.max(initial=0) <= ceiling or not over.any():
        return x
    x = x.copy()
    x[over] = np.sign(x[over]) * (knee + (ceiling - knee) * np.tanh((size[over] - knee) / (ceiling - knee)))
    return x


def _open(x, rate, place, seconds, reach=0.06):
    """Add silence at the quietest moment near `place`."""
    reach, block = int(rate * reach), int(rate * 0.01)
    lo, hi = max(block, place - reach), min(len(x) - block, place + reach)
    if hi > lo:
        power = np.convolve(x[lo - block:hi + block] ** 2, np.ones(2 * block), "valid")[:hi - lo]
        far = np.abs(np.arange(lo, lo + len(power)) - place) / reach
        place = lo + int(np.argmin(np.sqrt(power) * (1 + 0.5 * far)))
    fade = min(int(rate * 0.012), place, len(x) - place)
    first, second = x[:place].copy(), x[place:].copy()
    if fade > 1:
        ramp = 0.5 + 0.5 * np.cos(np.pi * np.arange(fade) / fade)
        first[-fade:] *= ramp
        second[:fade] *= ramp[::-1]
    return np.concatenate([first, np.zeros(int(seconds * rate)), second]), place


def follow(y, x, rate):
    """Make a converted voice follow the performance more closely: its melody and its loudness, not its pitch level."""
    size = min(len(x), len(y))
    fx, fy = track(x[:size], rate), track(y[:size], rate)
    grid = np.arange(len(fx)) * HOP
    both = (fx > 0) & (fy > 0)
    if both.sum() < 40:
        semitones = np.zeros(len(fx))
    else:
        note = lambda f: 12 * np.log2(np.maximum(f, 1) / np.median(f[both]))
        off = note(fx) - note(fy)
        both &= np.abs(off) < 7   # further apart is a misreading, not a melody
        spots = np.flatnonzero(both)
        semitones = np.interp(np.arange(len(fx)), spots, _middle(off[spots])) if len(spots) > 20 else np.zeros(len(fx))
        semitones = np.clip(np.convolve(np.pad(semitones, 4, mode="edge"), np.hanning(11)[1:-1] / 5, "valid"), -5, 5)
    def level(z):
        power = np.convolve(z ** 2, np.ones(int(rate * 0.05)) / int(rate * 0.05), "same")
        return 10 * np.log10(np.interp(grid * rate, np.arange(len(z)), power) + 1e-9)
    lx, ly = level(np.asarray(x[:size], float)), level(np.asarray(y[:size], float))
    talk = (lx > lx.max() - 30) & (ly > ly.max() - 40)
    middle = np.median((lx - ly)[talk]) if talk.any() else 0
    decibels = np.where(talk, np.clip(lx - ly - middle, -9, 7), np.minimum(0, np.clip(lx - ly - middle, -25, 0)))
    out, _ = lay(y, rate, grid, semitones, decibels, np.ones(len(grid)))
    return out


def _middle(values, width=9):
    padded = np.pad(values, width // 2, mode="edge")
    return np.median(np.lib.stride_tricks.sliding_window_view(padded, width), axis=1)


def listen(x, rate):
    f = track(x, rate)
    places, hums = marks(np.asarray(x, float), rate, f)
    return f, places, hums


# ---------- what to show ----------
def melody(x, rate):
    """Pitch and loudness for the graph: every STEP seconds, pitch in semitones around this voice's middle (or None)."""
    f = track(x, rate)
    count = max(2, int(round(len(x) / rate / STEP)) + 1)
    hum = f > 0
    middle = float(np.median(f[hum])) if hum.any() else 0.0
    per, notes, loud = int(round(STEP / HOP)), [], []
    level = np.asarray(x, float)
    for i in range(count):
        near = f[max(0, i * per - per // 2):i * per + per // 2 + 1]
        near = near[near > 0]
        notes.append(round(float(12 * np.log2(np.median(near) / middle)), 2) if len(near) >= 3 else None)
        a = int((i - 0.5) * STEP * rate)
        part = level[max(0, a):max(1, a + int(STEP * rate))]
        loud.append(round(float(np.sqrt((part ** 2).mean())), 5) if len(part) else 0.0)
    return {"step": STEP, "seconds": round(len(x) / rate, 3), "middle_hz": round(middle, 1), "notes": notes, "loud": loud}
