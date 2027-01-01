"use strict";
/* Shape how it's said: draw a line over a finished sentence. app.js, loaded after this file, gives h(), api() and the rest. */

/* ---------- drawing maths: pure functions ---------- */
const KINDS = ["line", "pitch", "loud", "pace"];
const NEAR_PLAIN = 0.06, BLEND = 0.15, SMOOTH = 0.12, LONGEST_PAUSE = 3, MIN_PX_PER_SECOND = 70;
const clampLine = (v) => Math.max(-1, Math.min(1, v));
const soft = (u) => 0.5 - 0.5 * Math.cos(Math.PI * Math.max(0, Math.min(1, u))); // 0 to 1 with no corners

/* A line of `count` points from whatever was saved. Missing means straight. */
function fitLine(values, count) {
  if (!values || !values.length) return new Array(count).fill(0);
  return Array.from({ length: count }, (_, i) => {
    const at = count > 1 ? i * (values.length - 1) / (count - 1) : 0, a = Math.floor(at), b = Math.min(values.length - 1, a + 1);
    return clampLine(values[a] + (values[b] - values[a]) * (at - a));
  });
}
const fitShape = (saved, count) => ({ ...Object.fromEntries(KINDS.map((kind) => [kind, fitLine((saved || {})[kind], count)])),
  pauses: ((saved || {}).pauses || []).map((p) => ({ at: p.at, seconds: p.seconds })) });
const copyShape = (shape) => ({ ...Object.fromEntries(KINDS.map((kind) => [kind, shape[kind].slice()])),
  pauses: shape.pauses.map((p) => ({ ...p })) });
const plainShape = (shape) => !shape.pauses.length && KINDS.every((kind) => shape[kind].every((v) => Math.abs(v) <= 0.004));
const sameShape = (a, b) => JSON.stringify(a) === JSON.stringify(b);

/* Put a stroke (points {t, v} in the order they were drawn) into a line. Only the part it covers changes,
   plus a short blend at each end so that there is no step. */
function mergeStroke(line, points, step) {
  const out = line.slice(), count = line.length;
  if (points.length < 2) return out;
  const drawn = new Array(count).fill(null);
  for (let n = 1; n < points.length; n++) {
    let a = points[n - 1], b = points[n];
    if (a.t > b.t) [a, b] = [b, a];
    for (let i = Math.max(0, Math.ceil(a.t / step - 1e-9)); i <= Math.min(count - 1, Math.floor(b.t / step + 1e-9)); i++)
      drawn[i] = b.t === a.t ? b.v : a.v + (b.v - a.v) * (i * step - a.t) / (b.t - a.t); // drawn later wins
  }
  const first = drawn.findIndex((v) => v !== null);
  if (first < 0) return out;
  let last = first;
  for (let i = first; i < count; i++) if (drawn[i] !== null) last = i;
  const reach = Math.max(1, Math.round(SMOOTH / step));
  for (let i = first; i <= last; i++) {
    let sum = 0, weight = 0;
    for (let k = -reach; k <= reach; k++) {
      const j = Math.max(first, Math.min(last, i + k)), w = reach + 1 - Math.abs(k);
      sum += w * drawn[j]; weight += w;
    }
    const value = clampLine(sum / weight);
    out[i] = Math.abs(value) < NEAR_PLAIN ? 0 : value;
  }
  const blend = Math.round(BLEND / step);
  for (let k = 1; k <= blend; k++) {
    const part = soft(1 - k / (blend + 1));
    if (first - k >= 0) out[first - k] = clampLine(line[first - k] + part * (out[first] - line[first - k]));
    if (last + k < count) out[last + k] = clampLine(line[last + k] + part * (out[last] - line[last + k]));
  }
  return out;
}

/* Raise or lower one stretch of time with a smooth bump. */
function bumpLine(line, step, from, to, amount) {
  const a = from - 0.1, b = to + 0.1;
  return line.map((v, i) => {
    const t = i * step;
    if (t < a || t > b) return v;
    const next = clampLine(v + amount * Math.sin(Math.PI * (t - a) / (b - a)));
    return Math.abs(next) < 0.005 ? 0 : next;
  });
}

const scaleLine = (line, factor) => line.map((v) => clampLine(v * factor));

/* A smooth line through points {t, v}. */
function through(points, count, step) {
  return Array.from({ length: count }, (_, i) => {
    const t = i * step, n = points.findIndex((p) => p.t >= t);
    if (n === 0) return clampLine(points[0].v);
    if (n < 0) return clampLine(points[points.length - 1].v);
    const a = points[n - 1], b = points[n];
    return clampLine(a.v + (b.v - a.v) * soft((t - a.t) / (b.t - a.t)));
  });
}

/* Where to put the tops of waves: on the longer words, about `apart` seconds from each other. */
function wavePeaks(words, seconds, apart) {
  const chosen = [];
  const longest = words.slice().sort((a, b) => (b.end - b.start) - (a.end - a.start));
  for (const word of longest) {
    const t = (word.start + word.end) / 2;
    if (chosen.every((other) => Math.abs(other - t) >= apart)) chosen.push(t);
  }
  if (!chosen.length) {
    const waves = Math.max(1, Math.round(seconds / (apart * 1.35)));
    for (let n = 0; n < waves; n++) chosen.push((n + 0.5) * seconds / waves);
  }
  return chosen.sort((a, b) => a - b);
}

