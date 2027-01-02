"""The clips of a Markdown page on this device: stored, downloaded and played
in the page with or without a connection (#1312, part 2)."""

import hashlib
import json
import re
from contextlib import suppress
from pathlib import Path

import pytest
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import expect

from .test_artifact_assets import VIDEO, clip
from .test_artifact_autosave_browser import click, queued, tool, unqueued
from .test_artifact_bridge_browser import FORM, PROGRAM, STYLE, form
from .test_artifact_offline_open_browser import (
    ASKS,
    BACK,
    NO_STORE,
    QUEUED,
    ROW,
    STORE,
    Net,
    bare,
    elsewhere,
    fleet,
    home,
    last_answer,
    rows,
)
from .test_browser import (  # noqa: F401
    browser,
    close_session,
    linked,
    page,
    server,
    spawn,
    wait_for_device_copy,
)

pytestmark = [pytest.mark.browser, pytest.mark.slow]

MB = 1024 * 1024
LINE = ".markdown-media"
STATUS = ".markdown-stage .canvas-controls [role=status]"
ON_DEVICE = "Media on this device · "
DELETED = "Media deleted from this device"
CLIP_CSS = "video{display:block;width:160px;height:120px}"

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


def videos(*names: str) -> str:
    return "# Clips\n\n" + "\n\n".join(VIDEO.format(n) for n in names) + "\n"


def big(*names: str) -> dict[str, bytes]:
    """Clips of a megabyte each, all different."""
    return {name: clip(n, MB) for n, name in enumerate(names, 1)}


def media(pg, srv, clips: dict[str, bytes], md=None, css="", js="") -> str:
    """Publish a page with `clips` in its assets folder, one video each unless
    `md` says otherwise, and show it."""
    pg.goto(srv.url)
    pg.wait_for_selector("#a2[data-view=fleet]")
    spawn(pg)
    draft = json.loads(
        tool(pg, "create", 1, title="Report", format="markdown").split("mcp ok: ")[1]
    )
    for name, data in clips.items():
        (Path(draft["assets"]) / name).write_bytes(data)
    text = dict(md=videos(*clips) if md is None else md, css=css, js=js)
    for key, value in text.items():
        Path(draft["paths"][key]).write_text(value)
    tool(pg, "send", 2, id=draft["id"], revision=0)
    expect(pg.locator(STATUS)).to_contain_text("Saved r1", timeout=10_000)
    return draft["id"]


def frame(pg):
    return pg.frame_locator(".markdown-run iframe")


def video(pg, name: str):
    return frame(pg).locator(f'video[data-asset="{name}"]').first


# Play, wait for the picture to move, then seek.
PLAYS = """async v => {
  v.muted = true;
  await v.play();
  while (v.currentTime === 0 && !v.ended) await new Promise((r) => setTimeout(r, 20));
  v.pause();
  const seeked = new Promise((r) => v.addEventListener('seeked', r, { once: true }));
  v.currentTime = 0.5;
  await seeked;
  return v.src.slice(0, 5);
}"""


def plays(pg, name: str) -> None:
    element = video(pg, name)
    element.scroll_into_view_if_needed()
    expect(element).to_have_attribute("data-asset-state", "ready", timeout=10_000)
    assert element.evaluate(PLAYS) == "blob:"


def kept(pg) -> int:
    """The bytes of clips this device stores."""
    return pg.evaluate(
        "async () => (await (await %s).mdMediaAll()).reduce((n, r) => n + r.bytes, 0)"
        % STORE
    )


def requested(pg) -> list[str]:
    """The sent files asked for from here on."""
    out: list[str] = []
    pg.on("request", lambda r: "/files/" in r.url and out.append(r.url))
    return out


def test_clips_download_by_themselves_and_play(server, page):  # noqa: F811
    clips = big("a.mp4", "vídeo 1 #2 50%.mp4", "c.mp4")
    asked = requested(page)
    media(page, server, clips)
    line = page.locator(LINE)
    expect(line).to_contain_text(ON_DEVICE + "3.0 MB", timeout=10_000)
    expect(line).to_have_attribute("role", "status")
    for name in clips:
        plays(page, name)
    assert kept(page) == sum(map(len, clips.values()))
    # The viewer shows the same page from the same device: nothing comes again.
    page.locator(".acard .view").click()
    expect(page.locator("#viewer " + LINE)).to_contain_text(ON_DEVICE)
    plays(page, "a.mp4")
    assert len(asked) == 3
    assert not page.errors


def test_a_page_without_files_says_nothing_about_media(server, page):  # noqa: F811
    media(page, server, {}, md="# Report")
    expect(frame(page).locator("h1")).to_have_text("Report")
    expect(page.locator(LINE)).to_have_count(0)


def test_a_clip_plays_before_the_rest_arrive(server, page):  # noqa: F811
    held = []
    page.route(re.compile(r".*/files/.*/[bc]\.mp4"), lambda route: held.append(route))
    media(page, server, big("a.mp4", "b.mp4", "c.mp4"))
    expect(page.locator(LINE)).to_contain_text(
        "Media: 1 of 3 · 1.0 of 3.0 MB", timeout=10_000
    )
    plays(page, "a.mp4")
    expect(video(page, "b.mp4")).to_have_attribute("data-asset-state", "waiting")
    for route in held:
        route.continue_()
    plays(page, "b.mp4")


def test_a_damaged_clip_is_not_kept(server, page):  # noqa: F811
    damage = ["short"]

    def answer(route):
        response = route.fetch()
        body = response.body()
        if damage[0] == "short":
            body = body[:-1]
        elif damage[0] == "changed":
            body = body[:-1] + bytes([body[-1] ^ 1])
        route.fulfill(response=response, body=body)

    page.route("**/files/**", answer)
    media(page, server, big("a.mp4"))
    line = page.locator(LINE)
    for how in ("short", "changed"):
        damage[0] = how
        page.reload()
        expect(line).to_contain_text("goes on when the connection is back")
        assert kept(page) == 0
        expect(video(page, "a.mp4")).to_have_attribute("data-asset-state", "waiting")
    damage[0] = ""
    page.reload()
    expect(line).to_contain_text(ON_DEVICE + "1.0 MB", timeout=10_000)
    plays(page, "a.mp4")


def test_a_clip_that_stays_damaged_is_given_up(server, page):  # noqa: F811
    tries = []

    def answer(route):
        tries.append(route)
        response = route.fetch()
        body = response.body()
        route.fulfill(response=response, body=body[:-1] + bytes([body[-1] ^ 1]))

    def later(seconds: int) -> None:
        page.wait_for_timeout(300)  # the round ends and sets its timer
        page.clock.fast_forward(seconds * 1000)
        page.wait_for_timeout(700)

    page.route("**/files/**", answer)
    page.clock.install()
    media(page, server, big("a.mp4"))
    line = page.locator(LINE)
    expect(line).to_contain_text("goes on when the connection is back")
    later(16)
    assert len(tries) == 2
    later(16)  # the second wait is longer
    assert len(tries) == 2
    later(16)
    assert len(tries) == 3
    expect(line).to_contain_text("arrives damaged from the server")
    expect(video(page, "a.mp4")).to_have_attribute("data-asset-state", "missing")
    # Neither time nor the server being heard again asks for it.
    page.evaluate(
        "async () => (await import('/static/js/markdown-media.js')).resumeMedia(() => true)"
    )
    later(600)
    assert len(tries) == 3
    # Showing the page again does.
    page.locator(".acard .view").click()
    waits(page, lambda: len(tries) == 4)


def test_a_clip_that_cannot_be_decoded_is_named(server, page):  # noqa: F811
    clips = {"bad.mp4": bytes(1000), "good.mp4": clip(1)}
    md = FORM + "\n\n" + videos(*clips)
    aid = media(page, server, clips, md=md, css=STYLE, js=PROGRAM)
    expect(page.locator(LINE)).to_contain_text(
        "bad.mp4 cannot be played on this device", timeout=10_000
    )
    plays(page, "good.mp4")
    form(page).fill("7")
    expect(frame(page).locator("output")).to_have_text("7")
    expect(page.locator(STATUS)).to_have_text("Saved r1")
    assert last_answer(server, aid) == {"qty": 7}


