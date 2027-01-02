// The page's side of an agent's artifact: one message listener for every
// frame in the transcript and every hidden probe frame. A message is taken
// only from a window this page mounted, so a page can never name another
// artifact; the operations are called with the id the frame's row carries.
// What a page saves with aegis.state is kept here until the server has it: in
// memory, and in the device store (devicestore.js) so a reload or a closed tab
// does not lose it. A save the connection could not carry stays "kept", the
// card says so, the page hears it as status.sync, and it is sent when the
// session's server answers again. A frame mounted meanwhile starts from it
// rather than from the server's older state.
// The theme reaches a frame as CSS variables, read from #a2, where the themes
// declare them.
//
// aegis.dictate and aegis.upload end here too. A page's origin is opaque, so
// the microphone and the Cache Storage dictation needs refuse it, and the 64 KB
// of a state or an event would not carry a file: the host runs both for the page
// (DESIGN.md, "Audio never leaves the browser"). The microphone starts only
// inside a click in the page, and the bar that says it is on is drawn here, in
// this document, where no page can reach it.
//
// aegis/point (pagepoint.js) is taken from any frame under #a2, a sent page's
// or a Files page's as well as an artifact's: it only proposes a menu or a
// bar, which app.js draws in this document (setup's `point`).

import { canvasOf, setupCanvas } from "./canvas-doc.js";
import { stageFile } from "./attach.js";
import { mdMediaAll, pageStateAll, pageStateDrop, pageStatePut } from "./devicestore.js";
import {
  PARKED, UNREACHED, flushQueues, sending, setupQueues, unsentFor,
} from "./markdown-queue.js";
import { dropMedia, movedAt, resumeMedia, setupMedia } from "./markdown-media.js";
import { unsentPanel } from "./markdown-unsent.js";
import { cancelAsk, choose } from "./dialog.js";
import { markNeedsNet } from "./net.js";
import { icon } from "./glyphs.js";

const VARS = ["--bg", "--ink", "--accent", "--accent-soft", "--on-accent", "--surface", "--raised",
  "--rule", "--muted", "--faint", "--strong", "--fill", "--ok", "--warn", "--err", "--err-bg",
  "--add-bg", "--del-bg", "--font-ui", "--font-mono", "--font-prose", "--font-chrome", "--font-head",
  "--prose-size", "--r", "--r-lg"];
const PROBE_GRACE_MS = 250; // an error right after ui/initialize (a throwing ready) still fails the probe
const PROBE_TIMEOUT_MS = 3000;
const SAYS = { loading: "Loading dictation", listening: "Listening for this page", finishing: "Finishing dictation" };
const MAX_HEIGHT = () => Math.round(window.innerHeight * 0.7);

let call = async () => {};
let entryOf = () => null;
const probes = new Map(); // iframe -> {id, key, timer, grace, done}
// A page posts state, then emit or submit, in order; each becomes its own
// call, so one artifact's calls are chained to reach the server in that order.
const chains = new Map(); // artifact id -> the last call's promise
function inOrder(id, fn) {
  const prev = chains.get(id) || Promise.resolve();
  const next = prev.then(fn, fn);
  chains.set(id, next);
  const settle = () => { if (chains.get(id) === next) chains.delete(id); }; // the map never outgrows the calls in flight
  next.then(settle, settle);
  return next;
}

const unsent = new Map(); // artifact id -> {key, state, n, kept}: the page's latest state the server lacks
let saves = 0;
// The records an earlier page left on the device, kept until they are sent.
const restored = pageStateAll().then((all) => {
  for (const r of all) if (!unsent.has(r.id)) unsent.set(r.id, { key: r.key, state: r.state, n: ++saves, kept: true });
});

// The server has save `n`, or refused it: nothing is owed for it any more.
function settled(id, n) {
  const u = unsent.get(id);
  if (!u || u.n !== n) return; // a newer save is still owed
  unsent.delete(id);
  pageStateDrop(u.key, id);
  if (u.kept) syncFrames(id, null);
}

