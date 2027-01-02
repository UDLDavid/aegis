// What this device keeps of what it has seen, for reading with no connection
// and for a cold start that asks the server only for what changed: the last
// Fleet, the KEEP transcripts saved most recently (as the wire carried them,
// without collapsed detail), the outbox of messages written offline
// (outbox.js), the state an artifact's page saved that the server has not
// acknowledged (artifacts.js), and, for Markdown pages, a copy of the
// KEEP_PAGES opened last and the queue of answers and Sends the server has
// not taken (markdown-queue.js), and the clips those pages play
// (markdown-media.js). Copies, clips and queues are separate stores, so
// dropping a copy or a clip can never touch an answer. Answers come before
// clips: a clip is not stored into the last RESERVE bytes, and an answer that
// does not fit takes clips away until it does. One IndexedDB database
// per origin. Every call resolves, never rejects: a browser without IndexedDB,
// or with storage blocked, keeps nothing and aegis works online as before.

const DB = "aegis";
const VERSION = 4;
const KEEP = 20;
const KEEP_PAGES = 50;
const RESERVE = 16 * 1024 * 1024;
const STORES = ["fleet", "transcripts", "outbox", "pages", "mdpages", "mdqueue", "mdclips", "mdmedia"];
const INDEXES = [
  ["transcripts", "seq"], ["mdpages", "opened_at"], ["mdqueue", "page"], ["mdclips", "page"],
];
const pageKey = (key, id) => `${key}\n${id}`;
let opening = null;

function open() {
  if (!opening)
    opening = new Promise((resolve) => {
      if (!globalThis.indexedDB) return resolve(null);
      let req;
      try {
        req = indexedDB.open(DB, VERSION);
      } catch {
        return resolve(null);
      }
      req.onupgradeneeded = () => {
        const db = req.result;
        for (const name of STORES) if (!db.objectStoreNames.contains(name)) db.createObjectStore(name);
        for (const [store, index] of INDEXES) {
          const os = req.transaction.objectStore(store);
          if (!os.indexNames.contains(index)) os.createIndex(index, index);
        }
      };
      req.onsuccess = () => {
        const db = req.result;
        // A newer build's upgrade waits for every older connection to close.
        db.onversionchange = () => {
          db.close();
          opening = null;
        };
        // After a blocked open this comes late: later calls get the database.
        opening = Promise.resolve(db);
        resolve(db);
      };
      req.onerror = () => resolve(null);
      // A tab on an older build holds the upgrade: nothing waits for it.
      req.onblocked = () => resolve(null);
    });
  return opening;
}

// One transaction on `stores`, a name or a list of them; `fn` gets one object
// store per name and returns an IDBRequest whose result is the answer, or
// nothing. Any failure answers null.
async function run(stores, mode, fn) {
  const db = await open();
  if (!db) return null;
  return new Promise((resolve) => {
    let out = null;
    try {
      const tx = db.transaction(stores, mode);
      const req = fn(...[stores].flat().map((store) => tx.objectStore(store)));
      if (req) req.onsuccess = () => (out = req.result ?? null);
      tx.oncomplete = () => resolve(out);
      tx.onerror = tx.onabort = () => resolve(null);
    } catch {
      resolve(null);
    }
  });
}

export const saveFleet = (metas) => run("fleet", "readwrite", (os) => os.put({ metas, saved_at: Date.now() }, "home"));
export const loadFleet = () => run("fleet", "readonly", (os) => os.get("home"));
export const loadTranscript = (key) => run("transcripts", "readonly", (os) => os.get(key));

