"use strict";
/* Act it out: record (or bring in) a performance, choose the part to keep, and put it in another voice.
   app.js, loaded after this file, gives h(), api() and the rest; graph.js draws the voice picture. */

/* ---------- recording: pure functions ---------- */
const LONGEST_RECORDING = 600, SHORTEST_PART = 1.05; // the app wants at least 1 s; this survives rounding

/* Blocks of samples from -1 to 1 -> the bytes of a 16-bit mono WAV file. */
function wavBytes(blocks, rate) {
  const count = blocks.reduce((sum, block) => sum + block.length, 0);
  const view = new DataView(new ArrayBuffer(44 + count * 2));
  const text = (at, value) => [...value].forEach((letter, i) => view.setUint8(at + i, letter.charCodeAt(0)));
  text(0, "RIFF"); view.setUint32(4, 36 + count * 2, true); text(8, "WAVE");
  text(12, "fmt "); view.setUint32(16, 16, true); view.setUint16(20, 1, true); view.setUint16(22, 1, true);
  view.setUint32(24, rate, true); view.setUint32(28, rate * 2, true); view.setUint16(32, 2, true); view.setUint16(34, 16, true);
  text(36, "data"); view.setUint32(40, count * 2, true);
  let at = 44;
  for (const block of blocks) for (const value of block) {
    view.setInt16(at, Math.max(-32768, Math.min(32767, Math.round(value * 32768))), true);
    at += 2;
  }
  return view.buffer;
}

/* Move one end of the chosen part. At least a second stays between the ends. */
function moveEnd(part, which, time, seconds) {
  let [begin, end] = part;
  if (which === 0) begin = Math.max(0, Math.min(time, end - SHORTEST_PART));
  else end = Math.min(seconds, Math.max(time, begin + SHORTEST_PART));
  return [Math.round(Math.max(0, begin) * 100) / 100, Math.min(seconds, Math.round(end * 100) / 100)];
}

function microphoneProblem(name) {
  if (name === "NotAllowedError" || name === "SecurityError") return "The app is not allowed to use the microphone. " +
    "Click the lock or settings icon at the top of the window and allow the microphone, and check that it is switched on " +
    "in Windows Settings > Privacy > Microphone. Then press Record again.";
  if (name === "NotFoundError" || name === "OverconstrainedError") return "No microphone was found. Plug one in and try again, or bring in a WAV or MP3 file.";
  if (name === "NotReadableError" || name === "AbortError") return "The microphone is busy or could not be started. Close other programs that are using it, then try again.";
  return "Recording could not be started. You can bring in a WAV or MP3 file instead.";
}
/* ---------- end of recording functions ---------- */

/* ---------- acting: pure functions ---------- */
const START_STRENGTH = 50;

/* Were the markers moved after the words were written? Less than a twentieth of a second is not a move:
   the app treats it as the same stretch and would change nothing. */
const markersMoved = (part, perf) => Boolean(perf) && perf.status === "ready" &&
  (Math.abs(part[0] - perf.from) >= 0.05 || Math.abs(part[1] - perf.to) >= 0.05);

const listeningText = (done, total, typed) => total
  ? `Listening to your recording, part ${Math.min(done + 1, total)} of ${total}`
  : typed ? "Placing your words…" : "Listening to your recording…";

/* Why "Say it in this voice" cannot be pressed now, or "" when it can. */
function whyNotSay({ running, problem, perf, moved, unapplied, busy, canListen }) {
  if (running) return "Wait for the current speech to finish, or press Stop.";
  if (problem) return problem;
  if (!perf) return "Your words are not ready yet.";
  if (perf.status === "listening") return "Wait until your words are written down.";
  const words = perf.status === "ready" && perf.sentences.length;
  if (moved) return canListen ? "The markers are not where they were when your words were written. Press “Write down my words” again first."
    : "The markers are not where they were when your words were written. Press “Use these words” again first.";
  if (unapplied) return "You changed the words. Press “Use these words” first.";
  if (!words) return canListen ? "Write down your words first." : "Type your words and press “Use these words” first.";
  return busy ? "Wait a moment…" : "";
}

/* One request at a time, and only the newest value: a slider moved quickly never makes a pile of requests.
   send(value, newer) handles its own problems; newer() is true when another value is already waiting. */
function latestOnly(send) {
  let next, waits = false, now, running = null;
  const run = async () => {
    while (waits) {
      waits = false;
      now = next;
      try { await send(now, () => waits); } catch { /* send reports it */ }
    }
    now = undefined;
    running = null;
  };
  return {
    push(value) { next = value; waits = true; return running || (running = run()); },
    idle: () => running || Promise.resolve(),
    wanted: () => waits ? next : now,
  };
}

/* The model's dials: as set on the Speak page, or the usual ones. */
const engineSettings = (engine, dials) => Object.fromEntries(engine.controls.map((control) =>
  [control.id, ((dials || {})[engine.id] || {})[control.id] ?? control.default]));
/* ---------- end of acting functions ---------- */

let actInfo = { problem: "", min_sample_seconds: 0 };
let take = null;      // the recording being made now
let unsent = null;    // a recording that could not be handed over yet: {blob, name}
const choices = new Map(); // item id -> what was chosen on its draft, while the app is open
const known = new Map();   // item id -> {fresh, recording}: what the history list does not say
const versions = new Map(); // item id -> which sound it has now, so that an old one is never played
const followers = new Map(); // item id -> the sender of its strength slider
let trimmer = null;   // the trim screen that is open