// Tell every frame of `id` (card, viewer or pane) and its card, whether its
// state is only on this device.
function syncFrames(id, sync) {
  for (const f of document.querySelectorAll(`iframe[data-artifact="${CSS.escape(id)}"]`)) {
    showSync(f, sync);
    notify(f, "aegis/sync", { sync });
  }
}

// The saves the connection could not carry go out, for the sessions `own`
// accepts: called when a server's sessions arrive, which is when it is reachable.
export async function flushPages(own = () => true) {
  await restored;
  for (const [id, u] of [...unsent]) {
    if (!u.kept || u.flushing || !own(u.key)) continue;
    u.flushing = true;
    try {
      await inOrder(id, () => call("artifact.state", { state: u.state, artifact_id: id }, u.key));
      settled(id, u.n);
    } catch (err) {
      if (!UNREACHED.has(err.code)) settled(id, u.n); // not_live, too_large: sending again cannot help
    } finally {
      u.flushing = false;
    }
  }
}

let keyNow = () => null; // the session on screen, read when a message arrives
let point = () => {}; // (frame, params): a page's gesture, for the host to draw
let dictationOf = () => null; // app.js's Dictation
let toast = () => {};
let drop = () => {}; // give up on a socket that stalls (protocol.js)
let go = () => {}; // show another address of the app
let waitOnline = async () => {};
let local = () => true; // the key's session is on this server, not a linked one
// A socket that stalls without closing answers nothing and keeps a queue
// waiting on it: drop it, so the queue goes out again. The size term lets a
// slow link that is still moving a page finish, and while clips are arriving
// the link is slow, not dead: wait on, for up to a minute. A Send or a reopen may also just
// take long, while its session starts again: it costs one socket, not one every
// 10 s.
const dropped = new Set(); // Sends and reopens a socket was already dropped for
const WRITES = new Set([
  "markdown.state", "markdown.save", "markdown.send", "session.send", "session.reopen",
]);
const STALL_MS = 10000;
const MOVING_MS = 5000; // a clip byte this recent means the link still carries
const PATIENCE_MS = 60000;
function queueCall(key, op, params) {
  const reply = call(op, params, key);
  if (!WRITES.has(op)) return reply;
  const once = params?.nonce ?? (op === "session.reopen" ? `reopen ${key}` : undefined);
  if (dropped.has(once)) return reply;
  const started = Date.now();
  const stalled = () => {
    if (Date.now() - movedAt() < MOVING_MS && Date.now() - started < PATIENCE_MS) {
      late = setTimeout(stalled, MOVING_MS);
      return;
    }
    if (once) dropped.add(once);
    drop();
  };
  let late = setTimeout(stalled, STALL_MS + JSON.stringify(params ?? {}).length / 4);
  return reply.finally(() => clearTimeout(late));
}

export function setup(opts) {
  dictationOf = opts.dictation ?? dictationOf;
  toast = opts.toast ?? toast;
  drop = opts.drop ?? drop;
  go = opts.go ?? go;
  waitOnline = opts.waitOnline ?? waitOnline;
  local = opts.local ?? local;
  setupMedia({ base: opts.via, reachable: opts.reachable });
  call = opts.call; // (op, params, key) -> Promise; key names the session
  setupQueues({
    call: queueCall, changed: redrawUnsent,
    accepted: (key, id) => dropMedia(key, id, "sent"),
  });
  entryOf = opts.entry;
  keyNow = opts.key;
  setupCanvas(call, keyNow, waitOnline, opts.confirmVersion);
  point = opts.point ?? point;
}

// -- aegis.dictate ----------------------------------------------------------
let speaking = null; // {frame, n} while a page's recording is not idle
const shims = new WeakMap(); // frame -> Map(n -> what Dictation sees as the field)
const spoken = new Set(); // artifact ids with dictated text since their last answer

