// One Markdown page's ordered queue of saves, answers and Sends, shared by its
// card, viewer and dock mounts in this tab and kept in the device store, so it
// outlives the tab. No DOM: markdown-card.js draws it.
//
// The rules: the row is written before a request leaves, so a Send's nonce is
// on the device first; the base of an unacknowledged draft never advances on
// reload; and a row has one owner at a time, the holder of the Web Lock
// aegis.md.<qid>, so two tabs never overwrite each other's answers. With the
// server out of reach a page opens from the device, its row first and then its
// copy, and is a `copy` until the server has been heard. A queue goes out with
// no card on screen too (flushQueues), and what it cannot deliver by itself
// stays in its row, with `why`. A row leaves the device only when the server
// accepts it or the person gives it up.
//
// A row the person is sending as a message carries message_nonce until the
// message is confirmed: nothing else sends it meanwhile, since the message may
// have arrived already. New answers drop the nonce, and the queue takes them.

import {
  mdPageGet, mdPagePut, mdQueueAll, mdQueueDrop, mdQueueFor, mdQueueMark, mdQueuePut, mdQueueTake,
} from "./devicestore.js";

// Codes that mean the server was out of reach, not that it refused.
export const UNREACHED = new Set(["offline", "server_offline", "timeout"]);
const NOT_SAVED = "This page is not saved on this device. It opens when the connection is back.";
const WAITING = "On this device · goes out when the connection is back";
const WAITING_UNKEPT = "Goes out when the connection is back"; // the device keeps nothing
const QUEUED = "Send queued on this device · goes out when the connection is back";
const QUEUED_UNKEPT = "Send queued · goes out when the connection is back";
// Refusals of a Send that sending again cannot change: only discarding it can.
const INVALID = new Set(["table_policy", "bad_params", "no_upload"]);
// Refusals that say where the answers stand: nothing takes them any more, and
// the person gets their text (markdown-unsent.js).
const PARKED_BY = {
  not_live: "closed", archived: "archived", no_session: "missing", no_artifact: "missing",
};
export const PARKED = {
  closed: "Not sent: the page was closed",
  archived: "Not sent: the session is archived",
  missing: "Not sent: the session no longer exists",
  unconfirmed: "Not confirmed: sent as a message, and no answer came back",
};
// Never sent again. An archived session can be reopened, so it is tried.
const GONE = new Set(["closed", "missing"]);
const PREFIX = "aegis.md.";
const LOCK_WAIT_MS = 1000; // a reloaded tab's old document may still be letting go
const LET_GO_WAIT_MS = 4000; // another tab may be finishing what it sends
const HELD = "Another tab has this page open and did not let go. Send from that tab, or close it.";
const READ_WAIT_MS = 4000; // then a page the device holds opens without the answer
const models = new Map(); // page -> {opening, model, carded}
let round = Promise.resolve(); // the flushQueues under way, or the last one
let call = async () => {};
let changed = () => {};
let onAccepted = () => {};
let moved = null; // the takeover of the older queue, once per page load
let asked = false; // for storage the browser will not clear, once per page load
const byHand = new Set(); // rows the person is sending as a message right now
const told = new Set(); // rows with no card anywhere, told once per page load
// Tabs of this browser tell each other that a queue which was held back has gone
// out: a card with nothing of its own then reads the page again.
const tabs = globalThis.BroadcastChannel ? new BroadcastChannel("aegis.md") : null;
if (tabs)
  tabs.onmessage = ({ data }) => {
    if (data?.letGo) return letGo(data.letGo);
    if (!data?.dropped) return recheck(data);
    forget(data.dropped); // another tab's person gave these answers up
    changed();
  };

const same = (left, right) => JSON.stringify(left) === JSON.stringify(right);
const filesOf = ({ md, css, js }) => ({ md, css, js });
const pageOf = (key, id) => `${key}\n${id}`;
// crypto.randomUUID is missing on plain http, where two tabs need names too.
const uuid = () => crypto.randomUUID?.() ?? `${Date.now()}-${Math.random().toString(36).slice(2)}`;