/* ----- the Act it out page ----- */
function buildAct() {
  const view = $("view-act");
  const intro = [h("h1", {}, "Act it out"),
    h("p", {}, "Say the line your way. The app keeps how you said it and changes who says it."),
    h("p", { className: "hint" }, "What stays yours: how you said it, which is your pace, pauses, melody, loudness and emphasis. " +
      "Your words are written down and the chosen voice says them fresh, so none of your sound is in the result."),
    h("p", { className: "hint" }, "If you tick “Keep my accent and pronunciation”, your recording itself is used, so your accent " +
      "and pronunciation stay too and the result sounds more like you. What changes either way: the voice."),
    h("p", { className: "hint" }, "Whispers, laughs and breathiness are not copied when the chosen voice says your words fresh.")];
  const saved = h("div", { className: "panel" },
    h("div", { className: "panel-head" }, h("h2", { id: "deliveries-title", tabIndex: -1 }, "Saved deliveries")),
    h("div", { id: "deliveries" }));
  if (actInfo.problem) { view.replaceChildren(...intro, h("div", { className: "note" }, actInfo.problem), saved); return; }

  const can = Boolean(navigator.mediaDevices && navigator.mediaDevices.getUserMedia && window.AudioWorkletNode);
  const record = h("button", { type: "button", className: "main big", id: "record", disabled: !can,
    onclick: () => take ? finishTake() : startTake() }, "Record");
  const meter = h("div", { className: "meter", "aria-hidden": "true" }, h("div", { id: "level" }));
  const mics = h("select", { id: "microphone" });
  mics.addEventListener("change", () => { prefs.microphone = mics.value; savePrefs(); });
  const file = h("input", { type: "file", accept: ".wav,.mp3,audio/wav,audio/mpeg", hidden: true });
  const drop = h("div", { className: "drop", id: "act-drop", tabIndex: 0, role: "button", "aria-label": "Choose a WAV or MP3 file" },
    h("strong", {}, "Or bring in a WAV or MP3"), h("span", {}, "Drag it here, or click to choose one. Up to 10 minutes."));
  drop.addEventListener("click", () => file.click());
  drop.addEventListener("keydown", (event) => { if (["Enter", " "].includes(event.key)) { event.preventDefault(); file.click(); } });
  file.addEventListener("change", () => { bringIn(file.files[0]); file.value = ""; });
  view.replaceChildren(...intro,
    h("div", { className: "panel recorder" },
      can ? null : h("div", { className: "note" }, "Recording is not available here. You can still bring in a WAV or MP3 file."),
      h("div", { className: "record-row" }, record, meter, h("span", { id: "record-time" }, "0:00")),
      h("label", { className: "picker", id: "microphones", hidden: true }, h("span", {}, "Microphone"), mics),
      h("div", { id: "record-message", "aria-live": "polite" })),
    h("div", { className: "panel" }, drop, file), saved);
  if (unsent) offerAgain("Your last recording has not been kept yet.");
  if (can) listMicrophones();
}

async function listMicrophones() {
  if (!$("microphone")) return;
  const found = (await navigator.mediaDevices.enumerateDevices().catch(() => []))
    .filter((one) => one.kind === "audioinput" && one.deviceId && !["default", "communications"].includes(one.deviceId));
  $("microphones").hidden = found.length < 2;
  $("microphone").replaceChildren(h("option", { value: "" }, "The one Windows uses"),
    ...found.map((one, n) => h("option", { value: one.deviceId }, one.label || `Microphone ${n + 1}`)));
  $("microphone").value = found.some((one) => one.deviceId === prefs.microphone) ? prefs.microphone : "";
}

function recordMessage(text, look = "bad", ...more) {
  const box = $("record-message");
  if (box) box.replaceChildren(...(text ? [h("div", { className: `note ${look}` }, text, ...more)] : []));
  else if (text) toast(text);
}

// Closing the window in the middle of a recording would lose it, so let the browser ask first.
window.addEventListener("beforeunload", (event) => { if (take || unsent) event.preventDefault(); });

let starting = false;
async function startTake() {
  if (starting || take) return;
  starting = true;
  recordMessage("");
  stopAllSound();
  let stream, context;
  try {
    const wanted = prefs.microphone && $("microphone") && $("microphone").value;
    // Automatic levelling would erase the loudness the user wants to keep.
    const audio = { echoCancellation: false, noiseSuppression: false, autoGainControl: false, channelCount: 1 };
    try { stream = await navigator.mediaDevices.getUserMedia({ audio: wanted ? { ...audio, deviceId: { exact: wanted } } : audio }); }
    catch (error) {
      if (!wanted || !["OverconstrainedError", "NotFoundError"].includes(error.name)) throw error;
      stream = await navigator.mediaDevices.getUserMedia({ audio });
    }
    if (view !== "act") { stream.getTracks().forEach((track) => track.stop()); return; }
    context = new AudioContext();
    await context.audioWorklet.addModule("/web/recorder.js");
    if (view !== "act") { stream.getTracks().forEach((track) => track.stop()); context.close(); return; }
    const node = new AudioWorkletNode(context, "recorder", { numberOfInputs: 1, numberOfOutputs: 1 });
    const mine = take = { stream, context, node, blocks: [], count: 0, rate: context.sampleRate, level: 0 };
    node.port.onmessage = (event) => {
      if (event.data === "done") { if (mine.flushed) mine.flushed(); return; }
      if (mine.full) return;
      const room = LONGEST_RECORDING * mine.rate - mine.count;
      const block = event.data.length > room ? event.data.subarray(0, room) : event.data;
      mine.blocks.push(block);
      mine.count += block.length;
      let loud = 0;
      for (const value of block) loud = Math.max(loud, Math.abs(value));
      mine.level = loud;
      showTake(mine);
      if (mine.count >= LONGEST_RECORDING * mine.rate) {
        mine.full = true;
        finishTake("The recording stopped by itself at 10 minutes, which is the longest it can be.");
      }
    };
    context.createMediaStreamSource(stream).connect(node).connect(context.destination);
    stream.getAudioTracks()[0].addEventListener("ended", () => {
      if (take === mine) finishTake("The microphone was disconnected. What was recorded until then is kept.");
    });
    if (context.state === "suspended") await context.resume();
    $("record").textContent = "Stop";
    $("record").classList.add("recording");
    listMicrophones(); // names are known once permission is given
  } catch (error) {
    if (stream) stream.getTracks().forEach((track) => track.stop());
    if (context) context.close();
    take = null;
    recordMessage(microphoneProblem(error.name));
  } finally { starting = false; }
}

