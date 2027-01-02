import { themeVars, unsentAnswers } from "./artifacts.js";
import { artifactEditor } from "./artifact-editor.js";
import { interactive } from "./artifact-runtime.js";
import { livePreview } from "./artifact-preview.js";
import { openMedia } from "./markdown-media.js";
import { closeQueue, openQueue } from "./markdown-queue.js";

const REASONS = { sent: " after your Send", age: " after 7 days without opening it", space: " to make room" };
// What the card says where the page would run, by what holds the edit
// (markdown-queue.js, editHeld).
const HELD = {
  waiting: "An edit to this page is waiting for the connection. The page runs again once the edit is saved.",
  stuck: "An edit to this page is not saved. The page runs again once it is.",
  saving: "Saving an edit to this page. The page runs again in a moment.",
};
const mb = (bytes) => (bytes < 10 * 1048576 ? (bytes / 1048576).toFixed(1) : String(Math.round(bytes / 1048576)));

// The line that says how the page's clips stand on this device and how much
// room they take. Only its text and buttons change, so nothing around it moves.
// A page with no clips has no line: draw answers whether there is one.
function mediaLine() {
  const line = document.createElement("div");
  line.className = "markdown-media";
  line.setAttribute("role", "status");
  line.hidden = true;
  const said = document.createElement("span");
  let media;
  const remove = button("Delete from this device", () => media.remove());
  const again = button("Download again", () => media.again());
  line.append(said, again, remove);
  function draw(from) {
    media = from;
    const { state, done, total, bytes, of, held, failed } = media.status;
    line.hidden = !media.synced;
    if (!total) return false;
    const progress = `Media: ${done} of ${total} · ${mb(bytes)} of ${mb(of)} MB`;
    const here = held ? ` · ${mb(held)} MB on this device` : "";
    let text = {
      loading: progress,
      waiting: progress + " · goes on when the connection is back",
      ready: `Media on this device · ${mb(of)} MB`,
      deleted: `Media deleted from this device${REASONS[media.why] ?? ""} · ${mb(of - held)} MB to download${here}`,
      missing: "The server no longer has this page's media. Ask the agent to publish it again." + here,
      damaged: "Some media arrives damaged from the server. Open the page again to retry." + here,
      unkept: "This device cannot keep the media. It plays while you are connected." + here,
    }[state];
    if (failed.length) text += ` · ${failed.join(", ")} cannot be played on this device`;
    if (said.textContent !== text) said.textContent = text;
    again.hidden = state !== "deleted";
    remove.hidden = !held && state !== "loading" && state !== "waiting";
    return true;
  }
  return { line, draw };
}

function button(label, fn) {
  const b = document.createElement("button");
  b.className = "btn";
  b.textContent = label;
  b.onclick = fn;
  return b;
}