def test_only_clips_near_the_screen_are_loaded(server, page):  # noqa: F811
    clips = {f"c{n:02}.mp4": clip(n) for n in range(60)}
    media(page, server, clips, css=CLIP_CSS)
    expect(page.locator(LINE)).to_contain_text(ON_DEVICE, timeout=30_000)
    plays(page, "c00.mp4")
    loaded = frame(page).locator("video[src]")
    assert 0 < loaded.count() < 15
    frame(page).locator("body").evaluate("b => scrollTo(0, b.scrollHeight)")
    plays(page, "c59.mp4")


def test_an_element_added_by_the_script_gets_its_clip(server, page):  # noqa: F811
    js = """document.querySelector("button").onclick = () => {
      const v = document.createElement("video");
      v.dataset.asset = "b.mp4";
      document.body.append(v);
    };"""
    md = videos("a.mp4") + "\n<button>Add</button>\n"
    media(page, server, {"a.mp4": clip(1), "b.mp4": clip(2)}, md=md, js=js)
    expect(page.locator(LINE)).to_contain_text(ON_DEVICE, timeout=10_000)
    frame(page).get_by_role("button", name="Add").click()
    plays(page, "b.mp4")


def test_the_frame_still_has_no_network(server, page):  # noqa: F811
    asked = requested(page)
    media(page, server, {"a.mp4": clip(1)})
    plays(page, "a.mp4")
    (url,) = asked
    assert page.evaluate("async u => (await fetch(u)).status", url) == 200
    got = (
        frame(page)
        .locator("body")
        .evaluate(
            """async (body, url) => {
          const tried = (tag) => new Promise((resolve) => {
            const el = document.createElement(tag);
            el.onerror = () => resolve('blocked');
            el.onload = el.onloadeddata = () => resolve('loaded');
            el.src = url;
            body.append(el);
          });
          const fetched = await fetch(url).then(() => 'loaded', () => 'blocked');
          return [fetched, await tried('img'), await tried('video')];
        }""",
            url,
        )
    )
    assert got == ["blocked", "blocked", "blocked"]
    policy = (
        frame(page)
        .locator('meta[http-equiv="Content-Security-Policy"]')
        .get_attribute("content")
    )
    assert re.fullmatch(
        r"default-src 'none'; script-src 'nonce-[-\w]+'; style-src 'unsafe-inline'; "
        r"img-src data: blob:; media-src blob:; base-uri 'none'",
        policy,
    )


def test_a_clip_plays_full_screen(server, page):  # noqa: F811
    held = []
    page.route(re.compile(r".*/files/.*/b\.mp4"), lambda route: held.append(route))
    js = """document.querySelector("button").onclick = async () => {
      const v = document.querySelector("video");
      await v.requestFullscreen();
      document.body.dataset.full = document.fullscreenElement === v ? "yes" : "no";
    };"""
    md = "<button>Full</button>\n\n" + videos("a.mp4", "b.mp4")
    media(page, server, big("a.mp4", "b.mp4"), md=md, js=js, css=CLIP_CSS)
    line = page.locator(LINE)
    expect(video(page, "a.mp4")).to_have_attribute(
        "data-asset-state", "ready", timeout=10_000
    )
    frame(page).get_by_role("button", name="Full").click()
    body = frame(page).locator("body")
    expect(body).to_have_attribute("data-full", "yes")
    assert video(page, "a.mp4").evaluate(PLAYS) == "blob:"
    # The media line is redrawn under a clip that is full screen.
    for route in held:
        route.continue_()
    expect(line).to_contain_text(ON_DEVICE, timeout=10_000)
    got = body.evaluate(
        """async () => {
      const still = document.fullscreenElement?.dataset.asset;
      await document.exitFullscreen();
      return { still, left: document.fullscreenElement === null, origin: self.origin };
    }"""
    )
    assert got == {"still": "a.mp4", "left": True, "origin": "null"}
    iframe = page.locator(".markdown-run iframe")
    expect(iframe).to_have_attribute("sandbox", "allow-scripts")
    expect(iframe).to_have_attribute("allow", "fullscreen")


def test_deleted_clips_wait_for_the_person_to_ask(server, page):  # noqa: F811
    media(page, server, big("a.mp4"))
    line = page.locator(LINE)
    plays(page, "a.mp4")
    line.get_by_role("button", name="Delete from this device").click()
    gone = "Media deleted from this device · 1.0 MB to download"
    expect(line).to_contain_text(gone)
    assert kept(page) == 0
    asked = requested(page)
    page.reload()
    expect(line).to_contain_text(gone)
    expect(video(page, "a.mp4")).to_have_attribute("data-asset-state", "waiting")
    assert not asked
    line.get_by_role("button", name="Download again").click()
    plays(page, "a.mp4")
    expect(line).to_contain_text(ON_DEVICE + "1.0 MB")
    assert len(asked) == 1


def test_a_device_that_cannot_store_plays_while_connected(server, browser):  # noqa: F811
    context = browser.new_context()
    context.add_init_script(NO_STORE)
    pg = context.new_page()
    media(pg, server, big("a.mp4"))
    expect(pg.locator(LINE)).to_contain_text(
        "This device cannot keep the media. It plays while you are connected.",
        timeout=10_000,
    )
    plays(pg, "a.mp4")
    context.close()


def test_a_clip_the_server_no_longer_has_is_said(server, page):  # noqa: F811
    page.route("**/files/**", lambda route: route.fulfill(status=404, body="gone"))
    media(page, server, big("a.mp4"))
    line = page.locator(LINE)
    expect(line).to_contain_text(
        "The server no longer has this page's media. Ask the agent to publish it again."
    )
    expect(line.get_by_role("button")).to_have_count(0)
    expect(video(page, "a.mp4")).to_have_attribute("data-asset-state", "missing")


def test_a_linked_servers_clips_come_through_it(linked, browser):  # noqa: F811
    context = browser.new_context()
    pg = context.new_page()
    media(pg, linked.beta, {"a b.mp4": clip(1)})
    lid = pg.url.split("#s=")[1]
    pg.goto(linked.alpha.url)
    asked = requested(pg)
    pg.click(f"#tablist .tab[data-id='beta/{lid}']")
    expect(pg.locator(LINE)).to_contain_text(ON_DEVICE, timeout=15_000)
    plays(pg, "a b.mp4")
    origin = linked.alpha.url.split("?")[0].split("#")[0].rstrip("/")
    assert asked and all(u.startswith(origin + "/via/beta/files/") for u in asked)
    context.close()


def names(urls: list[str]) -> list[str]:
    return sorted(url.rsplit("/", 1)[1] for url in urls)


def waits(pg, condition, timeout=10) -> None:
    """Let Playwright run, and its route handlers, until `condition()`."""
    for _ in range(timeout * 20):
        if condition():
            return
        pg.wait_for_timeout(50)
    raise AssertionError("never true")


def test_clips_play_offline_after_the_app_was_closed(server, browser):  # noqa: F811
    context = browser.new_context()
    pg = context.new_page()
    clips = big("a.mp4", "b.mp4")
    md = FORM + "\n\n" + videos(*clips)
    aid = media(pg, server, clips, md=md, css=STYLE + CLIP_CSS, js=PROGRAM)
    expect(pg.locator(LINE)).to_contain_text(ON_DEVICE, timeout=10_000)
    wait_for_device_copy(pg)
    pg.wait_for_timeout(2500)  # the transcript's save
    url = pg.url
    pg.close()
    server.stop()
    tab = context.new_page()
    tab.goto(url)
    for name in clips:
        plays(tab, name)
    expect(tab.locator(LINE)).to_contain_text(ON_DEVICE + "2.0 MB")
    form(tab).fill("7")
    queued(tab, '"qty":7')
    server.start()
    expect(tab.locator(STATUS)).to_have_text("Saved r1", timeout=15_000)
    unqueued(tab)
    assert last_answer(server, aid) == {"qty": 7}
    context.close()