function showTake(mine) {
  if (!$("level") || take !== mine) return;
  $("level").style.width = `${Math.min(100, Math.sqrt(mine.level) * 100)}%`;
  $("record-time").textContent = clock(mine.count / mine.rate);
}

/* Stop the microphone and hand over what was recorded. Also used when the page is left in the middle. */
async function finishTake(why = "") {
  const mine = take;
  if (!mine || mine.stopping) return;
  mine.stopping = true;
  await new Promise((resolve) => {
    mine.flushed = resolve;
    setTimeout(resolve, 500);
    mine.node.port.postMessage("flush");
  });
  mine.stream.getTracks().forEach((track) => track.stop());
  mine.context.close();
  take = null;
  if ($("record")) {
    $("record").textContent = "Record";
    $("record").classList.remove("recording");
    $("level").style.width = "0";
    $("record-time").textContent = "0:00";
  }
  if (why) toast(why);
  if (mine.count) await handOver({ blob: new Blob([wavBytes(mine.blocks, mine.rate)], { type: "audio/wav" }), name: "" });
}

function bringIn(file) {
  if (!file) return;
  if (take) return recordMessage("Press Stop first, then bring in the file.");
  handOver({ blob: file, name: file.name });
}

/* Upload at once; it becomes a draft item in the history. */
async function handOver(recording) {
  const form = new FormData();
  form.append("name", recording.name);
  form.append("file", recording.blob, recording.name || "recording.wav");
  const here = view === "act";
  if (here) recordMessage("Keeping your recording…", "good");
  let made;
  try { made = await api("/api/recordings", { method: "POST", body: form }); }
  catch (error) {
    // A file is still on the disk, but a take from the microphone exists only here. Keep it if trying again can help;
    // the app's own refusals ("silent", "too short") would only be repeated.
    const retry = !recording.name && !(error.status < 500);
    if (retry) unsent = recording;
    else if (unsent === recording) unsent = null;
    if (retry) offerAgain(error.message);
    else recordMessage(error.message);
    if (view !== "act") toast(`The recording was not kept: ${error.message}${retry ? " Open Act it out to try again." : ""}`);
    return;
  }
  if (unsent === recording) unsent = null;
  recordMessage("");
  if (unsent) offerAgain("An earlier recording has not been kept yet.");
  await refresh();
  if (here && view === "act" && !unsent) await showItem(made.id);
  else toast("Your recording is kept in the history.");
}
function offerAgain(why) {
  recordMessage(`${why} `, "bad", h("button", { type: "button", className: "quiet", onclick: () => handOver(unsent) }, "Try again"));
}

/* ----- a recording that is not used yet: choose the part, the words, the voice, and go ----- */
function closeTrim() {
  if (!trimmer) return;
  clearInterval(trimmer.ticker);
  clearTimeout(trimmer.timer);
  clearTimeout(trimmer.poll);
  trimmer.watch.disconnect();
  if (trimmer.audio) trimmer.audio.pause();
  trimmer = null;
}

/* The model chosen for this item. */
const actEngine = (choice) => engines.find((one) => one.id === (choice.engine || prefs.actEngine || actInfo.engine)) || engines[0];