// `call(key, op, params)` reaches the session `key` names; `changed()` hears
// that a queue on this device changed; `accepted(key, id)` that the server took
// a Send and this device owes it nothing more of that page.
export function setupQueues(opts) {
  call = opts.call;
  changed = opts.changed ?? changed;
  onAccepted = opts.accepted ?? onAccepted;
}

export function openQueue(key, id) {
  const entry = models.get(pageOf(key, id)) ?? register(key, id, () => claim(key, id));
  entry.carded = true;
  return entry.opening;
}

// This tab's one model of the page, on the row `claimRow` answers.
function register(key, id, claimRow) {
  const page = pageOf(key, id);
  const entry = { carded: false };
  models.set(page, entry);
  entry.opening = open(key, id, claimRow).then(
    (model) => {
      if (!model && models.get(page) === entry) models.delete(page);
      return (entry.model = model);
    },
    (error) => {
      if (models.get(page) === entry) models.delete(page);
      throw error;
    },
  );
  return entry;
}

// Forget the model, so the next open reads again, and let another owner have
// its row.
export function closeQueue(model) {
  const page = pageOf(model.key, model.id);
  if (models.get(page)?.model === model) models.delete(page);
  model.release();
}

// Read `page` again on this tab's card of it, unless it has answers of its own
// or is the model that just delivered them.
function recheck(page, from = null) {
  const model = models.get(page)?.model;
  if (model && model !== from && !model.draft.pending.length) model.reached();
}

const holder = (qid) => [...models.values()].find((e) => e.model?.qid === qid)?.model;

// Empty this tab's model of the row `qid` and forget it, so nothing writes the
// row again; a card that shows it reads the page afresh.
function forget(qid) {
  const model = holder(qid);
  if (!model) return;
  const shown = model.onScreen();
  const dropped = model.drop();
  closeQueue(model);
  return shown ? dropped.then(model.reload) : dropped;
}

// The queues of one page that this device holds, with the one this tab could
// not store.
export async function unsentFor(key, id) {
  const rows = await mdQueueFor(key, id);
  const model = models.get(pageOf(key, id))?.model;
  if (!model?.memory || !model.draft.pending.length) return rows;
  return [...rows.filter((row) => row.qid !== model.qid), model.row()];
}

// The person gave these answers up.
export async function discardUnsent(qid) {
  await (forget(qid) ?? mdQueueDrop(qid));
  tabs?.postMessage({ dropped: qid });
  changed();
}

// The person sends `row` as a message instead: `send(taken, landed)` delivers
// the row as it is now, under its message_nonce, so a second press after a lost
// reply is the same message. Its queue waits meanwhile, and what the message
// spoke for leaves it only once `send` succeeded.
export async function sendByHand(row, send) {
  if (byHand.has(row.qid)) return;
  byHand.add(row.qid);
  let release;
  let later; // answers typed while the message went: not in it, so they stay
  try {
    await models.get(pageOf(row.key, row.id))?.opening.catch(() => {});
    const model = holder(row.qid);
    let taken;
    if (model) {
      await model.idle();
      if (!model.draft.pending.length) return; // it got there itself
      taken = await model.asMessage();
    } else {
      // Held for the length of the send, so no other tab sends it meanwhile.
      if (navigator.locks) {
        release = (await hold(row.qid, { ifAvailable: true })) ?? (await askFor(row.qid));
        if (!release) throw new Error(HELD);
      }
      const kept = (await mdQueueFor(row.key, row.id)).find((r) => r.qid === row.qid);
      if (!kept) return;
      taken = { ...kept, message_nonce: kept.message_nonce ?? uuid() };
      if (!kept.message_nonce) await mdQueuePut(taken);
    }
    await send(taken, () => landed(taken));
    if (model?.delivered(taken.items)) later = model;
    else await discardUnsent(row.qid);
    // Without Web Locks a card opened meanwhile has the row under a new name.
    for (const other of await mdQueueFor(row.key, row.id))
      if (other.message_nonce === taken.message_nonce && other.qid !== later?.qid)
        await discardUnsent(other.qid);
  } finally {
    release?.();
    byHand.delete(row.qid);
    changed();
  }
  later?.resume();
}