function waveLine(words, count, step, apart, height) {
  const seconds = (count - 1) * step, peaks = wavePeaks(words, seconds, apart), points = [{ t: 0, v: 0 }];
  peaks.forEach((t, n) => {
    if (n) points.push({ t: (peaks[n - 1] + t) / 2, v: -height * 0.5 });
    points.push({ t, v: height });
  });
  points.push({ t: Math.max(seconds, peaks[peaks.length - 1] + 0.01), v: 0 });
  return through(points, count, step);
}

const SHAPES = [["rising", "Rising"], ["falling", "Falling"], ["two", "Two phrases"], ["lively", "Lively"],
  ["sweeping", "Sweeping"], ["ending", "Strong ending"], ["question", "Question"]];

function shapeLine(name, count, step, words = []) {
  const s = (count - 1) * step, line = (points) => through(points.map(([t, v]) => ({ t: t * s, v })), count, step);
  if (name === "rising") return line([[0, -0.5], [1, 0.7]]);
  if (name === "falling") return line([[0, 0.7], [1, -0.5]]);
  if (name === "two") return line([[0, 0], [0.22, 0.7], [0.44, 0], [0.56, 0], [0.78, 0.7], [1, 0]]);
  if (name === "lively") return waveLine(words, count, step, 0.6, 0.65);
  if (name === "sweeping") return waveLine(words, count, step, 2.2, 0.8);
  const last = words.length ? words[words.length - 1].start / s : 0.75;
  if (name === "ending") return line([[0, 0], [Math.min(0.62, last), 0], [0.88, 0.85], [1, 0.6]]);
  if (name === "question") return line([[0, 0], [Math.max(0.3, Math.min(0.85, last)), 0], [1, 0.9]]);
  return new Array(count).fill(0);
}

/* A drawing made for a sound of another length: lines of `count` points, pauses moved along by `factor`. */
function refitShape(shape, count, factor) {
  const fitted = fitShape(shape, count);
  fitted.pauses.forEach((pause) => { pause.at = Math.round(pause.at * factor * 1000) / 1000; });
  return fitted;
}

/* moved[i] is when the moment i * step of the plain sound is heard in the shaped one. */
function shapedTimeOf(moved, step, plain) {
  const at = Math.max(0, Math.min(moved.length - 1, plain / step)), a = Math.floor(at), b = Math.min(moved.length - 1, a + 1);
  return moved[a] + (moved[b] - moved[a]) * (at - a);
}
function plainTimeOf(moved, step, shaped) {
  if (shaped <= moved[0]) return 0;
  for (let i = 1; i < moved.length; i++)
    if (shaped <= moved[i]) return (i - 1 + (moved[i] > moved[i - 1] ? (shaped - moved[i - 1]) / (moved[i] - moved[i - 1]) : 0)) * step;
  return (moved.length - 1) * step;
}

/* The places between words where a pause can go. */
const wordGaps = (words) => words.slice(1).map((word, n) => Math.round((words[n].end + word.start) / 2 * 1000) / 1000);
const nearestGap = (gaps, at) => gaps.reduce((best, gap, n) => Math.abs(gap - at) < Math.abs(gaps[best] - at) ? n : best, 0);
/* How long the pause at each gap is. A saved pause belongs to the gap nearest to it. */
function pauseLengths(pauses, gaps) {
  const out = gaps.map(() => 0);
  if (gaps.length) for (const p of pauses) out[nearestGap(gaps, p.at)] += p.seconds;
  return out.map((v) => Math.round(v * 10) / 10);
}
/* Make the pause at gap `n` longer or shorter. 0 removes it. */
function changePause(pauses, gaps, n, delta) {
  const length = Math.max(0, Math.min(LONGEST_PAUSE, Math.round((pauseLengths(pauses, gaps)[n] + delta) * 10) / 10));
  const others = pauses.filter((p) => nearestGap(gaps, p.at) !== n);
  if (length) others.push({ at: gaps[n], seconds: length });
  return others.sort((a, b) => a.at - b.at);
}

/* Put labels of the given widths as near their centres as possible, on two rows. `fits` is false when some overlap. */
function twoRows(items, total) {
  const right = [-Infinity, -Infinity];
  let fits = true;
  const places = items.map(({ centre, width }) => {
    const left = Math.max(0, Math.min(total - width, centre - width / 2));
    let row = right[0] + 3 <= left ? 0 : right[1] + 3 <= left ? 1 : -1;
    if (row < 0) { fits = false; row = right[0] <= right[1] ? 0 : 1; }
    right[row] = left + width;
    return { left, row };
  });
  return { places, fits };
}
/* ---------- end of drawing maths ---------- */

const EDGES = { line: ["Higher and stronger", "Lower and softer"], pitch: ["Higher", "Lower"], loud: ["Louder", "Softer"],
  pace: ["Slower", "Quicker"] };
const KIND_NAMES = { line: "Everything together", pitch: "Higher or lower", loud: "Louder or softer", pace: "Slower or quicker" };
const HEIGHT = 240, REACH = HEIGHT / 2 - 14;