function trimScreen(job) {
  const choice = choices.get(job.id) || { part: job.trim.slice(), touched: false, close: job.close, keep: false,
    strength: actInfo.start_strength ?? START_STRENGTH, engine: "", text: null };
  choices.set(job.id, choice);
  const mine = job.has_recording !== false;
  if (!mine) choice.keep = false;
  const T = trimmer = { job, choice, mine, seconds: job.seconds, sound: null, perf: null, working: false, graphKey: "" };
  const button = (label, onclick, look = "quiet") => h("button", { type: "button", className: look, onclick }, label);

  /* the recording and its two markers */
  let recordingPanel = null;
  if (mine) {
    const audio = T.audio = h("audio", { preload: "auto", src: `/api/jobs/${job.id}/recording/sound` });
    T.play = button("Play", () => audio.paused ? playPart() : audio.pause());
    T.svg = svg("svg", { class: "graph trim", height: HEIGHT });
    T.chosen = h("p", { className: "hint" });
    recordingPanel = h("div", { className: "panel" },
      h("div", { className: "panel-head" }, h("h2", {}, "Your recording")),
      h("p", { className: "hint" }, "The line shows higher and lower; the soft shape shows louder and softer. " +
        "Drag the two markers to choose where to start and end."),
      h("div", { className: "graph-wrap" }, T.svg),
      h("div", { className: "tools" }, T.play, button("Record again", doing(recordAgain)), T.chosen), audio);
    for (const name of ["play", "pause", "ended"]) audio.addEventListener(name, () => {
      if (name !== "play" && !audio.paused && !audio.ended) return;
      T.play.textContent = audio.paused ? "Play" : "Stop";
      clearInterval(T.ticker);
      if (!audio.paused) T.ticker = setInterval(watchPart, 40);
      else moveHead(-10);
    });
  }

  /* the tick box */
  const keep = h("input", { type: "checkbox", id: "keep-accent", checked: choice.keep,
    onchange: () => { choice.keep = keep.checked; drawActVoice(); drawDraft(); estimate(); } });
  keep.setAttribute("aria-describedby", "keep-hint");
  const keepPanel = !mine ? null : h("div", { className: "panel keep" },
    h("label", { className: "check" }, keep, "Keep my accent and pronunciation"),
    h("p", { className: "hint", id: "keep-hint" }, "Uses your recording itself, so the result will sound more like you."));

  /* my words and delivery */
  T.status = h("p", { className: "status", tabIndex: -1, "aria-live": "polite" });
  T.notes = h("div", { "aria-live": "polite" });
  T.write = button("Write down my words", doing(writeAgain), "main");
  T.box = h("textarea", { className: "my-words", id: "my-words", spellcheck: false, writingsuggestions: "false", rows: 5 });
  T.box.addEventListener("input", () => {
    choice.text = T.box.value === (T.perf && T.perf.text || "") ? null : T.box.value;
    drawDraft();
  });
  T.use = button("Use these words", doing(() => writeWords(T.box.value)), "main");
  T.box.readOnly = !mine; // a delivery kept without its recording can't take other words
  T.words = h("div", {}, h("label", { className: "field-label", htmlFor: "my-words" }, "Your words"), T.box,
    h("p", { className: "hint" }, mine ? "You can correct the words. Changing them keeps your melody."
      : "This is a saved delivery, so its words stay as they are. You can still change the graph and the voice."),
    h("div", { className: "buttons" }, T.use));
  T.graphBox = h("div", {});
  T.smooth = h("input", { type: "range", id: "smoother", min: 0, max: 100, step: 5 });
  T.smoothText = h("output", {});
  T.smoothing = latestOnly((value) => sendSmooth(T, value));
  T.smooth.addEventListener("input", () => { T.smoothText.textContent = `${T.smooth.value}%`; });
  T.smooth.addEventListener("change", () => T.smoothing.push(Number(T.smooth.value)));
  T.save = button("Save this delivery", doing(saveDelivery));
  T.shapeTools = h("div", {},
    h("div", { className: "dial wide" }, h("label", { htmlFor: "smoother" }, "Smoother"), T.smooth, T.smoothText,
      h("p", { className: "hint" }, "Evens out small wobbles in the graph.")),
    h("div", { className: "buttons" }, T.save));
  T.wordsPanel = h("div", { className: "panel words-panel" },
    h("div", { className: "panel-head" }, h("h2", {}, "Your words and delivery")),
    T.status, T.notes, h("div", { className: "tools" }, T.write), T.words, T.graphBox, T.shapeTools);

  /* the voice, and for a fresh reading the model and how closely to follow */
  const close = h("input", { type: "checkbox", checked: choice.close, onchange: () => { choice.close = close.checked; } });
  const picker = h("select", { id: "act-voice" });
  picker.addEventListener("change", () => { prefs.actVoice = picker.value; savePrefs(); drawActVoice(); });
  T.listen = h("button", { type: "button", className: "quiet", onclick: () => playSample(T.listen.dataset.sample) }, "Listen");
  const filter = (kind, label) => {
    const select = h("select", { id: `act-${kind}` });
    select.addEventListener("change", () => setFilter(kind, select.value));
    return h("label", { className: "picker" }, h("span", {}, label), select);
  };
  T.models = h("div", { className: "switch", role: "radiogroup", "aria-label": "Model" }, ...engines.map((one) =>
    h("button", { type: "button", role: "radio", title: one.summary, onclick: () => {
      choice.engine = one.id;
      drawActVoice();
      drawDraft();
      estimate();
    } }, one.name)));
  const strength = h("input", { type: "range", id: "draft-strength", min: 0, max: 100, step: 5 });
  strength.value = choice.strength;
  const strengthText = h("output", {}, `${choice.strength}%`);
  strength.addEventListener("input", () => { choice.strength = Number(strength.value); strengthText.textContent = `${choice.strength}%`; });
  T.closeBox = h("div", {}, h("label", { className: "check" }, close, "Follow my melody and loudness closely"),
    h("p", { className: "hint" }, "Turn this off if the result sounds unnatural."));
  T.freshBox = h("div", {}, h("div", { className: "tools" }, h("span", { className: "picker" }, "Model"), T.models),
    actInfo.engine && engines.length > 1 ? h("p", { className: "hint" },
      `${engines.find((one) => one.id === actInfo.engine).name} sounds most like the chosen voice here, but takes longer.`) : null,
    followDial("draft-strength", strength, strengthText));
  T.estimate = h("p", { className: "line", "aria-live": "polite" });
  T.go = button("Change the voice", doing(convert), "main");
  T.why = h("p", { className: "hint", id: "why-not", "aria-live": "polite" });
  T.go.setAttribute("aria-describedby", "why-not");
  T.plainNote = h("p", { className: "notice whispers" }, "Whispers, laughs and breathiness are not copied.");
  T.changer = actInfo.problem ? h("div", { className: "note" }, actInfo.problem) : null;

  const root = h("div", {},
    ...job.notes.map((note) => h("div", { className: "note" }, note)),
    T.changer, recordingPanel, keepPanel, T.wordsPanel,
    h("div", { className: "panel" },
      h("div", { className: "tools" }, h("label", { className: "picker" }, h("span", {}, "Voice"), picker), T.listen),
      h("div", { className: "filters", id: "act-filters", hidden: true }, filter("category", "Category"), filter("gender", "Gender")),
      T.closeBox, T.freshBox, T.estimate,
      h("div", { className: "buttons" }, T.go), T.why),
    T.plainNote);
  T.watch = new ResizeObserver(() => { if (T.sound && T.svg.parentElement.clientWidth !== T.width) drawTrim(); });
  return { node: root, ready: async () => { // once the page is on screen, so that widths are known
    if (trimmer !== T) return;
    if (mine) T.watch.observe(T.svg.parentElement);
    drawFilters();
    drawActVoice();
    drawDraft();
    estimate();
    await Promise.all([loadPerformance(T), !mine ? null : api(`/api/jobs/${job.id}/recording`).then((sound) => {
      if (trimmer !== T) return;
      T.sound = sound;
      drawTrim();
    })]);
  } };
}

/* The slider that says how closely the new voice follows me, on a draft and on a finished item. */
function followDial(id, slider, output) {
  slider.setAttribute("aria-describedby", `${id}-ends`);
  return h("div", { className: "dial follow" }, h("label", { htmlFor: id }, "How closely to follow my delivery"), slider, output,
    h("p", { className: "hint ends", id: `${id}-ends` }, h("span", {}, "0: The voice's own reading"),
      h("span", {}, "100: As close to you as it goes")));
}

