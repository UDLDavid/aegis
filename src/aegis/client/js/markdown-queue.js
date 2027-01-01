// One Markdown page's ordered queue of saves, answers and Sends, shared by its
// card, viewer and dock mounts in this tab and kept in the device store, so it
// outlives the tab. No DOM: markdown-card.js draws it.
//
// The rules: the row is written before a request leaves, so a Send's nonce is
// on the device first; the base of an unacknowledged draft never advances on
// reload; and a row has one owner at a time, the holder of the Web Lock
// aegis.md.<qid>, so two tabs never overwrite each other's answers. With the
// server out of reach a page opens from the device, its row first and then its
// copy, and is a `copy` until the server has been heard.

import { mdPageGet, mdPagePut, mdQueueDrop, mdQueueFor, mdQueuePut, mdQueueTake } from "./devicestore.js";

// Codes that mean the server was out of reach, not that it refused.
export const UNREACHED = new Set(["offline", "server_offline", "timeout"]);
const NOT_SAVED = "This page is not saved on this device. It opens when the connection is back.";
const PREFIX = "aegis.md.";
const LOCK_WAIT_MS = 1000; // a reloaded tab's old document may still be letting go
const READ_WAIT_MS = 4000; // then a page the device holds opens without the answer
const models = new Map(); // page -> {opening, model}
let call = async () => {};
let changed = () => {};
let moved = null; // the takeover of the older queue, once per page load
let asked = false; // for storage the browser will not clear, once per page load

const same = (left, right) => JSON.stringify(left) === JSON.stringify(right);
const filesOf = ({ md, css, js }) => ({ md, css, js });
const pageOf = (key, id) => `${key}\n${id}`;
// crypto.randomUUID is missing on plain http, where two tabs need names too.
const uuid = () => crypto.randomUUID?.() ?? `${Date.now()}-${Math.random().toString(36).slice(2)}`;

// `call(key, op, params)` reaches the session `key` names; `changed()` hears
// that a queue on this device changed.
export function setupQueues(opts) {
  call = opts.call;
  changed = opts.changed ?? changed;
}

export function openQueue(key, id) {
  const page = pageOf(key, id);
  let entry = models.get(page);
  if (!entry) {
    models.set(page, (entry = {}));
    entry.opening = open(key, id).then(
      (model) => (entry.model = model),
      (error) => {
        models.delete(page);
        throw error;
      },
    );
  }
  return entry.opening;
}

// Forget the model, so the next open reads again, and let another owner have
// its row.
export function closeQueue(model) {
  const page = pageOf(model.key, model.id);
  if (models.get(page)?.model === model) models.delete(page);
  model.release();
}

// The server answers again for the sessions `own` accepts: the queues this tab
// holds open go out, and their copies are checked against it.
export async function flushQueues(own = () => true) {
  await Promise.all(
    [...models.values()].map(async ({ opening }) => {
      const model = await opening.catch(() => null);
      if (model && own(model.key)) await model.reached();
    }),
  );
}

// `promise`, or a "timeout" rejection once `ms` have gone by.
function within(promise, ms) {
  let timer;
  const late = new Promise((_, reject) => {
    timer = setTimeout(() => reject(Object.assign(new Error("no answer"), { code: "timeout" })), ms);
  });
  return Promise.race([promise, late]).finally(() => clearTimeout(timer));
}

// Resolves with the release of the lock aegis.md.<qid>, held until it is
// called, or with null when another owner keeps it.
function hold(qid) {
  return new Promise((resolve) => {
    navigator.locks
      // The lock lasts while the callback's promise is pending: its resolver is
      // the release.
      .request(PREFIX + qid, { signal: AbortSignal.timeout(LOCK_WAIT_MS) }, () => new Promise(resolve))
      .catch(() => resolve(null));
  });
}

// The page's oldest row this tab can own, or a new name for one. Without Web
// Locks (plain http) owning a row is renaming it: a live tab that had it writes
// a row of its own next time, and overwrites nothing.
async function claim(key, id) {
  for (const { qid } of await mdQueueFor(key, id)) {
    if (!navigator.locks) {
      const row = await mdQueueTake(qid, uuid());
      if (row) return { qid: row.qid, row, release: () => {} };
      continue;
    }
    const release = await hold(qid);
    if (!release) continue;
    // Read again: its last owner may have sent or changed it meanwhile.
    const row = (await mdQueueFor(key, id)).find((r) => r.qid === qid);
    if (row) return { qid, row, release };
    release();
  }
  const qid = uuid();
  return { qid, row: null, release: (navigator.locks && (await hold(qid))) || (() => {}) };
}