function svg(tag, attributes = {}, ...children) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
  node.append(...children);
  return node;
}
const round1 = (v) => Math.round(v * 10) / 10;
/* A path through values placed at x(i), y(value). Null values leave a gap. */
function linePath(values, x, y) {
  let d = "", pen = "M";
  values.forEach((v, i) => {
    if (v === null) { pen = "M"; return; }
    d += `${pen}${round1(x(i))} ${round1(y(v))}`;
    pen = "L";
  });
  return d;
}
/* The faint picture of a voice: how high (notes) and how loud. */
function voicePicture(sound, width, seconds, look) {
  const x = (i) => i * sound.step / seconds * width, loudest = Math.max(...sound.loud, 0.001);
  // A lively voice needs more room than a calm one; a few misread moments must not decide it.
  const far = sound.notes.filter((v) => v !== null).map(Math.abs).sort((a, b) => a - b);
  const tall = Math.max(8, Math.min(16, 1.15 * (far[Math.floor(far.length * 0.95)] || 0)));
  const half = sound.loud.map((v) => v / loudest * HEIGHT * 0.22);
  const top = half.map((v, i) => `${round1(x(i))} ${round1(HEIGHT / 2 - v)}`);
  const bottom = half.map((v, i) => `${round1(x(i))} ${round1(HEIGHT / 2 + v)}`).reverse();
  return [svg("path", { class: `band ${look}`, d: `M${top.concat(bottom).join("L")}Z` }),
    svg("path", { class: `notes ${look}`, d: linePath(sound.notes, x, (v) => HEIGHT / 2 - Math.max(-tall, Math.min(tall, v)) / tall * REACH) })];
}

/* ----- saving: one at a time, and only the newest drawing of each sentence ----- */
const waiting = new Map();
let saving = null;
function queueSave(key, send) {
  waiting.set(key, send);
  if (!saving) saving = (async () => {
    while (waiting.size) {
      const [next, run] = waiting.entries().next().value;
      waiting.delete(next);
      await run();
    }
    saving = null;
  })();
}
const savesDone = () => saving || Promise.resolve();
const changedSinceSave = new Set(); // items whose drawing changed since "Save shaped version", while the app is open

/* ----- the panel ----- */
let shaper = null;

function closeGraph() {
  if (!shaper) return;
  shaper.alive = false;
  clearInterval(shaper.ticker);
  shaper.watch.disconnect();
  shaper.root.querySelectorAll("audio").forEach((one) => one.pause());
  for (const piece of shaper.pieces.values()) if (piece.recording) URL.revokeObjectURL(piece.recording);
  shaper.root.remove();
  shaper = null;
}

/* options, for the graph of my delivery before anything is generated:
   base: where its sentences are; before: true; sound: false when there is no recording to play. */