function drawBar(frame, state) {
  const stage = frame.parentElement;
  let bar = stage?.querySelector(":scope > .dictbar");
  if (state === "idle" || !stage) return bar?.remove();
  if (!bar) {
    bar = document.createElement("div");
    bar.className = "dictbar";
    bar.setAttribute("role", "status");
    const stop = document.createElement("button");
    stop.className = "btn";
    stop.type = "button";
    stop.textContent = "Stop";
    stop.addEventListener("click", () => dictationOf()?.stop("button"));
    bar.append(icon("mic"), document.createElement("span"), stop);
    stage.prepend(bar); // first, so it can stick to the top while the page scrolls
  }
  bar.dataset.state = state;
  bar.querySelector("span").textContent = SAYS[state];
}

async function startDictation(frame, id, params) {
  const d = dictationOf();
  if (!d) return;
  const { n, value, at } = params;
  const idle = () => notify(frame, "aegis/dictation", { n, state: "idle" });
  // Not while the page is on its own: a click in it activates this document too.
  if (!navigator.userActivation?.isActive) {
    toast("Dictation starts from a click in the page");
    return idle();
  }
  await d.stop(); // says idle or finishing to the recording it stops, not this one
  if (speaking) {
    notify(speaking.frame, "aegis/dictation", { n: speaking.n, state: "idle" });
    drawBar(speaking.frame, "idle");
  }
  const el = {
    value: String(value ?? ""),
    selectionStart: at,
    dispatchEvent: () => notify(frame, "aegis/dictated", { n, value: el.value }),
  };
  if (!shims.has(frame)) shims.set(frame, new Map());
  shims.get(frame).set(n, el);
  speaking = { frame, n };
  d.start({ el, key: null, current: () => null, heard: () => spoken.add(id) });
}

// What app.js's Dictation says, for the page that is recording.
export function dictationState(state) {
  if (!speaking) return;
  notify(speaking.frame, "aegis/dictation", { n: speaking.n, state });
  drawBar(speaking.frame, state);
  if (state === "idle") speaking = null;
}

// Called with every block of audio: a page that left the screen stops the
// microphone, whatever took it away (a tab switch, a close, a redrawn card).
export function dictationCheck() {
  if (speaking && !speaking.frame.isConnected) dictationOf()?.stop("tab");
}

function stopFor(frame) {
  if (speaking?.frame === frame) dictationOf()?.stop("button");
}

// -- aegis.upload -----------------------------------------------------------
async function upload(frame, id, key, m) {
  const reply = (body) => send(frame, { jsonrpc: "2.0", id: m.id, ...body });
  try {
    const file = m.params?.file;
    if (!(file instanceof Blob)) throw new Error("aegis.upload takes a File or a Blob");
    const uid = await stageFile(
      (op, params) => call(op, params, key),
      waitOnline,
      file,
      file.name || "upload",
      (sent, size) => notify(frame, "aegis/upload-progress", { id: m.id, sent, size }),
    );
    try {
      reply({ result: await inOrder(id, () => call("artifact.upload", { upload_id: uid, artifact_id: id }, key)) });
    } catch (e) {
      call("attachment.drop", { upload_id: uid }, key).catch(() => {});
      throw e;
    }
  } catch (e) {
    reply({ error: { code: e.code || "error", message: e.message } });
  }
}

// A message to a frame from the pointing host: aegis/point-open and -closed.
export const tell = (frame, method, params = {}) => notify(frame, method, params);

export function themeVars() {
  const cs = getComputedStyle(document.getElementById("a2"));
  return Object.fromEntries(VARS.map((v) => [v, cs.getPropertyValue(v).trim()]).filter(([, v]) => v));
}

const send = (frame, m) => frame.contentWindow?.postMessage(m, "*");
const notify = (frame, method, params) => send(frame, { jsonrpc: "2.0", method, params });

export function theme() {
  const vars = themeVars();
  for (const f of document.querySelectorAll("iframe[data-artifact]")) notify(f, "aegis/theme", { theme: vars });
}

