"use strict";
const $ = (id) => document.getElementById(id);
const token = document.querySelector("meta[name=token]").content;
const LONG_JOB = 120; // seconds; longer jobs ask before starting
const BUILT_IN = "built-in";

let engines = [], voices = [], history = [], prefs = {}, progress = null, progressAt = 0;
let view = "speak", openItem = null, currentJob = null, planNumber = 0, chosenFile = null;
let itemDetail = null, itemNumber = 0; // the item page: what was fetched for it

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
  if (!answer.ok) throw Object.assign(new Error(value.problem || "Something went wrong. Please try again."), { status: answer.status });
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

/* ---------- voice details and filters: pure functions ---------- */
const MY_VOICES = "My own voices"; // voices without details are grouped and filtered under this
const groupOf = (voice) => voice.info ? voice.info.category : MY_VOICES;
function categoriesOf(list) {
  const found = [...new Set(list.filter((voice) => voice.info).map(groupOf))].filter((name) => name !== MY_VOICES);
  found.sort((a, b) => a.localeCompare(b));
  return list.some((voice) => groupOf(voice) === MY_VOICES) ? [MY_VOICES, ...found] : found;
}
/* The filter to use now. A saved choice that can't apply becomes "" (everything). */
function usableFilter(saved, list) {
  const none = { category: "", gender: "" };
  if (!saved || !list.some((voice) => voice.info)) return none;
  return { category: categoriesOf(list).includes(saved.category) ? saved.category : "",
    gender: ["Female", "Male"].includes(saved.gender) ? saved.gender : "" };
}
function matches(voice, filter) {
  if (filter.category && groupOf(voice) !== filter.category) return false;
  return !filter.gender || Boolean(voice.info) && voice.info.gender.toLowerCase() === filter.gender.toLowerCase();
}
/* What the picker shows. groups is null when no voice has details: then it is a plain list. */
function pickerList(list, filter, chosen) {
  if (!list.some((voice) => voice.info)) return { pinned: null, groups: null };
  const shown = list.filter((voice) => matches(voice, filter));
  const groups = categoriesOf(shown).map((label) => ({ label, voices: shown.filter((voice) => groupOf(voice) === label) }));
  const pinned = list.find((voice) => voice.id === chosen && !shown.includes(voice)) || null;
  return { pinned, groups };
}
/* ---------- end of pure functions ---------- */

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
function stopAllSound() {
  sample.pause(); showSampleButtons();
  document.querySelectorAll("audio").forEach((one) => one.pause());
}

/* ---------- moving around ---------- */
function show(name, item = null) {
  if (name !== "act") finishTake(); // leaving in the middle of a recording keeps it
  if (name !== "item") leaveItem();
  view = name; openItem = item;
  for (const one of ["speak", "act", "clone", "item"]) $("view-" + one).hidden = one !== name;
  $("nav-act").classList.toggle("on", name === "act");
  $("nav-speak").classList.toggle("on", name === "speak");
  $("nav-clone").classList.toggle("on", name === "clone");
  if (name !== "item") $("view-item").replaceChildren();
  if (name === "act") loadDeliveries();
  document.querySelector("main").scrollTop = 0;
  drawHistory();
}
function leaveItem() {
  closeGraph();
  closeTrim();
  $("view-item").querySelectorAll("audio").forEach((one) => one.pause());
}

function drawHistory() {
  const box = $("history"), top = box.scrollTop;
  box.replaceChildren(...history.map((job) => {
    let status = when(job.created);
    if (job.status === "running") status = `Working: ${job.done} of ${job.total}`;
    if (job.status === "paused") status = `Paused at ${job.done} of ${job.total}`;
    if (job.status === "draft") status = "Recording, not used yet";
    return h("button", { type: "button", className: "item" + (openItem === job.id ? " on" : ""), title: job.title,
      onclick: doing(() => showItem(job.id)) }, h("b", {}, job.title), h("small", {}, status));
  }));
  if (!history.length) box.append(h("p", { className: "empty" }, "Speech you make will be listed here."));
  box.scrollTop = top;
}