function drawActVoice() {
  const T = trimmer;
  if (!T || !$("act-voice")) return;
  const min = T.choice.keep ? actInfo.min_sample_seconds : actEngine(T.choice).min_sample_seconds;
  const wanted = voices.find((voice) => voice.id === prefs.actVoice);
  const chosen = wanted && wanted.seconds > min ? wanted.id : BUILT_IN;
  $("act-voice").replaceChildren(...voiceOptions(chosen, min));
  $("act-voice").value = chosen;
  T.voice = chosen;
  T.listen.dataset.sample = chosen;
  T.listen.disabled = chosen === BUILT_IN;
  showSampleButtons();
}

const canListen = (T) => T.perf ? T.perf.can_listen !== false : actInfo.can_listen !== false;

function drawGo() {
  const T = trimmer;
  if (!T) return;
  let why;
  if (T.choice.keep) why = progress ? "Wait for the current speech to finish, or press Stop." : actInfo.problem;
  else why = whyNotSay({ running: Boolean(progress), problem: actEngine(T.choice).problem, perf: T.perf,
    moved: T.mine && markersMoved(T.choice.part, T.perf), unapplied: T.choice.text !== null, busy: T.working,
    canListen: canListen(T) });
  T.go.textContent = T.choice.keep ? "Change the voice" : "Say it in this voice";
  T.go.disabled = Boolean(why) || Boolean(T.sending);
  T.go.title = why || "";
  const shown = T.choice.keep ? "" : why || "";
  if (T.why.textContent !== shown) T.why.textContent = shown; // or it would be read out again and again
}

/* Show what belongs to the draft as it is now. Nothing is rebuilt that holds the keyboard. */
function drawDraft() {
  const T = trimmer;
  if (!T) return;
  const { choice, perf } = T, engine = actEngine(choice), listener = canListen(T);
  T.wordsPanel.hidden = T.freshBox.hidden = T.plainNote.hidden = choice.keep;
  T.closeBox.hidden = !choice.keep;
  if (T.changer) T.changer.hidden = !choice.keep;
  [...T.models.children].forEach((button, i) => {
    const on = engines[i] === engine;
    button.className = on ? "on" : "";
    button.setAttribute("aria-checked", String(on));
  });

  const status = perf ? perf.status : "";
  const listening = status === "listening", ready = status === "ready";
  const moved = T.mine && markersMoved(choice.part, perf);
  const words = ready && perf.sentences.length > 0;
  const typing = ready || status === "problem" || (Boolean(perf) && !listener && !listening); // never lose typed words
  const say = listening ? listeningText(perf.done, perf.total, typeof (choice.pending || {}).text === "string") : !perf ? "Opening…" : T.working ? "One moment…" : "";
  if (!T.failed) { // a message with its "Try again" button stays until that is pressed
    if (T.status.textContent !== say) T.status.textContent = say;
    T.status.hidden = !say;
  }

  const notes = [];
  if (status === "problem" || (perf && perf.problem)) notes.push(["bad", perf.problem || "Your words could not be written down."]);
  if (perf && !listener && T.mine) notes.push(["", "The offline listener is not available, so please type what you said."]);
  else if (ready && !words && !perf.text) notes.push(["", "No words were heard there. You can type them, then press “Use these words”."]);
  if (words && !perf.sure) notes.push(["", "The places of the words are guesses, so your rhythm is followed less closely."]);
  if (moved) notes.push(["", "The markers are not where they were when your words were written. " +
    (listener ? "Press “Write down my words” again." : "Press “Use these words” to place them again.")]);
  const key = JSON.stringify(notes);
  if (T.noteKey !== key) {
    T.noteKey = key;
    T.notes.replaceChildren(...notes.map(([look, text]) => h("div", { className: `note ${look}` }, text)));
  }

  T.write.hidden = !(T.mine && listener && perf && (status === "none" || status === "problem" || moved || (ready && !words)));
  T.write.disabled = T.working;
  T.words.hidden = !typing;
  if (typing) {
    const text = choice.text ?? perf.text ?? "";
    if (T.box.value !== text) T.box.value = text;
  }
  // Without the listener, new markers can only be used by placing the same words again.
  T.use.hidden = !((choice.text !== null && !(moved && listener)) || (moved && (!listener || Boolean(perf.problem))));
  T.use.disabled = T.working || !T.box.value.trim();

  drawPerformanceGraph(words && !listening);
  T.shapeTools.hidden = !words;
  if (words && T.smoothing.wanted() === undefined) {
    T.smooth.value = perf.smooth;
    T.smoothText.textContent = `${T.smooth.value}%`;
  }
  T.save.disabled = moved || choice.text !== null || T.working;
  T.save.title = T.save.disabled ? "Finish the words first." : "";
  drawGo();
}

function drawPerformanceGraph(wanted) {
  const T = trimmer, { job, perf } = T;
  const key = wanted ? JSON.stringify([perf.from, perf.to, perf.sentences.map((one) => [one.n, one.text])]) : "";
  if (key === T.graphKey && (!key || shaper)) return;
  T.graphKey = key;
  closeGraph();
  if (key) openGraph({ id: job.id, kind: "act", pieces: perf.sentences.map((one) => ({ ...one })) }, T.graphBox,
    { base: `/api/jobs/${job.id}/performance`, before: true, sound: T.mine });
}

/* What the app has of my words. While it is still listening, ask again in half a second. */
async function loadPerformance(T) {
  clearTimeout(T.poll);
  let perf;
  try { perf = await api(`/api/jobs/${T.job.id}/performance`); }
  catch (error) {
    if (trimmer !== T) return;
    if (T.perf) { T.poll = setTimeout(() => loadPerformance(T), 2000); return; }
    T.failed = true;
    T.status.hidden = false;
    T.status.replaceChildren(`${error.message} `, h("button", { type: "button", className: "quiet",
      onclick: () => { T.failed = false; drawDraft(); loadPerformance(T); } }, "Try again"));
    return;
  }
  if (trimmer === T) takePerformance(T, perf);
}