// A probe request from the transcript channel: run the page hidden, report
// once, to the session the request came from (the person may switch tabs
// while the probe runs, so the answer never goes to "the session shown").
export function probe(req, key, src) {
  // src is req.url as the page may use it (entries.fileUrl): a linked server's
  // path rebuilt under /via/<server>, or about:blank, which no probe is run on.
  if (src === "about:blank") return;
  const f = document.createElement("iframe");
  f.setAttribute("sandbox", "allow-scripts");
  f.src = src;
  const p = { id: req.id, key, done: false, grace: 0, timer: 0 };
  p.timer = setTimeout(() => finish(f, null), PROBE_TIMEOUT_MS); // the server has given up too
  probes.set(f, p);
  document.getElementById("probes").append(f);
}

function finish(frame, outcome) {
  const p = probes.get(frame);
  if (!p || p.done) return;
  p.done = true;
  clearTimeout(p.timer);
  clearTimeout(p.grace);
  probes.delete(frame);
  frame.remove();
  if (outcome) call("artifact.probed", { probe_id: p.id, ...outcome }, p.key);
}

function frameOf(source) {
  for (const f of document.querySelectorAll("iframe[data-artifact], #probes iframe")) if (f.contentWindow === source) return f;
  return null;
}

// Any frame this page mounted and shows, for aegis/point only.
function anyFrameOf(source) {
  for (const f of document.querySelectorAll("#a2 iframe")) if (f.contentWindow === source && !f.closest("#probes")) return f;
  return null;
}