// One transaction: the next `seq` (two saves can share a millisecond, so
// saved_at alone cannot order them), the put, and the oldest beyond KEEP
// dropped. Walks the `seq` index's keys only: reading every record would
// read every kept transcript's entries on each save.
export const saveTranscript = (key, { entries, rev }) =>
  run("transcripts", "readwrite", (os) => {
    const bySeq = os.index("seq");
    bySeq.openKeyCursor(null, "prev").onsuccess = (ev) => {
      const seq = (ev.target.result?.key ?? 0) + 1;
      os.put({ entries, rev, saved_at: Date.now(), seq }, key).onsuccess = () => {
        os.count().onsuccess = (c) => {
          let extra = c.target.result - KEEP;
          if (extra <= 0) return;
          bySeq.openKeyCursor().onsuccess = (e) => {
            const cur = e.target.result;
            if (!cur || extra-- <= 0) return;
            os.delete(cur.primaryKey);
            cur.continue();
          };
        };
      };
    };
  });

// A refused token empties the device, except unsent answers: the queues, and
// the states historical pages have not sent.
export async function clearDevice() {
  for (const name of ["fleet", "transcripts", "outbox", "mdpages", "mdclips", "mdmedia"])
    await run(name, "readwrite", (os) => os.clear());
}

// The outbox store, for outbox.js: one draft per session key. Every change is
// one read-modify-write transaction, so two tabs, or a flush and a typed
// message, never overwrite each other.
export const outboxDelete = (key) =>
  inTurn(key, () => run("outbox", "readwrite", (os) => os.delete(key)));

// Appends and discards of one draft go one at a time, so one that is waiting
// for room is not overtaken by the next.
const turns = new Map(); // key -> the last one asked for
function inTurn(key, fn) {
  const next = (turns.get(key) ?? Promise.resolve()).then(fn);
  turns.set(key, next);
  return next;
}

// `fn(draft or undefined)` returns the draft to store, or null to delete it,
// or undefined to leave it; answers what was there before.
const outboxChange = (key, fn) =>
  run("outbox", "readwrite", (os) => {
    const req = os.get(key);
    req.addEventListener("success", () => {
      const next = fn(req.result);
      if (next === null) os.delete(key);
      else if (next !== undefined) os.put(next, key);
    });
    return req;
  });

// A message written offline. Appended to the session's draft; while that draft
// is being sent, kept aside in `more` (with the revision its writer saw) to
// become the next draft once the send settles. `nonce` is that of a send that
// went out and got no answer: kept only while the draft is that text alone,
// since the server answers a nonce it has seen with its first delivery. Like an
// answer, it takes clips away on a device that will not store it.
export const outboxAppend = (key, text, rev, nonce) => {
  const append = (d) => {
    if (!d) return { text, rev, written_at: Date.now(), state: "queued", ...(nonce && { nonce }) };
    if (d.state === "sending") return { ...d, more: d.more ? `${d.more}\n\n${text}` : text, moreRev: d.moreRev ?? rev };
    const { nonce: _, ...rest } = d;
    return { ...rest, text: `${d.text}\n\n${text}` };
  };
  // outboxChange answers what was there, which for a new draft is the same
  // nothing as a failure: ask whether the transaction committed.
  const put = async () =>
    (await run("outbox", "readwrite", (os) => {
      const req = os.get(key);
      req.addEventListener("success", () => os.put(append(req.result), key));
      return os.count();
    })) !== null;
  return inTurn(key, () => withRoom(put));
};

// Mark a draft as being sent if `ok(draft)` holds, judged inside the same
// transaction; answers the draft as it was, or null when it did not hold (say,
// another tab claimed it first). The draft stays on the device until the
// send's answer settles it.
export const outboxClaim = (key, ok = (d) => d.state === "queued") => {
  let took = null;
  return outboxChange(key, (d) => {
    if (!d || !ok(d)) return undefined;
    took = d;
    return { ...d, state: "sending", sent_at: Date.now() };
  }).then(() => took);
};

// The answer to a send: "sent" deletes the draft (or makes what was written
// meanwhile the next one); anything else puts it back in `state`, with `error`
// for a refusal the person should read. A draft discarded mid-send stays gone.
export const outboxSettle = (key, state, error = "") =>
  outboxChange(key, (d) => {
    if (!d) return undefined;
    if (state === "sent")
      return d.more ? { text: d.more, rev: d.moreRev ?? -1, written_at: Date.now(), state: "queued" } : null;
    const { more, moreRev, nonce, ...rest } = d;
    const text = more ? `${d.text}\n\n${more}` : d.text;
    return { ...rest, text, state, ...(error && { error }), ...(!more && nonce && { nonce }) };
  });