function takePerformance(T, perf) {
  clearTimeout(T.poll);
  T.perf = perf;
  T.failed = false;
  // Typed words stay "not used" until the app has really placed them: that work can still fail.
  const pending = T.choice.pending;
  if (pending && perf.status !== "listening") {
    if (perf.status === "ready" && (pending.text === null || T.choice.text === pending.text)) T.choice.text = null;
    delete T.choice.pending;
  }
  const held = document.activeElement === T.status;
  // After the app was closed, the markers go back to where the words were taken from.
  // A part that was chosen for another use of this recording stays; the page then says that the markers moved.
  const whole = T.job.trim[0] < 0.01 && T.job.trim[1] > T.seconds - 0.01;
  if (T.mine && !T.choice.touched && whole && perf.status !== "none") T.choice.part = [perf.from, perf.to];
  if (!T.mine) T.choice.part = [perf.from, perf.to];
  if (perf.status === "listening") T.poll = setTimeout(() => loadPerformance(T), 500);
  if (T.mine && T.x) drawEnds();
  drawDraft();
  if (held && T.status.hidden && !T.words.hidden) T.box.focus({ preventScroll: true });
  estimate();
}

/* text null: listen and write the words down. Otherwise: place these words. */
async function writeWords(text) {
  const T = trimmer;
  if (!T || T.working) return;
  const { job, choice } = T;
  T.working = true;
  drawDraft();
  try {
    await T.smoothing.idle();
    await flushGraph();
    if (trimmer !== T) return;
    if (T.audio) T.audio.pause();
    const [begin, end] = choice.part;
    const perf = await post(`/api/jobs/${job.id}/performance`, { begin, end, text });
    choice.pending = { text }; // kept with the item, so it is still known after leaving and coming back
    if (trimmer !== T) return;
    T.working = false;
    const held = document.activeElement;
    takePerformance(T, perf);
    // A button that has just gone must not take the keyboard with it.
    if ([T.use, T.write, T.status, document.body].includes(held))
      (perf.status === "listening" ? T.status : T.box).focus({ preventScroll: true });
  } finally {
    T.working = false;
    if (trimmer === T) drawDraft();
  }
}

async function writeAgain() {
  const T = trimmer;
  if (T.box.value.trim() && !T.words.hidden && !await ask({ title: "Write down your words again?", yes: "Write them down",
    text: "The words in the box are replaced. Drawings on sentences that change are lost." })) return;
  if (trimmer !== T) return;
  T.status.hidden = false;
  T.status.focus({ preventScroll: true });
  await writeWords(null);
}

async function sendSmooth(T, value) {
  try {
    await flushGraph();
    const perf = await post(`/api/jobs/${T.job.id}/performance/smooth`, { smooth: value });
    if (trimmer !== T) return;
    T.perf = perf;
    await reloadGraph();
  } catch (error) {
    toast(error.message);
    if (trimmer === T && T.perf) { T.smooth.value = T.perf.smooth; T.smoothText.textContent = `${T.perf.smooth}%`; }
  }
}

async function saveDelivery() {
  const T = trimmer;
  const name = await ask({ title: "Save this delivery", input: T.job.title, yes: "Save",
    text: "This keeps your words and the graph, without any sound, to use again with another voice." });
  if (!name || trimmer !== T) return;
  await T.smoothing.idle();
  await flushGraph();
  await post("/api/deliveries", { job: T.job.id, name });
  toast("Saved. You will find it on the Act it out page.");
}

function estimate() {
  const T = trimmer;
  if (!T) return;
  clearTimeout(T.timer);
  if (T.mine) T.chosen.textContent = `From ${tenth(T.choice.part[0])} to ${tenth(T.choice.part[1])}`;
  const path = () => {
    if (T.choice.keep) return `/api/jobs/${T.job.id}/estimate?begin=${T.choice.part[0]}&end=${T.choice.part[1]}`;
    if (!T.perf || T.perf.status !== "ready" || !T.perf.sentences.length) return "";
    return `/api/jobs/${T.job.id}/estimate?engine=${encodeURIComponent(actEngine(T.choice).id)}`;
  };
  const wanted = path();
  if (!wanted) { T.estimate.textContent = ""; return; }
  T.timer = setTimeout(doing(async () => {
    const answer = await api(wanted);
    if (trimmer !== T || wanted !== path()) return;
    T.estimate.textContent = `On this laptop it will take ${roughly(answer.seconds)}.` +
      (!answer.power.plugged_in && answer.seconds > LONG_JOB ? " The laptop is not plugged in." : "") +
      (answer.low_memory ? " Your laptop is low on free memory. Closing other programs first will help." : "");
  }), 300);
}
const tenth = (seconds) => `${Math.floor(seconds / 60)}:${(seconds % 60).toFixed(1).padStart(4, "0")}`;

