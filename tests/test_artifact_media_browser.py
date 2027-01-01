"""The clips of a Markdown page on this device: stored, downloaded and played
in the page with or without a connection (#1312, part 2)."""

import pytest

from .test_artifact_offline_open_browser import ROW, STORE, bare, home
from .test_browser import browser, page, server  # noqa: F401

pytestmark = [pytest.mark.browser, pytest.mark.slow]

# The database as part 1 built it (#1312), with a row in every store.
V3_DB = """() => new Promise((resolve, reject) => {
  const gone = indexedDB.deleteDatabase('aegis');
  gone.onsuccess = () => {
    const req = indexedDB.open('aegis', 3);
    req.onupgradeneeded = () => {
      const db = req.result;
      for (const name of ['fleet', 'transcripts', 'outbox', 'pages', 'mdpages', 'mdqueue'])
        db.createObjectStore(name);
      for (const [store, index] of [['transcripts', 'seq'], ['mdpages', 'opened_at'], ['mdqueue', 'page']])
        req.transaction.objectStore(store).createIndex(index, index);
    };
    req.onsuccess = () => {
      const db = req.result;
      const tx = db.transaction([...db.objectStoreNames], 'readwrite');
      const put = (store, key, value) => tx.objectStore(store).put(value, key);
      put('fleet', 'home', { metas: [{ key: 'k' }], saved_at: 1 });
      put('transcripts', 'k', { entries: [{ id: 'e1' }], rev: 1, saved_at: 1, seq: 1 });
      put('outbox', 'k', { text: 'unsent', rev: 1, written_at: 1, state: 'queued' });
      put('pages', 'k\\nold', { key: 'k', id: 'old', state: { n: 1 }, saved_at: 1 });
      put('mdpages', 'k\\na', { key: 'k', id: 'a', page: 'k\\na', md: 'x', opened_at: 1 });
      put('mdqueue', 'q1', { qid: 'q1', key: 'k', id: 'a', page: 'k\\na', title: 'T',
        draft: { pending: [{ value: { qty: 7 } }] }, why: '', saved_at: 1 });
      tx.oncomplete = () => { db.close(); resolve(true); };
    };
    req.onerror = () => reject(req.error);
  };
})"""

# Every row of the six stores part 1 had, whatever the version.
DUMP = """() => new Promise((resolve, reject) => {
  const req = indexedDB.open('aegis');
  req.onsuccess = () => {
    const db = req.result;
    const names = ['fleet', 'transcripts', 'outbox', 'pages', 'mdpages', 'mdqueue'];
    const tx = db.transaction(names);
    const out = {};
    for (const name of names) {
      const os = tx.objectStore(name);
      const keys = os.getAllKeys(), values = os.getAll();
      values.onsuccess = () => (out[name] = [keys.result, values.result]);
    }
    tx.oncomplete = () => { db.close(); resolve(out); };
  };
  req.onerror = () => reject(req.error);
})"""

# `s` is the store module; `put` stores a clip of page ('k', id) named after its
# fingerprint; `clips` lists the fingerprints a page has stored.
CLIPS = (
    """
  const s = await %s;
  const put = (sha256, size = 10, id = 'a') => s.mdClipPut('k', id,
    { sha256, name: sha256 + '.mp4', size, blob: new Blob([new Uint8Array(size)]) });
  const clips = async (id = 'a') => (await s.mdClipsFor('k', id)).map((c) => c.sha256).sort();
"""
    % STORE
)


def store(pg, body: str, arg=None):
    return pg.evaluate("async (arg) => {%s%s}" % (CLIPS, body), arg)


def test_a_version_3_database_gains_the_clip_stores(server, page):  # noqa: F811
    home(page, server)
    bare(page, server)
    page.evaluate(V3_DB)
    before = page.evaluate(DUMP)
    got = store(
        page,
        """
      const row = await s.mdMediaOpen('k', 'a', { title: 'T', want: ['x'] });
      return { row: !!row, put: await put('x'), clips: await clips() };
    """,
    )
    assert got == {"row": True, "put": "kept", "clips": ["x"]}
    assert page.evaluate(DUMP) == before
    assert all(keys for keys, _ in before.values())
    assert not page.errors