/* ---------- job card: progress, paused or finished ---------- */
/* A fresh reading of my words, as opposed to my recording changed into another voice. */
const isFresh = (job) => job.mode === "fresh" || Boolean((known.get(job.id) || {}).fresh);
const hasRecording = (job) => job.has_recording ?? (known.get(job.id) || {}).recording ?? true;

function jobCard(job) {
  const card = h("div", { className: "job" });
  card.job = job;
  const acted = job.kind === "act", fresh = acted && isFresh(job), piece = acted && !fresh ? "part" : "sentence";
  const act = (label, action, look = "quiet") => {
    const button = h("button", { type: "button", className: look }, label);
    button.addEventListener("click", async () => {
      button.disabled = true;
      try { await action(); } catch (error) { toast(error.message); }
      button.disabled = false;
    });
    return button;
  };
  const newest = versions.has(job.id) ? `&v=${encodeURIComponent(versions.get(job.id))}` : "";
  const player = (extra) => h("audio", { controls: true, preload: "metadata",
    src: `/api/jobs/${job.id}/sound?${extra}${extra === "done" ? newest : ""}` });

  if (job.status === "running") {
    const bar = h("div"), title = h("h2"), used = h("span"), left = h("span"), now = h("p", { className: "now" });
    const stop = act("Stop", () => post("/api/stop"));
    card.append(title, h("div", { className: "progress" }, bar), h("div", { className: "facts" }, used, left), now,
      h("div", { className: "buttons" }, stop));
    card.update = () => {
      const p = progress && progress.id === job.id ? progress : null;
      if (!p) return;
      const extra = (Date.now() - progressAt) / 1000;
      title.textContent = { loading: "Getting the voice model ready. This can take a minute…",
        joining: fresh ? "Putting your delivery on the new voice…" : `Joining the ${piece}s…`,
        stopping: "Stopping…" }[p.phase] || `${acted && !fresh ? "Changing part" : "Speaking sentence"} ${Math.min(p.done + 1, p.total)} of ${p.total}`;
      bar.style.width = `${Math.max(2, 100 * p.done / p.total)}%`;
      used.textContent = `Time used: ${clock(p.seconds_used + extra)}`;
      left.textContent = p.phase === "stopping" ? "" : `Time left: ${roughly(Math.max(5, p.seconds_left - extra))}`;
      now.textContent = p.phase === "speaking" && !acted ? p.now : "";
      stop.disabled = p.phase === "stopping";
    };
    card.update();
  } else if (job.status === "paused") {
    card.append(h("h2", {}, `Paused. ${job.done} of ${plural(job.total, piece)} finished.`));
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
        if (!card.soFar) card.insertBefore(card.soFar = player(`n=${job.done}`), buttons);
        await card.soFar.play();
      }),
      act("Save the finished part", async () => {
        const kept = await post(`/api/jobs/${job.id}/keep`);
        toast(`Saved as ${kept.file}`);
      }));
    if (acted) recordingButtons(card, job, act, buttons);
    card.append(buttons);
    if (acted) card.append(h("p", { className: "hint" }, `To choose another voice${fresh ? " or other words" : " or another part"}, press ` +
      `“${hasRecording(job) ? "Use this recording again" : "Use this delivery with another voice"}”.`));
  } else {
    card.append(h("h2", {}, "Ready to play"));
    // A fresh reading keeps its sound with the item, so it still plays when the saved file has gone.
    if (job.file_exists === false) card.append(h("div", { className: "note" }, fresh
      ? "The saved file has been moved or deleted. You can still hear it here and save it again."
      : `The sound file has been moved or deleted, so it can't be played. The ${acted ? "recording" : "text"} is still here, so you can use it again.`));
    if (job.file_exists !== false || fresh) card.append(player("done"), h("div", { className: "buttons" },
      h("a", { className: "quiet button", href: `/api/jobs/${job.id}/sound?download=true`, download: "" }, "Download"),
      act("Open folder", () => post(`/api/jobs/${job.id}/folder`))));
    card.append(h("p", { className: "hint" }, `${clock(job.audio_seconds || 0)} of speech, made in ${clock(job.seconds_used)}. ` +
      `Saved as ${job.file}`));
    finishedButtons(card, job, act);
  }
  return card;
}