window.addEventListener("message", async (ev) => {
  const m = ev.data;
  if (!m || m.jsonrpc !== "2.0") return;
  if (m.method === "aegis/point") {
    const f = anyFrameOf(ev.source);
    if (f) {
      canvasOf(f)?.target(m.params || {});
      point(f, m.params || {});
    }
    return;
  }
  const frame = frameOf(ev.source);
  if (!frame) return;
  const p = probes.get(frame);
  if (p) {
    if (m.method === "ui/initialize") {
      send(frame, { jsonrpc: "2.0", id: m.id, result: { artifact: null, state: {}, theme: themeVars(), status: "probe" } });
      p.grace = setTimeout(() => finish(frame, { started: true }), PROBE_GRACE_MS);
    } else if (m.method === "aegis/error") {
      finish(frame, { started: false, message: m.params?.message || "error", stack: m.params?.stack || "" });
    }
    return;
  }
  const id = frame.dataset.artifact;
  const e = entryOf(id);
  const editor = canvasOf(frame);
  if (editor && ev.isTrusted && ev.origin === "null") {
    if (m.method === "canvas/keyboard-ready") return editor.keyboardReady(m.capability);
    if (m.method === "canvas/keyboard") return editor.keyboardSend(m.capability);
  }
  if (editor && m.method === "canvas/target") return editor.inspected(m.params || {});
  if (editor && m.method === "canvas/positions") return editor.anchorPositions(m.params);
  const key = keyNow(); // captured now: a tab switch while the call waits must not reroute it
  const status = frame.dataset.status || e?.status || "live";
  if (m.method === "ui/initialize") {
    stopFor(frame); // the page reloaded, so the field it was dictating into is gone
    await restored;
    // What the person did in the page and the server never got comes before the
    // server's older state; a page that is no longer live has no use for it.
    const owed = status === "live" && !editor ? unsent.get(id) : null;
    const sync = owed?.kept ? "device" : null;
    send(frame, { jsonrpc: "2.0", id: m.id, result: { artifact: id, state: editor?.state() ?? (owed ? owed.state : e?.detail?.state) ?? {}, theme: themeVars(), status, canvas: Boolean(editor), sync } });
    if (sync) showSync(frame, sync);
    return;
  }
  if (m.method === "aegis/dictate") {
    if (status === "live") startDictation(frame, id, m.params || {});
    return;
  }
  if (m.method === "aegis/dictate-stop") return stopFor(frame);
  if (m.method === "aegis/dictate-edit") {
    const el = shims.get(frame)?.get(m.params?.n);
    if (el) el.value = String(m.params.value ?? "");
    return;
  }
  if (editor && ["aegis/state", "aegis/emit", "aegis/submit", "aegis/upload"].includes(m.method)) {
    if (m.method === "aegis/state") editor.componentState(m.params?.state);

    if (m.id !== undefined) send(frame, {
      jsonrpc: "2.0", id: m.id,
      error: { code: "canvas_host_only", message: "Use Send to Agent in the Canvas toolbar." },
    });
    return;
  }
  if (m.method === "aegis/upload") return upload(frame, id, key, m);
  if (m.method === "aegis/submit" && speaking?.frame === frame) {
    // Its data was read before the last words landed. Nothing is lost by asking
    // again, as the box's own send waits; a page cannot wait for words it cannot see.
    stopFor(frame);
    const refused = { code: "dictating", message: "dictation was still going. Send again once the text is in." };
    showRefused(frame, refused);
    notify(frame, "aegis/status", { status: "live", refused });
    return;
  }
  if (m.method === "aegis/size") {
    if (frame.closest("#viewer, #canvas .pane.docked")) return; // the viewer's frame and a pane's fill them
    frame.style.height = `${Math.min(Math.max(80, m.params?.height || 0), MAX_HEIGHT())}px`;
    return;
  }
  const ops = { "aegis/state": "artifact.state", "aegis/emit": "artifact.emit", "aegis/submit": "artifact.submit", "aegis/error": "artifact.error" };
  const op = ops[m.method];
  if (!op) return;
  if (m.method === "aegis/error") {
    // The server wakes the agent once per landed page; a frame's later errors
    // (a loop in its JS) would only be counted, so they never leave it.
    if (frame.dataset.errored) return;
    frame.dataset.errored = "1";
  }
  let n = 0; // this save's number, for a state the server may not get
  try {
    const said = (m.method === "aegis/emit" || m.method === "aegis/submit") && spoken.has(id);
    // The frame's id last, so a page that sends its own artifact_id cannot name another.
    const params = { ...(m.params || {}), artifact_id: id };
    if (m.method === "aegis/state") {
      n = ++saves;
      unsent.set(id, { key, state: params.state, n, kept: unsent.get(id)?.kept ?? false });
      pageStatePut(key, id, params.state);
    }
    await inOrder(id, () =>
      call(op, said ? { ...params, dictated: true } : params, key).catch((err) => {
        // A linked server older than the mark refuses it: the answer matters more.
        if (said && !local(key) && err.code === "bad_params") return call(op, params, key);
        throw err;
      }),
    );
    if (said) spoken.delete(id);
    if (n) settled(id, n);
    if (m.id !== undefined) send(frame, { jsonrpc: "2.0", id: m.id, result: "ok" });
    if (m.method === "aegis/submit") {
      showRefused(frame, null);
      notify(frame, "aegis/status", { status: "submitted", refused: null });
    }
  } catch (err) {
    if (n && UNREACHED.has(err.code)) {
      // Kept on this device and sent on reconnect: the page is told, not failed.
      const u = unsent.get(id);
      if (u?.n === n && !u.kept) {
        u.kept = true;
        syncFrames(id, "device");
      }
      if (m.id !== undefined) send(frame, { jsonrpc: "2.0", id: m.id, result: "device" });
      return;
    }
    if (n) settled(id, n);
    if (m.id !== undefined) send(frame, { jsonrpc: "2.0", id: m.id, error: { code: err.code || "error", message: err.message } });
    let now = "live";
    if (err.code === "not_live") {
      const was = entryOf(id)?.status; // the closing patch may not have landed yet
      now = was && was !== "live" ? was : "closed";
    }
    if (m.method === "aegis/submit") {
      // A refused submit is the person's answer not arriving: the card says so
      // and the page gets the same reason to render in its own look.
      const refused = reasonOf(err);
      showRefused(frame, refused);
      notify(frame, "aegis/status", { status: now, refused });
    } else if (now !== "live") notify(frame, "aegis/status", { status: now });
  }
});

