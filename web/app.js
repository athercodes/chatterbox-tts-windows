"use strict";
const $ = (id) => document.getElementById(id);
const token = document.querySelector("meta[name=token]").content;
const LONG_JOB = 120; // seconds; longer jobs ask before starting
const BUILT_IN = "built-in";

let engines = [], voices = [], history = [], prefs = {}, progress = null, progressAt = 0;
let view = "speak", openItem = null, currentJob = null, planNumber = 0, chosenFile = null;

/* ---------- small helpers ---------- */
function h(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key in node) node[key] = value;
    else node.setAttribute(key, value);
  }
  node.append(...children.filter((child) => child !== null && child !== undefined));
  return node;
}

async function api(path, options = {}) {
  const headers = { "X-Voice-App": token };
  let body = options.body;
  if (body !== undefined && !(body instanceof FormData)) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(body);
  }
  let answer;
  try {
    answer = await fetch(path, { method: options.method || (body === undefined ? "GET" : "POST"), headers, body });
  } catch { throw new Error("The app is not answering. Close this window and open it again."); }
  const value = await answer.json().catch(() => ({}));
  if (!answer.ok) throw new Error(value.problem || "Something went wrong. Please try again.");
  return value;
}
const post = (path, body = {}) => api(path, { method: "POST", body });