function openGraph(job, box, options = {}) {
  const base = options.base || `/api/jobs/${job.id}/pieces`;
  if (shaper && shaper.job.id === job.id && shaper.base === base) { shaper.root.scrollIntoView({ block: "nearest" }); return; }
  closeGraph();
  if (!job.pieces.length) return;
  const S = shaper = { job, base, before: Boolean(options.before), sound: options.sound !== false, alive: true, pieces: new Map(),
    list: job.pieces, n: null, kind: "line", mode: "shaped", turn: 0, act: job.kind === "act", width: 0, words: [], stroke: null };
  const button = (label, onclick, look = "quiet") => h("button", { type: "button", className: look, onclick }, label);
  const audio = S.audio = h("audio", { preload: "auto" });
  S.play = button("Play", () => audio.paused ? playFrom(0) : stopPlaying());
  S.play.classList.add("play");
  S.play.hidden = !S.sound;
  S.plain = button("Plain", () => setMode("plain"), "");
  S.shaped = button("Shaped", () => setMode("shaped"), "");
  S.undo = button("Undo", undo);
  S.redo = button("Redo", redo);
  S.straight = button("Straighten", () => change((shape) => fitShape(null, shape.line.length)));
  const after = h("input", { type: "checkbox", checked: prefs.playAfter !== false,
    onchange: () => { prefs.playAfter = after.checked; savePrefs(); } });

  S.edges = ["top", "middle", "bottom"].map((place) => h("span", { className: `edge ${place}` }));
  S.svg = svg("svg", { class: "graph", height: HEIGHT, role: "img", "aria-label": "The line over your sentence" });
  S.wordBox = h("div", { className: "words" });
  S.inner = h("div", { className: "graph-inner" }, S.svg, S.wordBox);
  S.scroll = h("div", { className: "graph-scroll" }, S.inner);
  S.problem = h("div", { className: "note bad", hidden: true, role: "alert" });
  S.finding = h("p", { className: "hint", hidden: true }, "Finding the exact word positions…");
  S.say = h("p", { className: "unseen", "aria-live": "polite" });
  S.loading = h("p", { className: "hint" }, "Opening…");

  S.shapeButtons = SHAPES.map(([name, label]) => {
    const preview = shapeLine(name, 61, 0.05);
    return h("button", { type: "button", className: "quiet shape", onclick: () => useShape(name) },
      svg("svg", { viewBox: "0 0 60 24", width: 44, height: 18, "aria-hidden": "true" },
        svg("path", { d: linePath(preview, (i) => i, (v) => 12 - v * 10) })), label);
  });
  S.strong = h("input", { type: "range", min: 0, max: 150, step: 5, id: "strong", oninput: strengthMoving, onchange: strengthDone });
  S.strong.value = 100;
  S.strongText = h("output", {}, "100%");

  S.kinds = Object.entries(KIND_NAMES).map(([kind, label]) => h("button", { type: "button", role: "radio",
    onclick: () => setKind(kind) }, label));
  const finer = h("details", { open: Boolean(prefs.finer) },
    h("summary", {}, "Finer control"),
    h("p", { className: "hint" }, "What the line changes"),
    h("div", { className: "switch wrap", role: "radiogroup", "aria-label": "What the line changes" }, ...S.kinds),
    S.pauseHint = h("p", { className: "hint" }, "Pauses: press + between two words to add a pause there. Use − and + to change its length."));
  finer.addEventListener("toggle", () => {
    prefs.finer = finer.open; savePrefs();
    if (!finer.open) setKind("line"); else drawWords();
  });
  S.finer = finer;

  S.saveButton = button("Save shaped version", doing(saveShaped), "main");
  S.savedBox = h("div", { className: "saved" });
  S.changed = h("p", { className: "hint", hidden: true }, "You have changed the drawing since this was saved.");

  S.items = S.list.length > 1 ? S.list.map((piece) => h("button", { type: "button", onclick: doing(() => openPiece(piece.n)) })) : [];
  S.root = h("div", { className: "panel shaper", tabIndex: -1 },
    h("div", { className: "panel-head" }, h("h2", {}, S.before ? "Your delivery" : "Shape how it's said")),
    S.items.length ? h("ul", { className: "pieces" }, ...S.items.map((item) => h("li", {}, item))) : null,
    h("div", { className: "tools" }, S.play, S.before ? null : h("div", { className: "switch", role: "group", "aria-label": "Which to hear" },
      S.plain, S.shaped), S.undo, S.redo, S.straight,
      S.before ? null : h("label", { className: "check" }, after, "Play after each change")),
    h("p", { className: "hint" }, S.before
      ? "Draw on the graph to add to how you said it. Up is higher and stronger, down is lower and softer. Leave a part flat to keep it as you said it."
      : "Draw on the graph. Up is higher and stronger, down is lower and softer. Leave a part flat to keep it plain."),
    S.act ? (S.legend = h("p", { className: "legend" }, h("span", { className: "you" }, "You"),
      S.before ? null : h("span", { className: "new" }, "The new voice"))) : null,
    S.loading, S.problem,
    h("div", { className: "graph-wrap" }, ...S.edges, S.scroll),
    S.finding,
    S.wordHint = h("p", { className: "hint", hidden: true },
      S.sound ? "Click a word to hear from there. With a word selected, the Up and Down arrow keys raise or lower it."
        : "With a word selected, the Up and Down arrow keys raise or lower it."),
    S.say,
    h("p", { className: "hint label" }, "Start from a shape"),
    h("div", { className: "shapes" }, ...S.shapeButtons),
    h("div", { className: "dial" }, h("label", { htmlFor: "strong" }, "How strong"), S.strong, S.strongText,
      h("p", { className: "hint" }, "Very tall shapes can start to sound artificial.")),
    finer,
    S.before ? null : h("div", { className: "buttons" }, S.saveButton), S.before ? null : S.savedBox, S.before ? null : S.changed, audio);

  S.svg.addEventListener("pointerdown", strokeStart);
  S.svg.addEventListener("pointermove", strokeMove);
  S.svg.addEventListener("pointerup", strokeEnd);
  S.svg.addEventListener("pointercancel", () => { S.stroke = null; drawGraph(); });
  S.root.addEventListener("keydown", (event) => {
    if (!event.ctrlKey || event.altKey || event.target.matches("textarea, input[type=text]")) return;
    const key = event.key.toLowerCase();
    if (key !== "z" && key !== "y") return;
    event.preventDefault();
    if (key === "y" || event.shiftKey) redo(); else undo();
  });
  audio.addEventListener("play", () => { S.play.textContent = "Stop"; clearInterval(S.ticker); S.ticker = setInterval(movePlayhead, 40); });
  for (const name of ["pause", "ended", "emptied"]) audio.addEventListener(name, () => {
    if (!audio.paused && !audio.ended) return; // a late event from the sound that was playing before
    S.play.textContent = "Play"; clearInterval(S.ticker); movePlayhead();
  });

  if (!S.before && (job.shaped_files || []).length && job.shaped_current === false) changedSinceSave.add(job.id); // also after reopening the app
  box.replaceChildren(S.root);
  S.watch = new ResizeObserver(() => { if (S.scroll.clientWidth !== S.boxWidth) drawGraph(); });
  S.watch.observe(S.scroll);
  drawList();
  if (!S.before) showSaved();
  openPiece(S.list[0].n).catch((error) => problem(error.message));
}

const current = () => shaper && shaper.pieces.get(shaper.n);
function problem(text) {
  if (!shaper) return;
  shaper.problem.textContent = text;
  shaper.problem.hidden = !text;
  shaper.loading.hidden = true;
}

async function openPiece(n) {
  const S = shaper, turn = ++S.turn;
  stopPlaying();
  S.n = n; S.stroke = null;
  let piece = S.pieces.get(n);
  if (!piece) {
    S.loading.hidden = false;
    drawAll();
    await savesDone();
    const data = await api(`${S.base}/${n}`);
    if (!S.alive || turn !== S.turn) return;
    piece = { n, data, words: data.words, shape: fitShape(data.shape, data.notes.length), shaped: data.shaped,
      undo: [], redo: [], base: null, strength: 100, problem: "", asked: false };
    S.pieces.set(n, piece);
  }
  S.loading.hidden = true;
  problem(piece.problem);
  // A new voice has nothing of mine behind it.
  if (S.legend && !S.before) S.legend.hidden = !piece.data.before;
  drawAll();
  S.scroll.scrollLeft = 0;
  if (!piece.data.words_sure && piece.data.can_listen && !piece.asked) findWords(S, piece);
  else S.finding.hidden = !piece.finding;
}