def test_a_clip_nobody_wants_is_not_stored(server, page):  # noqa: F811
    home(page, server)
    got = store(
        page,
        """
      const out = { norow: await put('x') };
      await s.mdMediaOpen('k', 'a', { title: 'T', want: ['x'] });
      out.other = await put('y');
      // Dropped while it was downloading.
      await s.mdMediaDrop('k', 'a', 'person');
      out.dropped = await put('x');
      out.clips = await clips();
      await s.mdMediaAgain('k', 'a');
      out.again = await put('x');
      return out;
    """,
    )
    assert got == {
        "norow": "unwanted",
        "other": "unwanted",
        "dropped": "unwanted",
        "clips": [],
        "again": "kept",
    }


def test_dropping_a_page_s_clips_says_why(server, page):  # noqa: F811
    home(page, server)
    got = store(
        page,
        """
      for (const id of ['a', 'b']) {
        await s.mdMediaOpen('k', id, { title: 'T', want: ['x', 'y'] });
        await put('x', 10, id);
      }
      await s.mdMediaDrop('k', 'a', 'sent');
      const [row] = (await s.mdMediaAll()).filter((r) => r.id === 'a');
      const out = { gone: row.gone, why: row.why, mine: await clips('a'), other: await clips('b') };
      await s.mdMediaDrop('k', 'a', null);
      out.rows = (await s.mdMediaAll()).map((r) => r.id);
      return out;
    """,
    )
    assert got == {
        "gone": ["x", "y"],
        "why": "sent",
        "mine": [],
        "other": ["x"],
        "rows": ["b"],
    }


def test_a_new_version_s_list_prunes_the_old_clips(server, page):  # noqa: F811
    home(page, server)
    got = store(
        page,
        """
      await s.mdMediaOpen('k', 'a', { title: 'T', want: ['x', 'y'] });
      await put('x');
      await put('y');
      const first = await s.mdMediaOpen('k', 'a', { title: 'New', want: ['y', 'z'] });
      const out = { title: first.title, why: first.why, clips: await clips() };
      // Deleted ones stay deleted while the page still names them.
      await s.mdMediaDrop('k', 'a', 'age');
      const kept = await s.mdMediaOpen('k', 'a', { title: 'New', want: ['z', 'w'] });
      out.kept = [kept.gone, kept.why];
      out.fresh = await put('w');
      const none = await s.mdMediaOpen('k', 'a', { title: 'New', want: ['w'] });
      out.none = [none.gone, none.why];
      return out;
    """,
    )
    assert got == {
        "title": "New",
        "why": "",
        "clips": ["y"],
        "kept": [["z"], "age"],
        "fresh": "kept",
        "none": [[], ""],
    }


def test_pages_are_listed_longest_unused_first_with_their_size(server, page):  # noqa: F811
    home(page, server)
    got = store(
        page,
        """
      const wait = () => new Promise((resolve) => setTimeout(resolve, 5));
      for (const id of ['b', 'a']) {
        await s.mdMediaOpen('k', id, { title: id, want: ['x', 'y'] });
        await put('x', 10, id);
        await wait();
      }
      await put('y', 5, 'b');
      const first = (await s.mdMediaAll()).map((r) => [r.id, r.bytes]);
      await s.mdMediaOpen('k', 'b', { title: 'b', want: ['x', 'y'] });
      return { first, then: (await s.mdMediaAll()).map((r) => r.id) };
    """,
    )
    assert got == {"first": [["b", 15], ["a", 10]], "then": ["a", "b"]}


def test_a_refused_token_removes_clips_and_keeps_answers(server, page):  # noqa: F811
    home(page, server)
    got = store(
        page,
        """
      await s.mdQueuePut(%s);
      await s.mdMediaOpen('k', 'a', { title: 'T', want: ['x'] });
      await put('x');
      await s.clearDevice();
      return { clips: await clips(), media: await s.mdMediaAll(),
        queue: (await s.mdQueueFor('k', 'a')).map((r) => r.qid) };
    """
        % ROW,
    )
    assert got == {"clips": [], "media": [], "queue": ["q1"]}


def test_a_full_device_answers_refused(server, page):  # noqa: F811
    # Chromium reads the override only if it is set before the origin first
    # uses its storage.
    origin = server.url.split("?")[0].split("#")[0].rstrip("/")
    cdp = page.context.new_cdp_session(page)
    cdp.send(
        "Storage.overrideQuotaForOrigin",
        {"origin": origin, "quotaSize": 16 * 1024 * 1024},
    )
    home(page, server)
    got = store(
        page,
        """
      await s.mdMediaOpen('k', 'a', { title: 'T', want: ['x'] });
      const out = { put: await put('x', 20 * 1024 * 1024), clips: await clips() };
      out.answer = await s.mdQueuePut(%s);
      return out;
    """
        % ROW,
    )
    assert got == {"put": "refused", "clips": [], "answer": True}