export const sending = (qid) => byHand.has(qid);

// Ask the tab that owns `qid` to let go of it, keeping the row. Resolves as
// hold() does, with null when it does not: a frozen tab hears nothing.
function askFor(qid) {
  // Queued before the owner is asked, so the row is not claimed in between.
  const wait = hold(qid, { signal: AbortSignal.timeout(LET_GO_WAIT_MS) });
  tabs?.postMessage({ letGo: qid });
  return wait;
}

function letGo(qid) {
  if (byHand.has(qid)) return; // this tab's person is sending it
  for (const { opening } of models.values())
    opening.then((model) => model?.qid === qid && model.yieldRow(), () => {});
}

// Whether the Send that is all `row` holds reached the agent. Only an archived
// session is asked: its page takes nothing new, so nothing goes out by this.
async function landed({ key, id, draft }) {
  const [head, ...rest] = draft.pending;
  if (!head?.nonce || rest.length) return false;
  const { nonce, attachments } = head;
  try {
    const reply = await call(key, "markdown.send", {
      artifact_id: id, revision: draft.revision, version: draft.version, nonce, attachments,
    });
    return reply.accepted === true;
  } catch (error) {
    if (UNREACHED.has(error.code)) throw error;
    return false;
  }
}

// The page of an archived session cannot be read, but its queued Send may have
// arrived before the archive. True when that was all the row held, which goes.
async function arrived(key, id, row, report) {
  const owned = await takeRow(key, id, row.qid, patient()); // open() let go of it
  if (!owned) return false;
  row.qid = owned.qid; // a new name without Web Locks
  try {
    const { draft } = owned.row;
    const [head] = draft.pending;
    const alone = { key, id, draft: { ...draft, pending: [head] } };
    if (!(await landed(alone))) return false; // false for anything but a Send
    draft.pending.shift();
    if (draft.pending.length) await mdQueuePut(owned.row);
    else await mdQueueDrop(owned.qid);
    report.sent.push({ title: owned.row.title || "A page" });
    changed();
    return !draft.pending.length;
  } catch {
    return false; // out of reach: the row stays, and is asked again
  } finally {
    owned.release();
  }
}

// The server answers again for the sessions `own(key)` accepts: every queue
// they have on this device goes out. Answers {sent, asks}: the Sends accepted
// with no card to show it, and the queues that newly need the person. Rounds
// run one after another, since each names its own server.
export function flushQueues(own = () => true) {
  const next = round.then(() => sweep(own));
  round = next.catch(() => {});
  return next;
}

async function sweep(own) {
  const report = { sent: [], asks: [] };
  await (moved ??= takeOver());
  // First the queues this tab holds open, and their copies.
  await Promise.all(
    [...models.values()].map(async ({ opening }) => {
      const model = await opening.catch(() => null); // null: no row to send
      if (!model || !own(model.key)) return;
      const before = { why: model.why, sends: model.sends };
      await model.reached();
      if (!model.onScreen()) tell(report, model, before);
    }),
  );
  for (const row of await mdQueueAll()) {
    if (!own(row.key)) continue;
    if (row.why === "missing") ask(report, row);
    // Without Web Locks nothing else says this tab's own rows are taken.
    if (!holder(row.qid) && !GONE.has(row.why) && !row.message_nonce) await flushRow(row, report);
  }
  return report;
}

// A queue that newly needs the person. One whose session is gone has no card to
// be found on, so it is told once in each page load while it is there.
function ask(report, { qid, key, id, title, why }) {
  if (why === "missing") {
    if (told.has(qid)) return;
    told.add(qid);
  }
  report.asks.push({ qid, key, id, title: title || "A page", why });
}

// What `model` did since `before` that no card says.
function tell(report, model, before, asks = true) {
  if (model.sends > before.sends) report.sent.push({ title: model.title || "A page" });
  if (asks && model.why && model.why !== before.why) ask(report, model);
}