async function findWords(S, piece) {
  piece.asked = piece.finding = true;
  S.finding.hidden = false;
  try {
    const answer = await post(`${S.base}/${piece.n}/words`);
    piece.words = answer.words;
  } catch { /* the guessed positions stay */ }
  piece.finding = false;
  if (!S.alive) return;
  drawList();
  if (S.n === piece.n) { S.finding.hidden = true; drawWords(); }
}

/* ----- drawing on screen ----- */
function drawAll() { drawList(); drawGraph(); drawTools(); drawSave(); }

function pieceName(piece) {
  const S = shaper;
  if (!S.act || piece.text) return piece.text;
  const open = S.pieces.get(piece.n);
  if (open && open.words.length) return open.words.map((word) => word.word).join(" ");
  let from = piece.from, to = piece.to;
  if (from === undefined) { // the times are known once this part and those before it have been opened
    const before = S.list.filter((one) => one.n <= piece.n).map((one) => S.pieces.get(one.n));
    if (before.every(Boolean)) {
      to = before.reduce((sum, one) => sum + one.data.seconds, 0);
      from = to - before[before.length - 1].data.seconds;
    }
  }
  return from === undefined ? `Part ${piece.n}` : `Part ${piece.n}, ${clock(from)} to ${clock(to)}`;
}
function drawList() {
  const S = shaper;
  S.items.forEach((item, i) => {
    const piece = S.list[i];
    item.className = piece.n === S.n ? "on" : "";
    item.setAttribute("aria-current", String(piece.n === S.n));
    item.replaceChildren(h("span", {}, pieceName(piece)), ...(piece.shaped ? [h("small", { className: "mark" }, "shaped")] : []));
  });
}

function drawTools() {
  const S = shaper, piece = current();
  S.play.disabled = S.strong.disabled = !piece;
  S.shapeButtons.forEach((one) => { one.disabled = !piece; });
  S.undo.disabled = !piece || !piece.undo.length;
  S.redo.disabled = !piece || !piece.redo.length;
  S.straight.disabled = !piece || plainShape(piece.shape);
  for (const [mode, button] of [["plain", S.plain], ["shaped", S.shaped]]) {
    button.className = S.mode === mode ? "on" : "";
    button.setAttribute("aria-pressed", String(S.mode === mode));
  }
  S.kinds.forEach((button, i) => {
    const on = Object.keys(KIND_NAMES)[i] === S.kind;
    button.className = on ? "on" : "";
    button.setAttribute("aria-checked", String(on));
  });
  const [top, bottom] = EDGES[S.kind];
  [top, S.before ? "Your way" : "Plain", bottom].forEach((text, i) => { S.edges[i].textContent = text; });
  S.strong.value = piece ? piece.strength : 100;
  S.strongText.textContent = `${S.strong.value}%`;
  // A button that has just switched itself off loses the focus, and Ctrl+Z would then miss the panel.
  if (S.root.contains(document.activeElement) && document.activeElement.disabled) S.root.focus({ preventScroll: true });
}

const secondsOf = (piece) => Math.max(piece.data.seconds, piece.data.step);
const xOf = (piece, t) => t / secondsOf(piece) * shaper.width;
const yOf = (v) => HEIGHT / 2 - v * REACH;

function drawGraph() {
  const S = shaper, piece = current();
  S.boxWidth = S.scroll.clientWidth;
  if (!piece) { S.svg.replaceChildren(); S.wordBox.replaceChildren(); S.wordButtons = null; return; }
  S.width = Math.max(S.boxWidth, Math.ceil(secondsOf(piece) * MIN_PX_PER_SECOND));
  drawWords(); // may widen the graph so that no two words overlap
}

function drawPicture() {
  const S = shaper, piece = current(), seconds = secondsOf(piece), width = S.width;
  const x = (i) => i * piece.data.step / seconds * width;
  S.inner.style.width = `${width}px`;
  S.svg.setAttribute("width", width);
  S.line = svg("path", { class: "drawn" });
  S.others = svg("g");
  S.head = svg("line", { class: "head", y1: 0, y2: HEIGHT, x1: -10, x2: -10 });
  S.svg.replaceChildren(
    ...(piece.data.before ? voicePicture(piece.data.before, width, seconds, "you") : []),
    ...voicePicture(piece.data, width, seconds, S.before ? "you" : "new"),
    svg("line", { class: "middle", x1: 0, x2: width, y1: HEIGHT / 2, y2: HEIGHT / 2 }),
    S.others, S.line, S.head);
  drawLines(piece.shape);
  S.x = x;
}

function drawLines(shape) {
  const S = shaper, piece = current(), x = (i) => i * piece.data.step / secondsOf(piece) * S.width;
  S.line.setAttribute("d", linePath(shape[S.kind], x, yOf));
  S.others.replaceChildren(...KINDS.filter((kind) => kind !== S.kind && shape[kind].some((v) => v))
    .map((kind) => svg("path", { class: "other", d: linePath(shape[kind], x, yOf) })));
}

