// One Markdown page's clips on this device: downloads them, hands each to the
// page's frame as a Blob, removes them. No DOM: markdown-card.js draws the line
// and talks to the frame; devicestore.js keeps the clips.
//
// A page has one Media per tab, shared by its card, viewer and pane, and it
// goes on downloading whatever screen the tab shows. Clips are told apart by
// their fingerprint, not their name: two names with the same content are one
// download, whose address may end in the other name, and each is handed over
// with the type its own listing gives. A clip counts only if it arrives whole
// and matches its fingerprint. One tab downloads a page at a time, the holder
// of the Web Lock aegis.media.<page>, and tells the others over the channel
// aegis.media what it stored. Deleted clips are not downloaded again until the
// person asks. On a device that will not store them, only the clips the frame
// asks for are downloaded, and are held in memory; the next open tries the
// device again.
//
// The clips go by themselves: after a Send the server accepted, when the page is
// closed or its session archived (artifacts.js says both), after KEEP_MS
// without using the page (sweepMedia, once per page load, before the first
// download), and, over KEEP_BYTES in all, those of the pages used longest ago,
// once the server answers a download of another page: never before, or a device
// with no connection would lose clips it cannot get back, for ones it cannot
// get. All of them go through dropMedia, and none of them can reach an answer.
// The page on screen keeps playing what its frame holds.
//
// A page is used when it is opened, asks for a clip, or is on a screen that is
// hidden or seen again (markdown-card.js): a tab can stay open for days.
//
// Another tab can hold a newer list of the page, or have forgotten the page: a
// clip that arrives and is no longer asked for is left out until the row is
// read again, and the round ends, which frees the lock for the tab that knows.
// While this tab shows another revision than its list's (answers still unsent,
// say), it also serves the names the row kept from before (devicestore.js).
//
// A download with no byte for 30 s is given up. A clip that did not arrive
// waits for the next round: at once when the server is heard again
// (resumeMedia), else 15 s later while it is reachable. One the server answers
// 404 for is not asked for again until the page is read again. A clip starts
// over: nothing resumes inside one.
//
// A clip that arrives whole and is not what was listed costs its full size each
// time, so it has waits of its own, which hearing the server does not cut: 15 s,
// then 30 s, and after the third it is given up until the page is next shown or
// its list changes.

import {
  mdClipGet, mdClipPut, mdClipsFor, mdMediaAgain, mdMediaAll, mdMediaDrop, mdMediaGet, mdMediaOpen,
  mdMediaSweep, mdMediaUsed,
} from "./devicestore.js";