let toastTimer;
function toast(text) {
  $("toast").textContent = text;
  $("toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { $("toast").hidden = true; }, 6000);
}
/* Run an action and show any problem in plain words. */
const doing = (action) => async (...args) => { try { return await action(...args); } catch (error) { toast(error.message); } };

function ask({ title, text = "", yes, input }) {
  return new Promise((resolve) => {
    const dialog = $("dialog"), field = $("dialog-input");
    $("dialog-title").textContent = title;
    $("dialog-text").textContent = text;
    $("dialog-yes").textContent = yes;
    field.hidden = input === undefined;
    field.value = input || "";
    // Answer straight away; the browser may delay its own "close" event while the window is hidden.
    $("dialog-form").onsubmit = () => resolve(input === undefined ? true : field.value.trim());
    $("dialog-no").onclick = () => { dialog.close(); resolve(null); };
    dialog.oncancel = () => resolve(null); // Esc
    dialog.onclose = () => { if (!dialog.open) resolve(null); }; // ignored if already answered
    dialog.showModal();
    if (input === undefined) $("dialog-no").focus(); else field.select();
  });
}

const plural = (count, word) => `${count.toLocaleString("en")} ${word}${count === 1 ? "" : "s"}`;
function roughly(seconds) {
  if (seconds < 55) return `about ${Math.max(5, Math.round(seconds / 5) * 5)} seconds`;
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `about ${plural(minutes, "minute")}`;
  const hours = Math.floor(minutes / 60), rest = Math.round((minutes % 60) / 5) * 5;
  if (rest === 60) return `about ${plural(hours + 1, "hour")}`;
  return `about ${plural(hours, "hour")}${rest ? ` ${rest} minutes` : ""}`;
}
function clock(seconds) {
  const s = Math.floor(seconds), two = (n) => String(n).padStart(2, "0");
  return s >= 3600 ? `${Math.floor(s / 3600)}:${two(Math.floor(s / 60) % 60)}:${two(s % 60)}` : `${Math.floor(s / 60)}:${two(s % 60)}`;
}
const when = (time) => new Date(time * 1000).toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
const nice = (value) => Number(value).toFixed(2);

let saveTimer;
function savePrefs() {
  clearTimeout(saveTimer);
  saveTimer = setTimeout(doing(() => post("/api/prefs", prefs)), 500);
}
const engine = () => engines.find((one) => one.id === prefs.engine) || engines[0];
const dialValues = () => {
  const saved = (prefs.dials || {})[engine().id] || {};
  return Object.fromEntries(engine().controls.map((c) => [c.id, saved[c.id] ?? c.default]));
};

/* One sound at a time. */
const sample = new Audio();
sample.addEventListener("ended", showSampleButtons);
let sampleOf = null;
function playSample(id) {
  if (sampleOf === id && !sample.paused) { sample.pause(); showSampleButtons(); return; }
  document.querySelectorAll("audio").forEach((one) => one.pause());
  sampleOf = id;
  sample.src = `/api/voices/${encodeURIComponent(id)}/sound`;
  sample.play().then(showSampleButtons, () => { sampleOf = null; showSampleButtons(); toast("This sample can't be played."); });
}
function stopSample() { sample.pause(); sample.removeAttribute("src"); sample.load(); sampleOf = null; showSampleButtons(); }
function showSampleButtons() {
  const playing = sample.paused ? null : sampleOf;
  document.querySelectorAll("[data-sample]").forEach((b) => { b.textContent = b.dataset.sample === playing ? "Stop" : "Listen"; });
}
document.addEventListener("play", (event) => {
  sample.pause(); showSampleButtons();
  document.querySelectorAll("audio").forEach((one) => { if (one !== event.target) one.pause(); });
}, true);

/* ---------- moving around ---------- */
function show(name, item = null) {
  view = name; openItem = item;
  for (const one of ["speak", "clone", "item"]) $("view-" + one).hidden = one !== name;
  $("nav-speak").classList.toggle("on", name === "speak");
  $("nav-clone").classList.toggle("on", name === "clone");
  if (name !== "item") $("view-item").replaceChildren();
  document.querySelector("main").scrollTop = 0;
  drawHistory();
}

function drawHistory() {
  const box = $("history"), top = box.scrollTop;
  box.replaceChildren(...history.map((job) => {
    let status = when(job.created);
    if (job.status === "running") status = `Working: ${job.done} of ${job.total}`;
    if (job.status === "paused") status = `Paused at ${job.done} of ${job.total}`;
    return h("button", { type: "button", className: "item" + (openItem === job.id ? " on" : ""), title: job.title,
      onclick: doing(() => showItem(job.id)) }, h("b", {}, job.title), h("small", {}, status));
  }));
  if (!history.length) box.append(h("p", { className: "empty" }, "Speech you make will be listed here."));
  box.scrollTop = top;
}

/* ---------- job card: progress, paused or finished ---------- */
function jobCard(job) {
  const card = h("div", { className: "job" });
  card.job = job;
  const act = (label, action, look = "quiet") => {
    const button = h("button", { type: "button", className: look }, label);
    button.addEventListener("click", async () => {
      button.disabled = true;
      try { await action(); } catch (error) { toast(error.message); }
      button.disabled = false;
    });
    return button;
  };
  const player = (extra) => h("audio", { controls: true, preload: "metadata", src: `/api/jobs/${job.id}/sound?${extra}` });

  if (job.status === "running") {
    const bar = h("div"), title = h("h2"), used = h("span"), left = h("span"), now = h("p", { className: "now" });
    const stop = act("Stop", () => post("/api/stop"));
    card.append(title, h("div", { className: "progress" }, bar), h("div", { className: "facts" }, used, left), now,
      h("div", { className: "buttons" }, stop));
    card.update = () => {
      const p = progress && progress.id === job.id ? progress : null;
      if (!p) return;
      const extra = (Date.now() - progressAt) / 1000;
      title.textContent = { loading: "Getting the voice model ready. This can take a minute…", joining: "Joining the sentences…",
        stopping: "Stopping…" }[p.phase] || `Speaking sentence ${Math.min(p.done + 1, p.total)} of ${p.total}`;
      bar.style.width = `${Math.max(2, 100 * p.done / p.total)}%`;
      used.textContent = `Time used: ${clock(p.seconds_used + extra)}`;
      left.textContent = p.phase === "stopping" ? "" : `Time left: ${roughly(Math.max(5, p.seconds_left - extra))}`;
      now.textContent = p.phase === "speaking" ? p.now : "";
      stop.disabled = p.phase === "stopping";
    };
    card.update();
  } else if (job.status === "paused") {
    card.append(h("h2", {}, `Paused. ${job.done} of ${plural(job.total, "sentence")} finished.`));
    if (job.problem) card.append(h("div", { className: "note" }, job.problem));
    const buttons = h("div", { className: "buttons" }, act("Resume", async () => {
      const { seconds_left: left } = await api(`/api/jobs/${job.id}`);
      if (left > LONG_JOB && !await ask({ title: `The rest will take ${roughly(left)}`, yes: "Resume",
        text: "Keep the laptop plugged in. You can press Stop, or close the app, and carry on later." })) return;
      await post(`/api/jobs/${job.id}/resume`);
      currentJob = job.id;
      await refresh();
    }, "main"));
    if (job.done) buttons.append(
      act("Listen so far", async () => {
        if (!card.querySelector("audio")) card.insertBefore(player(`n=${job.done}`), buttons);
        await card.querySelector("audio").play();
      }),
      act("Save the finished part", async () => {
        const kept = await post(`/api/jobs/${job.id}/keep`);
        toast(`Saved as ${kept.file}`);
      }));
    card.append(buttons);
  } else {
    card.append(h("h2", {}, "Ready to play"));
    if (job.file_exists === false) card.append(h("div", { className: "note" },
      "The sound file has been moved or deleted, so it can't be played. The text is still here, so you can use it again."));
    else card.append(player("done"), h("div", { className: "buttons" },
      h("a", { className: "quiet button", href: `/api/jobs/${job.id}/sound?download=true`, download: "" }, "Download"),
      act("Open folder", () => post(`/api/jobs/${job.id}/folder`))));
    card.append(h("p", { className: "hint" }, `${clock(job.audio_seconds || 0)} of speech, made in ${clock(job.seconds_used)}. ` +
      `Saved as ${job.file}`));
  }
  return card;
}

/* Replace a card only when its status changes, so a playing sound is not interrupted. */
function placeCard(box, job) {
  const old = box.firstElementChild;
  const key = job ? `${job.id} ${job.status} ${job.status === "paused" ? job.done : ""} ${job.problem} ${job.file_exists}` : "";
  if (old && old.dataset.key === key) { if (old.update) old.update(); return; }
  if (!job) { box.replaceChildren(); return; }
  const card = jobCard(job);
  card.dataset.key = key;
  box.replaceChildren(card);
}

async function showItem(id) {
  const job = await api(`/api/jobs/${id}`);
  const box = $("view-item");
  const engineInfo = engines.find((one) => one.id === job.engine);
  const dials = Object.entries(job.settings).map(([key, value]) => {
    const control = engineInfo && engineInfo.controls.find((c) => c.id === key);
    return h("span", {}, `${control ? control.name : key}: ${nice(value)}`);
  });
  const card = h("div", { id: "item-card" });
  box.replaceChildren(
    h("h1", { id: "item-title" }, job.title),
    h("div", { className: "facts" }, h("span", {}, when(job.created)), h("span", {}, job.engine_name),
      h("span", {}, `Voice: ${job.voice_name}`), ...dials),
    card,
    h("div", { className: "panel" },
      h("div", { className: "panel-head" }, h("h2", {}, "Text"),
        h("button", { type: "button", className: "quiet", onclick: doing(() => reuse(job)) }, "Use this text and settings again")),
      h("div", { className: "full-text" }, job.text)),
    h("div", { className: "buttons" },
      h("button", { type: "button", className: "quiet", onclick: doing(() => renameItem(id)) }, "Rename"),
      h("button", { type: "button", className: "quiet danger", onclick: doing(() => deleteItem(id)) }, "Delete")));
  show("item", id);
  placeCard(card, job);
}

async function renameItem(id) {
  const job = history.find((one) => one.id === id);
  const title = await ask({ title: "Rename this item?", input: job.title, yes: "Rename",
    text: "This changes the name in your history. The sound file keeps its own name." });
  if (title === null) return;
  await post(`/api/jobs/${id}/rename`, { name: title });
  await refresh();
  if (openItem === id) $("item-title").textContent = history.find((one) => one.id === id).title;
}

async function deleteItem(id) {
  const job = history.find((one) => one.id === id);
  if (job.status === "running") throw new Error("This is still being made. Press Stop first.");
  const sure = await ask({ title: `Delete “${job.title}”?`, yes: "Delete",
    text: job.status === "done" ? "It leaves your history, and its sound file moves to the Recycle Bin."
      : "It leaves your history, and its finished sentences move to the Recycle Bin." });
  if (!sure) return;
  // Let go of this item's sound only; Windows will not delete a file that is being played.
  const players = [...document.querySelectorAll("audio")].filter((one) => one.src.includes(`/jobs/${id}/`));
  const sources = players.map((one) => one.src);
  players.forEach((one) => { one.pause(); one.removeAttribute("src"); one.load(); });
  try { await api(`/api/jobs/${id}`, { method: "DELETE" }); }
  catch (error) { players.forEach((one, n) => { one.src = sources[n]; }); throw error; }
  if (currentJob === id) { currentJob = null; $("current").replaceChildren(); }
  await refresh();
  show("speak");
  toast("Moved to the Recycle Bin.");
}

async function reuse(job) {
  const mine = $("text").value.trim();
  if (mine && mine !== job.text.trim() && !await ask({ title: "Replace the text in the box?", yes: "Replace",
    text: "The Speak box already has some text in it. It will be replaced." })) return;
  $("text").value = prefs.draft = job.text;
  const known = engines.find((one) => one.id === job.engine);
  if (known) {
    prefs.engine = job.engine;
    prefs.dials = { ...prefs.dials, [job.engine]: { ...job.settings } };
  }
  const there = job.voice === BUILT_IN || voices.some((voice) => voice.id === job.voice);
  prefs.voice = there ? job.voice : BUILT_IN;
  savePrefs();
  show("speak");
  drawEngine();
  if (!there) toast(`The voice “${job.voice_name}” is no longer in your voices, so the built-in voice is chosen.`);
}

/* ---------- Speak ---------- */
function drawEngine() {
  const chosen = engine();
  $("engines").replaceChildren(...engines.map((one) => h("button", { type: "button", role: "radio", title: one.summary,
    className: one === chosen ? "on" : "", "aria-checked": String(one === chosen),
    onclick: () => { prefs.engine = one.id; savePrefs(); drawEngine(); } }, one.name)));

  const groups = chosen.tag_groups.filter((group) => group.tags.length);
  $("tags").replaceChildren(groups.length ? h("div", { className: "tag-groups" }, ...groups.map((group) =>
    h("div", { className: `panel ${group.applies}` },
      h("h2", {}, group.name + " ", h("span", { className: "badge" }, `(${group.badge})`)),
      h("p", { className: "hint" }, group.help),
      h("div", { className: "chips" }, ...group.tags.map((tag) => h("button", { type: "button", className: "chip",
        title: `Put ${tag} where the cursor is`, onmousedown: (event) => event.preventDefault(),
        onclick: () => insertTag(tag) }, tag)))))) : "");

  const values = dialValues();
  $("dials").replaceChildren(...chosen.controls.map((control) => {
    const output = h("output", {}, nice(values[control.id]));
    const slider = h("input", { type: "range", id: "dial-" + control.id, min: control.min, max: control.max,
      step: control.step, oninput: (event) => {
        output.textContent = nice(event.target.value);
        prefs.dials = { ...prefs.dials, [chosen.id]: { ...dialValues(), [control.id]: Number(event.target.value) } };
        savePrefs();
      } });
    slider.value = values[control.id];
    return h("div", { className: "dial" }, h("label", { htmlFor: "dial-" + control.id }, control.name), slider, output,
      h("p", { className: "hint" }, control.help));
  }));
  drawVoicePicker();
  makePlan();
}

const tooShort = (voice) => voice.seconds <= engine().min_sample_seconds;
function drawVoicePicker() {
  const options = [h("option", { value: BUILT_IN }, "Built-in voice")];
  for (const voice of voices) {
    const why = voice.seconds === 0 ? " (can't be read)" : tooShort(voice) ? " (too short)" : "";
    options.push(h("option", { value: voice.id, disabled: Boolean(why) }, voice.name + why));
  }
  $("voice").replaceChildren(...options);
  const wanted = voices.find((voice) => voice.id === prefs.voice);
  if (wanted && tooShort(wanted)) toast(`The sample “${wanted.name}” is too short for ${engine().name}, so the built-in voice is chosen.`);
  if (!wanted || tooShort(wanted)) prefs.voice = BUILT_IN;
  $("voice").value = prefs.voice;
  drawPreviewButton();
}
function drawPreviewButton() {
  $("preview-voice").dataset.sample = prefs.voice;
  $("preview-voice").disabled = prefs.voice === BUILT_IN;
  $("preview-voice").title = prefs.voice === BUILT_IN ? "The built-in voice has no sample to play. Generate a short sentence to hear it."
    : "Listen to this sample";
  showSampleButtons();
}

function insertTag(tag) {
  const box = $("text"), before = box.value.slice(0, box.selectionStart), after = box.value.slice(box.selectionEnd);
  const text = (before && !/\s$/.test(before) ? " " : "") + tag + (/^\s/.test(after) ? "" : " ");
  box.focus();
  if (!document.execCommand("insertText", false, text)) { // keeps Ctrl+Z working
    box.setRangeText(text, box.selectionStart, box.selectionEnd, "end");
    box.dispatchEvent(new Event("input"));
  }
}

let planTimer;
function makePlan() {
  clearTimeout(planTimer);
  planTimer = setTimeout(doing(fetchPlan), 300);
}
async function fetchPlan() {
  const number = ++planNumber, text = $("text").value;
  const plan = await post("/api/plan", { engine: engine().id, text });
  if (number === planNumber) drawPlan(plan, text);
  return plan;
}
function drawPlan(plan, text) {
  const line = $("estimate");
  if (!plan.total) line.textContent = text.trim() ? "There are no words to speak yet." : "";
  else {
    line.textContent = `${plural(plan.total, "sentence")}. On this laptop it will take ${roughly(plan.seconds)}.`;
    if (!plan.power.plugged_in && plan.seconds > LONG_JOB) line.textContent += " The laptop is not plugged in.";
  }
  const notes = plan.warnings.map((one) => one.text);
  if (engine().problem) notes.unshift(engine().problem);
  if (plan.low_memory && plan.total) notes.push("Your laptop is low on free memory. Closing other programs first will help.");
  $("warnings").replaceChildren(...notes.map((note) => h("div", { className: "note" }, note)));

  const hasMoods = engine().tag_groups.some((group) => group.applies === "following");
  $("reading").hidden = !plan.total;
  $("reading-hint").textContent = "Each line is made separately, then joined. A line across means a longer pause." +
    (hasMoods ? " The coloured label shows which delivery tag applies to that sentence." : "");
  $("sentences").replaceChildren(...plan.sentences.map((one) => h("li", { className: one.new_paragraph ? "gap" : "" },
    hasMoods ? h("span", { className: one.mood ? "mood" : "mood none" }, one.mood ? one.mood.slice(1, -1) : "normal") : null, one.text)));
  if (plan.total > plan.sentences.length)
    $("sentences").append(h("li", { className: "gap hint" }, `…and ${plural(plan.total - plan.sentences.length, "more sentence")}.`));
}

async function generate() {
  const text = $("text").value;
  if (!text.trim()) { $("text").focus(); throw new Error("Please type or paste some text first."); }
  const body = { engine: engine().id, text, voice: prefs.voice, settings: dialValues() };
  const plan = await fetchPlan();
  if (plan.total && plan.seconds > LONG_JOB) {
    const battery = plan.power.plugged_in ? "" : `\n\nThe laptop is not plugged in (${plan.power.percent}% battery). Plug it in first if you can.`;
    if (!await ask({ title: `This will take ${roughly(plan.seconds)}`, yes: "Start",
      text: `There ${plan.total === 1 ? "is" : "are"} ${plural(plan.total, "sentence")}. Each one is saved as it finishes, so you can press Stop, ` +
        `or close the app, and carry on later.${battery}` })) return;
  }
  const job = await post("/api/jobs", body);
  currentJob = job.id;
  await refresh();
  $("current").scrollIntoView({ block: "nearest", behavior: "smooth" });
}

/* ---------- Clone ---------- */
function chooseFile(file) {
  if (!file) return;
  chosenFile = file;
  $("drop-title").textContent = file.name;
  $("clone-result").replaceChildren();
  $("voice-name").value = file.name.replace(/\.[^.]*$/, "").slice(0, 60);
  $("voice-name").focus();
  $("voice-name").select();
}
async function saveVoice() {
  const box = $("clone-result"), button = $("save-voice");
  const say = (look, ...text) => box.append(h("div", { className: "note " + look }, ...text));
  box.replaceChildren();
  if (!chosenFile) return say("bad", "Please choose a recording first.");
  const name = $("voice-name").value.trim();
  if (!name) { $("voice-name").focus(); return say("bad", "Please give the voice a name."); }
  const form = new FormData();
  form.append("name", name);
  form.append("file", chosenFile);
  button.disabled = true;
  try {
    const answer = await api("/api/voices", { method: "POST", body: form });
    voices = answer.voices;
    prefs.voice = answer.voice;
    savePrefs();
    const saved = voices.find((voice) => voice.id === answer.voice);
    say("good", `Saved “${saved.name}”. It is now chosen in the voice picker. `,
      h("button", { type: "button", className: "quiet", onclick: () => show("speak") }, "Go to Speak"));
    answer.notes.forEach((note) => say("", note));
    chosenFile = null;
    $("file").value = $("voice-name").value = "";
    $("drop-title").textContent = "Drag a recording here, or click to choose one";
    drawVoices();
  } catch (error) { say("bad", error.message); }
  button.disabled = false;
}
function drawVoices() {
  $("voices").replaceChildren(...voices.map((voice) => h("div", { className: "voice" },
    h("div", {}, voice.name, h("small", {}, voice.seconds ? `${voice.seconds.toFixed(1)} seconds` : "This file can't be read")),
    h("button", { type: "button", className: "quiet", "data-sample": voice.id, disabled: !voice.seconds,
      onclick: () => playSample(voice.id) }, "Listen"),
    h("button", { type: "button", className: "quiet", onclick: doing(() => renameVoice(voice)) }, "Rename"),
    h("button", { type: "button", className: "quiet danger", onclick: doing(() => deleteVoice(voice)) }, "Delete"))));
  if (!voices.length) $("voices").append(h("p", { className: "hint" }, "No voices yet."));
  drawVoicePicker();
}
async function renameVoice(voice) {
  const name = await ask({ title: `Rename “${voice.name}”?`, text: "This renames the sample file in your voices folder.",
    input: voice.name, yes: "Rename" });
  if (name === null) return;
  stopSample();
  const answer = await post(`/api/voices/${encodeURIComponent(voice.id)}/rename`, { name });
  if (prefs.voice === voice.id) { prefs.voice = answer.voice; savePrefs(); }
  voices = answer.voices;
  drawVoices();
}
async function deleteVoice(voice) {
  if (!await ask({ title: `Delete the voice “${voice.name}”?`, yes: "Delete",
    text: "Its sample file moves to the Recycle Bin. Speech you already made with it stays." })) return;
  stopSample();
  const answer = await api(`/api/voices/${encodeURIComponent(voice.id)}`, { method: "DELETE" });
  voices = answer.voices;
  drawVoices();
  savePrefs();
  toast("Moved to the Recycle Bin.");
}

/* ---------- staying up to date ---------- */
function setProgress(value) { progress = value; progressAt = Date.now(); }
async function refresh() {
  const answer = await api("/api/history");
  history = answer.history;
  setProgress(answer.progress);
  if (progress) currentJob = progress.id;
  drawHistory();
  drawCards();
}
function drawCards() {
  const job = history.find((one) => one.id === currentJob);
  placeCard($("current"), job || null);
  $("generate").disabled = Boolean(progress);
  $("generate").title = progress ? "Wait for the current speech to finish, or press Stop." : "";
  if (view === "item" && $("item-card")) {
    const open = history.find((one) => one.id === openItem);
    if (open) placeCard($("item-card"), open);
  }
}
function connect() {
  const events = new EventSource("/api/events");
  let lost = null;
  events.onopen = () => { clearTimeout(lost); lost = null; };
  events.addEventListener("progress", (event) => {
    setProgress(JSON.parse(event.data));
    const job = progress && history.find((one) => one.id === progress.id);
    if (job && (job.done !== progress.done || job.status !== "running")) { Object.assign(job, progress); drawHistory(); }
    drawCards();
  });
  events.addEventListener("history", doing(refresh));
  events.onerror = () => { lost = lost || setTimeout(() => { events.close(); $("gone").hidden = false; }, 6000); };
}
setInterval(() => document.querySelectorAll(".job").forEach((card) => card.update && card.update()), 1000);

/* ---------- start ---------- */
function setTheme(theme) {
  document.documentElement.dataset.theme = theme;
  document.querySelectorAll("[data-theme-choice]").forEach((b) => b.classList.toggle("on", b.dataset.themeChoice === theme));
}
async function start() {
  const answer = await api("/api/start");
  ({ engines, voices, history } = answer);
  prefs = answer.prefs && typeof answer.prefs === "object" ? answer.prefs : {};
  setProgress(answer.progress);
  setTheme(["light", "dark"].includes(prefs.theme) ? prefs.theme : "auto");
  $("text").value = prefs.draft || "";

  document.querySelectorAll("[data-theme-choice]").forEach((button) => button.addEventListener("click", () => {
    prefs.theme = button.dataset.themeChoice; setTheme(prefs.theme); savePrefs();
  }));
  $("nav-speak").addEventListener("click", () => show("speak"));
  $("nav-clone").addEventListener("click", () => show("clone"));
  $("text").addEventListener("input", () => { prefs.draft = $("text").value; savePrefs(); makePlan(); });
  $("voice").addEventListener("change", () => { sample.pause(); prefs.voice = $("voice").value; savePrefs(); drawPreviewButton(); });
  $("preview-voice").addEventListener("click", () => playSample(prefs.voice));
  $("reset").addEventListener("click", () => {
    prefs.dials = { ...prefs.dials, [engine().id]: {} }; savePrefs(); drawEngine();
  });
  let busy = false;
  $("generate").addEventListener("click", doing(async () => {
    if (busy) return;
    busy = true;
    try { await generate(); } finally { busy = false; }
  }));

  const drop = $("drop");
  drop.addEventListener("click", () => $("file").click());
  drop.addEventListener("keydown", (event) => { if (["Enter", " "].includes(event.key)) { event.preventDefault(); $("file").click(); } });
  $("file").addEventListener("change", () => chooseFile($("file").files[0]));
  $("save-voice").addEventListener("click", saveVoice);
  $("voice-name").addEventListener("keydown", (event) => { if (event.key === "Enter") saveVoice(); });
  // A file dropped anywhere else must not replace the app with the file.
  for (const name of ["dragover", "drop"]) window.addEventListener(name, (event) => {
    if (!event.dataTransfer.types.includes("Files")) return;
    event.preventDefault();
    drop.classList.toggle("over", name === "dragover" && drop.contains(event.target));
    if (name === "drop" && view === "clone") chooseFile(event.dataTransfer.files[0]);
  });

  if (progress) currentJob = progress.id;
  show("speak");
  drawEngine();
  drawVoices();
  drawCards();
  connect();
}
start().catch((error) => { $("gone").hidden = false; $("gone").querySelector("p").textContent = error.message; });