/* The whole recording always fits the width, so both markers are in reach. */
function drawTrim() {
  const T = trimmer, width = T.width = T.svg.parentElement.clientWidth, inner = Math.max(1, width - 16);
  const x = (t) => 8 + t / T.seconds * inner;
  T.x = x;
  const picture = svg("g", { transform: "translate(8 0)" }, ...voicePicture(T.sound, inner, T.seconds, "you"));
  T.shade = [svg("rect", { class: "shade", y: 0, height: HEIGHT }), svg("rect", { class: "shade", y: 0, height: HEIGHT })];
  T.head = svg("line", { class: "head", y1: 0, y2: HEIGHT, x1: -10, x2: -10 });
  T.handles = ["Start", "End"].map((name, which) => {
    const handle = svg("g", { class: "handle", tabindex: 0, role: "slider", "aria-label": name, "aria-valuemin": 0,
      "aria-valuemax": T.seconds }, svg("line", { y1: 0, y2: HEIGHT }),
      svg("rect", { x: -7, y: which ? HEIGHT - 34 : 4, width: 14, height: 30, rx: 5 }));
    handle.addEventListener("keydown", (event) => {
      const by = event.shiftKey ? 1 : 0.1, at = T.choice.part[which];
      const to = { ArrowLeft: at - by, ArrowDown: at - by, ArrowRight: at + by, ArrowUp: at + by, Home: 0, End: T.seconds }[event.key];
      if (to === undefined) return;
      event.preventDefault();
      setEnd(which, to);
    });
    handle.addEventListener("pointerdown", (event) => {
      event.preventDefault();
      handle.focus();
      handle.setPointerCapture(event.pointerId);
    });
    handle.addEventListener("pointermove", (event) => {
      if (!handle.hasPointerCapture(event.pointerId)) return;
      setEnd(which, (event.clientX - T.svg.getBoundingClientRect().left - 8) / inner * T.seconds);
    });
    return handle;
  });
  T.svg.setAttribute("width", width);
  T.svg.replaceChildren(picture, ...T.shade, T.head, ...T.handles);
  drawEnds();
}
function drawEnds() {
  const T = trimmer;
  const [begin, end] = T.choice.part.map(T.x);
  T.shade[0].setAttribute("x", 0); T.shade[0].setAttribute("width", Math.max(0, begin));
  T.shade[1].setAttribute("x", end); T.shade[1].setAttribute("width", Math.max(0, T.width - end));
  T.handles.forEach((handle, which) => {
    handle.setAttribute("transform", `translate(${which ? end : begin} 0)`);
    handle.setAttribute("aria-valuenow", T.choice.part[which]);
    handle.setAttribute("aria-valuetext", tenth(T.choice.part[which]));
  });
}
function setEnd(which, time) {
  const T = trimmer;
  T.choice.part = moveEnd(T.choice.part, which, time, T.seconds);
  T.choice.touched = true;
  T.audio.pause();
  drawEnds();
  drawDraft();
  estimate();
}

/* Only the chosen part is played. */
function playPart() {
  const T = trimmer;
  T.audio.currentTime = T.choice.part[0];
  T.audio.play().catch((error) => { if (error.name !== "AbortError") toast("This recording can't be played."); });
}
function moveHead(x) {
  if (trimmer && trimmer.head) { trimmer.head.setAttribute("x1", x); trimmer.head.setAttribute("x2", x); }
}
function watchPart() {
  const T = trimmer;
  if (!T) return;
  if (T.audio.currentTime >= T.choice.part[1]) T.audio.pause();
  else if (T.x) moveHead(T.x(T.audio.currentTime));
}

async function recordAgain() {
  if (!await ask({ title: "Record again?", yes: "Record again",
    text: "This makes a new item. The recording you have now stays in your history." })) return;
  show("act");
  if ($("record") && !$("record").disabled) await startTake();
}

async function convert() {
  const T = trimmer, { job, choice } = T;
  T.sending = true;
  drawGo();
  try {
    if (T.audio) T.audio.pause();
    const body = { begin: choice.part[0], end: choice.part[1], voice: T.voice, close: choice.close, keep_accent: choice.keep };
    const engine = actEngine(choice);
    if (!choice.keep) {
      await T.smoothing.idle();
      await flushGraph(); // the graph as drawn is what gets used
      Object.assign(body, { engine: engine.id, settings: engineSettings(engine, prefs.dials), strength: choice.strength });
    }
    await post(`/api/jobs/${job.id}/convert`, body);
    if (!body.keep_accent) {
      prefs.actEngine = engine.id;
      savePrefs();
    }
    known.set(job.id, { fresh: !body.keep_accent, recording: T.mine });
    currentJob = job.id;
    await refresh();
  } catch (error) {
    T.sending = false;
    drawGo();
    throw error;
  }
}

/* ----- a finished fresh reading: how closely it follows me ----- */
function followPanel(job) {
  const wanted = followers.has(job.id) ? followers.get(job.id).wanted() : undefined;
  const slider = h("input", { type: "range", id: "strength", min: 0, max: 100, step: 5 });
  slider.value = wanted ?? job.strength;
  const output = h("output", {}, `${slider.value}%`);
  const status = h("p", { className: "status", id: "follow-status", "aria-live": "polite" },
    wanted === undefined ? "" : "Making the new sound…");
  slider.addEventListener("input", () => { output.textContent = `${slider.value}%`; });
  slider.addEventListener("change", () => {
    status.textContent = "Making the new sound…";
    follower(job.id).push(Number(slider.value));
  });
  const keep = h("button", { type: "button", className: "quiet", id: "save-version", onclick: doing(() => saveVersion(job.id)) },
    "Save this version");
  keep.disabled = Boolean(job.version_saved) || wanted !== undefined;
  return h("div", { className: "panel", id: "follow" },
    followDial("strength", slider, output), status,
    h("div", { className: "buttons" }, keep),
    h("p", { className: "hint" }, "Moving the slider changes what you hear here. Your first file stays as it is; " +
      "“Save this version” puts the sound at this strength in a new file."),
    h("p", { className: "hint", id: "drawn-note", hidden: !hasDrawing(job) },
      "“Save this version” keeps the slider’s sound without your drawing; “Save shaped version” includes it."),
    ...doubtNote(job),
    h("p", { className: "hint" }, "Whispers, laughs and breathiness are not copied."));
}

const hasDrawing = (job) => (job.pieces || []).some((piece) => piece.shaped);

/* The graph changes the moment something is drawn; once that is saved, the note under the slider follows. */
function watchDrawings(box) {
  new MutationObserver(() => savesDone().then(() => {
    const note = $("drawn-note");
    if (note && itemDetail) note.hidden = !hasDrawing(itemDetail);
  })).observe(box, { subtree: true, childList: true, attributes: true });
}