def test_a_cut_download_goes_on_with_what_is_missing(server, browser):  # noqa: F811
    context = browser.new_context()
    net = Net(context)
    held = []
    later = re.compile(r".*/files/.*/[cde]\.mp4")
    context.route(later, lambda route: held.append(route))
    pg = context.new_page()
    clips = big(*(f"{c}.mp4" for c in "abcde"))
    media(pg, server, clips, css=CLIP_CSS)
    line = pg.locator(LINE)
    expect(line).to_contain_text("Media: 2 of 5 · 2.0 of 5.0 MB", timeout=10_000)
    waits(pg, lambda: len(held) == 3)
    context.set_offline(True)
    net.cut()
    for route in held:
        route.abort("internetdisconnected")
    context.unroute(later)
    expect(line).to_contain_text(
        "Media: 2 of 5 · 2.0 of 5.0 MB · goes on when the connection is back"
    )
    plays(pg, "a.mp4")
    plays(pg, "b.mp4")
    pg.evaluate("location.hash = '#fleet'")
    pg.wait_for_selector("#a2[data-view=fleet]")
    asked = requested(pg)
    context.set_offline(False)
    net.restore()
    waits(pg, lambda: kept(pg) == sum(map(len, clips.values())), timeout=30)
    assert names(asked) == ["c.mp4", "d.mp4", "e.mp4"]
    context.close()


def test_a_download_that_stalls_is_tried_again(server, page):  # noqa: F811
    tries = []

    def answer(route):
        tries.append(route)
        if len(tries) > 1:
            route.continue_()

    page.route(re.compile(r".*/files/.*/b\.mp4"), answer)
    media(page, server, big("a.mp4", "b.mp4", "c.mp4"), css=CLIP_CSS)
    line = page.locator(LINE)
    expect(line).to_contain_text("Media: 2 of 3", timeout=10_000)
    plays(page, "a.mp4")
    plays(page, "c.mp4")
    # 30 s without a byte, then the next round 15 s later.
    expect(line).to_contain_text(ON_DEVICE, timeout=60_000)
    assert len(tries) == 2


class HeldReply:
    """Hold every reply to `op` until release(), on a socket that works."""

    def __init__(self, pg, op):
        self.op = op
        self.sockets = 0
        self.held = []
        pg.route_web_socket("**/ws", self.route)

    def route(self, ws):
        self.sockets += 1
        upstream = ws.connect_to_server()
        calls = set()

        def request(raw):
            m = json.loads(raw)
            if m.get("op") == self.op:
                calls.add(m["id"])
            upstream.send(raw)

        def reply(raw):
            m = json.loads(raw)
            if m.get("t") == "reply" and m.get("id") in calls:
                self.held.append((ws, raw))
            else:
                ws.send(raw)

        ws.on_message(request)
        upstream.on_message(reply)

    def release(self):
        ws, raw = self.held[-1]
        ws.send(raw)


@pytest.mark.parametrize("moving", [True, False])
def test_a_slow_answer_keeps_the_socket_while_clips_arrive(server, page, moving):  # noqa: F811
    wire = HeldReply(page, "markdown.state")
    md = FORM + "\n\n" + videos("a.mp4")
    media(page, server, big("a.mp4"), md=md, css=STYLE + CLIP_CSS, js=PROGRAM)
    line = page.locator(LINE)
    expect(line).to_contain_text(ON_DEVICE, timeout=10_000)
    if moving:
        # Again, over a link that takes 20 s to bring the megabyte.
        line.get_by_role("button", name="Delete from this device").click()
        cdp = page.context.new_cdp_session(page)
        cdp.send("Network.enable")
        slow = dict(downloadThroughput=50 * 1024, uploadThroughput=50 * 1024)
        cdp.send(
            "Network.emulateNetworkConditions",
            dict(offline=False, latency=0) | slow,
        )
        line.get_by_role("button", name="Download again").click()
        expect(line).to_contain_text("Media: 0 of 1")
    form(page).fill("7")
    page.wait_for_timeout(12_500)  # the stall timer is 10 s and a little
    if moving:
        assert wire.sockets == 1
        expect(line).to_contain_text("Media: 0 of 1")
        wire.release()
        expect(page.locator(STATUS)).to_have_text("Saved r1")
    else:
        assert wire.sockets == 2


@pytest.mark.parametrize("closes", [False, True])
def test_two_tabs_download_once(server, browser, closes):  # noqa: F811
    context = browser.new_context()
    held = []
    context.route("**/files/**", lambda route: held.append(route))
    first = context.new_page()
    media(first, server, big("a.mp4", "b.mp4"), css=CLIP_CSS)
    waits(first, lambda: len(held) == 2)
    second = context.new_page()
    second.goto(first.url)
    expect(second.locator(LINE)).to_contain_text("Media: 0 of 2", timeout=10_000)
    second.wait_for_timeout(1000)
    assert len(held) == 2  # the second tab waits its turn
    if closes:
        first.close()
        waits(second, lambda: len(held) == 4)
    for route in held[2 if closes else 0 :]:
        route.continue_()
    for tab in [second] if closes else [first, second]:
        plays(tab, "a.mp4")
        plays(tab, "b.mp4")
    assert len(held) == (4 if closes else 2)
    context.close()


def test_the_first_stored_clip_asks_to_keep_the_storage(server, browser):  # noqa: F811
    # Without a worker, which asks too once it holds the client.
    context = browser.new_context(service_workers="block")
    context.add_init_script(
        "navigator.storage.persist = () => {"
        " window.persists = (window.persists || 0) + 1; return Promise.resolve(true); };"
    )
    pg = context.new_page()
    media(pg, server, big("a.mp4", "b.mp4", "c.mp4"))
    expect(pg.locator(LINE)).to_contain_text(ON_DEVICE, timeout=10_000)
    assert pg.evaluate("window.persists") == 1
    context.close()


def test_a_new_version_downloads_only_what_changed(server, page):  # noqa: F811
    aid = media(page, server, {"a.mp4": clip(1), "b.mp4": clip(2)}, css=CLIP_CSS)
    expect(page.locator(LINE)).to_contain_text(ON_DEVICE, timeout=10_000)
    asked = requested(page)
    source = next(server.root.rglob("artifact.md"))
    (source.parent / "assets" / "c.mp4").write_bytes(clip(3))
    source.write_text(videos("b.mp4", "c.mp4"))
    tool(page, "update", 3, id=aid, revision=1)
    expect(page.locator(STATUS)).to_have_text("Saved r2", timeout=10_000)
    plays(page, "c.mp4")
    plays(page, "b.mp4")
    assert names(asked) == ["c.mp4"]
    stored = page.evaluate(
        """async () => {
          const s = await %s;
          const [row] = await s.mdMediaAll();
          return (await s.mdClipsFor(row.key, row.id)).map((c) => c.sha256).sort();
        }"""
        % STORE
    )
    assert stored == sorted(hashlib.sha256(clip(n)).hexdigest() for n in (2, 3))


class Deaf:
    """A socket that can stop bringing anything from the server, so its tab
    goes on showing the version it has."""

    def __init__(self, pg):
        self.deaf = False
        pg.route_web_socket("**/ws", self.route)

    def route(self, ws):
        upstream = ws.connect_to_server()
        upstream.on_message(lambda raw: self.deaf or ws.send(raw))


class Gate:
    """Hold the requests for sent files until open()."""

    def __init__(self, context):
        self.held, self.names, self.shut = [], [], True
        context.route("**/files/**", self.route)

    def route(self, route):
        self.names.append(route.request.url.rsplit("/", 1)[1])
        self.held.append(route) if self.shut else route.continue_()

    def open(self):
        self.shut = False
        for route in self.held:
            with suppress(PlaywrightError):  # its tab gave the request up
                route.continue_()


def republish(pg, srv, aid, md, clips: dict[str, bytes], turn=3) -> None:
    """The agent publishes r2 of the page: `clips` added to its folder, `md`
    its text."""
    source = next(srv.root.rglob("artifact.md"))
    for name, data in clips.items():
        (source.parent / "assets" / name).write_bytes(data)
    source.write_text(md)
    tool(pg, "update", turn, id=aid, revision=1)


def stored(pg) -> list[str]:
    """The fingerprints of the clips this device stores."""
    return pg.evaluate(
        """async () => {
          const s = await %s;
          const rows = await s.mdMediaAll();
          const clips = await Promise.all(rows.map((r) => s.mdClipsFor(r.key, r.id)));
          return clips.flat().map((c) => c.sha256).sort();
        }"""
        % STORE
    )