// The note under a card's frame while the page's state is only on this device.
// It sits where the refused note does, and is not an alert: nothing is wrong
// with the page, the connection is out.
function showSync(frame, sync) {
  const card = frame.closest(".acard, #viewer .vbody, #canvas .pane.docked .pbody");
  if (!card) return;
  let note = card.querySelector(":scope > .unsynced");
  if (!sync) {
    note?.remove();
    return;
  }
  if (!note) {
    note = document.createElement("div");
    note.className = "unsynced";
    note.setAttribute("role", "status");
    card.append(note);
  }
  note.textContent = "No connection: your changes are saved on this device and will be sent when it returns.";
}

// The server's refusal as {code, message}. OpError prefixes its message with
// the code, which the card would otherwise show twice.
function reasonOf(err) {
  const code = err.code || "error";
  const text = String(err.message || "");
  return { code, message: text.startsWith(`${code}: `) ? text.slice(code.length + 2) : text };
}

// The note under a card's frame, the viewer's or a docked pane's: set by a
// refused submit, cleared by the next one that lands. A card redrawn for a new
// status starts without it.
function showRefused(frame, refused) {
  const card = frame.closest(".acard, #viewer .vbody, #canvas .pane.docked .pbody");
  if (!card) return;
  let note = card.querySelector(":scope > .refused");
  if (!refused) {
    note?.remove();
    return;
  }
  if (!note) {
    note = document.createElement("div");
    note.className = "refused";
    note.setAttribute("role", "alert");
    card.append(note);
  }
  note.textContent = `Not sent: ${refused.message}`;
}

// entries.js asks, through a DOM event, for a state push on a frame it kept.
document.addEventListener("aegis:state", (ev) => notify(ev.target, "aegis/state", { state: ev.detail }));

// Markdown cards that could not open: no connection and no copy here, or an
// archived session.
const stranded = new Map(); // stage -> {id, key}

export function markdownStage(stage, id, key = keyNow()) {
  import("./markdown-card.js")
    .then(({mountMarkdown}) => mountMarkdown(stage, key, id,
      file => stageFile((op, params) => call(op, params, key), waitOnline, file, file.name)))
    .catch(error => {
      stage.textContent = error.message;
      if (UNREACHED.has(error.code) || error.code === "archived") stranded.set(stage, { id, key });
      // The card still says live: its session was archived under it.
      if (error.code === "archived") {
        stage.replaceChildren();
        unsentAnswers(stage, id, key, { reason: "archived", none: error.message });
      }
    });
}

// The places on screen that list a page's unsent answers, redrawn as the queues
// change.
const lists = new Set(); // WeakRef of each

// Put into `card` the answers of page `id` that it cannot take. `reason` says
// which of the page's rows to list: "closed" (an ended card) every row that is
// stuck, "archived" every row, "missing" those, null (a card still live) the
// ones the queue parked or left unconfirmed. `none` is the text shown when
// nothing waits.
export function unsentAnswers(card, id, key = keyNow(), { reason = "closed", none = "", done } = {}) {
  const list = document.createElement("div");
  list.unsent = { id, key, reason, none, done };
  card.append(list);
  lists.add(new WeakRef(list));
  drawUnsent(list);
}

function redrawUnsent() {
  for (const ref of lists) {
    const list = ref.deref();
    if (list) drawUnsent(list);
    else lists.delete(ref);
  }
}

