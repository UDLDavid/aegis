"""Markdown pages that open offline and keep their answers (#1312)."""

import json
import re
import sqlite3
import time
from contextlib import closing, suppress
from pathlib import Path

import pytest
from playwright.sync_api import expect

from .test_artifact_autosave_browser import (
    click,
    create,
    queued,
    replace,
    tool,
    unqueued,
    until,
)
from .test_artifact_bridge_browser import FORM, PROGRAM, STYLE, form
from .test_artifact_table_browser import table, verify_grid_delivery
from .test_browser import (  # noqa: F401
    browser,
    close_session,
    linked,
    page,
    server,
    wait_for_device_copy,
)
from .test_markdown_conflicts_browser import Hold, publish

pytestmark = [pytest.mark.browser, pytest.mark.slow]

STORE = "import('/static/js/devicestore.js')"
QUEUE = "import('/static/js/markdown-queue.js')"
STATUS = ".markdown-stage [role=status]"
WAITING = "On this device · goes out when the connection is back"
NO_STORE = "Object.defineProperty(window, 'indexedDB', { value: undefined });"
QUEUED = "Send queued on this device · goes out when the connection is back"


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
    until(
        tab,
        """async () => {
      const s = await %s;
      return s.mdQueuePut(%s);
    }"""
        % (STORE, ROW),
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


def last_answer(srv, aid):
    (store,) = srv.root.glob(f".aegis/state/markdown/*/{aid}.db")
    with closing(sqlite3.connect(store)) as db:
        (value,) = db.execute(
            "SELECT value FROM interactions ORDER BY version DESC LIMIT 1"
        ).fetchone()
    return json.loads(value)["response"]


def rows(pg):
    return pg.evaluate("async () => (await %s).mdQueueAll()" % STORE)


class LostReply:
    """Forward one `op`, swallow its reply and drop the socket: the server has
    saved, and the page does not know. The page then stays offline until `down`
    is cleared. With `hold`, that call of `op` or any
    other waits for resume(). With `refuse`, the next call of that op is answered
    with a conflict, as a server older than the replayable save answers it."""

    def __init__(self, pg):
        self.op = None
        self.hold = None
        self.release = None
        self.refuse = None
        self.refused = 0
        self.down = False
        pg.route_web_socket("**/ws", self.route)

    def route(self, ws):
        if self.down:
            ws.on_message(lambda _: ws.close())
            return
        upstream = ws.connect_to_server()
        lost = refusing = None

        def request(raw):
            nonlocal lost, refusing
            m = json.loads(raw)
            if self.refuse and m.get("op") == self.refuse:
                refusing, self.refuse = m["id"], None
            if self.op and m.get("op") == self.op:
                lost, self.op = m["id"], None
            if self.hold and m.get("op") == self.hold:
                self.release, self.hold = lambda: upstream.send(raw), None
                return
            upstream.send(raw)

        def reply(raw):
            m = json.loads(raw)
            if m.get("t") == "reply" and m.get("id") == lost:
                self.down = True
                ws.close()
                return
            if m.get("t") == "reply" and m.get("id") == refusing:
                self.refused += 1
                raw = json.dumps(m | {"result": {"error": "conflict"}})
            ws.send(raw)

        ws.on_message(request)
        upstream.on_message(reply)

    def resume(self):
        assert self.release
        self.release()
        self.release = None


def test_a_pending_answer_survives_a_closed_tab(server, browser):  # noqa: F811
    # One explicit context: browser.new_page() would take its storage with it.
    context = browser.new_context()
    first = context.new_page()
    wire = Hold(first)
    aid = create(first, server, FORM, STYLE, PROGRAM)
    wire.op = "markdown.state"
    form(first).fill("4")
    queued(first, '"qty":4')
    url = first.url
    first.close()
    tab = context.new_page()
    tab.goto(url)
    expect(form(tab)).to_have_value("4")
    unqueued(tab)
    assert last_answer(server, aid) == {"qty": 4}
    context.close()


def test_a_reply_lost_after_the_save_is_not_a_conflict(server, page):  # noqa: F811
    wire = LostReply(page)
    create(page, server, FORM, STYLE, PROGRAM)
    wire.op = "markdown.state"
    form(page).fill("4")
    expect(page.locator(STATUS)).to_have_text(WAITING)
    wire.down = False
    page.reload()
    expect(page.locator(STATUS)).to_have_text("Saved r1")
    expect(page.locator(".markdown-conflict")).to_have_count(0)
    expect(form(page)).to_have_value("4")
    unqueued(page)
    click(page, "Source")
    wire.op = "markdown.save"
    replace(page, "md", FORM.replace("Cafe", "Later"))
    expect(page.locator(STATUS)).to_have_text(WAITING)
    wire.down = False
    page.reload()
    expect(page.locator(STATUS)).to_have_text("Saved r2")
    expect(page.locator(".markdown-conflict")).to_have_count(0)
    unqueued(page)


def test_an_answer_from_another_device_is_not_overwritten(server, browser):  # noqa: F811
    # Keep mine queues [sources, answer]. The sources are saved, the reply is
    # lost, and another device answers before this one hears of it.
    context = browser.new_context()
    pg = context.new_page()
    wire = LostReply(pg)
    aid = create(pg, server, FORM, STYLE, PROGRAM)
    wire.hold = "markdown.state"
    form(pg).fill("4")
    queued(pg, '"qty":4')
    publish(pg, server, aid, "css", STYLE + " p{}")
    wire.resume()
    expect(pg.locator(".markdown-conflict")).to_be_visible()
    wire.op = "markdown.save"
    click(pg, "Keep mine")
    expect(pg.locator(STATUS)).to_have_text(WAITING)
    other = browser.new_page(storage_state=context.storage_state())
    other.goto(pg.url)
    expect(other.locator(STATUS)).to_have_text("Saved r3")
    form(other).fill("9")
    until(other, "async () => (await %s).mdQueueAll().then((r) => !r.length)" % STORE)
    expect(other.locator(STATUS)).to_have_text("Saved r3")
    assert last_answer(server, aid) == {"qty": 9}
    wire.down = False
    pg.reload()
    expect(pg.locator(".markdown-conflict")).to_contain_text('"qty": 9')
    assert last_answer(server, aid) == {"qty": 9}
    other.close()
    context.close()


def test_an_older_server_s_conflict_with_our_own_save_is_not_asked(server, page):  # noqa: F811
    # A linked server on an older build answers a replayed save with a conflict.
    lost = LostReply(page)
    create(page, server, FORM, STYLE, PROGRAM)
    click(page, "Source")
    lost.op = "markdown.save"
    replace(page, "md", FORM.replace("Cafe", "Later"))
    expect(page.locator(STATUS)).to_have_text(WAITING)
    lost.refuse = "markdown.save"
    lost.down = False
    page.reload()
    expect(page.locator(STATUS)).to_have_text("Saved r2")
    expect(page.locator(".markdown-conflict")).to_have_count(0)
    unqueued(page)
    assert lost.refused == 1


@pytest.mark.parametrize("partial", [False, True])
def test_a_send_behind_a_grid_save_whose_reply_was_lost(server, page, partial):  # noqa: F811
    # The server saved a table's sources and reconciled its answers; the retry
    # must hear that again, or the queued Send calls its own save a change.
    wire = LostReply(page)
    source = Path(table(page, server)["paths"]["md"]).read_text()
    frame = page.frame_locator(".markdown-run iframe")
    frame.get_by_label("Quantity, row 2").fill("9")
    click(page, "Source")
    status = page.locator(STATUS)
    expect(status).to_have_text("Saved r1")
    wire.op = wire.hold = "markdown.save"
    if partial:
        replace(page, "md", source.replace("<td>2</td>", "<td>-</td>"))
    replace(page, "md", source.replace("<td>2</td>", "<td>3</td>"))
    click(page, "Send to Agent")
    queued(page, "nonce")
    wire.resume()
    expect(status).to_have_text(QUEUED)
    wire.down = False
    page.reload()
    expect(status).to_have_text("Accepted")
    verify_grid_delivery(page, server, "3", "Quantity", "9")


@pytest.mark.parametrize("stores", [True, False])
def test_the_queue_an_older_build_left_is_taken_over(server, page, stores):  # noqa: F811
    # With stores False the device refuses the row, as while a tab on an older
    # build holds the database: the queue still goes out from where it is.
    wire = Hold(page)
    aid = create(page, server, FORM, STYLE, PROGRAM)
    wire.op = "markdown.state"
    form(page).fill("4")
    queued(page, '"qty":4')
    # Turn the row into what the older build would have left in this tab.
    name = page.evaluate(
        """async () => {
      const s = await %s;
      const [row] = await s.mdQueueAll();
      const name = `aegis.md.${row.key}.${row.id}`;
      sessionStorage.setItem(name, JSON.stringify(row.draft));
      await s.mdQueueDrop(row.qid);
      return name;
    }"""
        % STORE
    )
    if not stores:
        page.add_init_script(NO_STORE)
    page.reload()
    expect(page.locator(STATUS)).to_have_text("Saved r1")
    expect(form(page)).to_have_value("4")
    assert last_answer(server, aid) == {"qty": 4}
    page.wait_for_function("name => sessionStorage.getItem(name) === null", arg=name)


def test_an_older_queue_is_split_at_the_last_dot(server, page):  # noqa: F811
    # A linked server's name is part of the session key, and may hold dots.
    home(page, server)
    page.evaluate(
        """() => sessionStorage.setItem('aegis.md.my.box:s1.art-1',
          JSON.stringify({ pending: [{ value: 1 }] }))"""
    )
    page.reload()
    page.wait_for_selector("#a2[data-view=fleet]")
    got = page.evaluate(
        """async () => {
      await (await %s).openQueue('none', 'art-0').catch(() => {});
      return (await (await %s).mdQueueAll()).map((r) => [r.key, r.id]);
    }"""
        % (QUEUE, STORE)
    )
    assert got == [["my.box:s1", "art-1"]]


def test_a_queue_that_would_not_open_is_tried_again(server, page):  # noqa: F811
    home(page, server)
    got = page.evaluate(
        """async () => {
      const q = await %s;
      const first = q.openQueue('none', 'art-0');
      const shared = q.openQueue('none', 'art-0') === first;
      await first.catch(() => {});
      const held = (await navigator.locks.query()).held.filter((l) => l.name.startsWith('aegis.md.'));
      const second = q.openQueue('none', 'art-0');
      second.catch(() => {});
      return { shared, again: second !== first, held: held.length };
    }"""
        % QUEUE
    )
    assert got == {"shared": True, "again": True, "held": 0}


def test_a_device_that_cannot_store_still_sends(server, browser):  # noqa: F811
    context = browser.new_context()
    context.add_init_script(NO_STORE)
    pg = context.new_page()
    create(pg, server, FORM, STYLE, PROGRAM)
    form(pg).fill("4")
    click(pg, "Send to Agent")
    expect(pg.locator(STATUS)).to_contain_text("Accepted")
    expect(pg.locator(".markdown-stage")).to_contain_text(
        "This device cannot keep your answers. Stay connected until they are sent."
    )
    context.close()


# Log when a row holding a Send's nonce is committed, when the Send leaves, and
# how often persistent storage is asked for.
WATCH = """
window.order = [];
window.asked = 0;
navigator.storage.persist = () => { window.asked++; return Promise.resolve(false); };
const put = IDBObjectStore.prototype.put;
IDBObjectStore.prototype.put = function (value, key) {
  if (this.name === 'mdqueue' && value.draft.pending.some((p) => p.nonce))
    this.transaction.addEventListener('complete', () => window.order.push('stored'));
  return put.call(this, value, key);
};
const send = WebSocket.prototype.send;
WebSocket.prototype.send = function (data) {
  if (String(data).includes('markdown.send')) window.order.push('sent');
  return send.call(this, data);
};
"""


def test_a_send_is_on_the_device_before_it_leaves(server, page):  # noqa: F811
    page.add_init_script(WATCH)
    create(page, server, FORM, STYLE, PROGRAM)
    form(page).fill("4")
    click(page, "Send to Agent")
    expect(page.locator(STATUS)).to_contain_text("Accepted")
    unqueued(page)
    assert page.evaluate("window.order")[:2] == ["stored", "sent"]
    assert page.evaluate("window.asked") == 1


@pytest.mark.parametrize("locks", [True, False])
def test_a_second_tab_overwrites_nothing(server, browser, locks):  # noqa: F811
    # With Web Locks the second tab leaves the first one's row alone. Without
    # them (plain http) it takes the row under a new name, so the first tab's
    # next write makes a row of its own.
    context = browser.new_context()
    if not locks:
        context.add_init_script(
            "Object.defineProperty(navigator, 'locks', { value: undefined });"
        )
    first, second = context.new_page(), context.new_page()
    wire, other = Hold(first), Hold(second)
    create(first, server, FORM, STYLE, PROGRAM)
    wire.op = "markdown.state"
    form(first).fill("4")
    queued(first, '"qty":4')
    (mine,) = [r["qid"] for r in rows(first)]
    other.op = "markdown.state"
    second.goto(first.url)
    if locks:
        expect(form(second)).to_have_value("2")  # the page's own
        form(second).fill("9")
        queued(second, '"qty":9')
        theirs = {r["qid"]: json.dumps(r["draft"]) for r in rows(first)}
        assert len(theirs) == 2 and '"qty": 4' in theirs[mine]
    else:
        expect(form(second)).to_have_value("4")
        (taken,) = [r["qid"] for r in rows(first)]
        assert taken != mine
        form(first).fill("5")
        queued(first, '"qty":5')
        got = {r["qid"]: json.dumps(r["draft"]) for r in rows(first)}
        assert set(got) == {mine, taken} and '"qty": 5' not in got[taken]
    context.close()


# Wait for a queue's owner as long as it takes, so the test decides when the
# owner lets go and no timer races it.
PATIENT = """
const request = LockManager.prototype.request;
LockManager.prototype.request = function (name, { signal, ...options }, run) {
  return request.call(this, name, options, run);
};
"""


def test_the_draft_is_read_once_the_other_tab_lets_go(server, browser):  # noqa: F811
    context = browser.new_context()
    first = context.new_page()
    wire = LostReply(first)
    create(first, server, FORM, STYLE, PROGRAM)
    wire.hold = "markdown.state"
    form(first).fill("4")
    queued(first, '"qty":4')
    second = context.new_page()
    second.add_init_script(PATIENT)
    second.goto(first.url)
    until(second, "async () => (await navigator.locks.query()).pending.length > 0")
    wire.resume()
    unqueued(first)
    first.close()
    # The answer the first tab saved while this one waited for its lock.
    expect(form(second)).to_have_value("4")
    form(second).fill("9")
    expect(second.locator(STATUS)).to_have_text("Saved r1")
    unqueued(second)
    expect(second.locator(".markdown-conflict")).to_have_count(0)
    context.close()


def test_use_published_drops_the_queue(server, page):  # noqa: F811
    wire = Hold(page)
    aid = create(page, server, FORM, STYLE, PROGRAM)
    wire.op = "markdown.state"
    form(page).fill("4")
    publish(page, server, aid, "css", STYLE + " p{}")
    wire.resume()
    expect(page.locator(".markdown-conflict")).to_be_visible()
    click(page, "Use published")
    expect(page.locator(STATUS)).to_have_text("Saved r2")
    expect(page.locator(".markdown-conflict")).to_have_count(0)
    assert rows(page) == []


class Net:
    """Cut this context's socket and refuse new ones until restore(). Only the
    socket: the client's files still load."""

    def __init__(self, context):
        self.down = False
        self.sockets = []
        context.route_web_socket("**/ws", self.route)

    def route(self, ws):
        if self.down:
            # Closed on the hello: close() deadlocks inside the route handler.
            ws.on_message(lambda _: ws.close())
            return
        ws.connect_to_server()
        self.sockets.append(ws)

    def cut(self):
        self.down = True
        while self.sockets:
            with suppress(Exception):  # its page may be gone
                self.sockets.pop().close()

    def restore(self):
        self.down = False


# The retry backoff reaches 5 s.
BACK = 12000


def shown(pg, timeout=BACK):
    """Wait for the page's frame longer than form() does."""
    body = pg.frame_locator(".markdown-run iframe").locator("body")
    expect(body).to_have_attribute("data-ready", "yes", timeout=timeout)


def visit(context, srv):
    """Create the page, answer "4", and wait for the device to hold the page,
    the transcript and the client. Answers the id and the session's address."""
    pg = context.new_page()
    aid = create(pg, srv, FORM, STYLE, PROGRAM)
    form(pg).fill("4")
    expect(pg.frame_locator(".markdown-run iframe").locator("output")).to_have_text("4")
    unqueued(pg)
    wait_for_device_copy(pg)
    pg.wait_for_timeout(2500)  # the transcript's save
    url = pg.url
    pg.close()
    return aid, url


def test_a_page_opens_after_the_app_was_closed_offline(server, browser):  # noqa: F811
    context = browser.new_context()
    aid, url = visit(context, server)
    server.stop()
    tab = context.new_page()
    tab.goto(url)
    expect(form(tab)).to_have_value("4")
    expect(tab.locator(STATUS)).to_have_text("Saved copy r1 · no connection")
    form(tab).fill("7")
    queued(tab, '"qty":7')
    tab.close()
    tab = context.new_page()
    tab.goto(url)
    expect(form(tab)).to_have_value("7")
    server.start()
    expect(tab.locator(STATUS)).to_have_text("Saved r1", timeout=BACK)
    unqueued(tab)
    assert last_answer(server, aid) == {"qty": 7}
    context.close()


FORGET_PAGES = """() => new Promise((resolve, reject) => {
  const open = indexedDB.open('aegis');
  open.onsuccess = () => {
    const tx = open.result.transaction('mdpages', 'readwrite');
    tx.objectStore('mdpages').clear();
    tx.oncomplete = () => { open.result.close(); resolve(); };
    tx.onerror = () => reject(tx.error);
  };
})"""


def test_a_page_never_opened_here_says_so_and_opens_on_return(server, browser):  # noqa: F811
    context = browser.new_context()
    _, url = visit(context, server)
    tab = context.new_page()
    bare(tab, server)
    tab.evaluate(FORGET_PAGES)
    server.stop()
    tab.goto(url)
    stage = tab.locator(".markdown-stage")
    expect(stage).to_contain_text("This page is not saved on this device.")
    server.start()
    shown(tab)
    expect(form(tab)).to_have_value("4")
    context.close()


@pytest.mark.parametrize("seen", [False, True])
def test_an_untouched_copy_catches_up(server, browser, seen):  # noqa: F811
    # With `seen`, this tab heard of r2 while the person was in the page, so its
    # transcript is ahead of its copy: an offline reload must not remount in a
    # loop over that.
    context = browser.new_context()
    net = Net(context)
    pg = context.new_page()
    aid = create(pg, server, FORM, STYLE, PROGRAM)
    other = browser.new_page(storage_state=context.storage_state())
    other.goto(pg.url)
    if seen:
        form(pg).click()
    else:
        net.cut()
    publish(other, server, aid, "md", FORM.replace("qty", "price"))
    if seen:
        expect(pg.locator(STATUS)).to_have_text("Published r2 · editing r1")
        pg.wait_for_timeout(2500)  # the transcript's save
        net.cut()
    pg.reload()
    expect(form(pg)).to_have_id("qty")
    pg.locator(".markdown-run iframe").evaluate("f => f.dataset.mark = '1'")
    pg.wait_for_timeout(2000)
    expect(pg.locator(".markdown-run iframe[data-mark]")).to_have_count(1)
    net.restore()
    expect(form(pg)).to_have_id("price", timeout=BACK)
    expect(pg.locator(STATUS)).to_have_text("Saved r2")
    expect(pg.locator(".markdown-conflict")).to_have_count(0)
    other.close()
    context.close()


def test_an_edited_copy_asks(server, browser):  # noqa: F811
    context = browser.new_context()
    net = Net(context)
    pg = context.new_page()
    aid = create(pg, server, FORM, STYLE, PROGRAM)
    other = browser.new_page(storage_state=context.storage_state())
    other.goto(pg.url)
    net.cut()
    publish(other, server, aid, "md", FORM.replace("qty", "price"))
    pg.reload()
    form(pg).fill("9")
    queued(pg, '"qty":9')
    net.restore()
    conflict = pg.locator(".markdown-conflict")
    expect(conflict).to_contain_text("price", timeout=BACK)
    expect(conflict).to_contain_text('"qty": 9')
    click(pg, "Keep mine")
    expect(pg.locator(STATUS)).to_contain_text("Saved r")
    unqueued(pg)
    assert last_answer(server, aid) == {"qty": 9}
    other.close()
    context.close()


class Reads:
    """Hold every markdown.read from hold() to resume(): the card's own, and
    the one the flush on connect may send once the card is open."""

    def __init__(self, pg):
        self.held = None
        pg.route_web_socket("**/ws", self.route)

    def route(self, ws):
        upstream = ws.connect_to_server()

        def request(raw):
            if self.held is not None and json.loads(raw).get("op") == "markdown.read":
                return self.held.append((upstream, raw))
            upstream.send(raw)

        ws.on_message(request)
        upstream.on_message(ws.send)

    def hold(self):
        self.held = []

    def resume(self):
        held, self.held = self.held, None
        assert held
        for upstream, raw in held:
            upstream.send(raw)


def test_a_stalled_read_opens_the_copy(server, page):  # noqa: F811
    wire = Reads(page)
    create(page, server, FORM, STYLE, PROGRAM)
    form(page).fill("4")
    unqueued(page)
    page.wait_for_timeout(2500)  # the transcript's save
    wire.hold()
    page.reload()
    shown(page, 8000)
    expect(form(page)).to_have_value("4")
    expect(page.locator(STATUS)).to_have_text("Saved copy r1 · no connection")
    wire.resume()
    expect(page.locator(STATUS)).to_have_text("Saved r1")


ASKS = "Report needs you: its answers were not sent"
FLUSH = "async () => (await %s).flushQueues(() => true)" % QUEUE


def fleet(context, srv):
    """A new tab that shows no card."""
    pg = context.new_page()
    pg.goto(re.match(r"https?://[^/]+", srv.url).group(0) + "/#fleet")
    pg.wait_for_selector("#a2[data-view=fleet]")
    return pg


def sent(pg, aid):
    return pg.locator(".row.user", has_text=f"Markdown {aid}")


def test_a_send_pressed_offline_goes_out_from_the_fleet(server, browser):  # noqa: F811
    context = browser.new_context()
    net = Net(context)
    pg = context.new_page()
    aid = create(pg, server, FORM, STYLE, PROGRAM)
    url = pg.url
    net.cut()
    form(pg).fill("4")
    queued(pg, '"qty":4')
    click(pg, "Send to Agent")
    expect(pg.locator(STATUS)).to_have_text(QUEUED)
    queued(pg, "nonce")
    pg.close()
    tab = fleet(context, server)
    net.restore()
    expect(tab.locator(".toast", has_text="Sent: Report")).to_be_visible(timeout=BACK)
    unqueued(tab)
    assert last_answer(server, aid) == {"qty": 4}
    tab.goto(url)
    expect(sent(tab, aid)).to_have_count(1)
    context.close()


def test_two_tabs_keep_their_own_offline_answers(server, browser):  # noqa: F811
    context = browser.new_context()
    net = Net(context)
    first = context.new_page()
    aid = create(first, server, FORM, STYLE, PROGRAM)
    second = context.new_page()
    second.goto(first.url)
    expect(form(second)).to_have_value("2")
    net.cut()
    form(first).fill("4")
    queued(first, '"qty":4')
    form(second).fill("9")
    queued(second, '"qty":9')
    assert len(rows(first)) == 2
    first.close()
    second.close()
    tab = fleet(context, server)
    net.restore()
    toast = tab.locator(".toast", has_text=ASKS)
    expect(toast).to_be_visible(timeout=BACK)
    assert [r["why"] for r in rows(tab)] == ["conflict"]
    assert last_answer(server, aid) == {"qty": 4}
    # The next reconnect finds the same reason, and does not repeat itself.
    assert tab.evaluate(FLUSH) == {"sent": [], "asks": []}
    toast.get_by_role("button", name="Open").click()
    expect(tab.locator(".markdown-conflict")).to_contain_text('"qty": 9')
    click(tab, "Keep mine")
    unqueued(tab)
    assert last_answer(server, aid) == {"qty": 9}
    context.close()


def test_the_card_on_screen_takes_a_row_that_asks(server, browser):  # noqa: F811
    context = browser.new_context()
    pg = context.new_page()
    aid = create(pg, server, FORM, STYLE, PROGRAM)
    other = context.new_page()
    wire = Hold(other)
    other.goto(pg.url)
    expect(form(other)).to_have_value("2")
    wire.op = "markdown.state"
    form(other).fill("4")
    queued(other, '"qty":4')
    other.close()
    form(pg).fill("9")
    until(pg, "async () => (await %s).mdQueueAll().then((r) => r.length === 1)" % STORE)
    assert pg.evaluate(FLUSH) == {"sent": [], "asks": []}  # the card says it itself
    expect(pg.locator(".markdown-conflict")).to_contain_text('"qty": 4')
    assert last_answer(server, aid) == {"qty": 9}
    context.close()


def test_a_card_that_opens_during_a_flush_keeps_the_queue(server, browser):  # noqa: F811
    context = browser.new_context()
    first = context.new_page()
    wire = Hold(first)
    aid = create(first, server, FORM, STYLE, PROGRAM)
    key = first.url.split("#s=")[1]
    wire.op = "markdown.state"
    form(first).fill("4")
    queued(first, '"qty":4')
    first.close()
    tab = context.new_page()
    other = Hold(tab)
    tab.goto(re.match(r"https?://[^/]+", server.url).group(0) + "/#fleet")
    tab.wait_for_selector("#a2[data-view=fleet]")
    # The flush on connect may already have sent it; queue it again by hand.
    unqueued(tab)
    tab.evaluate(
        """async ([key, id]) => (await %s).mdQueuePut({ qid: 'q1', key, id, title: 'Report', why: '',
          draft: { version: 1, revision: 1, state: { response: { qty: 5 } }, files: {}, confirmed: {},
            pending: [{ value: { response: { qty: 5 } } }] } })"""
        % STORE,
        [key, aid],
    )
    other.op = "markdown.read"
    tab.evaluate(
        "async () => { const q = await %s; window.flushing = q.flushQueues(() => true); }"
        % QUEUE
    )
    end = time.monotonic() + 8
    while not other.release:
        assert time.monotonic() < end, "the flush never read the page"
        tab.wait_for_timeout(50)
    tab.evaluate(
        """async ([key, id]) => {
      const q = await %s;
      window.card = q.openQueue(key, id);
    }"""
        % QUEUE,
        [key, aid],
    )
    other.resume()
    got = tab.evaluate(
        """async () => {
      await window.flushing;
      const model = await window.card;
      const held = (await navigator.locks.query()).held.map((l) => l.name);
      return { qid: model.qid, held: held.includes('aegis.md.q1') };
    }"""
    )
    assert got == {"qid": "q1", "held": True}
    assert last_answer(server, aid) == {"qty": 5}
    context.close()


class Stall:
    """Forward `op`, then swallow all that socket hears, without closing it: a
    signal that went quiet. Later sockets work."""

    def __init__(self, pg):
        self.op = "markdown.send"
        self.armed = False
        self.sockets = 0
        pg.route_web_socket("**/ws", self.route)

    def route(self, ws):
        self.sockets += 1
        upstream = ws.connect_to_server()
        quiet = False

        def request(raw):
            nonlocal quiet
            if self.armed and json.loads(raw).get("op") == self.op:
                self.armed, quiet = False, True
            upstream.send(raw)

        def reply(raw):
            if not quiet:
                ws.send(raw)

        ws.on_message(request)
        upstream.on_message(reply)


def test_a_stalled_send_arrives_once(server, page):  # noqa: F811
    wire = Stall(page)
    aid = create(page, server, FORM, STYLE, PROGRAM)
    form(page).fill("4")
    unqueued(page)
    wire.armed = True
    click(page, "Send to Agent")
    expect(page.locator(STATUS)).to_have_text("Accepted", timeout=30000)
    expect(sent(page, aid)).to_have_count(1)
    assert wire.sockets == 2
    unqueued(page)


def test_signing_in_again_sends_what_was_waiting(server, browser):  # noqa: F811
    context = browser.new_context()
    net = Net(context)
    pg = context.new_page()
    aid = create(pg, server, FORM, STYLE, PROGRAM)
    net.cut()
    form(pg).fill("4")
    queued(pg, '"qty":4')
    context.clear_cookies()
    net.restore()
    pg.reload()
    expect(pg.locator("#login")).to_be_visible(timeout=BACK)
    assert len(rows(pg)) == 1
    assert pg.evaluate("async () => (await %s).loadFleet()" % STORE) is None
    token = (server.root / ".aegis" / "state" / "token").read_text().strip()
    pg.fill("#login-token", token)
    with pg.expect_navigation():
        pg.press("#login-token", "Enter")
    unqueued(pg)
    assert last_answer(server, aid) == {"qty": 4}
    context.close()


def test_a_queued_send_whose_file_is_gone_can_be_discarded(server, browser):  # noqa: F811
    context = browser.new_context()
    net = Net(context)
    pg = context.new_page()
    aid = create(pg, server, FORM, STYLE, PROGRAM)
    pg.get_by_label("Attach to next send").set_input_files(
        dict(name="note.txt", mimeType="text/plain", buffer=b"note")
    )
    expect(pg.locator(STATUS)).to_contain_text("Attached")
    net.cut()
    form(pg).fill("4")
    queued(pg, '"qty":4')
    click(pg, "Send to Agent")
    queued(pg, "nonce")
    server.stop()
    server.start()  # it forgets the files staged for the next send
    net.restore()
    discard = pg.locator(".markdown-stage").get_by_role("button", name="Discard send")
    expect(discard).to_be_visible(timeout=BACK)
    discard.click()
    unqueued(pg)
    assert last_answer(server, aid) == {"qty": 4}
    context.close()


def test_a_linked_servers_page_sends_when_its_link_returns(linked, browser):  # noqa: F811
    context = browser.new_context()
    pg = context.new_page()
    remote = linked.beta
    aid = create(pg, remote, FORM, STYLE, PROGRAM)
    lid = pg.url.split("#s=")[1]
    pg.goto(linked.alpha.url)
    pg.click(f"#tablist .tab[data-id='beta/{lid}']")
    expect(form(pg)).to_have_value("2")
    remote.stop()
    form(pg).fill("4")
    queued(pg, '"qty":4')
    expect(pg.locator(STATUS)).to_have_text(WAITING)
    remote.start()
    until(
        pg,
        "async () => (await %s).mdQueueAll().then((r) => !r.length)" % STORE,
        timeout=40,
    )
    assert last_answer(remote, aid) == {"qty": 4}
    context.close()


class Slow:
    """A slow link: every markdown.read reply arrives `after` seconds late,
    later than the card waits for it. pump() delivers the ones that are due."""

    def __init__(self, pg, after=5):
        self.pg = pg
        self.after = after
        self.reads = 0
        self.held = []
        pg.route_web_socket("**/ws", self.route)

    def route(self, ws):
        upstream = ws.connect_to_server()
        reading = set()

        def request(raw):
            m = json.loads(raw)
            if m.get("op") == "markdown.read":
                self.reads += 1
                reading.add(m["id"])
            upstream.send(raw)

        def reply(raw):
            m = json.loads(raw)
            if m.get("t") == "reply" and m.get("id") in reading:
                self.held.append((time.monotonic() + self.after, ws, raw))
            else:
                ws.send(raw)

        ws.on_message(request)
        upstream.on_message(reply)

    def pump(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            while self.held and self.held[0][0] <= time.monotonic():
                _, ws, raw = self.held.pop(0)
                with suppress(Exception):  # its page may be gone
                    ws.send(raw)
            self.pg.wait_for_timeout(100)


def test_slow_reads_of_a_republished_page_do_not_loop(server, browser):  # noqa: F811
    context = browser.new_context()
    aid, url = visit(context, server)  # the device holds r1
    other = browser.new_page(storage_state=context.storage_state())
    other.goto(url)
    publish(other, server, aid, "md", FORM.replace("qty", "price"))
    other.close()
    tab = context.new_page()
    wire = Slow(tab)
    tab.goto(url)
    wire.pump(22)
    expect(tab.frame_locator(".markdown-run iframe").locator("#price")).to_have_count(1)
    expect(tab.locator(STATUS)).to_have_text("Saved r2")
    settled = wire.reads
    wire.pump(10)
    assert wire.reads == settled <= 6  # open, check, remount, check, and stop
    context.close()


@pytest.mark.parametrize("attach", [False, True])
def test_a_second_send_pressed_offline_is_not_queued(server, browser, attach):  # noqa: F811
    context = browser.new_context()
    net = Net(context)
    pg = context.new_page()
    aid = create(pg, server, FORM, STYLE, PROGRAM)
    if attach:
        pg.get_by_label("Attach to next send").set_input_files(
            dict(name="note.txt", mimeType="text/plain", buffer=b"note")
        )
        expect(pg.locator(STATUS)).to_contain_text("Attached")
    net.cut()
    form(pg).fill("4")
    queued(pg, '"qty":4')
    if not attach:  # the status names the attachment until it is sent
        expect(pg.locator(STATUS)).to_have_text(WAITING)
    click(pg, "Send to Agent")
    expect(pg.locator(STATUS)).to_have_text(QUEUED)
    queued(pg, "nonce")
    click(pg, "Send to Agent")
    pg.wait_for_timeout(1000)
    (row,) = rows(pg)
    assert len([p for p in row["draft"]["pending"] if "nonce" in p]) == 1
    expect(pg.locator(STATUS)).to_have_text(QUEUED)
    net.restore()
    expect(pg.locator(STATUS)).to_have_text("Accepted", timeout=BACK)
    expect(sent(pg, aid)).to_have_count(1)
    context.close()


def elsewhere(browser, context, url):  # noqa: F811
    """The page on another device: the same sign-in, its own storage."""
    other = browser.new_page(storage_state=context.storage_state())
    other.goto(url)
    return other


@pytest.mark.parametrize("moved", ["answer", "publish"])
def test_a_queued_send_asks_when_the_page_moved(server, browser, moved):  # noqa: F811
    context = browser.new_context()
    net = Net(context)
    pg = context.new_page()
    aid = create(pg, server, FORM, STYLE, PROGRAM)
    form(pg).fill("4")
    unqueued(pg)
    other = elsewhere(browser, context, pg.url)
    expect(form(other)).to_have_value("4")
    net.cut()
    click(pg, "Send to Agent")
    expect(pg.locator(STATUS)).to_have_text(QUEUED)
    if moved == "answer":
        form(other).fill("9")
        until(
            other,
            "async () => (await %s).mdQueueAll().then((r) => !r.length)" % STORE,
        )
        expect(
            other.frame_locator(".markdown-run iframe").locator("output")
        ).to_have_text("9")
    else:
        publish(other, server, aid, "css", STYLE + " p{}")
    net.restore()
    expect(pg.locator(".markdown-conflict")).to_be_visible(timeout=BACK)
    expect(sent(other, aid)).to_have_count(0)
    click(pg, "Keep mine")
    expect(pg.locator(STATUS)).to_have_text("Accepted")
    expect(sent(pg, aid)).to_have_count(1)
    expect(sent(pg, aid)).to_contain_text('"qty": 4')
    unqueued(pg)
    assert last_answer(server, aid) == {"qty": 4}
    other.close()
    context.close()


def test_a_send_with_no_answers_asks_and_can_be_discarded(server, browser):  # noqa: F811
    # Nothing was answered here (version 0); another device answers meanwhile.
    context = browser.new_context()
    net = Net(context)
    pg = context.new_page()
    aid = create(pg, server, FORM, STYLE, PROGRAM)
    expect(form(pg)).to_have_value("2")
    other = elsewhere(browser, context, pg.url)
    net.cut()
    click(pg, "Send to Agent")
    expect(pg.locator(STATUS)).to_have_text(QUEUED)
    form(other).fill("9")
    expect(other.frame_locator(".markdown-run iframe").locator("output")).to_have_text(
        "9"
    )
    unqueued(other)
    net.restore()
    expect(pg.locator(".markdown-conflict")).to_contain_text('"qty": 9', timeout=BACK)
    click(pg, "Keep mine")
    click(pg, "Discard send")
    unqueued(pg)
    expect(form(pg)).to_have_value("9")  # what the server holds, not a stale view
    expect(sent(pg, aid)).to_have_count(0)
    assert last_answer(server, aid) == {"qty": 9}
    other.close()
    context.close()


def refuse_sends(ws):
    """Answer every markdown.send with an error no list of codes names."""
    upstream = ws.connect_to_server()

    def request(raw):
        m = json.loads(raw)
        if m.get("op") != "markdown.send":
            return upstream.send(raw)
        error = dict(code="boom", message="No such luck")
        ws.send(json.dumps(dict(t="reply", id=m["id"], error=error)))

    ws.on_message(request)
    upstream.on_message(ws.send)


def test_any_refused_send_can_be_discarded(server, page):  # noqa: F811
    page.route_web_socket("**/ws", refuse_sends)
    aid = create(page, server, FORM, STYLE, PROGRAM)
    form(page).fill("4")
    unqueued(page)
    click(page, "Send to Agent")
    expect(page.locator(STATUS)).to_have_text("Send failed: boom: No such luck")
    click(page, "Discard send")
    unqueued(page)
    expect(page.locator(STATUS)).to_have_text("Saved r1")
    expect(page.locator(".markdown-stage button", has_text="Retry")).to_have_count(0)
    assert last_answer(server, aid) == {"qty": 4}


def test_a_flushed_row_shows_on_the_card_that_had_nothing(server, browser):  # noqa: F811
    context = browser.new_context()
    pg = context.new_page()
    aid = create(pg, server, FORM, STYLE, PROGRAM)
    other = context.new_page()
    wire = Hold(other)
    other.goto(pg.url)
    expect(form(other)).to_have_value("2")
    wire.op = "markdown.state"
    form(other).fill("4")
    queued(other, '"qty":4')
    other.close()
    # Only this card's own queue name is left held: the closed tab let go.
    until(pg, "async () => (await navigator.locks.query()).held.length === 1")
    assert pg.evaluate(FLUSH) == {"sent": [], "asks": []}
    expect(form(pg)).to_have_value("4")
    expect(pg.locator(STATUS)).to_have_text("Saved r1")
    assert last_answer(server, aid) == {"qty": 4}
    context.close()


def test_another_tab_s_late_answer_shows_here(server, browser):  # noqa: F811
    # This tab reconnects, and reads, before the other one delivers.
    context = browser.new_context()
    first = context.new_page()
    theirs = Net(first)
    aid = create(first, server, FORM, STYLE, PROGRAM)
    second = context.new_page()
    mine = Net(second)
    second.goto(first.url)
    expect(form(second)).to_have_value("2")
    theirs.cut()
    mine.cut()
    form(first).fill("4")
    queued(first, '"qty":4')
    mine.restore()
    second.wait_for_timeout(6000)  # the retry backoff, and the read
    expect(form(second)).to_have_value("2")
    theirs.restore()
    expect(form(second)).to_have_value("4", timeout=BACK)
    assert last_answer(server, aid) == {"qty": 4}
    context.close()


def test_an_answer_from_another_device_shows_on_reconnect(server, browser):  # noqa: F811
    context = browser.new_context()
    net = Net(context)
    pg = context.new_page()
    aid = create(pg, server, FORM, STYLE, PROGRAM)
    other = elsewhere(browser, context, pg.url)
    net.cut()
    form(other).fill("9")
    expect(other.frame_locator(".markdown-run iframe").locator("output")).to_have_text(
        "9"
    )
    unqueued(other)
    net.restore()
    expect(form(pg)).to_have_value("9", timeout=BACK)
    expect(pg.locator(STATUS)).to_have_text("Saved r1")
    assert last_answer(server, aid) == {"qty": 9}
    other.close()
    context.close()


class SlowSend:
    """A Send the server takes long to answer, on a socket that works: every
    reply to markdown.send is held until release()."""

    def __init__(self, pg):
        self.sockets = 0
        self.held = []
        pg.route_web_socket("**/ws", self.route)

    def route(self, ws):
        self.sockets += 1
        upstream = ws.connect_to_server()
        sends = set()

        def request(raw):
            m = json.loads(raw)
            if m.get("op") == "markdown.send":
                sends.add(m["id"])
            upstream.send(raw)

        def reply(raw):
            m = json.loads(raw)
            if m.get("t") == "reply" and m.get("id") in sends:
                self.held.append((ws, raw))
            else:
                ws.send(raw)

        ws.on_message(request)
        upstream.on_message(reply)

    def release(self):
        ws, raw = self.held[-1]
        ws.send(raw)


def test_a_slow_send_drops_the_socket_only_once(server, page):  # noqa: F811
    wire = SlowSend(page)
    aid = create(page, server, FORM, STYLE, PROGRAM)
    form(page).fill("4")
    unqueued(page)
    click(page, "Send to Agent")
    page.wait_for_timeout(26000)  # the stall timer is 10 s and a little
    assert wire.sockets == 2
    wire.release()
    expect(page.locator(STATUS)).to_have_text("Accepted")
    expect(sent(page, aid)).to_have_count(1)
    unqueued(page)


PANEL = ".unsent"
BUTTONS = ["Copy", "Send as message", "Discard"]


def send_cut(net, pg):
    """Answer "4" and press Send with the socket cut."""
    net.cut()
    form(pg).fill("4")
    queued(pg, '"qty":4')
    click(pg, "Send to Agent")
    queued(pg, "nonce")


def closed_with_unsent(browser, server, context, net):  # noqa: F811
    """A page closed by the agent while this tab held a Send it could not
    deliver, reconnected. Answers the tab, the other device and the id."""
    pg = context.new_page()
    aid = create(pg, server, FORM, STYLE, PROGRAM)
    other = elsewhere(browser, context, pg.url)
    send_cut(net, pg)
    tool(other, "close", 3, id=aid)
    net.restore()
    expect(pg.locator(".acard " + PANEL)).to_be_visible(timeout=BACK)
    return pg, other, aid


def message(pg):
    return pg.locator(".row.user", has_text='"qty": 4')


def test_a_closed_page_offers_its_unsent_answers(server, browser):  # noqa: F811
    context = browser.new_context()
    pg, other, aid = closed_with_unsent(browser, server, context, Net(context))
    panel = pg.locator(".acard " + PANEL)
    expect(panel).to_contain_text("Not sent: the page was closed")
    expect(panel).to_contain_text('"qty": 4')
    assert panel.get_by_role("button").all_inner_texts() == BUTTONS
    panel.get_by_role("button", name="Send as message").click()
    expect(message(pg)).to_have_count(1)
    expect(panel).to_have_count(0)
    unqueued(pg)
    other.close()
    context.close()


@pytest.mark.parametrize("restart", [False, True])
def test_send_as_message_pressed_again_arrives_once(server, browser, restart):  # noqa: F811
    context = browser.new_context()
    pg = context.new_page()
    wire = LostReply(pg)
    aid = create(pg, server, FORM, STYLE, PROGRAM)
    other = elsewhere(browser, context, pg.url)
    wire.op = "markdown.state"
    form(pg).fill("4")
    until(pg, "async () => (await %s).mdQueueAll().then((r) => r.length === 1)" % STORE)
    end = time.monotonic() + 8
    while not wire.down:
        assert time.monotonic() < end, "the answer never reached the server"
        pg.wait_for_timeout(50)
    tool(other, "close", 3, id=aid)
    wire.down = False
    panel = pg.locator(".acard " + PANEL)
    expect(panel).to_be_visible(timeout=BACK)
    wire.op = "session.send"  # it arrives, and the page does not hear it
    panel.get_by_role("button", name="Send as message").click()
    expect(panel).to_contain_text("offline")
    (row,) = rows(pg)
    assert row["message_nonce"]
    if restart:  # the server forgets which sends it heard
        server.stop()
        server.start()
    wire.down = False
    expect(pg.locator("#a2:not([data-offline])")).to_be_visible(timeout=BACK)
    panel.get_by_role("button", name="Send as message").click()
    expect(panel).to_have_count(0)
    expect(message(pg)).to_have_count(1)
    unqueued(pg)
    other.close()
    context.close()


def test_an_archived_session_offers_its_unsent_answers(server, browser):  # noqa: F811
    context = browser.new_context()
    net = Net(context)
    pg = context.new_page()
    aid = create(pg, server, FORM, STYLE, PROGRAM)
    other = elsewhere(browser, context, pg.url)
    net.cut()
    form(pg).fill("4")
    queued(pg, '"qty":4')
    pg.close()
    tab = fleet(context, server)
    close_session(other)
    net.restore()
    toast = tab.locator(".toast", has_text=ASKS)
    expect(toast).to_be_visible(timeout=BACK)
    toast.get_by_role("button", name="Open").click()
    expect(tab).to_have_url(re.compile(r"#read="))
    panel = tab.locator(".acard " + PANEL)
    expect(panel).to_contain_text("Not sent: the session is archived")
    assert panel.get_by_role("button").all_inner_texts() == BUTTONS
    panel.get_by_role("button", name="Send as message").click()
    expect(message(tab)).to_have_count(1)
    unqueued(tab)
    (store,) = server.root.glob(f".aegis/state/markdown/*/{aid}.db")
    with closing(sqlite3.connect(store)) as db:  # it went as a message only
        assert db.execute("SELECT count(*) FROM interactions").fetchone() == (0,)
    other.close()
    context.close()


def test_reopening_an_archived_session_sends_what_was_waiting(server, browser):  # noqa: F811
    context = browser.new_context()
    net = Net(context)
    pg = context.new_page()
    aid = create(pg, server, FORM, STYLE, PROGRAM)
    url = pg.url
    other = elsewhere(browser, context, url)
    send_cut(net, pg)
    pg.close()
    tab = fleet(context, server)
    close_session(other)
    net.restore()
    expect(tab.locator(".toast", has_text=ASKS)).to_be_visible(timeout=BACK)
    tab.goto(url.replace("#s=", "#read="))
    expect(tab.locator(".acard " + PANEL)).to_contain_text("the session is archived")
    tab.click("#reopen")
    expect(sent(tab, aid)).to_have_count(1, timeout=BACK)
    unqueued(tab)
    expect(tab.locator(PANEL)).to_have_count(0)
    assert last_answer(server, aid) == {"qty": 4}
    other.close()
    context.close()


def test_discard_is_the_only_way_to_drop_them_by_hand(server, browser):  # noqa: F811
    context = browser.new_context()
    context.grant_permissions(["clipboard-read", "clipboard-write"])
    pg, other, aid = closed_with_unsent(browser, server, context, Net(context))
    panel = pg.locator(".acard " + PANEL)
    panel.get_by_role("button", name="Copy").click()
    want = pg.evaluate(
        """async () => {
      const u = await import('/static/js/markdown-unsent.js');
      return u.answersText((await (await %s).mdQueueAll())[0]);
    }"""
        % STORE
    )
    assert want.startswith(f'Unsent answers from "Report" ({aid}, revision 1):')
    assert '```json\n{\n  "qty": 4\n}\n```' in want
    until(pg, "async want => (await navigator.clipboard.readText()) === want", want)
    assert len(rows(pg)) == 1
    pg.reload()
    expect(panel).to_contain_text('"qty": 4')
    # Another tab discards: this one stops offering them too.
    tab = context.new_page()
    tab.goto(pg.url)
    tab.locator(".acard " + PANEL).get_by_role("button", name="Discard").click()
    expect(tab.locator(PANEL)).to_have_count(0)
    expect(panel).to_have_count(0)
    assert rows(pg) == []
    pg.reload()
    expect(pg.locator(".acard .done")).to_be_visible()
    expect(panel).to_have_count(0)
    other.close()
    context.close()


def test_answers_with_no_session_left_open_in_a_dialog(server, page):  # noqa: F811
    home(page, server)
    page.evaluate(
        """async () => (await %s).mdQueuePut({ qid: 'q1', key: 'gone', id: 'art-1', title: 'Report',
      why: '', draft: { version: 1, revision: 1, state: { response: { qty: 5 } }, files: {},
        confirmed: { files: {} }, pending: [{ value: { response: { qty: 5 } } }] } })"""
        % STORE
    )
    toast = page.locator(".toast", has_text=ASKS)
    page.reload()
    expect(toast).to_be_visible(timeout=BACK)
    assert [r["why"] for r in rows(page)] == ["missing"]
    assert page.evaluate(FLUSH) == {"sent": [], "asks": []}  # once is enough
    page.reload()  # and again at each start, while they are there
    toast.get_by_role("button", name="Open").click()
    panel = page.locator("#chooser " + PANEL)
    expect(panel).to_contain_text("Not sent: the session no longer exists")
    expect(panel).to_contain_text('"qty": 5')
    assert panel.get_by_role("button").all_inner_texts() == ["Copy", "Discard"]
    panel.get_by_role("button", name="Discard").click()
    expect(page.locator("#chooser")).to_be_hidden()
    assert rows(page) == []


def test_a_send_that_arrived_is_not_offered_again(server, browser):  # noqa: F811
    context = browser.new_context()
    pg = context.new_page()
    wire = LostReply(pg)
    aid = create(pg, server, FORM, STYLE, PROGRAM)
    other = elsewhere(browser, context, pg.url)
    form(pg).fill("4")
    unqueued(pg)
    wire.op = "markdown.send"
    click(pg, "Send to Agent")
    expect(sent(other, aid)).to_have_count(1)
    tool(other, "close", 4, id=aid)
    wire.down = False
    expect(pg.locator(".acard .done")).to_be_visible(timeout=BACK)
    unqueued(pg)
    expect(pg.locator(PANEL)).to_have_count(0)
    expect(sent(pg, aid)).to_have_count(1)
    other.close()
    context.close()


def test_a_device_that_cannot_store_still_offers_them(server, browser):  # noqa: F811
    context = browser.new_context()
    context.add_init_script(NO_STORE)
    net = Net(context)
    pg = context.new_page()
    aid = create(pg, server, FORM, STYLE, PROGRAM)
    other = elsewhere(browser, context, pg.url)
    net.cut()
    form(pg).fill("4")
    click(pg, "Send to Agent")
    expect(pg.locator(STATUS)).to_have_text(
        "Send queued · goes out when the connection is back"
    )
    tool(other, "close", 3, id=aid)
    net.restore()
    expect(pg.locator(".acard " + PANEL)).to_contain_text('"qty": 4', timeout=BACK)
    other.close()
    context.close()


def test_new_answers_are_a_new_message(server, browser):  # noqa: F811
    # A nonce kept for "Send as message" must not outlive the answers it named:
    # the server would take the next one for a repeat and swallow it.
    context = browser.new_context()
    net = Net(context)
    pg = context.new_page()
    create(pg, server, FORM, STYLE, PROGRAM)
    net.cut()
    form(pg).fill("4")
    queued(pg, '"qty":4')
    pg.evaluate(
        """async () => {
      const s = await %s;
      const [row] = await s.mdQueueAll();
      await s.mdQueuePut({ ...row, message_nonce: 'kept-nonce' });
    }"""
        % STORE
    )
    pg.reload()
    form(pg).fill("5")
    queued(pg, '"qty":5')
    assert [row.get("message_nonce") for row in rows(pg)] == [None]
    context.close()


def wired(context, srv, url, wire):
    """A new tab on `url` with `wire` on its socket; a page's route wins over
    the context's. It starts on the Fleet, as a person reaching a view does."""
    pg = context.new_page()
    on_it = wire(pg)  # before the first load, so it sees the only socket
    pg.goto(re.match(r"https?://[^/]+", srv.url).group(0) + "/#fleet")
    pg.wait_for_selector("#a2[data-view=fleet]")
    online(pg)  # a #read view reached before the socket is up freezes the tab
    pg.goto(url)
    return pg, on_it


def archived_with_unsent(browser, server, context):  # noqa: F811
    """A session archived while a tab, now closed, held a Send it could not
    deliver. Answers the other device, the id, the archived address and a tab
    on it, with its LostReply."""
    net = Net(context)
    pg = context.new_page()
    aid = create(pg, server, FORM, STYLE, PROGRAM)
    url = pg.url.replace("#s=", "#read=")
    other = elsewhere(browser, context, pg.url)
    send_cut(net, pg)
    pg.close()
    close_session(other)
    net.restore()
    tab, wire = wired(context, server, url, LostReply)
    expect(tab.locator(".acard " + PANEL)).to_contain_text("the session is archived")
    return other, aid, url, tab, wire


def held_after_reopen(pg, wire, op):
    """Press "Send as message" and stop with `op` for the reopened session in
    the wire's hand: the first session.send only hears that it is archived."""
    wire.hold = "session.reopen"
    pg.locator(PANEL).get_by_role("button", name="Send as message").click()
    wait_held(pg, wire)
    setattr(wire, op, "session.send")
    wire.resume()


def wait_held(pg, wire):
    end = time.monotonic() + 8
    while not wire.release:
        assert time.monotonic() < end, "nothing was held"
        pg.wait_for_timeout(50)


def online(pg):
    expect(pg.locator("#a2:not([data-offline])")).to_be_visible(timeout=BACK)


def test_a_message_not_confirmed_is_left_to_the_button(server, browser):  # noqa: F811
    # The message arrived and its reply did not. The queue must not deliver the
    # same answers again under the Send's own nonce.
    context = browser.new_context()
    other, aid, url, tab, wire = archived_with_unsent(browser, server, context)
    held_after_reopen(tab, wire, "op")  # delivered, and the reply is lost
    end = time.monotonic() + 8
    while not wire.down:
        assert time.monotonic() < end, "the message never reached the server"
        tab.wait_for_timeout(50)
    wire.down = False
    online(tab)
    tab.goto(url.replace("#read=", "#s="))
    expect(message(tab)).to_have_count(1)
    assert tab.evaluate(FLUSH) == {"sent": [], "asks": []}  # a whole round
    expect(sent(tab, aid)).to_have_count(0)
    (row,) = rows(tab)
    assert row["message_nonce"]
    # The card says where they stand, and the button is how they leave.
    panel = tab.locator(".acard " + PANEL)
    expect(panel).to_contain_text("Not confirmed")
    panel.get_by_role("button", name="Send as message").click()
    expect(panel).to_have_count(0)
    unqueued(tab)
    expect(message(tab)).to_have_count(1)
    expect(sent(tab, aid)).to_have_count(0)
    other.close()
    context.close()


def test_send_as_message_takes_the_queue_from_the_tab_that_holds_it(server, browser):  # noqa: F811
    context = browser.new_context()
    net = Net(context)
    holder = context.new_page()
    aid = create(holder, server, FORM, STYLE, PROGRAM)
    url = holder.url
    other = elsewhere(browser, context, url)
    # The read view keeps its card when the session is archived under it.
    holder.goto(url.replace("#s=", "#read="))
    expect(form(holder)).to_have_value("2")
    send_cut(net, holder)
    close_session(other)
    net.restore()
    online(holder)
    tab, wire = wired(context, server, url.replace("#s=", "#read="), LostReply)
    panel = tab.locator(".acard " + PANEL)
    expect(panel).to_contain_text('"qty": 4')
    # Answered after this tab drew its panel: the message is built from the row.
    form(holder).fill("5")
    queued(holder, '"qty":5')
    held_after_reopen(tab, wire, "hold")
    wait_held(tab, wire)
    online(holder)
    holder.evaluate(FLUSH)  # the holder hears of the reopen: a whole round
    wire.resume()
    said = tab.locator(".row.user", has_text="Unsent answers")
    expect(said).to_contain_text('"qty": 5', timeout=BACK)
    unqueued(tab)
    expect(said).to_have_count(1)
    expect(sent(tab, aid)).to_have_count(0)
    other.close()
    context.close()


# A tab that does not hear the others: one that is frozen, or an older build.
DEAF = "Object.defineProperty(window, 'BroadcastChannel', { value: undefined });"


def test_a_queue_another_tab_will_not_let_go_is_not_sent(server, browser):  # noqa: F811
    context = browser.new_context()
    net = Net(context)
    holder = context.new_page()
    holder.add_init_script(DEAF)
    aid = create(holder, server, FORM, STYLE, PROGRAM)
    url = holder.url
    other = elsewhere(browser, context, url)
    send_cut(net, holder)
    close_session(other)
    net.restore()
    online(holder)
    tab = fleet(context, server)
    online(tab)
    tab.goto(url.replace("#s=", "#read="))
    panel = tab.locator(".acard " + PANEL)
    panel.get_by_role("button", name="Send as message").click()
    expect(panel).to_contain_text("Another tab has this page open", timeout=BACK)
    expect(tab.locator("#reopen")).to_be_visible()  # nothing was reopened or sent
    (row,) = rows(tab)
    assert not row.get("message_nonce")
    expect(sent(tab, aid)).to_have_count(0)
    other.close()
    context.close()


NO_LOCKS = "Object.defineProperty(navigator, 'locks', { value: undefined });"


@pytest.mark.parametrize("hears", ["going", "gone"])
def test_without_locks_a_tab_does_not_send_what_went_as_a_message(
    server,  # noqa: F811
    browser,  # noqa: F811
    hears,
):
    # Plain http: no tab can ask another for the row, so the one that holds the
    # Send in memory reads the row before anything leaves. It looks while the
    # message is going, or, having heard nothing (a frozen tab), after it went.
    context = browser.new_context()
    context.add_init_script(NO_LOCKS)
    net = Net(context)
    holder = context.new_page()
    if hears == "gone":
        holder.add_init_script(DEAF)
    aid = create(holder, server, FORM, STYLE, PROGRAM)
    url = holder.url
    other = elsewhere(browser, context, url)
    # The read view keeps its card when the session is archived under it.
    holder.goto(url.replace("#s=", "#read="))
    expect(form(holder)).to_have_value("2")
    send_cut(net, holder)
    close_session(other)
    if hears == "going":
        net.restore()
        online(holder)
    tab, wire = wired(context, server, url.replace("#s=", "#read="), LostReply)
    panel = tab.locator(".acard " + PANEL)
    expect(panel).to_contain_text('"qty": 4')
    said = tab.locator(".row.user", has_text="Unsent answers")
    if hears == "going":
        held_after_reopen(tab, wire, "hold")
        wait_held(tab, wire)
        online(holder)
        holder.evaluate(FLUSH)  # it hears of the reopen: a whole round
        wire.resume()
    else:
        panel.get_by_role("button", name="Send as message").click()
        expect(said).to_have_count(1, timeout=BACK)
        unqueued(tab)
        net.restore()
        online(holder)
        holder.evaluate(FLUSH)
    expect(said).to_have_count(1, timeout=BACK)
    unqueued(tab)
    holder.evaluate(FLUSH)  # a round after the message landed
    expect(sent(tab, aid)).to_have_count(0)
    other.close()
    context.close()


def test_an_answer_typed_while_the_message_goes_is_kept(server, browser):  # noqa: F811
    context = browser.new_context()
    pg = context.new_page()
    wire = LostReply(pg)
    aid = create(pg, server, FORM, STYLE, PROGRAM)
    other = elsewhere(browser, context, pg.url)
    # The read view keeps its card when the session is archived under it.
    pg.goto(pg.url.replace("#s=", "#read="))
    expect(form(pg)).to_have_value("2")
    close_session(other)
    form(pg).fill("4")  # refused: the session is archived
    panel = pg.locator(".acard " + PANEL)
    expect(panel).to_contain_text("the session is archived")
    wire.hold = "session.reopen"
    panel.get_by_role("button", name="Send as message").click()
    wait_held(pg, wire)
    form(pg).fill("5")
    queued(pg, '"qty":5')
    wire.resume()
    expect(message(pg)).to_have_count(1)
    unqueued(pg)
    assert last_answer(server, aid) == {"qty": 5}  # it went by itself, not dropped
    other.close()
    context.close()


@pytest.mark.parametrize("pressed", [False, True])
def test_a_send_that_arrived_before_the_archive_is_not_offered(
    server,  # noqa: F811
    browser,  # noqa: F811
    pressed,  # noqa: F811
):
    context = browser.new_context()
    pg = context.new_page()
    wire = LostReply(pg)
    aid = create(pg, server, FORM, STYLE, PROGRAM)
    url = pg.url.replace("#s=", "#read=")
    other = elsewhere(browser, context, pg.url)
    form(pg).fill("4")
    unqueued(pg)
    wire.op = "markdown.send"
    click(pg, "Send to Agent")
    expect(sent(other, aid)).to_have_count(1)
    queued(pg, "nonce")
    if pressed:  # a row left to the button, so only the button looks
        pg.evaluate(
            """async () => {
          const s = await %s;
          const [row] = await s.mdQueueAll();
          await s.mdQueuePut({ ...row, why: 'archived', message_nonce: 'kept-nonce' });
        }"""
            % STORE
        )
    pg.close()
    close_session(other)
    tab = fleet(context, server)
    if pressed:
        online(tab)
        tab.goto(url)
        panel = tab.locator(".acard " + PANEL)
        panel.get_by_role("button", name="Send as message").click()
        expect(panel).to_have_count(0)
    unqueued(tab)
    tab.goto(url)
    expect(sent(tab, aid)).to_have_count(1)
    expect(tab.locator("#reopen")).to_be_visible()  # nothing reopened it
    expect(tab.locator(".row.user", has_text="Unsent answers")).to_have_count(0)
    expect(tab.locator(PANEL)).to_have_count(0)
    other.close()
    context.close()


@pytest.mark.parametrize("op", ["session.send", "session.reopen"])
def test_a_stalled_send_as_message_can_be_pressed_again(server, browser, op):  # noqa: F811
    context = browser.new_context()
    net = Net(context)
    pg = context.new_page()
    aid = create(pg, server, FORM, STYLE, PROGRAM)
    url = pg.url
    other = elsewhere(browser, context, url)
    send_cut(net, pg)
    if op == "session.send":
        tool(other, "close", 3, id=aid)
    else:
        close_session(other)
        url = url.replace("#s=", "#read=")
    pg.close()
    net.restore()
    tab, wire = wired(context, server, url, Stall)
    panel = tab.locator(".acard " + PANEL)
    wire.op, wire.armed = op, True
    button = panel.get_by_role("button", name="Send as message")
    button.click()
    expect(panel).to_contain_text("offline", timeout=20000)  # the socket was dropped
    online(tab)
    button.click()
    expect(panel).to_have_count(0, timeout=BACK)
    expect(message(tab)).to_have_count(1)
    unqueued(tab)
    other.close()
    context.close()


def test_answers_typed_after_a_send_that_arrived_are_what_stays(server, browser):  # noqa: F811
    context = browser.new_context()
    pg = context.new_page()
    wire = LostReply(pg)
    aid = create(pg, server, FORM, STYLE, PROGRAM)
    other = elsewhere(browser, context, pg.url)
    form(pg).fill("4")
    unqueued(pg)
    wire.op = "markdown.send"
    click(pg, "Send to Agent")
    expect(sent(other, aid)).to_have_count(1)
    end = time.monotonic() + 8
    while not wire.down:
        assert time.monotonic() < end, "the reply was not lost"
        pg.wait_for_timeout(50)
    form(pg).fill("5")
    queued(pg, '"qty":5')
    pg.close()
    close_session(other)
    tab = fleet(context, server)
    expect(tab.locator(".toast", has_text=ASKS)).to_be_visible(timeout=BACK)
    (row,) = rows(tab)
    assert row["why"] == "archived"
    (item,) = row["draft"]["pending"]  # the Send is gone from it
    assert item["value"]["response"] == {"qty": 5}
    other.close()
    context.close()


# An edit to the sources waiting to be saved: the page does not run until the
# server has seen it, and the card says so instead of showing nothing.

HELD = ".markdown-stage .markdown-held"
HELD_WAITING = (
    "An edit to this page is waiting for the connection. "
    "The page runs again once the edit is saved."
)


def mistype(pg, text="8nn"):
    """Type into the page's Markdown in Rich Edit and go back to Interactive."""
    click(pg, "Rich Edit")
    pg.locator(".markdown-stage .cm-content:visible").click()
    pg.keyboard.type(text)
    queued(pg, text)
    click(pg, "Interactive")


@pytest.mark.parametrize("discard", [True, False])
def test_an_edit_waiting_offline_says_so_and_can_be_discarded(server, browser, discard):  # noqa: F811
    context = browser.new_context()
    net = Net(context)
    pg = context.new_page()
    aid = create(pg, server, FORM, STYLE, PROGRAM)
    net.cut()
    form(pg).fill("7")
    queued(pg, '"qty":7')
    mistype(pg)
    expect(pg.locator(HELD)).to_contain_text(HELD_WAITING)
    expect(pg.locator(".markdown-run iframe")).to_have_count(0)
    if discard:
        click(pg, "Discard edit")
        expect(form(pg)).to_have_value("7")
        expect(pg.locator(HELD)).to_have_count(0)
        expect(pg.locator(STATUS)).to_have_text(WAITING)
        # Only the edit went: the answer is still owed, and no source is.
        (row,) = rows(pg)
        assert ["value" in item for item in row["draft"]["pending"]] == [True]
        click(pg, "Rich Edit")
        expect(pg.locator(".markdown-stage .cm-content:visible")).not_to_contain_text(
            "8nn"
        )
        click(pg, "Interactive")
    net.restore()
    expect(pg.locator(STATUS)).to_have_text(
        "Saved r1" if discard else "Saved r2", timeout=BACK
    )
    unqueued(pg)
    shown(pg)
    expect(pg.locator(HELD)).to_have_count(0)
    # A kept edit that changes the structure resets the answers, as ever.
    if discard:
        assert last_answer(server, aid) == {"qty": 7}
    click(pg, "Source")
    source = pg.locator(".markdown-stage .cm-content:visible")
    if discard:
        expect(source).not_to_contain_text("8nn")
    else:
        expect(source).to_contain_text("8nn")
    context.close()


def test_an_edit_left_when_the_app_was_closed_offline_can_be_discarded(
    server,  # noqa: F811
    browser,  # noqa: F811
):
    context = browser.new_context()
    aid, url = visit(context, server)
    server.stop()
    tab = context.new_page()
    tab.goto(url)
    expect(form(tab)).to_have_value("4")
    mistype(tab)
    tab.close()
    tab = context.new_page()
    tab.goto(url)
    expect(tab.locator(HELD)).to_contain_text(HELD_WAITING, timeout=BACK)
    click(tab, "Discard edit")
    shown(tab)
    expect(form(tab)).to_have_value("4")
    expect(tab.locator(STATUS)).to_have_text("Saved copy r1 · no connection")
    unqueued(tab)
    server.start()
    expect(tab.locator(STATUS)).to_have_text("Saved r1", timeout=BACK)
    assert last_answer(server, aid) == {"qty": 4}
    context.close()


def test_a_send_behind_a_discarded_edit_still_goes(server, browser):  # noqa: F811
    context = browser.new_context()
    net = Net(context)
    pg = context.new_page()
    aid = create(pg, server, FORM, STYLE, PROGRAM)
    net.cut()
    form(pg).fill("7")
    queued(pg, '"qty":7')
    click(pg, "Rich Edit")
    pg.locator(".markdown-stage .cm-content:visible").click()
    pg.keyboard.type("8nn")
    queued(pg, "8nn")
    click(pg, "Send to Agent")
    queued(pg, "nonce")
    click(pg, "Interactive")
    click(pg, "Discard edit")
    expect(form(pg)).to_have_value("7")
    expect(pg.locator(STATUS)).to_have_text(QUEUED)
    net.restore()
    expect(sent(pg, aid)).to_have_count(1, timeout=BACK)
    unqueued(pg)
    expect(pg.get_by_role("button", name="Discard send")).to_have_count(0)
    assert last_answer(server, aid) == {"qty": 7}
    context.close()


def refuse_saves(ws):
    """Answer every markdown.save with an error no list of codes names."""
    upstream = ws.connect_to_server()

    def request(raw):
        m = json.loads(raw)
        if m.get("op") != "markdown.save":
            return upstream.send(raw)
        error = dict(code="boom", message="No such luck")
        ws.send(json.dumps(dict(t="reply", id=m["id"], error=error)))

    ws.on_message(request)
    upstream.on_message(ws.send)


def test_a_refused_edit_can_be_discarded(server, page):  # noqa: F811
    page.route_web_socket("**/ws", refuse_saves)
    aid = create(page, server, FORM, STYLE, PROGRAM)
    form(page).fill("4")
    unqueued(page)
    mistype(page)
    expect(page.locator(STATUS)).to_have_text("Save failed: boom: No such luck")
    expect(page.locator(HELD)).to_contain_text(
        "An edit to this page is not saved. The page runs again once it is."
    )
    click(page, "Discard edit")
    expect(form(page)).to_have_value("4")
    unqueued(page)
    expect(page.locator(STATUS)).to_have_text("Saved r1")
    expect(page.locator(".markdown-stage button", has_text="Retry")).to_have_count(0)
    assert last_answer(server, aid) == {"qty": 4}