def shas(*data: bytes) -> list[str]:
    return sorted(hashlib.sha256(d).hexdigest() for d in data)


def test_a_clip_a_newer_version_dropped_does_not_hold_the_download(server, browser):  # noqa: F811
    """One tab downloads r1 and holds the page's download; another opens r2,
    which no longer names one of its clips."""
    context = browser.new_context()
    gate = Gate(context)
    first = context.new_page()
    wire = Deaf(first)
    aid = media(first, server, {"a.mp4": clip(1), "b.mp4": clip(2)}, css=CLIP_CSS)
    waits(first, lambda: len(gate.held) == 2)
    wire.deaf = True  # it never hears of r2
    second = context.new_page()
    second.goto(first.url)
    expect(second.locator(LINE)).to_contain_text("Media: 0 of 2", timeout=10_000)
    republish(second, server, aid, videos("a.mp4", "c.mp4"), {"c.mp4": clip(3)})
    expect(second.locator(STATUS)).to_contain_text("Saved r2", timeout=10_000)
    gate.open()
    expect(second.locator(LINE)).to_contain_text(ON_DEVICE, timeout=15_000)
    assert stored(second) == shas(clip(1), clip(3))
    first.wait_for_timeout(1500)
    assert gate.names.count("b.mp4") == 1
    context.close()


def test_a_clip_whose_page_was_forgotten_is_fetched_once(server, browser):  # noqa: F811
    context = browser.new_context()
    gate = Gate(context)
    pg = context.new_page()
    media(pg, server, {"a.mp4": clip(1)}, css=CLIP_CSS)
    waits(pg, lambda: len(gate.held) == 1)
    # Another tab takes the page's row away while its clip is on the way.
    pg.evaluate(
        """async () => {
          const s = await %s;
          const [row] = await s.mdMediaAll();
          await s.mdMediaDrop(row.key, row.id, null);
        }"""
        % STORE
    )
    gate.open()
    pg.wait_for_timeout(2000)
    assert gate.names == ["a.mp4"]
    assert stored(pg) == []
    context.close()


def quota(pg, srv, size: int) -> None:
    """Give the server's origin `size` bytes. Chromium reads it only if it is
    set before the origin first uses its storage."""
    origin = srv.url.split("?")[0].split("#")[0].rstrip("/")
    pg.context.new_cdp_session(pg).send(
        "Storage.overrideQuotaForOrigin", {"origin": origin, "quotaSize": size}
    )


# Bytes the store cannot compress.
NOISE = """
  const noise = (size) => {
    const out = new Uint8Array(size);
    for (let i = 0; i < size; i += 65536) crypto.getRandomValues(out.subarray(i, i + 65536));
    return out;
  };
"""

# Two pages with 20 MB of clips each, the page `old` used longest ago, and a
# queued answer of a third page. The clips are a megabyte each: Chromium counts
# a larger blob against the quota late.
FILLED = """
  const shas = [...Array(20).keys()].map((n) => 'x' + n);
  for (const id of ['old', 'new']) {
    await s.mdMediaOpen('k', id, { title: id, want: shas });
    for (const sha256 of shas) await put(sha256, 1048576, id);
    await new Promise((resolve) => setTimeout(resolve, 5));
  }
  await s.mdPagePut('k', 'old', { md: 'x' });
  await s.mdQueuePut({ qid: 'q0', key: 'k', id: 'z', title: 'T', draft: { pending: [1] }, why: '' });
  const answers = noise(30 * 1048576);
  const left = async () => ({
    old: (await clips('old')).length, new: (await clips('new')).length,
    why: Object.fromEntries((await s.mdMediaAll()).map((r) => [r.id, r.why])),
    page: !!(await s.mdPageGet('k', 'old')),
    queue: (await s.mdQueueAll()).map((r) => r.qid),
  });
"""


@pytest.mark.parametrize("kind", ["queue", "state"])
def test_clips_give_way_to_an_answer(server, page, kind):  # noqa: F811
    quota(page, server, 64 * MB)
    home(page, server)
    write = {
        "queue": "s.mdQueuePut({ qid: 'q1', key: 'k', id: 'z', draft: { pending: [answers] }, why: '' })",
        "state": "s.pageStatePut('k', 'z', { answers })",
    }[kind]
    got = store(
        page,
        NOISE
        + FILLED
        + """
      await %s;
      const out = await left();
      out.states = (await s.pageStateAll()).length;
      return out;
    """
        % write,
    )
    # Only as many clips as it took, of the page used longest ago first.
    assert got == {
        "old": 0,
        "new": 20,
        "why": {"old": "space", "new": ""},
        "page": True,
        "queue": ["q0", "q1"] if kind == "queue" else ["q0"],
        "states": 0 if kind == "queue" else 1,
    }


def test_a_write_that_had_to_wait_does_not_undo_a_later_one(server, page):  # noqa: F811
    quota(page, server, 64 * MB)
    home(page, server)
    got = store(
        page,
        NOISE
        + FILLED
        + """
      const first = s.mdQueuePut({ qid: 'q1', key: 'k', id: 'z', draft: { pending: [answers] }, why: '' });
      const dropped = s.mdQueueDrop('q1');
      return { first: await first, dropped: (await dropped, true), queue: (await left()).queue };
    """,
    )
    assert got == {"first": True, "dropped": True, "queue": ["q0"]}


def test_a_clip_leaves_room_free_for_answers(server, page):  # noqa: F811
    home(page, server)
    got = store(
        page,
        """
      await s.mdMediaOpen('k', 'a', { title: 'T', want: ['x', 'y'] });
      const free = (bytes) => (navigator.storage.estimate =
        async () => ({ quota: 100 * 1048576, usage: 100 * 1048576 - bytes }));
      free(10 * 1048576);
      const out = { low: await put('x', 1048576) };
      free(50 * 1048576);
      out.high = await put('y', 1048576);
      navigator.storage.estimate = () => Promise.reject(new Error('no estimate'));
      out.unknown = await put('x', 1048576);
      return out;
    """,
    )
    assert got == {"low": "refused", "high": "kept", "unknown": "kept"}


# What Chromium does on a device over its quota: a transaction that writes
# anything is aborted, its deletions with it, until one that only deletes clips
# has committed.
FULL_DEVICE = """
  const { put: write, delete: drop } = IDBObjectStore.prototype;
  let full = true;
  IDBObjectStore.prototype.delete = function (k) {
    if (this.name === 'mdclips')
      this.transaction.addEventListener('complete', () => (full = false));
    return drop.call(this, k);
  };
  IDBObjectStore.prototype.put = function (...args) {
    const req = write.apply(this, args);
    if (full) this.transaction.abort();
    return req;
  };
"""


def test_a_full_device_still_lets_clips_go(server, page):  # noqa: F811
    home(page, server)
    got = store(
        page,
        """
      await s.mdMediaOpen('k', 'a', { title: 'T', want: ['x'] });
      await put('x');
      %s
      const out = { stored: await s.mdQueuePut(%s), clips: await clips() };
      out.why = (await s.mdMediaAll())[0].why;
      return out;
    """
        % (FULL_DEVICE, ROW),
    )
    assert got == {"stored": True, "clips": [], "why": "space"}


def test_a_page_says_its_clips_made_room(server, page):  # noqa: F811
    media(page, server, {"a.mp4": clip(1)}, css=CLIP_CSS)
    line = page.locator(LINE)
    expect(line).to_contain_text(ON_DEVICE, timeout=10_000)
    assert store(page, FULL_DEVICE + "return s.mdQueuePut(%s);" % ROW)
    expect(line).to_contain_text("Media deleted from this device to make room")


def switch(*names: str) -> str:
    """A script whose button moves the first video to the next of `names`."""
    return """const names = %s;
    document.querySelector("button").onclick = () => {
      document.querySelector("video").dataset.asset = names.shift();
    };""" % json.dumps(names)


def first_video(pg):
    return frame(pg).locator("video").first