// Builds before this one kept each queue in its tab's sessionStorage, under
// aegis.md.<key>.<id>. Move them into rows. A linked server's name may hold
// dots, so the id starts after the last one.
async function takeOver() {
  for (const name of Object.keys(sessionStorage)) {
    if (!name.startsWith(PREFIX)) continue;
    const dot = name.lastIndexOf(".");
    const draft = JSON.parse(sessionStorage.getItem(name));
    const row = { qid: uuid(), key: name.slice(PREFIX.length, dot), id: name.slice(dot + 1), title: "", draft, why: "" };
    if (!draft.pending.length || (await mdQueuePut(row))) sessionStorage.removeItem(name);
  }
}

// Never advance the base of an unacknowledged draft on reload.
async function open(key, id) {
  await (moved ??= takeOver());
  // Own the row before reading the page: its last owner may still be sending
  // from it, and a draft built on an older read would conflict with that.
  const { qid, row, release } = await claim(key, id);
  // A queue the device refused to take over is still in the tab.
  let tabCopy = row ? null : PREFIX + key + "." + id;
  const local = row ? row.draft : JSON.parse(sessionStorage.getItem(tabCopy));
  // Older tabs may have queued a review choice ahead of a real edit.
  // Never mount the blocked state. Keep actual edits for conflict recovery.
  if (local?.pending[0]?.decision) local.pending.shift();
  const unsent = local?.pending.length ? local : null;
  const kept = await mdPageGet(key, id);
  const reading = call(key, "markdown.read", { artifact_id: id });
  let remote = null;
  try {
    remote = await (unsent || kept ? within(reading, READ_WAIT_MS) : reading);
  } catch (error) {
    // Out of reach keeps the claim, and the page is built from the device.
    const here = UNREACHED.has(error.code) && (unsent || kept);
    if (!here) {
      release();
      if (!UNREACHED.has(error.code)) throw error;
      throw Object.assign(new Error(NOT_SAVED), { code: error.code });
    }
  }
  const page = remote ?? kept;
  const draft = unsent ?? {
    version: page.version,
    state: page.state,
    confirmed: { files: filesOf(page), state: page.state },
    revision: page.revision,
    files: filesOf(page),
    pending: [],
  };
  if (draft.review) {
    draft.state = null;
    delete draft.review;
  }
  let busy = false;
  let flying = Promise.resolve(); // the flush under way, or the last one
  let written = Promise.resolve();
  const model = {
    key,
    id,
    title: remote?.title || row?.title || kept?.title || "",
    qid,
    draft,
    status: "",
    memory: false, // the device refused to store the queue
    copy: !remote, // opened from the device, not yet checked against the server
    behind: false, // the server holds something newer than this copy
    update: () => {},
    enqueue,
    flush,
    keep,
    cancel,
    drop,
    reached,
    release,
  };
  // What the device opens this page from next time, with no connection.
  function keepCopy({ revision, version, md, css, js, state }) {
    mdPagePut(key, id, { title: model.title, revision, version, md, css, js, state });
  }
  function forgetTabCopy() {
    if (tabCopy) sessionStorage.removeItem(tabCopy);
    tabCopy = null;
  }
  function stored(ok) {
    if (ok) {
      forgetTabCopy();
      if (!asked) navigator.storage?.persist?.()?.catch(() => {});
      asked = true;
    }
    if (model.memory !== !ok) {
      model.memory = !ok;
      model.update();
    }
  }
  // The store runs writes in the order they are asked for.
  function persist() {
    if (draft.pending.length)
      written = mdQueuePut({ qid, key, id, title: model.title, draft, why: "" }).then(stored);
    else {
      forgetTabCopy();
      written = mdQueueDrop(qid);
    }
    written.then(changed);
    return written;
  }
  function status(text) {
    model.status = text;
    model.update();
  }
  function enqueue(item) {
    // Replace only unsent drafts of the same kind after the last barrier.
    const last = draft.pending.at(-1);
    if (draft.pending.length > 1 &&
        ((item.files && last.files) || ("value" in item && "value" in last)))
      draft.pending.pop();
    draft.pending.push(item);
    resume();
  }
  function resume() {
    persist();
    flush();
  }
  function keep() {
    if (busy || !model.conflict) return;
    const remote = model.conflict;
    // A replay has a different base. Require the exact captured snapshot.
    for (const item of draft.pending) delete item.reconcile;
    // Replay the old base, then the original queue. draft.files can already
    // include edits made *after* a gesture waiting in that queue.
    const original = draft.confirmed.files;
    draft.revision = remote.revision;
    draft.version = remote.version;
    draft.confirmed = { files: filesOf(remote), state: remote.state };
    if (!draft.pending[0].files && !same(original, draft.confirmed.files))
      draft.pending.unshift({ files: original });
    model.conflict = null;
    resume();
  }
  function cancel() {
    if (busy || !model.invalid) return;
    draft.pending.shift();
    model.invalid = false;
    resume();
  }
  // The person gave up these answers.
  function drop() {
    draft.pending.length = 0;
    return persist();
  }
  // The server answers again. What is queued goes out; a copy is then checked
  // against the page, and one that fell behind says so to its card.
  async function reached() {
    model.error = null;
    const idle = !draft.pending.length;
    if (!idle) await flush();
    if (!model.copy || draft.pending.length) return;
    let latest;
    try {
      latest = await call(key, "markdown.read", { artifact_id: id });
    } catch (error) {
      if (!UNREACHED.has(error.code)) status(error.message);
      return;
    }
    if (draft.pending.length) return flush(); // written while it was read
    if (latest.revision === draft.revision && latest.version === draft.version) {
      model.copy = false;
      keepCopy(latest);
      if (idle) status("Saved r" + draft.revision);
      else model.update();
    } else {
      model.behind = true;
      status(`Saved copy r${draft.revision} · the page has changed`);
    }
    model.follow?.();
  }
  // Answers the flush under way, so a caller can wait for it.
  function flush() {
    if (!busy && !model.conflict && !model.error && !model.invalid) flying = drain();
    return flying;
  }
  async function drain() {
    busy = true;
    let accepted = false;
    const ask = (op, params) => call(key, op, { ...params, artifact_id: id });
    try {
      while (draft.pending.length) {
        const item = draft.pending[0];
        status(item.nonce ? "Sending…" : "Saving…");
        const base = { revision: draft.revision, version: draft.version };
        if (item.nonce) {
          const reconciled = item.reconcile?.version === base.version &&
            same(item.snapshot.files, draft.confirmed.files);
          if (!reconciled && !same(item.snapshot, draft.confirmed)) {
            model.invalid = true;
            status("Content changed. Discard this request and send again.");
            return;
          }
          await written; // the nonce is on the device before it leaves
          await ask("markdown.send", { ...base, nonce: item.nonce, attachments: item.attachments });
          draft.pending.shift();
          persist();
          accepted = true;
          continue;
        }
        accepted = false;
        await written;
        let saved = item.files
          ? await ask("markdown.save", { ...base, ...item.files })
          : await ask("markdown.state", { ...base, ...item });
        if (saved.error === "conflict") {
          const remote = await ask("markdown.read", {});
          model.copy = model.behind = false; // the server has been heard
          // A save whose reply was lost conflicts with itself: the page
          // already holds what this item would have written. Sources count
          // only as exactly our own publish, one revision on with the version
          // it leaves; anything later is someone else's, and asks.
          const landed = item.files
            ? remote.revision === base.revision + 1 &&
              remote.version === (base.version ? base.version + 1 : 0) &&
              same(item.files, filesOf(remote))
            : remote.revision === base.revision && same(item.value, remote.state);
          if (!landed) {
            model.conflict = remote;
            status("Conflict");
            return;
          }
          saved = remote;
        }
        // Only a local grid save can advance a captured answer. Follow
        // its exact input through consecutive saves, never a later edit.
        if (item.files && saved.reconciled) {
          let files = item.files;
          for (const next of draft.pending) {
            if ("value" in next) break;
            if (next.files) files = next.files;
            if (!next.reconcile || !same(next.snapshot.files, files)) continue;
            const matches = next.reconcile.version == null
              ? same(next.snapshot.state, draft.confirmed.state)
              : next.reconcile.version === base.version;
            if (matches) next.reconcile.version = saved.version;
            else delete next.reconcile;
          }
        }
        model.copy = model.behind = false; // it took what was built on this base
        draft.revision = saved.revision;
        draft.version = saved.version;
        draft.confirmed = { files: item.files ?? draft.confirmed.files, state: saved.state };
        draft.pending.shift();
        if (!draft.pending.some((x) => "value" in x)) draft.state = saved.state;
        if (!item.files) model.notify?.(saved.state);
        persist();
      }
      keepCopy({ ...draft.confirmed.files, revision: draft.revision, version: draft.version, state: draft.confirmed.state });
      status(accepted ? "Accepted" : "Saved r" + draft.revision);
    } catch (error) {
      if (draft.pending[0]?.nonce && ["table_policy", "bad_params"].includes(error.code)) {
        model.invalid = true;
        status(error.message + " Discard this request, correct the data and send again.");
        return;
      }
      model.error = error;
      status((draft.pending[0]?.nonce ? "Send failed: " : "Save failed: ") + error.message);
    } finally {
      busy = false;
    }
  }
  // A row left with nothing to send.
  if (local && !draft.pending.length) persist();
  if (remote) keepCopy(remote);
  else {
    // The answer that did not come in time, if it comes, is the server's.
    reading.then(reached, (error) => {
      if (!UNREACHED.has(error.code)) reached();
    });
  }
  if (draft.pending.length) flush();
  else model.status = model.copy ? `Saved copy r${draft.revision} · no connection` : "Saved r" + draft.revision;
  return model;
}