export async function outboxAll() {
  const vals = await run("outbox", "readonly", (os) => os.getAll());
  const keys = await run("outbox", "readonly", (os) => os.getAllKeys());
  return vals && keys ? keys.map((k, i) => [k, vals[i]]) : [];
}

// The pages store: the latest state an artifact's page saved that the server
// has not acknowledged, one record per artifact and session, {key, id, state,
// saved_at}. It is written before the save is sent and dropped once the server
// answers, so a connection that dies mid-save, or a tab closed offline, loses
// nothing the person did in the page.
export const pageStatePut = (key, id, state) =>
  keepAnswer("pages", pageKey(key, id), { key, id, state, saved_at: Date.now() });
export const pageStateDrop = (key, id) => dropAnswer("pages", pageKey(key, id));
export const pageStateAll = async () => (await run("pages", "readonly", (os) => os.getAll())) || [];

// A Markdown page as it was last read from the server, {title, revision,
// version, md, css, js, state}, so it opens with no connection. The copies
// opened longest ago beyond KEEP_PAGES are dropped in the same transaction.
export const mdPagePut = (key, id, page) =>
  run("mdpages", "readwrite", (os) => {
    const record = { key, id, page: pageKey(key, id), ...page, opened_at: Date.now() };
    const req = os.put(record, pageKey(key, id));
    req.addEventListener("success", () => {
      os.count().onsuccess = (c) => {
        let extra = c.target.result - KEEP_PAGES;
        if (extra <= 0) return;
        os.index("opened_at").openKeyCursor().onsuccess = (e) => {
          const cur = e.target.result;
          if (!cur || extra-- <= 0) return;
          os.delete(cur.primaryKey);
          cur.continue();
        };
      };
    });
    return req;
  }).then((done) => done !== null);
export const mdPageGet = (key, id) => run("mdpages", "readonly", (os) => os.get(pageKey(key, id)));

// The newest write asked for of each answer: one that had to make room first
// gives way to it, so it cannot undo it or bring back what was dropped since.
const written = new Map(); // store and key -> the promise of that write

// Run `put` until it answers true. Each time the device will not take what the
// person wrote, one page's clips go, the longest unused first: never anything
// else. `overtaken` answers a newer write of the same record, which then stands
// for this one.
async function withRoom(put, overtaken = () => null) {
  if (await put()) return true;
  for (const { key, id, page, bytes } of await mdMediaAll()) {
    if (!bytes) continue;
    await mdMediaDrop(key, id, "space");
    tellDropped(page);
    const newer = overtaken();
    if (newer) return newer;
    if (await put()) return true;
  }
  return false;
}

// Store an answer, true once it is committed.
function keepAnswer(store, k, record) {
  const at = `${store}\n${k}`;
  const put = async () => (await run(store, "readwrite", (os) => os.put(record, k))) !== null;
  const mine = withRoom(put, () => written.get(at) !== mine && written.get(at));
  written.set(at, mine);
  return mine;
}

function dropAnswer(store, k) {
  const done = run(store, "readwrite", (os) => os.delete(k));
  written.set(`${store}\n${k}`, done.then(() => true));
  return done;
}

// The tabs showing `page`, this one too, read its row again (markdown-media.js).
function tellDropped(page) {
  if (!globalThis.BroadcastChannel) return;
  const tabs = new BroadcastChannel("aegis.media");
  tabs.postMessage({ page, dropped: true });
  tabs.close();
}

// The queues, for markdown-queue.js: one row per queue, {qid, key, id, title,
// draft, why, message_nonce?}. A page can have several, one per tab that wrote
// with no connection. mdQueuePut answers true only once the row is committed.
export const mdQueuePut = (row) =>
  keepAnswer("mdqueue", row.qid, { ...row, page: pageKey(row.key, row.id), saved_at: Date.now() });