def test_a_script_moving_an_element_to_another_file_gets_it(server, page):  # noqa: F811
    held = []
    page.route(re.compile(r".*/files/.*/c\.mp4"), lambda route: held.append(route))
    md = "<button>Next</button>\n\n" + videos("a.mp4") + VIDEO.format("b.mp4")
    clips = {f"{c}.mp4": clip(n) for n, c in enumerate("abc", 1)}
    js = switch("b.mp4", "a.mp4", "c.mp4")
    media(page, server, clips, md=md, js=js, css=CLIP_CSS)
    element = first_video(page)
    press = frame(page).get_by_role("button", name="Next").click
    expect(element).to_have_attribute("data-asset-state", "ready", timeout=10_000)
    first = element.get_attribute("src")
    plays(page, "b.mp4")  # the second element, which shows b's address
    second = video(page, "b.mp4").get_attribute("src")
    press()
    expect(element).to_have_attribute("src", second)
    expect(element).to_have_attribute("data-asset-state", "ready")
    press()
    expect(element).to_have_attribute("src", first)
    # Nothing of the old file is left while the new one is on its way.
    press()
    expect(element).to_have_attribute("data-asset-state", "waiting")
    expect(element).not_to_have_attribute("src", re.compile("."))
    assert element.evaluate("v => v.readyState") == 0
    waits(page, lambda: len(held) == 1)
    held[0].continue_()
    plays(page, "c.mp4")
    assert element.get_attribute("src") not in (first, second)


def test_a_file_that_arrives_for_an_old_name_is_ignored(server, page):  # noqa: F811
    held = []
    page.route(re.compile(r".*/files/.*/a\.mp4"), lambda route: held.append(route))
    md = "<button>Next</button>\n\n" + videos("a.mp4")
    clips = {"a.mp4": clip(1), "b.mp4": clip(2)}
    # b is on the page only once the button names it.
    media(page, server, clips, md=md, js=switch("b.mp4"), css=CLIP_CSS)
    element = first_video(page)
    expect(element).to_have_attribute("data-asset-state", "waiting")
    waits(page, lambda: len(held) == 1)
    frame(page).get_by_role("button", name="Next").click()
    expect(element).to_have_attribute("data-asset-state", "ready", timeout=10_000)
    src = element.get_attribute("src")
    held[0].continue_()
    expect(page.locator(LINE)).to_contain_text(ON_DEVICE, timeout=10_000)
    page.wait_for_timeout(500)
    assert element.get_attribute("src") == src
    expect(element).to_have_attribute("data-asset", "b.mp4")


# A page's list as the store takes it: one clip, named, on a revision.
LISTS = """
  const open = (revision, name, sha256, more = {}) => s.mdMediaOpen('k', 'a', {
    title: 'r' + revision, revision, assets: name ? [{ name, sha256 }] : [], ...more });
  const answer = (revision) => s.mdQueuePut({ qid: 'q', key: 'k', id: 'a', title: 'T',
    draft: { revision, pending: [1] }, why: '' });
"""


def test_an_older_version_s_list_is_ignored(server, page):  # noqa: F811
    home(page, server)
    got = store(
        page,
        LISTS
        + """
      await open(2, 'b', 'y');
      await put('y');
      const row = await open(1, 'a', 'x');
      const out = { want: row.want, title: row.title, clips: await clips(), old: await put('x') };
      out.none = (await open(1, null)).want;
      return out;
    """,
    )
    assert got == {
        "want": ["y"],
        "title": "r2",
        "clips": ["y"],
        "old": "unwanted",
        "none": ["y"],
    }


def test_answers_on_an_older_version_keep_its_clips(server, page):  # noqa: F811
    home(page, server)
    got = store(
        page,
        LISTS
        + """
      await open(1, 'a', 'x');
      await put('x');
      await answer(1);
      const row = await open(2, 'b', 'y');
      await put('y');
      const out = { both: [row.want.sort(), row.assets.map((a) => a.name).sort()] };
      // A version with no files at all.
      out.empty = (await open(3, null)).want.sort();
      out.clips = await clips();
      // Sent or given up: the list is the page's own again.
      await s.mdQueueDrop('q');
      out.after = (await open(3, null)).want;
      out.left = await clips();
      out.stale = (await open(2, 'b', 'y')).want;
      return out;
    """,
    )
    assert got == {
        "both": [["x", "y"], ["a", "b"]],
        "empty": ["x", "y"],
        "clips": ["x", "y"],
        "after": [],
        "left": [],
        "stale": [],
    }


def test_a_tab_still_showing_an_older_version_keeps_its_clips(server, page):  # noqa: F811
    home(page, server)
    got = store(
        page,
        LISTS
        + """
      await open(2, 'b', 'y');
      await put('y');
      // Its answers are not in the store yet, or it could not store them.
      const row = await open(1, 'a', 'x', { held: true });
      const out = { want: row.want.sort(), title: row.title, put: await put('x') };
      out.clips = await clips();
      // Answers on the newest version ask for nothing older.
      await answer(2);
      await open(2, 'b', 'y');
      out.pruned = await clips();
      return out;
    """,
    )
    assert got == {
        "want": ["x", "y"],
        "title": "r2",
        "put": "kept",
        "clips": ["x", "y"],
        "pruned": ["y"],
    }


class HeldCall:
    """Hold what the page sends for `op` until release(): the server takes it
    after whatever happened meanwhile."""

    def __init__(self, pg, op):
        self.op, self.held, self.shut = op, [], True
        pg.route_web_socket("**/ws", self.route)

    def route(self, ws):
        upstream = ws.connect_to_server()

        def request(raw):
            if self.shut and json.loads(raw).get("op") == self.op:
                self.held.append((upstream, raw))
            else:
                upstream.send(raw)

        ws.on_message(request)

    def release(self):
        self.shut = False
        for upstream, raw in self.held:
            upstream.send(raw)


@pytest.mark.parametrize("later", [["b.mp4"], []], ids=["renamed", "removed"])
def test_unsent_answers_keep_the_clips_of_their_version(server, page, later):  # noqa: F811
    wire = HeldCall(page, "markdown.state")
    md = FORM + "\n\n" + videos("a.mp4")
    aid = media(page, server, {"a.mp4": clip(1)}, md=md, css=STYLE, js=PROGRAM)
    line = page.locator(LINE)
    expect(line).to_contain_text(ON_DEVICE, timeout=10_000)
    form(page).fill("7")
    waits(page, lambda: wire.held)
    newer = {name: clip(2) for name in later}
    republish(page, server, aid, FORM + "\n\n" + videos(*later), newer)
    wire.release()
    keep = page.get_by_role("button", name="Keep mine")
    expect(keep).to_be_visible(timeout=10_000)
    waits(page, lambda: stored(page) == shas(clip(1), *newer.values()))
    expect(line).to_contain_text(ON_DEVICE, timeout=10_000)
    plays(page, "a.mp4")
    # A fresh tab only reads the newer list, and still shows the older page.
    page.reload()
    expect(keep).to_be_visible(timeout=10_000)
    plays(page, "a.mp4")
    assert stored(page) == shas(clip(1), *newer.values())
    with page.expect_navigation():
        page.get_by_role("button", name="Use published").click()
    waits(page, lambda: stored(page) == shas(*newer.values()))


def test_a_tab_left_behind_does_not_delete_the_new_clips(server, browser):  # noqa: F811
    context = browser.new_context()
    first = context.new_page()
    wire = Deaf(first)
    aid = media(first, server, {"a.mp4": clip(1)}, css=CLIP_CSS)
    expect(first.locator(LINE)).to_contain_text(ON_DEVICE, timeout=10_000)
    second = context.new_page()
    second.goto(first.url)
    line = second.locator(LINE)
    expect(line).to_contain_text(ON_DEVICE, timeout=10_000)
    wire.deaf = True
    republish(second, server, aid, videos("c.mp4"), {"c.mp4": clip(3)})
    expect(second.locator(STATUS)).to_contain_text("Saved r2", timeout=10_000)
    plays(second, "c.mp4")
    assert stored(second) == shas(clip(3))
    # Each press has the other tab read the row again, with its own older list.
    line.get_by_role("button", name="Delete from this device").click()
    expect(line).to_contain_text("Media deleted from this device")
    second.wait_for_timeout(500)
    line.get_by_role("button", name="Download again").click()
    expect(line).to_contain_text(ON_DEVICE, timeout=10_000)
    second.wait_for_timeout(1000)
    assert stored(second) == shas(clip(3))
    context.close()