/* Sentences where the words still did not come out as written, even after being made again. */
function doubtNote(job) {
  const doubtful = job.doubtful || [];
  if (!doubtful.length) return [];
  const lines = doubtful.slice(0, 3).map((one) =>
    `Please check sentence ${one.n}. The app heard: ${one.heard || "nothing"}`);
  if (doubtful.length > 3) lines.push(`and ${doubtful.length - 3} more`);
  return [h("div", { className: "note", id: "doubtful" }, ...lines.map((line) => h("div", {}, line)))];
}

function follower(id) {
  if (!followers.has(id)) followers.set(id, latestOnly((value, newer) => sendStrength(id, value, newer)));
  return followers.get(id);
}
const onScreen = (id) => view === "item" && openItem === id && itemDetail && itemDetail.id === id;
function showStrength(value, text, saved) {
  if (!$("follow")) return;
  if (value !== undefined) {
    $("strength").value = value;
    $("follow").querySelector("output").textContent = `${value}%`;
  }
  $("follow-status").textContent = text;
  $("save-version").disabled = saved;
}

async function sendStrength(id, value, newer) {
  let answer;
  try {
    if (shaper && shaper.job.id === id) await flushGraph(); // the drawing is part of the new sound
    answer = await post(`/api/jobs/${id}/strength`, { strength: value });
  } catch (error) {
    if (newer()) return;
    toast(error.message);
    if (onScreen(id)) showStrength(itemDetail.strength, "", Boolean(itemDetail.version_saved));
    return;
  }
  newVersion(id, answer.version);
  if (!itemDetail || itemDetail.id !== id) return;
  Object.assign(itemDetail, { strength: answer.strength, version: answer.version, version_saved: Boolean(answer.version_saved), audio_seconds: answer.seconds });
  for (const fresh of answer.pieces || []) {
    const old = (itemDetail.pieces || []).find((one) => one.n === fresh.n);
    if (old) Object.assign(old, fresh); // the graph's list holds these same objects
  }
  if ((itemDetail.shaped_files || []).length) changedSinceSave.add(id);
  if (!onScreen(id)) return;
  const graph = shaper && shaper.job.id === id;
  if (graph) {
    await reloadGraph().catch((error) => toast(error.message));
    if (shaper) drawSave();
  }
  if (!onScreen(id) || newer()) return;
  showStrength(undefined, "Done.", false);
  if (prefs.playAfter === false) return;
  if (shaper && shaper.job.id === id && current()) playFrom(0);
  else {
    const player = $("item-card") && $("item-card").querySelector(".job > audio");
    if (player) player.play().catch(() => {});
  }
}

/* Every player and download of this item must use the new sound. */
function newVersion(id, version) {
  if (versions.get(id) === version) return;
  versions.set(id, version);
  const path = `/api/jobs/${id}/sound`;
  document.querySelectorAll(".job > audio").forEach((one) => {
    if ((one.getAttribute("src") || "").startsWith(`${path}?done`)) one.src = `${path}?done&v=${encodeURIComponent(version)}`;
  });
}

async function saveVersion(id) {
  const button = $("save-version");
  button.disabled = true;
  try {
    await follower(id).idle();
    if (shaper && shaper.job.id === id) await flushGraph();
    const made = await post(`/api/jobs/${id}/version`);
    if (itemDetail && itemDetail.id === id) itemDetail.version_saved = true;
    toast(`Saved as ${made.file.split(/[\\/]/).pop()}`);
  } catch (error) {
    if (onScreen(id)) button.disabled = false;
    throw error;
  }
}

/* ----- saved deliveries, on the Act it out page ----- */
let deliveryNumber = 0;
async function loadDeliveries() {
  const box = $("deliveries"), number = ++deliveryNumber;
  if (!box) return;
  if (!box.children.length) box.replaceChildren(h("p", { className: "hint" }, "Looking for saved deliveries…"));
  let list;
  try { list = await api("/api/deliveries"); }
  catch (error) {
    if (number !== deliveryNumber) return;
    box.replaceChildren(h("div", { className: "note bad" }, `${error.message} `,
      h("button", { type: "button", className: "quiet", onclick: loadDeliveries }, "Try again")));
    return;
  }
  if (number !== deliveryNumber) return;
  box.replaceChildren(...list.map(deliveryRow));
  if (!list.length) box.replaceChildren(h("p", { className: "hint" },
    "Nothing saved yet. Once your words are written down, press “Save this delivery” to use it again with another voice."));
}

function deliveryRow(one) {
  const button = (label, action, look = "quiet") => h("button", { type: "button", className: look,
    "aria-label": `${label} “${one.name}”`, onclick: doing(action) }, label);
  const path = `/api/deliveries/${encodeURIComponent(one.id)}`;
  let using = false;
  return h("div", { className: "voice delivery" },
    h("div", {}, one.name, h("small", { className: "said", title: one.text }, one.text),
      h("small", {}, `${when(one.created)} · ${clock(one.seconds)}`)),
    button("Use", async () => {
      if (using) return;
      using = true;
      try {
        const made = await post(`${path}/use`);
        await refresh();
        await showItem(made.id);
      } finally { using = false; }
    }),
    button("Rename", async () => {
      const name = await ask({ title: `Rename “${one.name}”?`, input: one.name, yes: "Rename" });
      if (!name) return;
      await post(`${path}/rename`, { name });
      await loadDeliveries();
      $("deliveries-title").focus();
    }),
    button("Delete", async () => {
      if (!await ask({ title: `Delete the delivery “${one.name}”?`, yes: "Delete",
        text: "It moves to the Recycle Bin. Speech you already made with it stays." })) return;
      await api(path, { method: "DELETE" });
      toast("Moved to the Recycle Bin.");
      await loadDeliveries();
      $("deliveries-title").focus();
    }, "quiet danger"));
}