export const mdQueueDrop = (qid) => dropAnswer("mdqueue", qid);
// Move a row to the name `to` in one transaction, and answer it; null when it
// is gone. How a tab takes a row where there are no Web Locks.
export const mdQueueTake = async (qid, to) => {
  let taken = null;
  const done = await run("mdqueue", "readwrite", (os) => {
    const req = os.get(qid);
    req.addEventListener("success", () => {
      if (!req.result) return;
      taken = { ...req.result, qid: to };
      os.delete(qid);
      os.put(taken, to);
    });
    return req;
  });
  return done && taken;
};
// Say why a queue waits, if its row is still there; true when it was written.
export const mdQueueMark = async (qid, why) => {
  let marked = false;
  const done = await run("mdqueue", "readwrite", (os) => {
    const req = os.get(qid);
    req.addEventListener("success", () => {
      if (!req.result) return;
      marked = true;
      os.put({ ...req.result, why }, qid);
    });
    return req;
  });
  return done !== null && marked;
};
const oldestFirst = (rows) => (rows || []).sort((a, b) => a.saved_at - b.saved_at);
export const mdQueueFor = async (key, id) =>
  oldestFirst(await run("mdqueue", "readonly", (os) => os.index("page").getAll(pageKey(key, id))));
export const mdQueueAll = async () => oldestFirst(await run("mdqueue", "readonly", (os) => os.getAll()));

// The clips, for markdown-media.js. `mdmedia` holds one row per page, {key, id,
// page, title, revision, assets, want, gone, why, used_at}: the newest list seen
// and the revision it lists, the fingerprints wanted, those deleted from this
// device and not asked for again, and why ("", "sent", "person", "age" or
// "space"). While the person has answers on another revision, or a tab still
// shows one, `assets` and `want` also keep what was there before. A page that
// lost all its files keeps its row, with nothing wanted, so an older list does
// not bring them back. `mdclips` holds the clips themselves,
// {key, id, page, sha256, name, size, blob}, one per page and fingerprint. A
// clip is written only once it is whole and only while its row wants it, in one
// transaction over both stores, so a download that ends late stores nothing.
const MEDIA = ["mdmedia", "mdclips"];
// True once the transaction committed. The count only gives `run` an answer
// that is never null.
const committed = async (fn, stores = MEDIA) =>
  (await run(stores, "readwrite", (...os) => {
    fn(...os);
    return os[0].count();
  })) !== null;
const then = (req, fn) => req.addEventListener("success", () => fn(req.result));
// Delete the page's clips except those `keep` names, without reading them.
const dropClips = (clips, page, keep = new Set()) =>
  then(clips.index("page").getAllKeys(page), (keys) => {
    for (const k of keys) if (!keep.has(k)) clips.delete(k);
  });

// The page as a tab sees it, used just now: `assets` is the list of `revision`,
// and `held` says the tab shows another revision. A list older than the row's
// changes nothing, unless that tab's page still needs it. Answers the row.
export async function mdMediaOpen(key, id, {
  title, assets = [], want = assets.map((asset) => asset.sha256), revision = 0, held = false,
}) {
  const page = pageKey(key, id);
  let row = { want: [], gone: [], why: "" };
  const done = await committed((media, clips, queue) =>
    then(media.get(page), (was) => then(queue.index("page").getAll(page), (queued) => {
      const older = was?.revision > revision;
      const latest = older ? was.revision : revision;
      const both = held ||
        queued.some(({ draft }) => draft?.pending?.length && draft.revision !== latest);
      if (older && !both) {
        row = { ...was, used_at: Date.now() };
        media.put(row, page);
        return;
      }
      const before = older || both ? was : null;
      const named = new Map(
        [...(before?.assets ?? []), ...assets].map((asset) => [asset.name, asset]),
      );
      const wanted = [...new Set([...(before?.want ?? []), ...want])];
      if (!wanted.length && !was) return; // a page that never had files
      const gone = (was?.gone ?? []).filter((sha256) => wanted.includes(sha256));
      row = {
        key, id, page, title: older ? was.title : title, revision: latest,
        assets: [...named.values()], want: wanted, gone, why: gone.length ? was.why : "",
        used_at: Date.now(),
      };
      media.put(row, page);
      dropClips(clips, page, new Set(wanted.map((sha256) => pageKey(page, sha256))));
    })), [...MEDIA, "mdqueue"]);
  return done ? row : null;
}