def test_a_device_with_room_again_stores_the_clips(server, browser):  # noqa: F811
    context = browser.new_context()
    context.add_init_script(
        "const real = navigator.storage.estimate.bind(navigator.storage);"
        "window.full = true;"
        "navigator.storage.estimate = () =>"
        " window.full ? Promise.resolve({ quota: 1, usage: 1 }) : real();"
    )
    pg = context.new_page()
    media(pg, server, {"a.mp4": clip(1)}, css=CLIP_CSS)
    expect(pg.locator(LINE)).to_contain_text(
        "This device cannot keep the media.", timeout=10_000
    )
    plays(pg, "a.mp4")
    assert stored(pg) == []
    pg.evaluate("window.full = false")
    # Showing the page again tries the device again.
    pg.locator(".acard .view").click()
    expect(pg.locator("#viewer " + LINE)).to_contain_text(
        ON_DEVICE + "0.0 MB", timeout=10_000
    )
    assert stored(pg) == shas(clip(1))
    context.close()


def test_a_page_without_files_gets_no_media_line_from_a_conflict(server, page):  # noqa: F811
    wire = HeldCall(page, "markdown.state")
    aid = media(page, server, {}, md=FORM, css=STYLE, js=PROGRAM)
    form(page).fill("7")
    waits(page, lambda: wire.held)
    republish(page, server, aid, FORM + "\n\nMore.", {})
    wire.release()
    # The screen shows r1 and the list is r2's.
    expect(page.get_by_role("button", name="Keep mine")).to_be_visible(timeout=10_000)
    page.wait_for_timeout(500)
    expect(page.locator(LINE)).to_have_count(0)


# -- The device cleans up by itself ------------------------------------------


def answering(pg, srv, clips: dict[str, bytes]) -> str:
    """A page with a form to answer and send, above its clips."""
    md = FORM + "\n\n" + videos(*clips)
    return media(pg, srv, clips, md=md, css=STYLE + CLIP_CSS, js=PROGRAM)


def pages(pg) -> dict:
    """What the device holds of each page's clips: id -> [why, bytes]."""
    got = pg.evaluate("async () => (await %s).mdMediaAll()" % STORE)
    return {row["id"]: [row["why"], row["bytes"]] for row in got}


# Set `field` of the row of page `id` in `name` to that many days ago.
AGE = """([name, field, id, days]) => new Promise((resolve, reject) => {
  const req = indexedDB.open('aegis');
  req.onsuccess = () => {
    const db = req.result;
    const tx = db.transaction(name, 'readwrite');
    tx.objectStore(name).openCursor().onsuccess = (ev) => {
      const cursor = ev.target.result;
      if (!cursor) return;
      if (cursor.value.id === id)
        cursor.update({ ...cursor.value, [field]: Date.now() - days * 86400000 });
      cursor.continue();
    };
    tx.oncomplete = () => { db.close(); resolve(true); };
    tx.onerror = () => reject(tx.error);
  };
})"""


def age(pg, aid, days, store="mdmedia", field="used_at") -> None:
    pg.evaluate(AGE, [store, field, aid, days])


def fake(pg, aid: str, size: int, days: float) -> None:
    """A page the device holds `size` bytes of, last used `days` ago: the rules
    read the size written beside a clip, not its blob. It is of a server this
    client does not link, so no snapshot says its session is gone."""
    store(
        pg,
        """
      await s.mdMediaOpen('away/k', arg.id, { title: arg.id, want: ['f'] });
      await s.mdClipPut('away/k', arg.id,
        { sha256: 'f', name: 'f.mp4', size: arg.size, blob: new Blob(['x']) });
    """,
        {"id": aid, "size": size},
    )
    age(pg, aid, days)


def test_an_accepted_send_deletes_the_clips(server, page):  # noqa: F811
    answering(page, server, big("a.mp4"))
    line = page.locator(LINE)
    plays(page, "a.mp4")
    form(page).fill("7")
    click(page, "Send to Agent")
    expect(page.locator(STATUS)).to_have_text("Accepted")
    expect(line).to_contain_text(DELETED + " after your Send")
    assert kept(page) == 0
    plays(page, "a.mp4")  # the page on screen keeps what it holds
    asked = requested(page)
    page.reload()
    expect(line).to_contain_text(DELETED + " after your Send")
    expect(video(page, "a.mp4")).to_have_attribute("data-asset-state", "waiting")
    assert not asked
    line.get_by_role("button", name="Download again").click()
    plays(page, "a.mp4")
    expect(line).to_contain_text(ON_DEVICE + "1.0 MB")
    assert len(asked) == 1


def test_a_send_takes_nothing_from_a_device_that_stores_nothing(server, browser):  # noqa: F811
    context = browser.new_context()
    context.add_init_script(NO_STORE)
    pg = context.new_page()
    # b is on the page only once the button adds it, after the Send.
    later = """
    document.querySelector("#add").onclick = () => {
      const v = document.createElement("video");
      v.dataset.asset = "b.mp4";
      document.body.append(v);
    };"""
    md = FORM + '\n\n<button id="add">Add</button>\n\n' + videos("a.mp4")
    media(
        pg,
        server,
        {"a.mp4": clip(1), "b.mp4": clip(2)},
        md=md,
        css=STYLE + CLIP_CSS,
        js=PROGRAM + later,
    )
    plays(pg, "a.mp4")
    form(pg).fill("7")
    click(pg, "Send to Agent")
    expect(pg.locator(STATUS)).to_have_text("Accepted")
    frame(pg).get_by_role("button", name="Add").click()
    plays(pg, "b.mp4")
    context.close()


def test_a_send_with_answers_still_waiting_keeps_them(server, page):  # noqa: F811
    aid = answering(page, server, big("a.mp4"))
    expect(page.locator(LINE)).to_contain_text(ON_DEVICE, timeout=10_000)
    # Another tab's answers of this page, which nothing has taken.
    store(
        page,
        """
      const [row] = await s.mdMediaAll();
      await s.mdQueuePut({ qid: 'other', key: row.key, id: row.id, title: 'T',
        draft: { revision: 1, pending: [{ value: { qty: 1 } }] }, why: 'closed' });
    """,
    )
    form(page).fill("7")
    click(page, "Send to Agent")
    expect(page.locator(STATUS)).to_have_text("Accepted")
    page.wait_for_timeout(1000)
    assert pages(page) == {aid: ["", len(clip(1, MB))]}
    expect(page.locator(LINE)).to_contain_text(ON_DEVICE)


def test_a_send_that_goes_out_from_the_fleet_deletes_them(server, browser):  # noqa: F811
    context = browser.new_context()
    net = Net(context)
    pg = context.new_page()
    aid = answering(pg, server, big("a.mp4"))
    expect(pg.locator(LINE)).to_contain_text(ON_DEVICE, timeout=10_000)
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
    waits(tab, lambda: pages(tab) == {aid: ["sent", 0]})
    context.close()


@pytest.mark.parametrize("how", ["close", "archive", "archive on screen"])
def test_closing_the_page_or_archiving_deletes_them(server, browser, how):  # noqa: F811
    context = browser.new_context()
    net = Net(context)
    pg = context.new_page()
    aid = answering(pg, server, big("a.mp4"))
    expect(pg.locator(LINE)).to_contain_text(ON_DEVICE, timeout=10_000)
    other = elsewhere(browser, context, pg.url)
    if how != "archive on screen":
        net.cut()
        form(pg).fill("4")
        queued(pg, '"qty":4')
    if how == "close":
        tool(other, "close", 3, id=aid)
        net.restore()
        tab = pg
        expect(tab.locator(".acard .unsent")).to_contain_text('"qty": 4', timeout=BACK)
    elif how == "archive":
        pg.close()
        close_session(other)
        net.restore()
        tab = fleet(context, server)
        expect(tab.locator(".toast", has_text=ASKS)).to_be_visible(timeout=BACK)
    else:
        close_session(other)
        tab = pg
    waits(tab, lambda: pages(tab) == {} and stored(tab) == [], timeout=15)
    if how != "archive on screen":
        assert [row["id"] for row in rows(tab)] == [aid]  # the answer is kept
    other.close()
    context.close()