export async function mountMarkdown(stage, key, id, upload) {
  stage.classList.add("markdown-stage");
  const controls = document.createElement("div");
  controls.className = "canvas-controls";
  const tabs = controls.cloneNode();
  const status = document.createElement("span");
  status.setAttribute("role", "status");
  const notice = document.createElement("div");
  const owed = document.createElement("div"); // answers the page cannot take
  const edit = document.createElement("div");
  edit.className = "markdown-edit";
  const run = document.createElement("div");
  run.className = "markdown-run";
  stage.append(controls, tabs, notice, owed, run, edit);
  const model = await openQueue(key, id);
  const {draft} = model;
  if (!stage.isConnected) return;
  unsentAnswers(owed, id, key, {reason: null});
  // Its session was archived when it last tried: it may be open again.
  if (model.why === "archived") model.flush();
  // Move the existing CodeMirror views to retain selection, composition and undo.
  const editor = await (model.editor ??= artifactEditor(edit, draft.files, () => {
    draft.files = editor.files();
    model.enqueue({files: draft.files});
    if (model.conflict) model.update();
  }));
  if (!stage.isConnected) return;
  if (model.edit) edit.append(...model.edit.childNodes);
  else {
    const md = editor.show("md");
    md.dispatch({selection:{anchor:md.state.doc.length}});
  }
  model.edit = edit;
  let mode, frame, capability;
  model.retire?.();
  const captures = new Map();
  function capture(fn) {
    if (!frame) return fn();
    const request = crypto.randomUUID();
    captures.set(request, fn);
    frame.contentWindow.postMessage({action:"capture", request}, "*");
    setTimeout(() => {
      if (captures.delete(request)) status.textContent = "Capture failed. Try again.";
    }, 3000);
  }

  const picker = document.createElement("input");
  picker.type = "file";
  picker.setAttribute("aria-label", "Attach to next send");
  picker.onchange = async () => {
    if (!picker.files.length) return;
    submit.disabled = picker.disabled = model.uploading = true;
    try {
      model.attachment = await upload(picker.files[0]);
      model.attachmentName = picker.files[0].name;
    } catch (error) {
      model.status = error.message;
      picker.value = "";
      picker.disabled = false;
    } finally { model.uploading = false; model.update(); }
  };
  function send() {
    if (model.uploading || model.conflict || model.invalid || model.error) return;
    const attachments = model.attachment ? [model.attachment] : [];
    model.attachment = null;
    picker.value = "";
    picker.disabled = false;
    const snapshot = {files:draft.files, state:draft.state};
    const reconcile = draft.pending.some(item => item.files) ? {} : null;
    model.enqueue({nonce:crypto.randomUUID(),attachments,snapshot,reconcile});
  }
  function receive(event) {
    if (!frame?.isConnected || event.source !== frame.contentWindow) return;
    const message = event.data;
    if (message?.action === "ready" && !capability) capability = message.capability;
    if (!capability || message?.capability !== capability) return;
    // A capture follows its state proposals on the same postMessage queue.
    // Refuse to send or unmount if the host did not receive that exact value.
    if (["shortcut","captured"].includes(message.action) &&
        JSON.stringify(message.value) !== JSON.stringify(draft.state)) {
      status.textContent = "State changed during capture. Try again.";
      return;
    }
    if (message.action === "asset") {
      asked.add(message.name);
      give(message.name);
    }
    if (message.action === "asset-error") media?.broken(message.name);
    if (message.action === "shortcut" && document.activeElement === frame) send();
    if (message.action === "captured") {
      const fn = captures.get(message.request);
      captures.delete(message.request);
      fn?.();
    }
    if (message.action === "state") {
      draft.state = message.value;
      model.enqueue({value: message.value});
    }
  }
  const listeners = new AbortController();
  const {signal} = listeners;
  window.addEventListener("message", receive, {signal});
  model.retire = () => listeners.abort();
  // The page's clips: one Media per page and tab, whatever mounts it.
  let media = null, listed, drawing = 0, stopListening;
  const clips = mediaLine();
  const asked = new Set(); // names this frame asked for
  document.addEventListener("visibilitychange", () => {
    if (stage.isConnected) media?.used();
  }, {signal});
  signal.addEventListener("abort", () => {
    stopListening?.();
    clearTimeout(drawing);
  });
  function redraw() {
    // At most four times a second while clips arrive.
    drawing ||= setTimeout(() => {
      drawing = 0;
      if (!media) return;
      if (!clips.draw(media)) clips.line.remove();
      else if (!clips.line.isConnected) controls.after(clips.line);
    }, 250);
  }
  function give(name) {
    const to = frame;
    (media?.take(name) ?? Promise.resolve(null)).then(blob => {
      if (to === frame) to?.contentWindow?.postMessage({action:"asset", name, blob}, "*");
    });
  }
  function attach() {
    // Answers kept, or not yet refreshed: the page on screen is another version
    // than the list, and its clips stay.
    const held = model.listed !== draft.revision;
    const list = JSON.stringify([model.assets, model.listed, held]); // every read makes a new array
    if (signal.aborted || list === listed) return;
    listed = list;
    stopListening?.();
    media = openMedia(key, id, model.title, model.assets, model.kept, {revision: model.listed, held});
    if (!media) return clips.line.remove();
    stopListening = media.listen(redraw);
    redraw();
    for (const name of asked) give(name);
  }
  model.notify = value => frame?.contentWindow?.postMessage({action:"saved",value}, "*");
  const held = document.createElement("div");
  held.className = "markdown-held";
  const why = document.createElement("p");
  const discard = button("Discard edit", async () => {
    if (!model.discardEdit()) return;
    editor.reset(draft.files);
  });
  held.append(why, discard);
  // In place of the page while an edit to its sources is not saved. A frame
  // already on screen stays, and in a conflict the choice above speaks.
  function drawHeld() {
    const state = mode === "Interactive" && !frame && !model.conflict && model.editHeld();
    if (!state) return held.remove();
    if (why.textContent !== HELD[state]) why.textContent = HELD[state];
    discard.disabled = state === "saving";
    if (!held.isConnected) run.append(held);
  }
  function launch() {
    drawHeld();
    if (mode !== "Interactive" || frame || draft.pending.some(x => x.files)) return;
    asked.clear();
    frame = interactive(draft.files, {state:draft.state,theme:themeVars()});
    run.append(frame);
  }
  let composing = false, deferred;
  edit.addEventListener("compositionstart", () => composing = true);
  edit.addEventListener("compositionend", () => {
    composing = false;
    if (deferred) setTimeout(() => { deferred?.(); deferred = null; }, 0);
  });
  function show(next, file="md") {
    if (composing) {
      deferred = () => show(next, file);
      return;
    }
    model.mode = mode = next;
    model.file = file;
    frame = capability = null;
    tabs.hidden = mode !== "Source";
    edit.hidden = mode === "Interactive";
    run.hidden = !edit.hidden;
    for (const b of controls.querySelectorAll("button"))
      b.setAttribute("aria-pressed", b.textContent === mode);
    for (const b of tabs.children)
      b.setAttribute("aria-pressed", b.textContent === "artifact." + file);
    run.replaceChildren();
    if (!run.hidden) launch();
    else editor.show(file, mode === "Rich Edit" ? livePreview(draft.files.css) : []);
  }
  for (const mode of ["Interactive","Rich Edit","Source"])
    controls.append(button(mode, () => capture(() => show(mode))));
  const submit = button("Send to Agent", event => {
    if (event.isTrusted && event.currentTarget.isConnected) capture(send);
  });
  stage.addEventListener("keydown", event => {
    if (event.isTrusted && event.altKey && event.key === "Enter" && !event.repeat &&
        stage.contains(document.activeElement)) {
      event.preventDefault();
      capture(send);
    }
  }, {capture:true, signal});
  controls.append(submit, status, picker);
  for (const file of Object.keys(draft.files))
    tabs.append(button("artifact."+file, () => show("Source", file)));
  // An agent update can arrive while a control has focus, or while a
  // human save is waiting for its reply. Never exchange that draft for
  // the agent's snapshot. A stale write will enter the normal conflict UI.
  // A copy opened with no connection can be older than the transcript: that is
  // no reason to reopen it, which offline would find the same copy again.
  const newer = () => model.behind || (!model.copy && Number(stage.dataset.published) > draft.revision);
  function published() {
    if (!newer() || !stage.isConnected) return;
    if (draft.pending.length || captures.size || composing || model.uploading || model.attachment ||
        stage.contains(document.activeElement)) {
      model.update();
      return;
    }
    refresh();
  }
  let left = false; // this card gave its place to a fresh mount
  function refresh() {
    if (left || draft.pending.length || captures.size || composing || model.uploading || model.attachment) return;
    left = true;
    model.retire();
    closeQueue(model);
    stage.replaceChildren();
    mountMarkdown(stage, key, id, upload).catch(error => { stage.textContent = error.message; });
  }
  stage.addEventListener("markdown-published", published, {signal});
  model.update = () => {
    attach();
    submit.disabled = Boolean(model.uploading || model.conflict || model.invalid || model.error);
    picker.disabled = Boolean(model.uploading || model.attachment);
    status.textContent = model.attachment ? "Attached: "+model.attachmentName : model.status;
    notice.replaceChildren();
    if (model.memory) {
      const warning = document.createElement("div");
      warning.className = "unsynced";
      warning.textContent = "This device cannot keep your answers. Stay connected until they are sent.";
      notice.append(warning);
    }
    const revision = Number(stage.dataset.published);
    if (revision > draft.revision && !model.conflict)
      status.textContent = "Published r"+revision+" · editing r"+draft.revision;
    if (newer() && !model.conflict && !draft.pending.length && !model.uploading && !model.attachment)
      notice.append(button("Load published", refresh));
    if (model.invalid || (model.error && draft.pending[0]?.nonce))
      notice.append(button("Discard send", model.cancel));
    if (model.error) notice.append(button("Retry", () => {
      model.error = null;
      model.flush();
    }));
    if (!model.conflict) {
      launch();
      return;
    }
    drawHeld();
    const remote = model.conflict;
    const compare = document.createElement("pre");
    compare.className = "markdown-conflict";
    compare.textContent = JSON.stringify({mine:draft.files, state:draft.state, published:remote}, null, 2);
    notice.append(compare, button("Keep mine", model.keep), button("Use published", async () => {
      await model.drop();
      location.reload();
    }));
  };
  model.follow = published;
  model.reload = refresh;
  model.onScreen = () => stage.isConnected && stage.checkVisibility();
  model.update();
  show(model.mode || "Interactive", model.file);
  published();
}