const LANES = 3;
const STALL_MS = 30000;
const RETRY_MS = 15000;
const DAMAGED_TRIES = 3;
const USED_MS = 60000; // how often a use is written
export const KEEP_MS = 7 * 24 * 3600 * 1000;
export const KEEP_BYTES = 300 * 1024 * 1024;
// The one shape /files and /via serve: a linked server's list is not trusted to
// name any other address on this origin.
const SENT = /^\/files\/[A-Za-z0-9_-]+\/[^/?#]+$/;
const medias = new Map(); // page -> Media
let base = () => ""; // key -> "" or /via/<server>
let reachable = () => true; // key -> whether its server answers now
let moved = 0; // when the last byte of a clip arrived
let asked = false; // for storage the browser will not clear, once per page load
let swept = null; // sweepMedia's one run
const tabs = globalThis.BroadcastChannel ? new BroadcastChannel("aegis.media") : null;
if (tabs)
  tabs.onmessage = ({ data }) => {
    if (data?.forgotten) forget(data.page);
    else medias.get(data?.page)?.heard(data);
  };

export function setupMedia(opts) {
  base = opts.base ?? base;
  reachable = opts.reachable ?? reachable;
  sweepMedia();
}

// This tab's Media of a page that is gone, which would bring its row back.
function forget(page) {
  medias.get(page)?.stop();
  medias.delete(page);
}

// Delete the page's clips from this device and remember why, so they wait for
// the person; `why` null forgets the page, which is gone. Every tab hears.
export async function dropMedia(key, id, why) {
  const page = pageOf(key, id);
  // The row first: the tab that gets the download next reads it there.
  await mdMediaDrop(key, id, why);
  if (why === null) forget(page);
  else medias.get(page)?.dropped(why);
  tabs?.postMessage({ page, [why === null ? "forgotten" : "dropped"]: true });
}

// What nothing claims, then the pages not opened for KEEP_MS.
export function sweepMedia() {
  return (swept ??= (async () => {
    await mdMediaSweep();
    const old = Date.now() - KEEP_MS;
    for (const { key, id, page, bytes, used_at } of await mdMediaAll())
      if (bytes && used_at < old && !medias.has(page)) await dropMedia(key, id, "age");
  })().catch((error) => console.warn("aegis: media", error)));
}

// The servers of the sessions `own` accepts were heard: what failed is tried now.
export function resumeMedia(own) {
  for (const media of medias.values()) if (own(media.key)) media.resume();
}

export const movedAt = () => moved;

const pageOf = (key, id) => `${key}\n${id}`;

// The download ended and is not the clip the page lists.
class Damaged extends Error {}

// `assets` is the page's list as markdown.read gave it for `revision`: empty
// when the page has no files, and absent when this device does not know, which
// removes nothing. `held` says the page on screen is another revision. `after`
// is awaited before anything is stored.
export function openMedia(key, id, title, assets, after, { revision, held = false } = {}) {
  const page = pageOf(key, id);
  let media = medias.get(page);
  if (!assets) return null;
  if (!assets.length && !held) {
    media?.stop();
    medias.delete(page);
    mdMediaOpen(key, id, { title, revision }); // another tab's answers may keep some
    return null;
  }
  if (!media) medias.set(page, (media = new Media(key, id)));
  media.open(title, assets, after, revision, held);
  return media;
}

async function sha256(blob) {
  const digest = await crypto.subtle.digest("SHA-256", await blob.arrayBuffer());
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

class Media {
  synced = false; // what the device holds is known
  why = ""; // why the clips in `gone` were deleted
  #files = []; // one per fingerprint, in the page's order
  #names = new Map(); // name -> its listing
  #read = []; // the list this tab read, without what the row kept
  #revision; // the revision it lists
  #shown = false; // the page on screen is another revision
  #held = new Set(); // fingerprints stored on the device
  #memory = new Map(); // fingerprint -> Blob, on a device that stores nothing
  #gone = new Set(); // deleted, until the person asks for them
  #lost = new Set(); // the server answered 404
  #failed = new Set(); // did not arrive whole: waits for the next round
  #unwanted = new Set(); // not in the page's row any more: a newer list's tab knows
  #round = { over: false }; // of the download under way
  #used = 0; // when the device was last told of a use
  #retry = 0; // the timer of that round
  #damaged = new Map(); // fingerprint -> times it arrived damaged
  #cooling = new Map(); // fingerprint -> the timer of its wait
  #broken = new Set(); // names this device cannot play
  #partial = new Map(); // fingerprint -> {bytes, stop} while it downloads
  #waiters = new Map(); // fingerprint -> [resolve] of the takes under way
  #urgent = []; // asked for: downloaded first
  #keeps = true; // false once the device refused to store
  #listeners = new Set();
  #ready = Promise.resolve(); // the sync under way, or the last one
  #pumping = null;
  #stopped = false; // the page is gone, or has no files

  constructor(key, id) {
    this.key = key;
    this.id = id;
    this.page = pageOf(key, id);
  }

  // The page was shown: take its list, which also counts as using it.
  open(title, assets, after, revision, held) {
    this.title = title;
    this.#read = assets;
    this.#revision = revision;
    this.#shown = held;
    this.#used = Date.now(); // the sync writes it
    this.#take(assets);
    if (!this.#keeps) {
      this.#keeps = true; // the device may have room by now
      this.#memory.clear(); // fetched again, to be stored
    }
    this.#failed.clear();
    this.#lost.clear();
    this.#pardon();
    this.#refresh(after);
  }

  // These are the files of the page now.
  #take(assets) {
    this.#names = new Map(assets.map((asset) => [asset.name, asset]));
    this.#files = [...new Map(assets.map((asset) => [asset.sha256, asset])).values()];
  }

  // Read the device again, then see that what is missing is fetched.
  #refresh(after) {
    this.#ready = this.#ready
      .then(() => swept)
      .then(() => after)
      .then(() => this.#sync())
      .catch((error) => console.warn("aegis: media", error));
    this.#ready.then(() => this.#pump());
  }

  get status() {
    const out = { state: "ready", done: 0, total: 0, bytes: 0, of: 0, held: 0, failed: [...this.#broken] };
    let left = 0, lost = 0, failed = 0, damaged = 0;
    const files = this.#files.filter(
      ({ sha256: sha }) => !this.#unwanted.has(sha) || this.#held.has(sha) || this.#memory.has(sha),
    );
    out.total = files.length;
    for (const { sha256: sha, size, url } of files) {
      out.of += size;
      if (this.#held.has(sha) || this.#memory.has(sha)) {
        out.done++;
        out.bytes += size;
        if (this.#held.has(sha)) out.held += size;
        continue;
      }
      out.bytes += this.#partial.get(sha)?.bytes ?? 0;
      if (this.#gone.has(sha)) continue;
      if (this.#lost.has(sha) || !url) lost++;
      else if (this.#givenUp(sha)) damaged++;
      else {
        left++;
        if (this.#failed.has(sha) || this.#cooling.has(sha)) failed++;
      }
    }
    if (!this.#keeps) out.state = "unkept";
    else if (left) out.state = failed === left ? "waiting" : "loading";
    else if (this.#gone.size) out.state = "deleted";
    else if (lost) out.state = "missing";
    else if (damaged) out.state = "damaged";
    return out;
  }

  // The clip the page calls `name`, moved to the front of the queue. Resolves
  // when it is here, which for a deleted one is after the person asks; null for
  // a name the page does not list or a clip the server no longer has.
  take(name) {
    this.used();
    return this.#ready.then(() => this.#taken(name)); // the row may name more
  }

  #taken(name) {
    const asset = this.#names.get(name);
    if (!asset) return Promise.resolve(null);
    return new Promise((resolve) => {
      const give = (blob) =>
        resolve(blob && (blob.type === asset.type ? blob : blob.slice(0, blob.size, asset.type)));
      const sha = asset.sha256;
      this.#waiters.set(sha, [...(this.#waiters.get(sha) ?? []), give]);
      this.#serve(sha);
    });
  }

  // The person is on the page still.
  used() {
    if (Date.now() - this.#used < USED_MS) return;
    this.#used = Date.now();
    mdMediaUsed(this.key, this.id);
  }

  // The frame could not play what it was given.
  broken(name) {
    if (!this.#names.has(name) || this.#broken.has(name)) return;
    this.#broken.add(name);
    this.#changed();
  }

  listen(fn) {
    this.#listeners.add(fn);
    return () => this.#listeners.delete(fn);
  }

  // The person asks for the deleted clips again.
  async again() {
    await mdMediaAgain(this.key, this.id);
    this.#gone.clear();
    this.#unwanted.clear();
    this.#failed.clear();
    this.#pardon();
    this.why = "";
    this.#tell({ again: true });
    this.#changed();
    this.#pump();
  }

  // The person deletes the page's clips from this device.
  remove() {
    return dropMedia(this.key, this.id, "person");
  }

  // dropMedia took them.
  dropped(why) {
    // A device that stores nothing has nothing to give up: what the frame asks
    // for goes on coming into memory.
    if (!this.#keeps) return void this.#held.clear();
    this.#forget(why);
    this.#refresh();
  }

  stop() {
    this.#stopped = true;
    for (const { stop } of this.#partial.values()) stop.abort();
    for (const sha of [...this.#waiters.keys()]) this.#give(sha, null);
    this.#files = [];
    clearTimeout(this.#retry);
    this.#pardon();
  }

  // Try again what did not arrive.
  resume() {
    clearTimeout(this.#retry);
    this.#retry = 0;
    this.#failed.clear();
    this.#ready.then(() => this.#pump());
  }

  #retryLater() {
    if (this.#retry || !this.#failed.size) return;
    this.#retry = setTimeout(() => {
      this.#retry = 0;
      if (reachable(this.key)) this.resume();
      else this.#retryLater();
    }, RETRY_MS);
  }

  #givenUp(sha) {
    return this.#damaged.get(sha) >= DAMAGED_TRIES;
  }

  // Count one more damaged download: wait longer for the next, or give up.
  #strike(sha) {
    const times = (this.#damaged.get(sha) ?? 0) + 1;
    this.#damaged.set(sha, times);
    if (this.#givenUp(sha)) return this.#give(sha, null);
    this.#cooling.set(sha, setTimeout(() => {
      this.#cooling.delete(sha);
      this.#ready.then(() => this.#pump());
    }, RETRY_MS * 2 ** (times - 1)));
  }

  #pardon() {
    for (const timer of this.#cooling.values()) clearTimeout(timer);
    this.#cooling.clear();
    this.#damaged.clear();
  }

  // Another tab stored a clip, wants one, or changed what is deleted.
  heard({ stored, want, again, dropped }) {
    if (stored) {
      this.#held.add(stored);
      this.#serve(stored);
      this.#changed();
    } else if (want) this.#urgent.push(want);
    else if (again || dropped) {
      if (dropped) this.#memory.clear();
      this.#refresh();
    }
  }

  #forget(why) {
    this.why = why;
    this.#gone = new Set(this.#files.map((file) => file.sha256));
    this.#held.clear();
    this.#memory.clear();
    for (const { stop } of this.#partial.values()) stop.abort();
    this.#changed();
  }

  #changed() {
    for (const fn of this.#listeners) fn();
  }

  #tell(message) {
    tabs?.postMessage({ page: this.page, ...message });
  }

  // What the device holds and what was deleted from it.
  async #sync() {
    if (this.#stopped) return;
    const row = await mdMediaOpen(this.key, this.id, {
      title: this.title, assets: this.#read, revision: this.#revision, held: this.#shown,
    });
    // The names the row kept, and this tab's own over them.
    const named = new Map(
      [...(this.#shown ? row?.assets ?? [] : []), ...this.#read].map((a) => [a.name, a]),
    );
    this.#take([...named.values()]);
    const want = this.#files.map((file) => file.sha256);
    for (const sha of [...this.#waiters.keys()]) if (!want.includes(sha)) this.#give(sha, null);
    if (!row) this.#keeps = false;
    else {
      this.#unwanted = new Set(want.filter((sha) => !row.want.includes(sha)));
      // Nothing waits for the person on a device that stores nothing.
      this.#gone = new Set(this.#keeps ? row.gone : []);
      this.why = row.why;
    }
    await this.#list();
    for (const sha of this.#gone) this.#partial.get(sha)?.stop.abort();
    this.synced = true;
    this.#changed();
  }

  async #list() {
    this.#held = new Set((await mdClipsFor(this.key, this.id)).map((clip) => clip.sha256));
    for (const sha of [...this.#waiters.keys()]) if (this.#held.has(sha)) this.#serve(sha);
  }

  #give(sha, blob) {
    const waiting = this.#waiters.get(sha);
    this.#waiters.delete(sha);
    for (const give of waiting ?? []) give(blob);
  }

  // Answer the takes of `sha` with what is here, or see that it is fetched.
  async #serve(sha) {
    if (!this.#waiters.has(sha)) return;
    if (this.#memory.has(sha)) return this.#give(sha, this.#memory.get(sha));
    if (this.#held.has(sha)) {
      const clip = await mdClipGet(this.key, this.id, sha);
      if (clip) return this.#give(sha, clip.blob);
      this.#held.delete(sha); // another tab deleted it
    }
    const file = this.#files.find((f) => f.sha256 === sha);
    if (!file?.url || this.#unwanted.has(sha) || this.#lost.has(sha) || this.#givenUp(sha))
      return this.#give(sha, null);
    if (this.#gone.has(sha)) return;
    this.#urgent.push(sha);
    this.#tell({ want: sha });
    this.#pump();
  }

  #needs({ sha256: sha, url }) {
    return Boolean(url) && !this.#held.has(sha) && !this.#memory.has(sha) && !this.#gone.has(sha) &&
      !this.#unwanted.has(sha) &&
      !this.#lost.has(sha) && !this.#failed.has(sha) && !this.#partial.has(sha) &&
      !this.#cooling.has(sha) && !this.#givenUp(sha) &&
      (this.#keeps || this.#waiters.has(sha));
  }

  #next() {
    while (this.#urgent.length) {
      const sha = this.#urgent.shift();
      const file = this.#files.find((f) => f.sha256 === sha);
      if (file && this.#needs(file)) return file;
    }
    return this.#files.find((file) => this.#needs(file));
  }

  #pump() {
    if (this.#pumping || !this.#files.some((file) => this.#needs(file))) return;
    const lane = async (round) => {
      for (let file; !round.over && (file = this.#next()); ) await this.#fetch(file);
    };
    const run = async () => {
      const round = (this.#round = { over: false });
      if (this.#keeps) {
        // The tab before this one may have deleted or stored some.
        const row = await mdMediaGet(this.key, this.id);
        if (!row) return forget(this.page);
        this.#gone = new Set(row.gone);
        this.why = row.why;
        await this.#list();
      }
      this.#changed();
      await Promise.all(Array.from({ length: LANES }, () => lane(round)));
    };
    const alone = this.#keeps && navigator.locks;
    this.#pumping = (alone ? navigator.locks.request("aegis.media." + this.page, run) : run())
      .then(
        () => {
          this.#pumping = null;
          this.#changed();
          this.#retryLater();
          this.#pump(); // asked for while the last lane was ending
        },
        (error) => {
          this.#pumping = null;
          console.warn("aegis: media", error);
        },
      );
  }

  // Once a round, before its first clip is stored: the pages used longest ago
  // give up their clips until what this one wants fits with what they hold.
  async #room() {
    const others = (await mdMediaAll()).filter((row) => row.page !== this.page && row.bytes);
    let total = others.reduce((sum, row) => sum + row.bytes, 0);
    for (const { sha256: sha, size } of this.#files) if (!this.#gone.has(sha)) total += size;
    for (const { key, id, bytes } of others) {
      if (total <= KEEP_BYTES) return;
      await dropMedia(key, id, "space");
      total -= bytes;
    }
  }

  async #fetch(file) {
    const { sha256: sha, name, size, type, url } = file;
    const part = { bytes: 0, stop: new AbortController() };
    this.#partial.set(sha, part);
    let stall;
    const patience = () => {
      clearTimeout(stall);
      stall = setTimeout(() => part.stop.abort(), STALL_MS);
    };
    patience();
    try {
      if (!SENT.test(url)) throw new Error("not a sent file: " + url);
      // no-store: the browser would keep a second copy of its own.
      const reply = await fetch(base(this.key) + url, { cache: "no-store", signal: part.stop.signal });
      if (reply.status === 404) {
        this.#lost.add(sha);
        this.#give(sha, null);
        return;
      }
      if (!reply.ok) throw new Error(`${reply.status} for ${name}`);
      // The server has this one: now other pages may make room for the page.
      if (this.#keeps) await (this.#round.room ??= this.#room());
      const chunks = [];
      const reader = reply.body.getReader();
      for (let read; !(read = await reader.read()).done; ) {
        moved = Date.now();
        patience();
        chunks.push(read.value);
        part.bytes += read.value.length;
        if (part.bytes > size) throw new Damaged(`${name} is larger than listed`);
        this.#changed();
      }
      clearTimeout(stall);
      const blob = new Blob(chunks, { type });
      if (blob.size !== size || (await sha256(blob)) !== sha) throw new Damaged(`${name} did not arrive whole`);
      await this.#store(file, blob);
    } catch (error) {
      if (this.#gone.has(sha) || part.stop.signal.reason === "yield") return;
      if (error instanceof Damaged) this.#strike(sha);
      else this.#failed.add(sha);
    } finally {
      clearTimeout(stall);
      this.#partial.delete(sha);
      this.#changed();
    }
  }

  // The page moved on under this list: `sha` is not asked for again, and what
  // else is on its way is dropped, so the lock goes to the next tab.
  #yield(sha) {
    this.#unwanted.add(sha);
    this.#give(sha, null);
    this.#round.over = true;
    for (const { stop } of this.#partial.values()) stop.abort("yield");
  }

  async #store({ sha256: sha, name, size }, blob) {
    if (this.#keeps) {
      const answer = await mdClipPut(this.key, this.id, { sha256: sha, name, size, blob });
      if (answer === "unwanted") return this.#yield(sha);
      if (answer === "kept") {
        this.#held.add(sha);
        this.#tell({ stored: sha });
        if (!asked) navigator.storage?.persist?.()?.catch(() => {});
        asked = true;
        return this.#give(sha, blob);
      }
      this.#keeps = false;
    }
    if (!this.#waiters.has(sha)) return;
    this.#memory.set(sha, blob);
    this.#give(sha, blob);
  }
}