/* Word buttons are kept and only moved, so that the keyboard focus stays where it is. */
function drawWords() {
  const S = shaper, piece = current();
  if (!piece) return;
  const words = piece.words;
  S.wordHint.hidden = S.wordBox.hidden = !words.length;
  S.pauseHint.hidden = words.length < 2;
  if (!S.wordButtons || S.wordPiece !== piece.n || S.wordButtons.length !== words.length) {
    S.wordPiece = piece.n;
    S.wordButtons = words.map((_, i) => {
      const word = h("button", { type: "button", className: "word" });
      word.addEventListener("click", () => playFrom(current().words[i].start));
      word.addEventListener("keydown", (event) => {
        if (event.key !== "ArrowUp" && event.key !== "ArrowDown") return;
        event.preventDefault();
        nudge(i, event.key === "ArrowUp" ? 0.1 : -0.1);
      });
      return word;
    });
    S.pauseBox = h("div", { className: "pauses" });
    S.wordBox.replaceChildren(...S.wordButtons, S.pauseBox);
  }
  S.wordButtons.forEach((button, i) => { button.textContent = words[i].word; });
  const widths = S.wordButtons.map((button) => button.offsetWidth);
  let layout;
  for (let tries = 0; tries < 12; tries++) {
    layout = twoRows(words.map((word, i) => ({ centre: xOf(piece, (word.start + word.end) / 2), width: widths[i] })), S.width);
    if (layout.fits) break;
    S.width = Math.ceil(S.width * 1.15);
  }
  S.wordButtons.forEach((button, i) => {
    button.style.left = `${layout.places[i].left}px`;
    button.style.top = `${layout.places[i].row * 28}px`;
  });
  drawPicture();
  drawPauses();
}

function drawPauses() {
  const S = shaper, piece = current();
  if (!piece || !S.pauseBox) return;
  const focused = S.pauseBox.contains(document.activeElement) && document.activeElement.dataset.id;
  const gaps = wordGaps(piece.words), lengths = pauseLengths(piece.shape.pauses, gaps);
  const small = (label, name, id, onclick) => h("button", { type: "button", "aria-label": name, title: name, onclick, "data-id": id }, label);
  const chips = gaps.map((at, n) => {
    const where = `after “${piece.words[n].word}”`;
    const change_ = (delta) => change((shape) => ({ ...shape, pauses: changePause(shape.pauses, gaps, n, delta) }));
    if (lengths[n]) return { at, node: h("span", { className: "pause" },
      small("−", `Shorter pause ${where}`, `less${n}`, () => change_(-0.1)), h("span", {}, `${lengths[n].toFixed(1)} s`),
      small("+", `Longer pause ${where}`, `more${n}`, () => change_(0.1))) };
    if (!S.finer.open) return null;
    return { at, node: h("span", { className: "pause add" }, small("+", `Add a pause ${where}`, `more${n}`, () => change_(0.3))) };
  }).filter(Boolean);
  S.pauseBox.replaceChildren(...chips.map((chip) => chip.node));
  const layout = twoRows(chips.map((chip) => ({ centre: xOf(piece, chip.at), width: chip.node.offsetWidth })), S.width);
  chips.forEach((chip, i) => {
    chip.node.style.left = `${layout.places[i].left}px`;
    chip.node.style.top = `${layout.places[i].row * 28}px`;
  });
  if (focused) {
    const again = S.pauseBox.querySelector(`[data-id="${focused}"]`) || S.pauseBox.querySelector(`[data-id="${focused.replace("less", "more")}"]`);
    if (again) again.focus();
  }
}

/* ----- changing the drawing ----- */
/* Every change goes through here: one undo step, then save. */
function commit(piece, before, keepBase) {
  if (sameShape(before, piece.shape)) return;
  piece.undo.push(before);
  if (piece.undo.length > 100) piece.undo.shift();
  piece.redo = [];
  if (!keepBase) { piece.base = null; piece.strength = 100; }
  changed(piece);
}
function changed(piece) {
  const S = shaper;
  S.mode = "shaped";
  if (!S.before) changedSinceSave.add(S.job.id);
  stopPlaying();
  drawLines(piece.shape);
  drawPauses();
  drawTools();
  drawSave();
  save(S, piece);
}
function change(make) {
  const piece = current();
  if (!piece) return;
  const before = copyShape(piece.shape);
  piece.shape = make(piece.shape);
  commit(piece, before);
}
function stepHistory(piece, from, to) {
  if (!piece || !from.length) return;
  to.push(copyShape(piece.shape));
  piece.shape = from.pop();
  piece.base = null; piece.strength = 100;
  changed(piece);
}
const undo = () => { const piece = current(); if (piece) stepHistory(piece, piece.undo, piece.redo); };
const redo = () => { const piece = current(); if (piece) stepHistory(piece, piece.redo, piece.undo); };