// One row nothing holds, sent through a model with no card. A card that opens
// the page meanwhile shares that model, which then stays open. The page's slot
// is taken before the row, so no card can look for the row in between.
async function flushRow({ key, id, qid }, report) {
  const page = pageOf(key, id);
  await models.get(page)?.opening.catch(() => {}); // a card's claim comes first
  if (models.get(page)?.model?.qid === qid) return;
  let held = null;
  let shared = null;
  let model;
  const take = async () => (held = await takeRow(key, id, qid, { ifAvailable: true }));
  try {
    if (models.has(page)) model = await open(key, id, take);
    else {
      shared = register(key, id, async () => (await take()) ?? (shared.carded ? claim(key, id) : null));
      model = await shared.opening;
    }
  } catch (error) {
    // The page cannot be read any more: the row stays, and says why.
    const row = held?.row;
    const why = PARKED_BY[error.code] ?? "refused";
    if (row && why === "archived" && (await arrived(key, id, row, report))) return;
    if (row && !UNREACHED.has(error.code) && row.why !== why && (await mdQueueMark(row.qid, why))) {
      changed();
      ask(report, { ...row, why });
    }
    return;
  }
  if (!model) return; // another owner has the row
  await model.flush();
  // A card on screen with nothing queued takes a row that asks, and shows it.
  const card = models.get(page)?.model;
  const stuck = model.conflict || model.invalid || model.error;
  const takes = stuck && card && card !== model && card.onScreen() && !card.draft.pending.length;
  if (!model.onScreen()) tell(report, model, { why: held?.row.why ?? "", sends: 0 }, !takes);
  await model.settled();
  if (!shared?.carded) closeQueue(model);
  if (takes) card.reload();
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
function hold(qid, options) {
  return new Promise((resolve) => {
    navigator.locks
      // The lock lasts while the callback's promise is pending: its resolver is
      // the release.
      .request(PREFIX + qid, options, (lock) => (lock ? new Promise(resolve) : resolve(null)))
      .catch(() => resolve(null));
  });
}

// Own the row `qid`: {qid, row, release}, or null when it is another owner's or
// gone. Without Web Locks (plain http) owning a row is renaming it: a live tab
// that had it writes a row of its own next time, and overwrites nothing.
async function takeRow(key, id, qid, options) {
  if (byHand.has(qid)) return null;
  if (!navigator.locks) {
    const row = await mdQueueTake(qid, uuid());
    return row && { qid: row.qid, row, release: () => {} };
  }
  const release = await hold(qid, options);
  if (!release) return null;
  // Read again: its last owner may have sent or changed it meanwhile.
  const row = (await mdQueueFor(key, id)).find((r) => r.qid === qid);
  if (row) return { qid, row, release };
  release();
  return null;
}

const patient = () => ({ signal: AbortSignal.timeout(LOCK_WAIT_MS) });

// The page's oldest row this tab can own, or a new name for one.
async function claim(key, id) {
  for (const { qid } of await mdQueueFor(key, id)) {
    const held = await takeRow(key, id, qid, patient());
    if (held) return held;
  }
  const qid = uuid();
  return { qid, row: null, release: (navigator.locks && (await hold(qid, patient()))) || (() => {}) };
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
async function open(key, id, claimRow) {
  await (moved ??= takeOver());
  // Own the row before reading the page: its last owner may still be sending
  // from it, and a draft built on an older read would conflict with that.
  const held = await claimRow();
  if (!held) return null;
  const { row } = held;
  let { qid, release } = held; // a row handed to another tab is left for a new name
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
  // The files the page lists, from the last read: a reply to a save has none,
  // and a read with none means none. A copy kept before pages had files says
  // nothing, which removes nothing from the device.
  const listOf = (read) => ({ assets: read.assets ?? [], listed: read.revision });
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
  let heldBack = Boolean(unsent); // left from before, or the server was out of reach
  let flying = Promise.resolve(); // the flush under way, or the last one
  let written = Promise.resolve();
  let message = row?.message_nonce; // set while the answers wait to go as a message
  let yielding = false; // another tab asked for the row
  const model = {
    key,
    id,
    title: remote?.title || row?.title || kept?.title || "",
    qid,
    draft,
    status: "",
    memory: false, // the device refused to store the queue
    copy: !remote, // opened from the device, not yet checked against the server
    // The page's files, and `listed`, the revision whose list they are.
    ...(remote ? listOf(remote) : { assets: kept?.assets, listed: kept?.listed ?? kept?.revision }),
    kept: Promise.resolve(), // the copy being written to the device
    behind: false, // the server holds something newer than this copy
    waiting: false, // the last call did not reach the server
    // What keeps the queue here: conflict, invalid, refused, or one of PARKED.
    why: row?.why ?? "",
    sends: 0, // Sends the server accepted through this model
    onScreen: () => false,
    reload: () => {}, // mount the card again, to take another row
    update: () => {},
    enqueue,
    flush,
    keep,
    cancel,
    editHeld,
    discardEdit,
    drop,
    reached,
    settled: () => written,
    idle: () => flying,
    row: () => ({ ...row, qid, key, id, title: model.title, draft, why: model.why, message_nonce: message }),
    asMessage,
    delivered,
    resume,
    yieldRow,
    release,
  };
  // What the device opens this page from next time, with no connection.
  function keepCopy({ revision, version, md, css, js, state }) {
    const { title, assets, listed } = model;
    return (model.kept = mdPagePut(key, id, {
      title, revision, version, md, css, js, state, assets, listed,
    }));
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
      // What else the row holds is kept: it is not this queue's to drop.
      written = mdQueuePut(model.row()).then(stored);
    else {
      forgetTabCopy();
      written = mdQueueDrop(qid);
    }
    written.then(changed);
    return written;
  }
  // The row as a message, taken at one instant: its text, its nonce and the
  // items it speaks for.
  async function asMessage() {
    message ??= uuid();
    const taken = { ...structuredClone(model.row()), items: [...draft.pending] };
    await persist();
    return taken;
  }
  // The message that spoke for `items` arrived. True when later answers stay;
  // with none, the caller drops the row.
  function delivered(items) {
    const later = draft.pending.filter((item) => !items.includes(item));
    if (!later.length) return false;
    draft.pending.splice(0, draft.pending.length, ...later);
    message = undefined;
    model.why = "";
    return true;
  }
  // Another tab's person sends these answers: the row is theirs. What is on its
  // way finishes first; then this model goes on under a new name with nothing
  // queued, and its card reads the page again.
  async function yieldRow() {
    if (yielding) return;
    yielding = true;
    const name = uuid();
    const next = (navigator.locks && (await hold(name, patient()))) || (() => {});
    await flying;
    for (let seen; seen !== written; ) await (seen = written);
    yielding = false;
    // What the device did not take is not in the row, so it stays here.
    if (model.memory) return next();
    release();
    release = model.release = next;
    qid = model.qid = name;
    draft.pending.length = 0;
    message = undefined;
    model.why = "";
    model.conflict = model.error = null;
    model.invalid = false;
    status("Another tab is sending these answers");
    model.reload();
  }
  function status(text) {
    model.status = text;
    model.update();
  }
  function enqueue(item) {
    const last = draft.pending.at(-1);
    // A Send pressed again while it waits: the same page, and nothing new
    // attached (the press took the attachment with it). It goes out once.
    if (item.nonce && last?.nonce && same(item.snapshot, last.snapshot) &&
        (!item.attachments.length || same(item.attachments, last.attachments))) {
      model.update();
      flush();
      return;
    }
    // Replace only unsent drafts of the same kind after the last barrier.
    if (draft.pending.length > 1 &&
        ((item.files && last.files) || ("value" in item && "value" in last)))
      draft.pending.pop();
    draft.pending.push(item);
    message = undefined; // new answers are a new message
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
    const { files: original, state: answered } = draft.confirmed;
    draft.revision = remote.revision;
    draft.version = remote.version;
    draft.confirmed = { files: filesOf(remote), state: remote.state };
    // The Send itself conflicted: the answers it stood on were saved before it
    // was queued, so they are not in the queue. Put them back. Behind a save of
    // sources they are not, and the Send asks for a new press instead.
    if (draft.pending[0].nonce && answered !== null && !same(answered, remote.state))
      draft.pending.unshift({ value: answered });
    if (!draft.pending[0].files && !same(original, draft.confirmed.files))
      draft.pending.unshift({ files: original });
    model.conflict = null;
    model.why = "";
    resume();
  }
  function cancel() {
    const refused = model.error && draft.pending[0]?.nonce;
    if (busy || !(model.invalid || refused)) return;
    draft.pending.shift();
    model.invalid = false;
    model.error = null;
    model.why = "";
    // With nothing left, answers that are only on screen (after a conflict, the
    // ones this Send stood on) give way to what the server holds.
    const stale = !draft.pending.length &&
      !same([draft.files, draft.state], [draft.confirmed.files, draft.confirmed.state]);
    resume();
    if (stale) written.then(() => model.reload());
  }
  // Why an edit to the sources is not saved yet, or null with none queued:
  // "waiting" for the server, "stuck" until the person acts, or "saving". The
  // page does not run meanwhile, and its card says so (markdown-card.js).
  function editHeld() {
    if (!draft.pending.some((item) => item.files)) return null;
    if (model.waiting) return "waiting";
    return model.error || model.why || message ? "stuck" : "saving";
  }
  // The person gave up their edit to the sources, and nothing else: answers and
  // a Send go on, on the sources the server holds. An edit that is on its way
  // cannot be taken back, so nothing is dropped then.
  function discardEdit() {
    if (busy || byHand.has(qid) || yielding || model.conflict) return false;
    const first = draft.pending.findIndex((item) => item.files);
    if (first < 0) return false;
    draft.files = { ...draft.confirmed.files };
    // A Send behind the edit has not left the device. It stood on the sources
    // that go, and would be refused as changed content.
    for (const item of draft.pending.slice(first))
      if (item.nonce) {
        item.snapshot = { ...item.snapshot, files: draft.files };
        delete item.reconcile;
      }
    if (first === 0) model.error = null; // a refusal was of the edit
    draft.pending.splice(0, draft.pending.length, ...draft.pending.filter((item) => !item.files));
    message = undefined; // what is left is a new message
    if (!draft.pending.length || (model.why === "refused" && !model.error)) model.why = "";
    resume();
    if (model.copy && !draft.pending.length) status(`Saved copy r${draft.revision} · no connection`);
    return true;
  }
  // The person gave up these answers.
  function drop() {
    draft.pending.length = 0;
    model.why = "";
    return persist();
  }
  // The server answers again. What is queued goes out; with nothing queued the
  // page is read again, and a card that fell behind says so.
  async function reached() {
    model.error = null;
    const idle = !draft.pending.length;
    if (!idle) await flush();
    if (draft.pending.length) return;
    const { revision, version } = draft;
    let latest;
    try {
      latest = await call(key, "markdown.read", { artifact_id: id });
    } catch (error) {
      if (model.copy && !UNREACHED.has(error.code)) status(error.message);
      return;
    }
    if (draft.pending.length) return flush(); // written while it was read
    // A save of this card's came back meanwhile: the read is the older one.
    if (draft.revision !== revision || draft.version !== version) return;
    Object.assign(model, listOf(latest));
    if (latest.revision === revision && latest.version === version) {
      if (!model.copy) return model.update(); // the list may be news
      model.copy = false;
      keepCopy(latest);
      if (idle) status("Saved r" + revision);
      else model.update();
    } else {
      model.behind = true;
      // The card mounts again, perhaps from the device: with the older page
      // still there it would fall behind again, and remount for ever. A device
      // that cannot take the newer one leaves "Load published" to the person.
      const kept = (await keepCopy(latest)) || !(await mdPageGet(key, id));
      status(`Saved ${model.copy ? "copy " : ""}r${revision} · the page has changed`);
      if (!kept) return;
    }
    model.follow?.();
  }
  // Answers the flush under way, so a caller can wait for it.
  function flush() {
    const held = GONE.has(model.why) || byHand.has(qid) || message || yielding;
    if (!busy && !held && !model.conflict && !model.error && !model.invalid) flying = drain();
    return flying;
  }
  // The queue stays, and its row says why.
  function stays(why) {
    model.why = why;
    persist();
  }
  // The page or its answers moved under the queue: the person chooses.
  function clash(remote) {
    model.copy = model.behind = false; // the server has been heard
    Object.assign(model, listOf(remote));
    model.conflict = remote;
    stays("conflict");
    status("Conflict");
  }
  // Without Web Locks (plain http) no tab can ask for the row, so before
  // anything leaves: false when it is gone, another tab's now, or it went as a
  // message. Before a save too, whose write would take the nonce off the row.
  async function stillOurs() {
    await written;
    if (model.memory || tabCopy) return true; // the row was never on the device
    const kept = (await mdQueueFor(key, id)).find((r) => r.qid === qid);
    if (!kept) return yieldRow(), false; // not awaited: it waits for this flush
    if (!kept.message_nonce) return true;
    message = kept.message_nonce;
    status(PARKED.unconfirmed);
    return false;
  }
  async function drain() {
    busy = true;
    model.waiting = false;
    let accepted = false;
    const ask = (op, params) => call(key, op, { ...params, artifact_id: id });
    try {
      while (draft.pending.length) {
        if (!navigator.locks && !(await stillOurs())) return;
        const item = draft.pending[0];
        status(item.nonce ? "Sending…" : "Saving…");
        const base = { revision: draft.revision, version: draft.version };
        if (item.nonce) {
          const reconciled = item.reconcile?.version === base.version &&
            same(item.snapshot.files, draft.confirmed.files);
          if (!reconciled && !same(item.snapshot, draft.confirmed)) {
            model.invalid = true;
            stays("invalid");
            status("Content changed. Discard this request and send again.");
            return;
          }
          await written; // the nonce is on the device before it leaves
          const reply = await ask("markdown.send", { ...base, nonce: item.nonce, attachments: item.attachments });
          if (reply.error === "conflict") {
            clash(await ask("markdown.read", {}));
            return;
          }
          draft.pending.shift();
          model.why = "";
          model.sends++;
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
            clash(remote);
            return;
          }
          Object.assign(model, listOf(remote));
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
        model.why = "";
        persist();
      }
      keepCopy({ ...draft.confirmed.files, revision: draft.revision, version: draft.version, state: draft.confirmed.state });
      status(accepted ? "Accepted" : "Saved r" + draft.revision);
      if (accepted)
        written.then(async () => {
          // Another tab's row of the page, or an answer typed since, is still owed.
          if (!draft.pending.length && !(await mdQueueFor(key, id)).length) onAccepted(key, id);
        });
      if (heldBack) {
        heldBack = false;
        tabs?.postMessage(pageOf(key, id));
        recheck(pageOf(key, id), model);
      }
    } catch (error) {
      if (UNREACHED.has(error.code)) {
        model.waiting = heldBack = true;
        const send = draft.pending.some((item) => item.nonce);
        status(model.memory ? (send ? QUEUED_UNKEPT : WAITING_UNKEPT) : send ? QUEUED : WAITING);
        return;
      }
      if (PARKED_BY[error.code]) {
        stays(PARKED_BY[error.code]);
        status(PARKED[model.why]);
        return;
      }
      if (draft.pending[0]?.nonce && INVALID.has(error.code)) {
        model.invalid = true;
        stays("invalid");
        status(error.message + " Discard this request, correct the data and send again.");
        return;
      }
      model.error = error;
      stays("refused");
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
    reading.then(
      async (late) => {
        // Kept before anything else: a slow link must not be read for nothing.
        if (model.copy) {
          model.assets = listOf(late);
          await keepCopy(late);
        }
        reached();
      },
      (error) => {
        if (!UNREACHED.has(error.code)) reached();
      },
    );
  }
  if (GONE.has(model.why)) model.status = PARKED[model.why];
  else if (message && draft.pending.length) model.status = PARKED.unconfirmed;
  else if (draft.pending.length) flush();
  else model.status = model.copy ? `Saved copy r${draft.revision} · no connection` : "Saved r" + draft.revision;
  return model;
}