def test_a_page_closed_elsewhere_is_forgotten_in_every_tab(server, browser):  # noqa: F811
    context = browser.new_context()
    gate = Gate(context)
    first = context.new_page()
    aid = media(first, server, {"a.mp4": clip(1)}, css=CLIP_CSS)
    waits(first, lambda: len(gate.held) == 1)
    second = context.new_page()
    second.goto(first.url)
    expect(second.locator(LINE)).to_contain_text("Media: 0 of 1", timeout=10_000)
    # The first tab goes on downloading with no card of the page on screen.
    first.evaluate("location.hash = '#fleet'")
    first.wait_for_selector("#a2[data-view=fleet]")
    tool(second, "close", 3, id=aid)
    waits(second, lambda: pages(second) == {})
    gate.open()
    second.wait_for_timeout(2000)
    assert pages(second) == {} and stored(second) == []
    assert gate.names == ["a.mp4"]
    context.close()


def test_seven_days_unopened_deletes_and_offline_use_counts(server, browser):  # noqa: F811
    context = browser.new_context()
    pg = context.new_page()
    aid = media(pg, server, big("a.mp4"), css=CLIP_CSS)
    expect(pg.locator(LINE)).to_contain_text(ON_DEVICE, timeout=10_000)
    wait_for_device_copy(pg)
    pg.wait_for_timeout(2500)  # the transcript's save
    url = pg.url
    pg.close()
    server.stop()
    tab = context.new_page()
    tab.goto(url)
    plays(tab, "a.mp4")
    used = "async () => (await (await %s).mdMediaAll())[0].used_at" % STORE
    age(tab, aid, 6)
    old = tab.evaluate(used)
    tab.reload()  # opening it with no connection counts
    plays(tab, "a.mp4")
    waits(tab, lambda: tab.evaluate(used) > old + 86_400_000)
    age(tab, aid, 1)
    age(tab, aid, 9, store="mdpages", field="opened_at")
    fake(tab, "old", 10, 8)
    tab.reload()
    waits(tab, lambda: pages(tab)["old"] == ["age", 0])
    plays(tab, "a.mp4")
    expect(tab.locator(LINE)).to_contain_text(ON_DEVICE + "1.0 MB")
    server.start()
    context.close()


def test_over_300_mb_the_page_used_longest_ago_goes(server, page):  # noqa: F811
    home(page, server)
    fake(page, "older", 180 * MB, 2)
    fake(page, "newer", 120 * MB, 1)
    aid = media(page, server, big("a.mp4"))
    expect(page.locator(LINE)).to_contain_text(ON_DEVICE, timeout=10_000)
    assert pages(page) == {
        "older": ["space", 0],
        "newer": ["", 120 * MB],
        aid: ["", len(clip(1, MB))],
    }


# A clip written past the store's own checks, and the keys of all of them.
ORPHAN = """([page, sha256]) => new Promise((resolve) => {
  const req = indexedDB.open('aegis');
  req.onsuccess = () => {
    const db = req.result;
    const tx = db.transaction('mdclips', 'readwrite');
    const [key, id] = page.split('\\n');
    tx.objectStore('mdclips').put(
      { key, id, page, sha256, name: 'o', size: 1, blob: new Blob(['x']) }, page + '\\n' + sha256);
    tx.oncomplete = () => { db.close(); resolve(true); };
  };
})"""


def test_clips_no_page_claims_go_at_start(server, page):  # noqa: F811
    media(page, server, {"a.mp4": clip(1)})
    expect(page.locator(LINE)).to_contain_text(ON_DEVICE, timeout=10_000)
    mine = page.evaluate("async () => (await (await %s).mdMediaAll())[0].page" % STORE)
    page.evaluate(ORPHAN, ["k\nnobody", "x"])
    page.evaluate(ORPHAN, [mine, "unwanted"])
    keys = """() => new Promise((resolve) => {
      const req = indexedDB.open('aegis');
      req.onsuccess = () => {
        const db = req.result;
        const all = db.transaction('mdclips').objectStore('mdclips').getAllKeys();
        all.onsuccess = () => { db.close(); resolve(all.result.map((k) => k.split('\\n').pop())); };
      };
    })"""
    assert len(page.evaluate(keys)) == 3
    page.evaluate("location.hash = '#fleet'")
    page.reload()
    waits(page, lambda: page.evaluate(keys) == shas(clip(1)))


@pytest.mark.parametrize("presses", ["the tab that downloads", "the other tab"])
def test_delete_from_this_device_stops_the_download(server, browser, presses):  # noqa: F811
    context = browser.new_context()
    held = []

    def answer(route):
        if route.request.url.endswith("a.mp4"):
            route.continue_()
        else:
            held.append(route)

    context.route("**/files/**", answer)
    first = context.new_page()
    media(first, server, big("a.mp4", "b.mp4", "c.mp4"), css=CLIP_CSS)
    waits(first, lambda: len(held) == 2)
    second = context.new_page()
    second.goto(first.url)
    for tab in (first, second):
        expect(tab.locator(LINE)).to_contain_text("Media: 1 of 3", timeout=10_000)
    tab = first if presses == "the tab that downloads" else second
    tab.locator(LINE).get_by_role("button", name="Delete from this device").click()
    for tab in (first, second):
        expect(tab.locator(LINE)).to_contain_text(DELETED + " · 3.0 MB to download")
    for route in held:
        with suppress(PlaywrightError):  # its tab gave the request up
            route.continue_()
    second.wait_for_timeout(1500)
    assert stored(second) == [] and len(held) == 2
    context.close()


def test_no_cleanup_touches_an_answer(server, browser):  # noqa: F811
    context = browser.new_context()
    net = Net(context)
    pg = context.new_page()
    answering(pg, server, big("a.mp4"))
    expect(pg.locator(LINE)).to_contain_text(ON_DEVICE, timeout=10_000)
    net.cut()
    form(pg).fill("4")
    queued(pg, '"qty":4')
    mine = lambda: [(r["qid"], r["id"], r["draft"], r["why"]) for r in rows(pg)]  # noqa: E731
    before = mine()
    store(
        pg,
        """
      const media = await import('/static/js/markdown-media.js');
      const [row] = await s.mdMediaAll();
      for (const why of ['sent', 'person', 'space', 'age', null])
        await media.dropMedia(row.key, row.id, why);
      await (await import('/static/js/artifacts.js')).sessionsChanged(() => true, () => false);
    """,
    )
    assert pages(pg) == {} and mine() == before
    fake(pg, "stale", 10, 8)  # and the sweep of the next start
    pg.reload()
    waits(pg, lambda: pages(pg)["stale"] == ["age", 0])
    assert mine() == before
    context.close()


def test_a_message_written_offline_takes_the_room_of_clips(server, page):  # noqa: F811
    home(page, server)
    got = store(
        page,
        """
      await s.mdMediaOpen('k', 'a', { title: 'T', want: ['x'] });
      await put('x');
      %s
      await Promise.all([s.outboxAppend('k', 'one', 1), s.outboxAppend('k', 'two', 1)]);
      const out = { text: (await s.outboxAll()).map(([, d]) => d.text), clips: await clips() };
      out.why = (await s.mdMediaAll())[0].why;
      return out;
    """
        % FULL_DEVICE,
    )
    assert got == {"text": ["one\n\ntwo"], "clips": [], "why": "space"}


# -- Nothing is thrown away that cannot come back ----------------------------