function useShape(name) {
  const piece = current(), kind = shaper.kind;
  change((shape) => ({ ...shape, [kind]: shapeLine(name, shape[kind].length, piece.data.step, piece.words) }));
}
function nudge(i, amount) {
  const piece = current(), word = piece.words[i], kind = shaper.kind;
  change((shape) => ({ ...shape, [kind]: bumpLine(shape[kind], piece.data.step, word.start, word.end, amount) }));
  const [top, bottom] = EDGES[kind];
  shaper.say.textContent = "";
  shaper.say.textContent = `“${word.word}” is now a little ${(amount > 0 ? top : bottom).toLowerCase()}.`;
}
function strengthMoving() {
  const piece = current(), kind = shaper.kind;
  if (!piece) return;
  if (!piece.base || piece.base.kind !== kind) piece.base = { kind, line: piece.shape[kind].slice() };
  if (!piece.before) piece.before = copyShape(piece.shape);
  piece.strength = Number(shaper.strong.value);
  piece.shape = { ...piece.shape, [kind]: scaleLine(piece.base.line, piece.strength / 100) };
  shaper.strongText.textContent = `${piece.strength}%`;
  drawLines(piece.shape);
}
function strengthDone() {
  strengthMoving();
  const piece = current();
  if (!piece || !piece.before) return;
  const before = piece.before;
  piece.before = null;
  commit(piece, before, true);
}
function setKind(kind) {
  const piece = current();
  shaper.kind = kind;
  if (piece) { piece.base = null; piece.strength = 100; drawLines(piece.shape); drawPauses(); }
  drawTools();
}

/* ----- the mouse ----- */
function pointOf(event) {
  const box = shaper.svg.getBoundingClientRect(), piece = current();
  return { x: event.clientX, y: event.clientY,
    t: Math.max(0, Math.min(1, (event.clientX - box.left) / shaper.width)) * secondsOf(piece),
    v: clampLine((HEIGHT / 2 - (event.clientY - box.top)) / REACH) };
}
function strokeStart(event) {
  if (event.button !== 0 || !current()) return;
  event.preventDefault();
  shaper.root.focus({ preventScroll: true });
  shaper.svg.setPointerCapture(event.pointerId);
  shaper.stroke = { id: event.pointerId, points: [pointOf(event)] };
}
function strokeMove(event) {
  const stroke = shaper.stroke, piece = current();
  if (!stroke || event.pointerId !== stroke.id) return;
  const events = event.getCoalescedEvents ? event.getCoalescedEvents() : [];
  stroke.points.push(...(events.length ? events : [event]).map(pointOf));
  drawLines({ ...piece.shape, [shaper.kind]: mergeStroke(piece.shape[shaper.kind], stroke.points, piece.data.step) });
}
function strokeEnd(event) {
  const stroke = shaper.stroke, piece = current(), kind = shaper.kind;
  if (!stroke || event.pointerId !== stroke.id) return;
  shaper.stroke = null;
  stroke.points.push(pointOf(event));
  const first = stroke.points[0];
  if (!stroke.points.some((p) => Math.hypot(p.x - first.x, p.y - first.y) > 4)) { drawLines(piece.shape); return; } // a click
  change((shape) => ({ ...shape, [kind]: mergeStroke(shape[kind], stroke.points, piece.data.step) }));
}

/* ----- saving and hearing ----- */
function save(S, piece) {
  queueSave(`${S.base}/${piece.n}`, async () => {
    const sent = copyShape(piece.shape);
    try {
      const answer = await post(`${S.base}/${piece.n}/shape`, sent);
      if (!sameShape(sent, piece.shape)) return; // a newer drawing is waiting; this answer is out of date
      piece.shaped = answer.shaped;
      piece.problem = "";
      S.list.find((one) => one.n === piece.n).shaped = Boolean(answer.shaped);
      if (!S.alive) return;
      drawList(); drawSave();
      if (S.n !== piece.n) return;
      problem("");
      if (!S.before && prefs.playAfter !== false) playFrom(0);
    } catch (error) {
      piece.problem = `Your drawing could not be saved: ${error.message}`;
      if (S.alive && S.n === piece.n) problem(piece.problem);
    }
  });
}