// Whether `size` more bytes leave RESERVE free, as far as the browser says.
async function roomFor(size) {
  const { quota, usage } = (await navigator.storage?.estimate?.().catch(() => null)) ?? {};
  return !(quota - usage < size + RESERVE);
}

// "kept"; "unwanted" when the page no longer asks for it; "refused" when the
// device will not store it.
export async function mdClipPut(key, id, { sha256, name, size, blob }) {
  if (!(await roomFor(size))) return "refused";
  const page = pageKey(key, id);
  let answer = "unwanted";
  const done = await committed((media, clips) =>
    then(media.get(page), (row) => {
      if (!row?.want.includes(sha256) || row.gone.includes(sha256)) return;
      clips.put({ key, id, page, sha256, name, size, blob }, pageKey(page, sha256));
      answer = "kept";
    }));
  return done ? answer : "refused";
}

export const mdMediaGet = (key, id) => run("mdmedia", "readonly", (os) => os.get(pageKey(key, id)));

// Delete the clips no row claims: nothing else would ever free them.
export const mdMediaSweep = () =>
  committed((media, clips) =>
    then(media.getAll(), (rows) => {
      const claimed = new Set(rows.flatMap((row) => row.want.map((sha256) => pageKey(row.page, sha256))));
      then(clips.getAllKeys(), (keys) => {
        for (const k of keys) if (!claimed.has(k)) clips.delete(k);
      });
    }));

export const mdClipGet = (key, id, sha256) =>
  run("mdclips", "readonly", (os) => os.get(pageKey(pageKey(key, id), sha256)));
export const mdClipsFor = async (key, id) =>
  (await run("mdclips", "readonly", (os) => os.index("page").getAll(pageKey(key, id)))) || [];

// Every page's row with the bytes its stored clips take, longest unused first.
export async function mdMediaAll() {
  let rows, clips;
  await run(MEDIA, "readonly", (media, stored) => {
    then(media.getAll(), (all) => (rows = all));
    then(stored.getAll(), (all) => (clips = all));
  });
  const bytes = new Map();
  for (const clip of clips || []) bytes.set(clip.page, (bytes.get(clip.page) ?? 0) + clip.size);
  return (rows || [])
    .map((row) => ({ ...row, bytes: bytes.get(row.page) ?? 0 }))
    .sort((a, b) => a.used_at - b.used_at);
}

// Delete the page's clips and remember why, so they are not downloaded again by
// themselves; `why` null forgets the page altogether.
export async function mdMediaDrop(key, id, why) {
  const page = pageKey(key, id);
  // Deletions alone first: a device over its quota aborts any transaction that
  // also writes, its deletions with it.
  await committed((_, clips) => dropClips(clips, page));
  return committed((media, clips) => {
    dropClips(clips, page);
    if (why === null) media.delete(page);
    else then(media.get(page), (row) => row && media.put({ ...row, gone: [...row.want], why }, page));
  });
}

// The page was used without being opened anew.
export const mdMediaUsed = (key, id) => {
  const page = pageKey(key, id);
  return committed((media) =>
    then(media.get(page), (row) => row && media.put({ ...row, used_at: Date.now() }, page)));
};

// The person asks for the deleted clips again.
export const mdMediaAgain = (key, id) => {
  const page = pageKey(key, id);
  return committed((media) =>
    then(media.get(page), (row) => row && media.put({ ...row, gone: [], why: "" }, page)));
};