def test_a_page_opened_offline_takes_no_other_page_s_clips(server, browser):  # noqa: F811
    context = browser.new_context()
    context.route("**/files/**", lambda route: route.abort())
    pg = context.new_page()
    aid = media(pg, server, big("a.mp4"), css=CLIP_CSS)
    expect(pg.locator(LINE)).to_contain_text(
        "goes on when the connection is back", timeout=10_000
    )
    wait_for_device_copy(pg)
    pg.wait_for_timeout(2500)  # the transcript's save
    url = pg.url
    pg.close()
    server.stop()
    context.unroute("**/files/**")
    tab = context.new_page()
    home_url = url.split("#")[0]
    tab.goto(home_url)
    # The other page fills the device: one more megabyte does not fit with it.
    fake(tab, "old", 300 * MB, 2)
    tab.goto(url)
    expect(tab.locator(LINE)).to_contain_text(
        "goes on when the connection is back", timeout=10_000
    )
    tab.wait_for_timeout(1000)
    assert pages(tab)["old"] == ["", 300 * MB]
    # The server answers: now the room can be made, and it is.
    server.start()
    expect(tab.locator(LINE)).to_contain_text(ON_DEVICE, timeout=30_000)
    assert pages(tab) == {"old": ["space", 0], aid: ["", len(clip(1, MB))]}
    context.close()


USED = (
    "async (id) => (await (await %s).mdMediaAll()).find((r) => r.id === id).used_at"
    % STORE
)
# The tab goes behind another one and comes back.
HIDE_AND_SHOW = """() => {
  for (const hidden of [true, false]) {
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden });
    Object.defineProperty(document, 'visibilityState',
      { configurable: true, get: () => (hidden ? 'hidden' : 'visible') });
    document.dispatchEvent(new Event('visibilitychange'));
  }
}"""


@pytest.mark.parametrize("how", ["the page asks for a clip", "the tab is seen again"])
def test_a_page_left_open_for_days_is_still_in_use(server, page, how):  # noqa: F811
    page.clock.install()
    js = """document.querySelector("button").onclick = () => {
      const v = document.createElement("video");
      v.dataset.asset = "b.mp4";
      document.body.append(v);
    };"""
    md = "<button>Add</button>\n\n" + videos("a.mp4")
    clips = {"a.mp4": clip(1), "b.mp4": clip(2)}
    aid = media(page, server, clips, md=md, js=js, css=CLIP_CSS)
    expect(page.locator(LINE)).to_contain_text(ON_DEVICE, timeout=10_000)
    page.clock.fast_forward(8 * 86_400_000)
    now = page.evaluate("Date.now()")
    assert page.evaluate(USED, aid) < now - 7 * 86_400_000
    if how == "the tab is seen again":
        page.evaluate(HIDE_AND_SHOW)
    else:
        frame(page).get_by_role("button", name="Add").click()
        plays(page, "b.mp4")
    waits(page, lambda: page.evaluate(USED, aid) >= now)


def test_a_page_closed_unseen_loses_its_clips_at_the_next_connect(server, browser):  # noqa: F811
    context = browser.new_context()
    pg = context.new_page()
    aid = media(pg, server, {"a.mp4": clip(1)}, css=CLIP_CSS)
    expect(pg.locator(LINE)).to_contain_text(ON_DEVICE, timeout=10_000)
    other = elsewhere(browser, context, pg.url)
    # This device is on the Fleet when the agent closes the page, and stays
    # there: the card is never drawn closed here.
    pg.close()
    tool(other, "close", 3, id=aid)
    tab = fleet(context, server)
    waits(tab, lambda: pages(tab) == {} and stored(tab) == [], timeout=15)
    other.close()
    context.close()


# The card's one row of controls on a phone, measured: every box in CSS px.
ABOVE = """stage => {
  const box = el => el.getBoundingClientRect();
  const row = [...stage.querySelector('.canvas-controls').children]
    .filter(el => el.checkVisibility());
  return {
    above: box(stage.querySelector('.markdown-run iframe, .markdown-edit:not([hidden])')).top\n      - box(stage).top,
    row: row.map(el => el.className),
    targets: [...stage.querySelectorAll('button, input[type=file]')]
      .filter(el => el.checkVisibility()).map(el => box(el).height),
    wide: document.documentElement.scrollWidth,
  };
}"""
NOW = ".markdown-now"


def phone(browser, page, where, action):  # noqa: F811
    """The page on screen, opened again in a phone's viewport."""
    ctx = browser.new_context(
        viewport={"width": 412, "height": 892},
        has_touch=True,
        is_mobile=True,
        storage_state=page.context.storage_state(),
    )
    pg = ctx.new_page()
    pg.goto(page.url)
    pg.locator(".acard " + action).tap()
    if action == ".dock":  # a phone shows one pane: the view has its own tab
        pg.locator(".canvas>.ptabs button", has_text="Report").tap()
    return ctx, pg, pg.locator(where + " .markdown-stage")


@pytest.mark.parametrize("action,where", [(".dock", ".docked"), (".view", "#viewer")])
def test_a_phone_has_one_row_of_controls(
    server,  # noqa: F811
    browser,  # noqa: F811
    page,  # noqa: F811
    action,
    where,
):
    # Published from a desktop tab: on a touch screen Enter adds a line.
    media(page, server, big("a.mp4"))
    ctx, pg, stage = phone(browser, page, where, action)
    now, more = stage.locator(NOW), stage.get_by_role("button", name="More")
    expect(now).to_have_text("Ready offline", timeout=10_000)
    expect(stage.locator(LINE)).to_be_hidden()
    expect(stage.locator(".markdown-run iframe")).to_be_visible()
    got = stage.evaluate(ABOVE)
    assert len(got["row"]) == 3, got  # the menu, what matters now, Send
    assert got["above"] <= 70, got
    assert min(got["targets"]) >= 44, got
    assert got["wide"] <= 412, got

    rich = stage.get_by_role("button", name="Rich Edit")
    expect(rich).to_be_hidden()
    more.tap()
    expect(rich).to_be_visible()
    expect(stage.locator("input[type=file]")).to_be_visible()
    got = stage.evaluate(ABOVE)
    assert min(got["targets"]) >= 44, got
    stage.get_by_role("button", name="Source").tap()
    expect(rich).to_be_hidden()
    expect(more).to_be_focused()  # Alt+Enter still sends
    expect(stage.locator(".markdown-edit")).to_be_visible()

    # A tap elsewhere closes the menu.
    more.tap()
    now.tap()
    expect(rich).to_be_hidden()

    more.tap()
    stage.get_by_role("button", name="Delete media").tap()
    expect(rich).to_be_hidden()
    expect(stage.locator(LINE)).to_contain_text(DELETED)
    expect(stage.get_by_role("button", name="Download again")).to_be_visible()

    pg.set_viewport_size({"width": 360, "height": 800})
    assert stage.evaluate(ABOVE)["wide"] <= 360
    # Back to a wide window, the controls are all in sight again.
    pg.set_viewport_size({"width": 1200, "height": 800})
    expect(rich).to_be_visible()
    expect(more).to_be_hidden()
    ctx.close()


def test_a_phone_says_how_much_media_has_arrived_and_when_it_is_offline(
    server,  # noqa: F811
    browser,  # noqa: F811
    page,  # noqa: F811
):
    media(page, server, big("a.mp4", "b.mp4", "c.mp4", "d.mp4"))
    ctx = browser.new_context(
        viewport={"width": 412, "height": 892},
        has_touch=True,
        storage_state=page.context.storage_state(),
    )
    pg = ctx.new_page()
    held = []
    pg.route(re.compile(r".*/files/.*/[bcd]\.mp4"), lambda route: held.append(route))
    pg.goto(page.url)
    pg.locator(".acard .view").tap()
    now = pg.locator("#viewer " + NOW)
    expect(now).to_have_text("Media 25%", timeout=10_000)
    ctx.set_offline(True)
    expect(now).to_have_text("Offline")
    ctx.close()


def test_a_phone_does_not_call_a_failing_download_offline(
    server,  # noqa: F811
    browser,  # noqa: F811
    page,  # noqa: F811
):
    media(page, server, big("a.mp4", "b.mp4"))
    ctx = browser.new_context(
        viewport={"width": 412, "height": 892},
        has_touch=True,
        storage_state=page.context.storage_state(),
    )
    pg = ctx.new_page()
    pg.route(re.compile(r".*/files/.*/b\.mp4"), lambda r: r.fulfill(status=500))
    pg.goto(page.url)
    pg.locator(".acard .view").tap()
    expect(pg.locator("#viewer " + NOW)).to_have_text("Media waiting", timeout=10_000)
    expect(pg.locator("#viewer " + LINE)).to_be_visible()
    ctx.close()