function setMode(mode) {
  const S = shaper, piece = current(), was = S.mode;
  if (!piece || mode === was) return;
  const playing = !S.audio.paused, at = plainNow();
  S.mode = mode;
  drawTools();
  if (playing) playFrom(at);
}
// Before generating, what plays is my recording, which has no shaped form.
const hearingShaped = (piece) => !shaper.before && shaper.mode === "shaped" && Boolean(piece.shaped);
function plainNow() {
  const S = shaper, piece = current();
  if (!piece) return 0;
  return S.audio.dataset.shaped && piece.shaped ? plainTimeOf(piece.shaped.moved, piece.data.step, S.audio.currentTime) : S.audio.currentTime;
}
function playFrom(plain) {
  const S = shaper, piece = current(), audio = S.audio;
  if (!piece || !S.sound) return;
  if (S.before) return playRecording(S, piece, plain);
  const shaped = hearingShaped(piece);
  // The job's version changes when the strength does: then nothing old may be played from the cache.
  const url = `${S.base}/${piece.n}/sound?${shaped ? `v=${piece.shaped.version}` : "plain=true"}${S.job.version ? `&job=${encodeURIComponent(S.job.version)}` : ""}`;
  const at = shaped ? shapedTimeOf(piece.shaped.moved, piece.data.step, plain) : plain;
  audio.dataset.shaped = shaped ? "1" : "";
  playAt(audio, url, at);
}
function playAt(audio, url, at) {
  if (audio.getAttribute("src") !== url) audio.src = url;
  audio.currentTime = Math.max(0, at - 0.05); // before it is loaded, this is where it will start
  audio.play().catch((error) => { if (error.name !== "AbortError") toast("This sound can't be played."); });
}
/* My recording of one sentence. Taken whole first, so that it can always be played from any word. */
async function playRecording(S, piece, from) {
  const turn = S.playTurn = (S.playTurn || 0) + 1;
  try {
    if (!piece.recording) {
      const answer = await fetch(`${S.base}/${piece.n}/sound`, { headers: { "X-Voice-App": token } });
      if (!answer.ok) throw new Error();
      const url = URL.createObjectURL(await answer.blob());
      if (!S.alive || piece.recording) URL.revokeObjectURL(url);
      else piece.recording = url;
    }
  } catch { toast("This sound can't be played."); return; }
  if (!S.alive || turn !== S.playTurn || S.n !== piece.n) return; // stopped or moved on in the meantime
  S.audio.dataset.shaped = "";
  playAt(S.audio, piece.recording, from);
}
function stopPlaying() {
  if (!shaper) return;
  shaper.playTurn = (shaper.playTurn || 0) + 1;
  shaper.audio.pause();
  if (shaper.head) { shaper.head.setAttribute("x1", -10); shaper.head.setAttribute("x2", -10); }
}
function movePlayhead() {
  const S = shaper, piece = S && current();
  if (!piece || !S.head) return;
  const x = S.audio.paused ? -10 : xOf(piece, plainNow());
  S.head.setAttribute("x1", x);
  S.head.setAttribute("x2", x);
  if (x >= 0 && (x > S.scroll.scrollLeft + S.scroll.clientWidth - 30 || x < S.scroll.scrollLeft)) S.scroll.scrollLeft = x - 30;
}

/* Save every drawing now. A save that failed gets another try before giving up. */
async function flushGraph() {
  const S = shaper;
  await savesDone();
  if (!S) return;
  for (const piece of S.pieces.values()) if (piece.problem) save(S, piece);
  await savesDone();
  const failed = [...S.pieces.values()].find((piece) => piece.problem);
  if (failed) throw new Error(failed.problem);
}

/* The sentences have new sound or new curves (the Smoother or the strength slider): fetch them again.
   The drawings, their undo steps, the chosen sentence and what the line changes all stay. */
async function reloadGraph() {
  const S = shaper;
  if (!S) return;
  await savesDone();
  S.turn++;
  S.audio.pause();
  S.audio.removeAttribute("src");
  for (const piece of [...S.pieces.values()]) {
    const drawn = piece.shape;
    const data = await api(`${S.base}/${piece.n}`);
    if (!S.alive || shaper !== S) return;
    const factor = piece.data.seconds ? data.seconds / piece.data.seconds : 1, count = data.notes.length;
    const newer = piece.shape !== drawn; // drawn while the answer was on its way
    piece.data = data;
    piece.words = data.words;
    piece.shape = newer ? refitShape(piece.shape, count, factor) : fitShape(data.shape, count);
    piece.undo = piece.undo.map((shape) => refitShape(shape, count, factor));
    piece.redo = piece.redo.map((shape) => refitShape(shape, count, factor));
    piece.shaped = data.shaped;
    piece.base = null; piece.before = null; piece.strength = 100; piece.asked = false;
    if (newer) save(S, piece);
  }
  S.stroke = null;
  if (S.pieces.has(S.n)) {
    S.loading.hidden = true;
    drawAll();
    const now = current();
    if (!now.data.words_sure && now.data.can_listen) findWords(S, now);
  }
  else await openPiece(S.n);
}

/* ----- the whole item as a new file ----- */
function drawSave() {
  const S = shaper;
  S.saveButton.disabled = S.busy || !S.list.some((piece) => piece.shaped || (S.pieces.has(piece.n) && !plainShape(S.pieces.get(piece.n).shape)));
  S.changed.hidden = !(S.savedFile && changedSinceSave.has(S.job.id));
}
function showSaved() {
  const S = shaper, files = S.job.shaped_files || [];
  S.savedFile = files[files.length - 1] || "";
  if (!S.savedFile) { S.savedBox.replaceChildren(); return; }
  const name = S.savedFile.split(/[\\/]/).pop(), url = `/api/jobs/${S.job.id}/shaped/sound`;
  S.savedBox.replaceChildren(
    h("audio", { controls: true, preload: "metadata", src: `${url}?f=${encodeURIComponent(name)}` }),
    h("div", { className: "buttons" }, h("a", { className: "quiet button", href: `${url}?download=true`, download: "" }, "Download"),
      h("button", { type: "button", className: "quiet", onclick: doing(() => post(`/api/jobs/${S.job.id}/shaped/folder`)) }, "Open folder")),
    h("p", { className: "hint" }, `Saved as ${name}. Your first version stays as it is.`));
}
async function saveShaped() {
  const S = shaper;
  S.busy = true;
  drawSave();
  try {
    await flushGraph();
    changedSinceSave.delete(S.job.id); // a stroke drawn from here on is not in this file, and marks it again
    const made = await post(`/api/jobs/${S.job.id}/shaped`).catch((error) => { changedSinceSave.add(S.job.id); throw error; });
    S.job.shaped_files = [...(S.job.shaped_files || []), made.file];
    if (S.alive) showSaved();
  } finally {
    S.busy = false;
    if (S.alive) drawSave();
  }
}