async function drawUnsent(list) {
  const { id, key, reason, none, done } = list.unsent;
  const turn = (list.turn = (list.turn ?? 0) + 1);
  const listed = {
    closed: (row) => row.why,
    archived: () => true,
    missing: (row) => row.why === "missing",
  }[reason] ?? ((row) => row.message_nonce || Object.hasOwn(PARKED, row.why));
  const rows = (await unsentFor(key, id)).filter(listed);
  if (list.turn !== turn) return; // a newer draw is under way
  const before = [...list.children];
  const panels = rows.map((row) => {
    const why = reason ?? row.why;
    // On a live card, a message no one confirmed says so, once it is not going.
    const says = reason ?? (row.message_nonce && !sending(row.qid) ? "unconfirmed" : row.why);
    // A panel whose answers are the same stays, with what it last said.
    const shows = JSON.stringify([row.qid, why, row.draft]);
    const kept = before.find((panel) => panel.shows === shows);
    if (kept) {
      kept.querySelector(".unsent-why").textContent = PARKED[says] ?? PARKED.unconfirmed;
      return kept;
    }
    const panel = unsentPanel(row, {
      why,
      call: queueCall, // a stalled socket is dropped, and the press can be repeated
      done: (how) => {
        done?.(how);
        if (how === "sent" && why === "archived") go(`#s=${key}`); // it is open again
      },
    });
    panel.shows = shows;
    panel.querySelector(".unsent-why").textContent = PARKED[says] ?? PARKED.unconfirmed;
    return panel;
  });
  if (panels.length !== before.length || panels.some((panel, i) => panel !== before[i]))
    list.replaceChildren(...panels);
  if (!panels.length) list.textContent = none;
  markNeedsNet(list);
}

// A page whose session is gone has no card: its answers open in a dialog.
function showMissing(key, id) {
  const body = document.createElement("div");
  unsentAnswers(body, id, key, { reason: "missing", done: (how) => how === "discarded" && cancelAsk() });
  choose("Answers that could not be sent", body, [{ label: "Close", value: "close" }]);
}

// As flushPages, for Markdown pages: the sessions `own` accepts are reachable,
// so cards that could not open try again and what is queued goes out.
export async function flushMarkdown(own = () => true) {
  resumeMedia(own);
  for (const [stage, { id, key }] of [...stranded]) {
    if (!own(key)) continue;
    stranded.delete(stage);
    if (!stage.isConnected) continue;
    stage.replaceChildren();
    markdownStage(stage, id, key);
  }
  const { sent, asks } = await flushQueues(own);
  for (const { title } of sent) toast(`Sent: ${title}`, { kind: "info" });
  for (const { title, key, id, why } of asks)
    toast(`${title} needs you: its answers were not sent`, {
      kind: "info",
      ms: Infinity,
      action: {
        label: "Open",
        run: () => {
          if (why === "missing") showMissing(key, id);
          else go(why === "archived" ? `#read=${key}` : `#s=${key}`);
        },
      },
    });
}

// The sessions `own` accepts that `has` does not are archived or deleted, and
// the server has deleted their pages' files: the clips here go too. So do those
// of a page closed while no screen here drew its card: each one with clips
// stored is asked about, which is few (KEEP_BYTES).
export async function sessionsChanged(own, has) {
  for (const { key, id, bytes } of await mdMediaAll()) {
    if (!own(key)) continue;
    if (has(key) && !(bytes && (await closed(key, id)))) continue;
    await dropMedia(key, id, null);
  }
}

const closed = (key, id) =>
  call("markdown.read", { artifact_id: id }, key).then((page) => page.closed, () => false);

// A page's card drawn closed: its clips go.
export function forgetMedia(id, key = keyNow()) {
  if (key) dropMedia(key, id, null);
}

// Ended documents have no executable bridge or editor. Keep the saved
// contributions visible even when the HTML component no longer runs.
export async function savedDocument(stage, id, format) {
  const view = document.createElement("details");
  const title = document.createElement("summary");
  title.textContent = "Saved document";
  view.open = true;
  view.style.overflow = "auto";
  view.append(title);
  stage.prepend(view);
  try {
    const data = await call(format+".read", {artifact_id:id}, keyNow());
    if (format === "markdown") {
      for (const key of ["md","css","js"]) {
        const link = document.createElement("a");
        link.download = link.textContent = "artifact."+key;
        link.href = "data:text/plain;charset=utf-8,"+encodeURIComponent(data[key]);
        view.append(link, " ");
      }
    }
    const pre = document.createElement("pre");
    pre.style.whiteSpace = "pre-wrap";
    pre.textContent = (data.md ?? data.blocks.map(b=>b.text).join("\n"))+"\n"+
      JSON.stringify({state:data.state, comments:data.comments},null,2);
    view.append(pre);
  } catch (error) { view.append(error.message); }
}