/* The recording behind an acted item stays within reach, also when changing the voice was stopped. */
function recordingButtons(card, job, act, buttons) {
  const recorded = hasRecording(job);
  const mine = recorded ? h("audio", { controls: true, preload: "metadata", hidden: true, src: `/api/jobs/${job.id}/recording/sound` }) : null;
  if (recorded) buttons.append(act("Listen to my recording", async () => { mine.hidden = false; await mine.play(); }));
  buttons.append(act(recorded ? "Use this recording again" : "Use this delivery with another voice", async () => {
    const made = await post(`/api/jobs/${job.id}/again`);
    await refresh();
    await showItem(made.id);
  }));
  if (mine) card.append(mine);
}
/* What else can be done with a finished item. */
function finishedButtons(card, job, act) {
  const here = view === "item" || card.onItemPage;
  const buttons = h("div", { className: "buttons" });
  const detail = itemDetail && itemDetail.id === job.id ? itemDetail : null;
  if (!(detail && detail.why_not_shape)) buttons.append(act("Shape how it's said", async () => {
    await showItem(job.id);
    if (itemDetail && itemDetail.id === job.id) shapeItem();
  }, here ? "main" : "quiet"));
  if (job.kind === "act") {
    recordingButtons(card, job, act, buttons);
  }
  card.append(buttons);
}
function shapeItem() {
  if (itemDetail.pieces && !itemDetail.why_not_shape) openGraph(itemDetail, $("item-graph"));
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
  // Already on screen: don't rebuild it, or an open graph and its undo steps would be lost.
  if (view === "item" && openItem === id && itemDetail && itemDetail.id === id) return;
  await buildItem(id);
}
async function buildItem(id) {
  const number = ++itemNumber;
  const job = await api(`/api/jobs/${id}`);
  if (number !== itemNumber) return;
  leaveItem();
  itemDetail = job;
  if (job.mode === "fresh" || job.has_recording !== undefined)
    known.set(id, { fresh: job.mode === "fresh", recording: job.has_recording !== false });
  if (job.version) newVersion(id, job.version);
  const box = $("view-item"), acted = job.kind === "act", draft = job.status === "draft";
  const engineInfo = engines.find((one) => one.id === job.engine);
  const dials = Object.entries(job.settings).map(([key, value]) => {
    const control = engineInfo && engineInfo.controls.find((c) => c.id === key);
    return h("span", {}, `${control ? control.name : key}: ${nice(value)}`);
  });
  const card = h("div", { id: "item-card" }), trim = draft ? trimScreen(job) : null;
  box.replaceChildren(
    h("h1", { id: "item-title" }, job.title),
    h("div", { className: "facts" }, h("span", {}, when(job.created)), ...(draft
      ? hasRecording(job) ? [h("span", {}, "Recording, not used yet"), h("span", {}, `Length: ${clock(job.seconds)}`)]
        : [h("span", {}, "Saved delivery, not used yet")]
      : [h("span", {}, job.engine_name), h("span", {}, `Voice: ${job.voice_name}`), ...dials])),
    draft ? trim.node : card,
    job.mode === "fresh" && job.status === "done" ? followPanel(job) : "",
    h("div", { id: "item-graph" }, job.why_not_shape ? h("div", { className: "note" }, job.why_not_shape) : null),
    acted ? "" : h("div", { className: "panel" },
      h("div", { className: "panel-head" }, h("h2", {}, "Text"),
        h("button", { type: "button", className: "quiet", onclick: doing(() => reuse(job)) }, "Use this text and settings again")),
      h("div", { className: "full-text" }, job.text)),
    h("div", { className: "buttons" },
      h("button", { type: "button", className: "quiet", onclick: doing(() => renameItem(id)) }, "Rename"),
      h("button", { type: "button", className: "quiet danger", onclick: doing(() => deleteItem(id)) }, "Delete")));
  show("item", id);
  if (job.mode === "fresh" && job.status === "done") watchDrawings($("item-graph"));
  if (draft) await trim.ready();
  else placeCard(card, job);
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

function deletedText(job) {
  const recorded = hasRecording(job);
  if (job.status === "draft") return `${recorded ? "The recording" : "This item"} moves to the Recycle Bin.`;
  const acted = job.kind === "act", mine = acted && recorded ? "your recording and " : "";
  const also = [(job.shaped_files || []).length && "the shaped ones", (job.versions || []).length && "the saved versions"]
    .filter(Boolean);
  const rest = job.status !== "done" ? `its finished ${acted ? "parts" : "sentences"}`
    : also.length ? `its sound files, also ${also.join(" and ")},` : "its sound file";
  return `It leaves your history, and ${mine}${rest} move${!mine && rest === "its sound file" ? "s" : ""} to the Recycle Bin.`;
}
async function deleteItem(id) {
  const job = history.find((one) => one.id === id);
  if (job.status === "running") throw new Error("This is still being made. Press Stop first.");
  const sure = await ask({ title: `Delete “${job.title}”?`, yes: "Delete",
    text: deletedText(job) });
  if (!sure) return;
  // Let go of this item's sound only; Windows will not delete a file that is being played.
  const players = [...document.querySelectorAll("audio")].filter((one) => one.src.includes(`/jobs/${id}/`));
  const sources = players.map((one) => one.src);
  players.forEach((one) => { one.pause(); one.removeAttribute("src"); one.load(); });
  try { await api(`/api/jobs/${id}`, { method: "DELETE" }); }
  catch (error) { players.forEach((one, n) => { one.src = sources[n]; }); throw error; }
  choices.delete(id);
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

const tooShort = (voice, min = engine().min_sample_seconds) => voice.seconds <= min;
const filterNow = () => usableFilter(prefs.filter, voices);
function voiceOption(voice, min) {
  const why = voice.seconds === 0 ? " (can't be read)" : tooShort(voice, min) ? " (too short)" : "";
  return h("option", { value: voice.id, disabled: Boolean(why) }, voice.name + why);
}
function drawFilters() {
  const filter = filterNow(), any = voices.some((voice) => voice.info);
  const choices = { category: [["", "All categories"], ...categoriesOf(voices).map((name) => [name, name])],
    gender: [["", "Any"], ["Female", "Female"], ["Male", "Male"]] };
  for (const place of ["speak", "clone", "act"]) {
    if (!$(`${place}-filters`)) continue; // Act it out has these only while a recording is open
    $(`${place}-filters`).hidden = !any;
    for (const [kind, list] of Object.entries(choices)) {
      const select = $(`${place}-${kind}`);
      select.replaceChildren(...list.map(([value, label]) => h("option", { value }, label)));
      select.value = filter[kind];
    }
  }
}
function setFilter(kind, value) {
  prefs.filter = { ...filterNow(), [kind]: value };
  savePrefs();
  drawVoices();
}
function voiceOptions(chosen, min) {
  const { pinned, groups } = pickerList(voices, filterNow(), chosen);
  const option = (voice) => voiceOption(voice, min);
  const options = [h("option", { value: BUILT_IN }, "Built-in voice")];
  if (!groups) options.push(...voices.map(option));
  else {
    if (pinned) options.unshift(option(pinned));
    if (!groups.length) options.push(h("option", { disabled: true }, "No voices match these filters"));
    options.push(...groups.map((group) => h("optgroup", { label: group.label }, ...group.voices.map(option))));
  }
  return options;
}
function drawVoicePicker() {
  $("voice").replaceChildren(...voiceOptions(prefs.voice, engine().min_sample_seconds));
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
  const info = (voices.find((voice) => voice.id === prefs.voice) || {}).info;
  const about = info ? [info.description, info.accent && `Accent: ${info.accent}`].filter(Boolean).join(" · ") : "";
  $("voice-about").textContent = about;
  $("voice-about").hidden = !about;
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
    prefs.filter = null; // or the new voice could be hidden from the list just below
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
function voiceText(voice) {
  const info = voice.info || {};
  const length = voice.seconds ? `${voice.seconds.toFixed(1)} seconds` : "This file can't be read";
  const box = h("div", {}, voice.name, h("small", {}, [length, info.category, info.accent].filter(Boolean).join(" · ")));
  if (info.description) box.append(h("small", {}, info.description));
  if (info.tags && info.tags.length) box.append(h("span", { className: "voice-tags" },
    ...info.tags.map((tag) => h("span", { className: "voice-tag" }, tag))));
  const credits = [["Source", info.source], ["Licence", info.licence], ["Credit", info.credit]].filter(([, value]) => value);
  if (credits.length) box.append(h("details", {}, h("summary", {}, "Source and credit"),
    ...credits.map(([label, value]) => h("small", {}, `${label}: ${value}`))));
  return box;
}
function drawVoices() {
  drawFilters();
  const filter = filterNow(), shown = voices.filter((voice) => matches(voice, filter));
  $("voices").replaceChildren(...shown.map((voice) => h("div", { className: "voice" },
    voiceText(voice),
    h("button", { type: "button", className: "quiet", "data-sample": voice.id, disabled: !voice.seconds,
      onclick: () => playSample(voice.id) }, "Listen"),
    h("button", { type: "button", className: "quiet", onclick: doing(() => renameVoice(voice)) }, "Rename"),
    h("button", { type: "button", className: "quiet danger", onclick: doing(() => deleteVoice(voice)) }, "Delete"))));
  if (!voices.length) $("voices").append(h("p", { className: "hint" }, "No voices yet."));
  else if (!shown.length) $("voices").append(h("p", { className: "hint" },
    "No voices match these filters. Choose “All categories” and “Any” to see them all."));
  $("voice-count").hidden = !voices.some((voice) => voice.info);
  $("voice-count").textContent = `${shown.length} of ${plural(voices.length, "voice")}`;
  drawVoicePicker();
  drawActVoice();
}
async function renameVoice(voice) {
  const name = await ask({ title: `Rename “${voice.name}”?`, text: "This renames the sample file in your voices folder.",
    input: voice.name, yes: "Rename" });
  if (name === null) return;
  stopSample();
  const answer = await post(`/api/voices/${encodeURIComponent(voice.id)}/rename`, { name });
  if (prefs.voice === voice.id) { prefs.voice = answer.voice; savePrefs(); }
  if (prefs.actVoice === voice.id) { prefs.actVoice = answer.voice; savePrefs(); }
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
  drawGo();
  if (view === "item" && itemDetail && itemDetail.id === openItem) {
    const open = history.find((one) => one.id === openItem);
    if (!open) return;
    if (open.status !== itemDetail.status) { // for example it has just finished: the page has other parts now
      itemDetail.status = open.status;
      doing(() => buildItem(open.id))();
    } else if ($("item-card")) placeCard($("item-card"), open);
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
  actInfo = answer.act;
  prefs = answer.prefs && typeof answer.prefs === "object" ? answer.prefs : {};
  setProgress(answer.progress);
  setTheme(["light", "dark"].includes(prefs.theme) ? prefs.theme : "auto");
  $("text").value = prefs.draft || "";

  document.querySelectorAll("[data-theme-choice]").forEach((button) => button.addEventListener("click", () => {
    prefs.theme = button.dataset.themeChoice; setTheme(prefs.theme); savePrefs();
  }));
  $("nav-speak").addEventListener("click", () => show("speak"));
  $("nav-act").addEventListener("click", () => { if (view !== "act") { buildAct(); stopAllSound(); } show("act"); });
  $("nav-clone").addEventListener("click", () => show("clone"));
  $("text").addEventListener("input", () => { prefs.draft = $("text").value; savePrefs(); makePlan(); });
  $("voice").addEventListener("change", () => { sample.pause(); prefs.voice = $("voice").value; savePrefs(); drawVoicePicker(); });
  for (const place of ["speak", "clone"]) for (const kind of ["category", "gender"])
    $(`${place}-${kind}`).addEventListener("change", (event) => setFilter(kind, event.target.value));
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
    const other = $("act-drop");
    if (other) other.classList.toggle("over", name === "dragover" && other.contains(event.target));
    if (name === "drop" && view === "act") bringIn(event.dataTransfer.files[0]);
  });

  if (progress) currentJob = progress.id;
  buildAct();
  if (navigator.mediaDevices) navigator.mediaDevices.addEventListener("devicechange", listMicrophones);
  show("speak");
  drawEngine();
  drawVoices();
  drawCards();
  connect();
}
start().catch((error) => { $("gone").hidden = false; $("gone").querySelector("p").textContent = error.message; });
