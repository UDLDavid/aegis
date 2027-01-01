"""Markdown pages that open offline and keep their answers (#1312)."""

import pytest

from .test_browser import browser, page, server  # noqa: F401

pytestmark = [pytest.mark.browser, pytest.mark.slow]

STORE = "import('/static/js/devicestore.js')"


def home(pg, srv):
    pg.goto(srv.url)
    pg.wait_for_selector("#a2[data-view=fleet]")


def bare(pg, srv):
    """A page of the server's origin that has not loaded the client, signed in
    the way the client signs in, so its database can be made by hand first."""
    origin = srv.url.split("?")[0].split("#")[0].rstrip("/")
    pg.goto(origin + "/manifest.webmanifest")
    return origin


# The database as version 2 built it (#1310), holding one `pages` record.
OLD_DB = """() => new Promise((resolve, reject) => {
  const req = indexedDB.open('aegis', 2);
  req.onupgradeneeded = () => {
    const db = req.result;
    for (const name of ['fleet', 'transcripts', 'outbox', 'pages']) db.createObjectStore(name);
    req.transaction.objectStore('transcripts').createIndex('seq', 'seq');
  };
  req.onsuccess = () => {
    const db = req.result;
    const tx = db.transaction('pages', 'readwrite');
    tx.objectStore('pages').put({ key: 'k', id: 'old', state: { n: 1 }, saved_at: 1 }, 'k\\nold');
    tx.oncomplete = () => { window.held = db; resolve(true); };
  };
  req.onerror = () => reject(req.error);
})"""

ROW = "{ qid: 'q1', key: 'k', id: 'a', title: 'T', draft: { pending: [1] }, why: '' }"


def test_a_refused_token_keeps_only_unsent_answers(server, page):  # noqa: F811
    home(page, server)
    got = page.evaluate(
        """async () => {
      const s = await %s;
      const row = %s;
      const put = await s.mdQueuePut(row);
      await s.mdPagePut('k', 'a', { title: 'T', revision: 1, version: 0, md: 'x', css: '', js: '', state: null });
      await s.pageStatePut('k', 'old', { n: 1 });
      await s.saveFleet([{ key: 'k' }]);
      await s.outboxAppend('k', 'hello', 1);
      await s.clearDevice();
      return { put, queue: await s.mdQueueFor('k', 'a'), page: await s.mdPageGet('k', 'a'),
        states: await s.pageStateAll(), fleet: await s.loadFleet(), outbox: await s.outboxAll() };
    }"""
        % (STORE, ROW)
    )
    assert got["put"] is True
    assert [r["qid"] for r in got["queue"]] == ["q1"]
    assert got["queue"][0]["draft"] == {"pending": [1]}
    assert [r["id"] for r in got["states"]] == ["old"]
    assert got["page"] is None and got["fleet"] is None and got["outbox"] == []


def test_queues_are_listed_oldest_first_and_dropped_one_by_one(server, page):  # noqa: F811
    home(page, server)
    got = page.evaluate(
        """async () => {
      const s = await %s;
      const put = (qid, id) => s.mdQueuePut({ qid, key: 'k', id, title: 'T', draft: {}, why: '' });
      for (const [qid, id] of [['z', 'a'], ['m', 'b'], ['a', 'a']]) {
        await put(qid, id);
        await new Promise((resolve) => setTimeout(resolve, 5));
      }
      const all = (await s.mdQueueAll()).map((r) => r.qid);
      const mine = (await s.mdQueueFor('k', 'a')).map((r) => r.qid);
      await s.mdQueueDrop('z');
      return { all, mine, left: (await s.mdQueueFor('k', 'a')).map((r) => r.qid) };
    }"""
        % STORE
    )
    assert got == {"all": ["z", "m", "a"], "mine": ["z", "a"], "left": ["a"]}


def test_an_older_database_gains_the_new_stores(server, page):  # noqa: F811
    home(page, server)
    # Start over from a version 2 database, on a page without the client.
    bare(page, server)
    page.evaluate(
        """() => new Promise((resolve) => {
      const req = indexedDB.deleteDatabase('aegis');
      req.onsuccess = resolve;
    })"""
    )
    page.evaluate(OLD_DB)
    page.evaluate("() => window.held.close()")
    got = page.evaluate(
        """async () => {
      const s = await %s;
      const put = await s.mdQueuePut(%s);
      return { put, states: await s.pageStateAll() };
    }"""
        % (STORE, ROW)
    )
    assert got["put"] is True
    assert [r["id"] for r in got["states"]] == ["old"]
    assert not page.errors


def test_the_store_works_once_a_blocking_tab_lets_go(server, browser):  # noqa: F811
    context = browser.new_context()
    holder, tab = context.new_page(), context.new_page()
    home(holder, server)
    bare(holder, server)
    holder.evaluate(
        """() => new Promise((resolve) => {
      const req = indexedDB.deleteDatabase('aegis');
      req.onsuccess = resolve;
    })"""
    )
    holder.evaluate(OLD_DB)
    bare(tab, server)
    first = tab.evaluate(
        """async () => {
      const s = await %s;
      return Promise.race([
        s.mdQueuePut(%s),
        new Promise((resolve) => setTimeout(() => resolve('hung'), 5000)),
      ]);
    }"""
        % (STORE, ROW)
    )
    assert first is False
    holder.evaluate("() => window.held.close()")
    tab.wait_for_function(
        """async () => {
      const s = await %s;
      return s.mdQueuePut(%s);
    }"""
        % (STORE, ROW),
        timeout=5000,
    )
    context.close()


def test_the_device_keeps_the_fifty_pages_opened_last(server, page):  # noqa: F811
    home(page, server)
    got = page.evaluate(
        """async () => {
      const s = await %s;
      await s.mdQueuePut({ qid: 'q1', key: 'k', id: 'p0', title: 'T', draft: {}, why: '' });
      for (let n = 0; n <= 50; n++) {
        await s.mdPagePut('k', 'p' + n, { title: 'T', revision: n, version: 0, md: '', css: '', js: '', state: null });
        await new Promise((resolve) => setTimeout(resolve, 2));
      }
      return { first: await s.mdPageGet('k', 'p0'), second: await s.mdPageGet('k', 'p1'),
        last: await s.mdPageGet('k', 'p50'), queue: await s.mdQueueFor('k', 'p0') };
    }"""
        % STORE
    )
    assert got["first"] is None
    assert got["second"]["revision"] == 1
    assert got["last"]["revision"] == 50 and got["last"]["opened_at"]
    assert [r["qid"] for r in got["queue"]] == ["q1"]
