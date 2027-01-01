# Artifact pages that open offline and keep their answers: implementation plan (part 1 of #1312)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A Markdown artifact opens with no connection, even after the app was closed, and what the person answered or sent there stays on the device and goes out by itself when the server is reachable.

**Architecture:** The ordered queue inside `markdown-card.js` moves to a DOM-free module, `markdown-queue.js`, which keeps each queue as a row in the device store (IndexedDB) instead of `sessionStorage`. The card mounts from the server's page, or from the device's copy when the server is out of reach. `app.js` flushes the queues when a server's `sessions` snapshot arrives, as it already does for `outbox` and `flushPages`, so no card needs to be on screen.

**Tech Stack:** Plain ES modules (no build step), IndexedDB, Web Locks, Python 3.13 with Pydantic and SQLite on the server, pytest with Playwright and headless Chromium.

**Spec:** `docs/superpowers/specs/2027-01-01-artifact-assets-design.html` (Spanish). Only "Primera parte" under "Entrega" is planned here. Videos, assets and their cleanup are part 2.

## Global Constraints

- The queue leaves `sessionStorage` for the device's permanent storage and goes out by itself when the network returns, with aegis open on any screen, without pressing Retry. With the app closed it goes out when the app is opened.
- Conflicts still ask. Nothing is merged or overwritten without the person.
- "Send to Agent" with no network is queued and goes out on return.
- Unsent answers are **never** deleted by aegis itself: only by the server's acceptance or by the person (Discard, Use published, Discard send, Send as message).
- Answers for a closed page or an archived session are shown with exactly `Copy`, `Send as message` and `Discard`.
- A rejected browser token keeps unsent answers on the device. Everything else is emptied as today.
- If the device cannot store, the card says so and the page works online.
- The device database goes to the next version and creates every store that is missing.
- Reference phone: Chrome on Android. Every layout is checked at 1440 px and 390 px.
- The page's frame keeps its opaque origin and its Content-Security-Policy. This part changes neither.
- No new dependency. No emoji and no icon-like Unicode: an icon is a symbol in `glyphs.js` with a row in `help/icons.md` (none is needed here).
- Code, comments, docs and commits in English. Conventional commits, one per task, `git commit -- <paths>`, never amend.

**Room left for part 2:** page copies and queues are separate stores, so cleaning up a page's media or copy can never touch answers. A page copy carries `opened_at` with an index, which the seven-day rule can read. Later versions add their stores in the same `onupgradeneeded` loop.

**Before Task 1:** run `uv sync --python 3.13` in the worktree. Without the version, uv picks 3.15 here and fails building `pydantic-core`. Browser tests run as `uv run pytest -q <file> -k <name>`, one file at a time.

## Review Focus

1. The connection dies after the server saved an answer but before its reply arrives: the retry is recognised as already saved, with no conflict against the person's own answer. (Task 2)
2. The page opens from an old copy while the agent has published, or another device has answered: an untouched page catches up on reconnect, an edited one asks, and the card never remounts in a loop while offline. (Task 3)
3. Two tabs of one browser hold different offline answers for the same page: neither overwrites the other, and the second one asks. (Task 4)
4. The socket stalls without closing in the middle of a Send, as on a weak phone signal: the Send arrives exactly once, without Retry. (Task 4)
5. A Send arrived, its reply was lost, and the agent closed the page before the reconnect: the answers are not offered again as unsent. (Task 5)

## What the code does today (measured 2027-01-01)

- With the server stopped, a reload draws the card with the text `offline: not connected`. It still says so after the server returns, until the page is reloaded.
- `markdown.state` and `markdown.send` on a closed page answer `not_live`. `markdown.read` still works there.
- An archived session's page keeps the entry status `live`. `markdown.read` and `session.send` both answer `archived`, so its card shows the raw error.
- A missing session answers `no_session` and a missing page `no_artifact`.
- `Connection.call` rejects with the code `offline` at once while the socket is not open, and rejects every pending call with `offline` when it closes.

## File Structure

| File | Responsibility |
|---|---|
| `src/aegis/client/js/devicestore.js` (modify) | Version 3: stores `mdpages` and `mdqueue`, their accessors, what `clearDevice` keeps |
| `src/aegis/client/js/markdown-queue.js` (create) | One page's ordered queue: open, persist, flush, conflict, ownership between tabs. No DOM |
| `src/aegis/client/js/markdown-card.js` (modify) | The card's DOM only: editor, frame, toolbar, notices |
| `src/aegis/client/js/markdown-unsent.js` (create) | Answers with nowhere to go: their text and the Copy / Send as message / Discard panel |
| `src/aegis/client/js/artifacts.js` (modify) | Wires the queue to `call`, remounts cards that could not open, toasts |
| `src/aegis/client/js/app.js` (modify) | Flush on each server's `sessions` snapshot; passes `drop` and `go` |
| `src/aegis/client/js/entries.js` (modify) | The panel on a closed Markdown card |
| `src/aegis/client/css/client.css` (modify) | The panel's style, beside `.unsynced` |
| `src/aegis/markdown_artifacts.py` (modify) | `markdown.send` answers an accepted receipt even once the page is closed |
| `tests/test_artifact_offline_open_browser.py` (create) | Every browser test of this plan |

---

## Where this plan departs from the spec

- **Known limit: browsers without Web Locks** (aegis served over plain http). A tab cannot tell whether another tab that holds a queue is still open, so it takes the row under a new name and the first tab, if it is live, keeps its own copy in memory. The two can then send the same unsent answers: the second finds them already saved, or, if the first went on answering, asks about a conflict with the person's own newer answer. Nothing is overwritten without asking, and a Send keeps its nonce, so it is delivered once. Send as message has another nonce, so there the queue reads its row before anything leaves (`stillOurs`): gone, or holding `message_nonce`, nothing is sent; before a save too, whose write would take the nonce off. The sender removes the row by that nonce, since a card opened meanwhile renames it. The read and the send are not one step: a mark made while a save is in flight can still be written over. The other effects are not fixed in part 1.
- **`markdown.save` answers a replay** (review of Tasks 1-2). The same person's save, sent again on the same base while nothing has followed it, gets the first answer back, `reconciled` included, instead of a conflict. Only the server knows that a table half way through a repair (no answers yet) still authorizes a queued Send. The client keeps its own check for linked servers on an older build, and counts a save as done only when it is exactly its own publish.
- **A Send on a page that moved asks** (review of Tasks 3-4). `markdown.send` with no receipt and a revision or answer version that is not the current one answers `{"error": "conflict"}` and reserves nothing; before, it froze and delivered the old content. A retry of a Send that has a receipt is answered as before. This also holds with a connection: Send on a card that says "Published r2 · editing r1" asks. When the Send itself conflicted, Keep mine puts back the answers it stood on and sends; a Send that stood on none, or one queued behind a save of sources whose answers have since changed, needs Discard send and a new press. Any refused Send offers Discard send. For Task 6: help, DESIGN.md and the changelog say so.
- **What waits is shown and not doubled** (same review). The status says a Send is queued, and a second press with nothing new to send is ignored, also when the first took an attachment with it. Cards with nothing queued read their page again on reconnect, and after a held queue goes out, in this tab or another (`BroadcastChannel` `aegis.md`). A stalled Send costs one socket, not one every ten seconds; if the next socket stalls on it too, it waits for the connection to close by itself.

- **Reopening is not a snapshot** (Task 5). A reopened session reaches a tab as a `sessions` patch, and its transcript is not rebuilt. So `app.js` also calls `flushMarkdown` for a session that appears in a patch, a stage that failed with `archived` is remembered and drawn again, and a card mounting a queue marked `archived` tries it once. A card still live also shows the panel for a row the server has refused for good.
- **Send as message holds its queue** (Task 5). While it is on its way the row is not drained, and is locked against other tabs; new answers drop the kept nonce, so a later press is a new message. It reopens when `session.send` answers `archived`, whatever the row's `why`, so a closed page in an archived session works too. Discard is told to the other tabs over `BroadcastChannel` `aegis.md`, or one that holds the row would write it back. `unsentPanel(row, {why, call, done})` takes the place of `{call, discard}`.
- **Handed over pushed** (Task 6). The branch was pushed to `origin`, as the person asked when handing out the slice; no PR and no merge.
- **A Send that arrived, then archived** (review of Tasks 5-6). `markdown.send` answers an accepted receipt for an archived session too, reading `receipts.db` only if it exists. The page cannot be read there, so a flush that hears `archived` asks for the receipt when the queue's head is a Send, and Send as message asks before it reopens. Send as message only asks for the old receipt when the Send is all the row holds: with anything queued behind it, the message goes without asking, and repeats a Send that had arrived.
- **Send as message owns its answers** (same review). A row with `message_nonce` is sent by the button alone, and the card says "Not confirmed". With Web Locks the button asks the owning tab to let go (`{letGo}` over `aegis.md`) and sends nothing if it does not; the text is built from the row as it is then. Only what the message spoke for leaves the queue. `session.send` goes with `canvas: true`, so the transcript dedupes it after a server restart, and `session.send` and `session.reopen` have the writes' stall timer.
- **A failed delivery is no receipt** (later review). The transcript records a `send` with its `canvas_nonce` before the harness takes it. When that fails, `session.send` records `send_failed` with the nonce and the fold drops the receipt, so the next press delivers; this covers Send as message, a Markdown page's Send and a canvas Send. A server killed between the two records still counts it as received.
- **Known limit: typing while an unconfirmed message had a queued Send.** New answers drop the nonce, so if the reply to the message is then lost, the queue sends the older Send again and the agent reads those answers twice. Holding the queue instead would need a second mark on the row.
- **Known limit: a missing page reads as a missing session.** `no_artifact` and `no_session` both become `missing`, whose panel says "the session no longer exists" and has no Send as message.
- **Known limit: reads have no stall timer** (E-06). Only `markdown.state`, `markdown.save` and `markdown.send` drop a socket that stalls. A socket that goes silent during a flush's `markdown.read` holds that flush round until the socket closes.

### Task 1: The device store holds page copies and queues

**Files:**
- Modify: `src/aegis/client/js/devicestore.js`
- Test: `tests/test_artifact_offline_open_browser.py` (create)

**Interfaces:**
- Produces, all exported from `devicestore.js`, none ever rejecting:
  - `mdPagePut(key, id, page) -> Promise<boolean>`, where `page` is `{title, revision, version, md, css, js, state}`. Stored as `{key, id, page: pageKey(key, id), ...page, opened_at}`.
  - `mdPageGet(key, id) -> Promise<object|null>`
  - `mdQueuePut(row) -> Promise<boolean>`: true only once the transaction committed. `row` is `{qid, key, id, title, draft, why, message_nonce?}`; the store adds `page` and `saved_at`.
  - `mdQueueDrop(qid) -> Promise`
  - `mdQueueFor(key, id) -> Promise<row[]>` and `mdQueueAll() -> Promise<row[]>`, oldest `saved_at` first.

- [x] **Step 1: Write the failing tests**

The file starts with `pytestmark = [pytest.mark.browser, pytest.mark.slow]` and imports `browser`, `page` and `server` from `.test_browser`. `STORE` is `"import('/static/js/devicestore.js')"`.

```python
def test_a_refused_token_keeps_only_unsent_answers(server, page):
    got = page.evaluate("""async () => {
      const s = await import('/static/js/devicestore.js');
      const row = { qid: 'q1', key: 'k', id: 'a', title: 'T', draft: { pending: [1] }, why: '' };
      const put = await s.mdQueuePut(row);
      await s.mdPagePut('k', 'a', { title: 'T', revision: 1, version: 0, md: 'x', css: '', js: '', state: null });
      await s.pageStatePut('k', 'old', { n: 1 });
      await s.saveFleet([{ key: 'k' }]);
      await s.outboxAppend('k', 'hello', 1);
      await s.clearDevice();
      return { put, queue: await s.mdQueueFor('k', 'a'), page: await s.mdPageGet('k', 'a'),
        states: await s.pageStateAll(), fleet: await s.loadFleet(), outbox: await s.outboxAll() };
    }""")
    assert got["put"] is True
    assert [r["qid"] for r in got["queue"]] == ["q1"]
    assert got["queue"][0]["draft"] == {"pending": [1]}
    assert [r["id"] for r in got["states"]] == ["old"]
    assert got["page"] is None and got["fleet"] is None and got["outbox"] == []


def test_an_older_database_gains_the_new_stores(server, page):
    # A version 2 database made by hand, holding one `pages` record, then opened
    # by the client: the record is still there and mdQueuePut answers true.


def test_the_store_works_once_a_blocking_tab_lets_go(server, browser):
    # A raw version 2 connection held open in one tab of a context blocks the
    # upgrade. In a second tab mdQueuePut answers false and does not hang; after
    # the first tab closes its connection, mdQueuePut answers true, no reload.


def test_the_device_keeps_the_fifty_pages_opened_last(server, page):
    # 51 mdPagePut: the first is gone, the last is there, and a queue row
    # written for the first page is still there.
```

Each test first does `page.goto(server.url)` and waits for `#a2[data-view=fleet]`. The two about the old database open it by hand from a page that has not loaded the client (`{origin}/manifest.webmanifest`).

- [x] **Step 2: Run them and see them fail**

Run: `uv run pytest -q tests/test_artifact_offline_open_browser.py`
Expected: FAIL, `s.mdQueuePut is not a function`.

- [x] **Step 3: Implement**

- `VERSION = 3`; stores `mdpages` (key `pageKey(key, id)`, index `opened_at`) and `mdqueue` (key `qid`, index `page`).
- `KEEP_PAGES = 50`. `mdPagePut` drops the oldest `opened_at` beyond it in the same transaction, as `saveTranscript` does by `seq`.
- `clearDevice` clears `fleet`, `transcripts`, `outbox` and `mdpages`. It keeps `mdqueue`, and `pages` too: those are historical pages' unsent answers (#1310), and the spec's promise is about answers.
- `onblocked` still resolves `null` so nothing waits, but a later `onsuccess` replaces `opening` with the database. Each connection sets `onversionchange = () => { db.close(); opening = null; }`, so part 2's upgrade is not blocked by this build.
- Update the module's head comment, which names every store.

- [x] **Step 4: Run them and see them pass**, with the neighbours that read the store:

Run: `uv run pytest -q tests/test_artifact_offline_open_browser.py tests/test_artifact_offline_state_browser.py && uv run pytest -q tests/test_browser.py -k "device_store or indexeddb or refused_token or offline"`
Expected: PASS.

- [x] **Step 5: Commit** `feat(client): keep artifact pages and their unsent answers on the device (#1312)`

---

### Task 2: The queue lives in the device store

**Files:**
- Create: `src/aegis/client/js/markdown-queue.js`
- Modify: `src/aegis/client/js/markdown-card.js:6-146,169-170,310-346`, `src/aegis/client/js/artifacts.js:455-462`
- Modify tests: `tests/test_artifact_autosave_browser.py:127`, `tests/test_artifact_delivery_browser.py:101,159`, `tests/test_markdown_conflicts_browser.py:101`, `tests/test_artifact_table_browser.py:420`
- Test: `tests/test_artifact_offline_open_browser.py`

**Interfaces:**
- Consumes: Task 1's accessors.
- Produces, from `markdown-queue.js`:
  - `setupQueues({ call, changed })`: `call(key, op, params) -> Promise`, `changed()` after any queue changes. Called from `artifacts.setup`.
  - `openQueue(key, id) -> Promise<Model>`: one model per page and browser tab, shared by card, viewer and pane. A rejected open is forgotten, so the next call tries again.
  - `closeQueue(model)`: forgets the model and releases its row.
  - `Model`: today's `draft`, `status`, `conflict`, `invalid`, `error`, `update`, `notify`, `enqueue`, `flush`, `keep`, `cancel`, plus `key`, `id`, `title`, `qid`, `memory` (the device refused to store) and `drop() -> Promise` (empties the queue and deletes its row).
- `mountMarkdown(stage, key, id, call, upload)` replaces the `storage` string parameter.
- Produces for tests, in `tests/test_artifact_autosave_browser.py`: `queued(pg, needle)`, which waits until a row's `JSON.stringify(row.draft)` holds `needle`, and `unqueued(pg)`, which waits until `mdQueueAll()` is empty.

- [x] **Step 1: Write the failing tests**

```python
def test_a_pending_answer_survives_a_closed_tab(server, browser):
    # One explicit context: browser.new_page() would take its storage with it.
    # Hold(pg).op = "markdown.state"; fill "4"; queued(pg, '"qty":4'); pg.close().
    # A new tab of the same context on the same URL:
    expect(form(tab)).to_have_value("4")
    unqueued(tab)
    assert last_answer(server, aid) == {"qty": 4}


def test_a_reply_lost_after_the_save_is_not_a_conflict(server, page):
    # A websocket route forwards markdown.state, swallows its reply and closes
    # the socket (Review Focus 1). Then page.reload():
    expect(page.locator(STATUS)).to_have_text("Saved r1")
    expect(page.locator(".markdown-conflict")).to_have_count(0)
    expect(form(page)).to_have_value("4")
    # The same for markdown.save from Source: "Saved r2", no conflict.


def test_the_queue_an_older_build_left_is_taken_over(server, page):
    # Put a real draft under sessionStorage["aegis.md.<key>.<id>"], reload:
    # the answer reaches the server and the sessionStorage entry is gone.


def test_a_device_that_cannot_store_still_sends(server, browser):
    # add_init_script removes indexedDB. Fill "4", Send to Agent:
    expect(page.locator(STATUS)).to_contain_text("Accepted")
    expect(page.locator(".markdown-stage")).to_contain_text(
        "This device cannot keep your answers. Stay connected until they are sent."
    )
```

`last_answer(srv, aid)` reads the newest `interactions.value` from `.aegis/state/markdown/*/<aid>.db` and returns its `response`.

- [x] **Step 2: Run them and see them fail**

Run: `uv run pytest -q tests/test_artifact_offline_open_browser.py -k "closed_tab or reply_lost or older_build or cannot_store"`
Expected: FAIL.

- [x] **Step 3: Move `open()` into `markdown-queue.js` and persist to the device**

Keep the flush algorithm as it is, including the grid reconciliation, except for these decisions:

- **Write before send.** `persist()` puts or drops the row and returns its promise. `flush()` awaits the last one before each call, so a nonce is on the device before `markdown.send` leaves. Puts run in call order.
- **A device that refuses** (`mdQueuePut` answers false) sets `memory = true` and the flush goes on. Today it stops with an error. The notice is the sentence in the test.
- **First row written:** call `navigator.storage?.persist?.()` once per page load and ignore its answer.
- **One owner per row.** A model holds the Web Lock `aegis.md.<qid>` while it lives. `openQueue` takes the page's oldest row whose lock it gets within 1 s (a reload's old document may still be letting go); with none it starts a new `qid`. Where `navigator.locks` does not exist (plain http), taking a row re-keys it to a new `qid` in one transaction, so another live tab's next write creates its own row and overwrites nothing.
- **A lost reply.** On `conflict`, read the page. If it already holds what the item would have written (`same(item.files, filesOf(remote))`, or the same revision and `same(item.value, remote.state)`), treat `remote` as the item's reply and go on. Otherwise it is a conflict, as now.
- **The older queue.** Before the first open, move every `sessionStorage` entry named `aegis.md.<key>.<id>` into a row and remove it once the put answered true. Split at the **last** dot: a linked server's name may hold dots. Keep the handling of `decision` and `review`.
- "Use published" awaits `model.drop()` before `location.reload()`.

- [x] **Step 4: Point the five existing `sessionStorage` reads at the device**

Use `queued(...)` with the same needles (`Offline`, `"qty":7`, `nonce`, `nonce`). In `test_send_during_grid_save` call `queued(page, "nonce")` first, then read the nonce from `mdQueueAll()`: the write is no longer synchronous with the click.

- [x] **Step 5: Run the new tests and every Markdown browser test**

Run: `uv run pytest -q tests/test_artifact_offline_open_browser.py tests/test_artifact_autosave_browser.py tests/test_artifact_bridge_browser.py tests/test_artifact_delivery_browser.py tests/test_artifact_table_browser.py tests/test_markdown_conflicts_browser.py tests/test_markdown_layout_browser.py tests/test_artifact_history_browser.py`
Expected: PASS. `grep -n sessionStorage src/aegis/client/js/markdown-*.js` finds only the takeover of the older queue.

- [x] **Step 6: Commit** `feat(artifacts): keep a page's unsent answers on the device, not in the tab (#1312)`

---

### Task 3: The page opens with no connection

**Files:**
- Modify: `src/aegis/client/js/markdown-queue.js`, `src/aegis/client/js/markdown-card.js:300-350`, `src/aegis/client/js/artifacts.js:455-462`, `src/aegis/client/js/app.js:1075`
- Test: `tests/test_artifact_offline_open_browser.py`

**Interfaces:**
- Consumes: `openQueue`, `closeQueue`, `mdPagePut`, `mdPageGet`.
- Produces:
  - `UNREACHED = new Set(["offline", "server_offline", "timeout"])`, exported from `markdown-queue.js`; `artifacts.js` uses it in place of its own copy.
  - `Model.copy: boolean` (opened from the device, not yet checked against the server), `Model.behind: boolean` (the server holds something newer), `Model.reached() -> Promise` (the server answers again).
  - `artifacts.flushMarkdown(own) -> Promise`, called in `app.js` right after `artifacts.flushPages` with the same filter. In this task it calls `reached()` on the open models that `own(key)` accepts and remounts the stages that could not open. Task 4 extends it.

- [x] **Step 1: Write the failing tests**

```python
def test_a_page_opens_after_the_app_was_closed_offline(server, browser):
    # Create the page, answer "4", wait for "Saved r1", wait_for_device_copy,
    # 2.5 s for the transcript's save, close the tab, server.stop().
    # A new tab of the same context on {origin}/#s={sid}:
    expect(form(tab)).to_have_value("4")
    expect(tab.locator(STATUS)).to_have_text("Saved copy r1 · no connection")
    form(tab).fill("7")
    queued(tab, '"qty":7')
    # Close it, open another, still offline: the value is "7".
    # server.start(): "Saved r1" without a click; last_answer == {"qty": 7}.


def test_a_page_never_opened_here_says_so_and_opens_on_return(server, browser):
    # As above with the mdpages record deleted:
    expect(stage).to_contain_text("This page is not saved on this device.")
    # server.start(): the form appears without a reload.


def test_an_untouched_copy_catches_up(server, browser):
    # `net` cuts only this tab. Another context publishes r2 (qty -> price).
    # While cut, reload: id "qty", "Published r2" never remounts the frame:
    # a marker set on the iframe element is still there after 2 s (Review Focus 2).
    # net.restore(): id "price", "Saved r2", no conflict.


def test_an_edited_copy_asks(server, browser):
    # The same, filling "9" while cut: after restore .markdown-conflict shows
    # "price" and '"qty": 9'; "Keep mine" then saves 9.


def test_a_stalled_read_opens_the_copy(server, page):
    # A route that swallows markdown.read after a first good visit: the form
    # appears within 8 s from the copy; releasing the reply gives "Saved r1".
```

`Net(ctx)` is a helper in this file built on `ctx.route_web_socket("**/ws", ...)`: `cut()` closes every socket and refuses new ones, `restore()` lets the next retry through. Set `expect(..., timeout=12000)` after a return, since the retry backoff reaches 5 s.

- [x] **Step 2: Run them and see them fail**

Run: `uv run pytest -q tests/test_artifact_offline_open_browser.py -k "opens or copy"`
Expected: FAIL with `offline: not connected` in the stage.

- [x] **Step 3: Implement the open**

- `openQueue` reads the page from the server. A good answer is written with `mdPagePut`. So is the confirmed page each time the queue empties.
- When the read fails with a code in `UNREACHED`, or has not answered in 4 s and the device has a row or a copy, open from the device with `copy = true`. The row's draft comes first, then the copy. A late answer calls `reached()`.
- With neither, reject with the message `This page is not saved on this device. It opens when the connection is back.` `markdownStage` remembers the stage, and `flushMarkdown` remounts it if it is still connected.
- `reached()`: clear `error`. With pending items, `flush()`. With none and `copy` set, read: same revision and version clears `copy` and says `Saved r<n>`; otherwise set `behind` and call `update()`.
- In the card, `published()` and the `Load published` notice also act on `behind`, under the same guards (focus, composition, captures, attachment). **While `copy` is set and `behind` is not, `published()` never calls `refresh()`:** offline it would reopen the same copy forever.
- `refresh()` calls `closeQueue(model)` before it remounts.

- [x] **Step 4: Run them and see them pass**, plus `tests/test_markdown_conflicts_browser.py` and `tests/test_artifact_history_browser.py`.

- [x] **Step 5: Commit** `feat(artifacts): open a page from the device when there is no connection (#1312)`

---

### Task 4: Answers and Sends go out by themselves, on any screen

**Files:**
- Modify: `src/aegis/client/js/markdown-queue.js`, `src/aegis/client/js/markdown-card.js`, `src/aegis/client/js/artifacts.js`, `src/aegis/client/js/app.js:368-378`
- Test: `tests/test_artifact_offline_open_browser.py`

**Interfaces:**
- Consumes: `Model.reached`, `artifacts.flushMarkdown(own)`.
- Produces:
  - `Model.waiting: boolean`: the last call did not reach the server. Not an error: Send stays enabled.
  - `flushQueues(own) -> Promise<{sent: [{title}], asks: [{qid, key, id, title, why}]}>` in `markdown-queue.js`.
  - `row.why`: `""`, `"conflict"`, `"invalid"`, `"refused"`; Task 5 adds `"closed"`, `"archived"`, `"missing"`.
  - `artifacts.setup` takes two more options: `drop: () => app.conn.drop()` and `go: (hash) => go(hash)`.

- [x] **Step 1: Write the failing tests**

```python
def test_a_send_pressed_offline_goes_out_from_the_fleet(server, browser):
    # Cut; fill "4"; click "Send to Agent":
    expect(page.locator(STATUS)).to_have_text("On this device · goes out when the connection is back")
    # Close the tab, open {origin}/#fleet still cut, then restore. Never open the
    # session until the toast "Sent: Report" shows. Then in the session:
    expect(page.locator(".row.user", has_text=f"Markdown {aid}")).to_have_count(1)
    assert last_answer(server, aid) == {"qty": 4}


def test_two_tabs_keep_their_own_offline_answers(server, browser):
    # Two tabs of ONE context, both cut: "4" in one, "9" in the other. Two rows.
    # Close both, open #fleet, restore (Review Focus 3): one answer is on the
    # server, one row is left with why "conflict", and the toast
    # "Report needs you: its answers were not sent" has Open. Open shows
    # .markdown-conflict with the other value; "Keep mine" saves it.


def test_a_stalled_send_arrives_once(server, page):
    # A route forwards markdown.send and swallows every reply after it, without
    # closing (Review Focus 4). Within 30 s the socket is replaced, the status
    # is "Accepted", and the agent's transcript has one "Markdown {aid}" row.


def test_signing_in_again_sends_what_was_waiting(server, browser):
    # Cut, fill "4", clear the cookies, restore, reload: #login is visible,
    # mdQueueAll has one row, loadFleet is null. Sign in with the token:
    # last_answer becomes {"qty": 4}.


def test_a_queued_send_whose_file_is_gone_can_be_discarded(server, browser):
    # Attach, cut, Send, restart the server (it forgets staged uploads),
    # restore: the card offers "Discard send"; after it the answers are saved.


def test_a_linked_servers_page_sends_when_its_link_returns(linked, browser):
    # test_artifact_history_browser's `linked`: stop beta, fill "4" in beta's
    # page seen from alpha, start beta: the answer is in beta's database.
```

- [x] **Step 2: Run them and see them fail**

Run: `uv run pytest -q tests/test_artifact_offline_open_browser.py -k "fleet or two_tabs or stalled_send or signing_in or file_is_gone or linked"`
Expected: FAIL.

- [x] **Step 3: Implement**

- In `flush()`, a code in `UNREACHED` sets `waiting` and the status in the first test. Any other refusal behaves as today (`error` with Retry, or `invalid`), and `reached()` retries an `error` once per reconnect.
- Add the code `no_upload`, which a lost upload answers (`src/aegis/attachments.py:93`), to the list that sets `invalid`, next to `table_policy` and `bad_params`. Otherwise a Send whose file is gone blocks its queue with no way out.
- `flushQueues(own)`: first `reached()` on this tab's open models; then each remaining row `own(row.key)` accepts, oldest first, whose lock is free **at once** (`ifAvailable`), through a model with no card that is closed at the end. A round in progress is awaited, not doubled.
- A row that ends up asking stores its `why`. It is in `asks` only when `why` changed, so a reconnect does not repeat the toast.
- If a row asks and this tab shows its page with an empty queue, that card's `refresh()` runs, so the card takes the row and shows the conflict.
- Toasts (`artifacts.js`): `Sent: <title>` for Sends accepted without their card on screen, and `<title> needs you: its answers were not sent` with the action `Open`, which goes to `#s=<key>`. An answer saved without a Send says nothing.
- A call that stalls: in `artifacts.js`, `markdown.state`, `markdown.save` and `markdown.send` call `drop()` when no reply came in `10000 + bytes / 4` ms, `bytes` being the length of the JSON sent. The size term keeps a slow link that is still moving a 256 KiB page from being cut in a loop. Clear the timer when the call settles.

- [x] **Step 4: Run the whole new file, `tests/test_artifact_delivery_browser.py` and `tests/test_artifact_offline_state_browser.py`.** Expected: PASS.

- [x] **Step 5: Commit** `feat(artifacts): send waiting answers when the server is reachable, on any screen (#1312)`

---

### Task 5: Answers for a closed page or an archived session

**Files:**
- Create: `src/aegis/client/js/markdown-unsent.js`
- Modify: `src/aegis/client/js/markdown-queue.js`, `src/aegis/client/js/artifacts.js`, `src/aegis/client/js/entries.js:2335-2338`, `src/aegis/client/css/client.css:1235`, `src/aegis/markdown_artifacts.py:423-428`
- Test: `tests/test_artifact_offline_open_browser.py`, `tests/test_artifact_revisions.py`

**Interfaces:**
- Consumes: rows and `why` from Task 4.
- Produces:
  - In `markdown-queue.js`: `unsentFor(key, id) -> Promise<row[]>` (rows, or this tab's model when `memory` is set) and `discardUnsent(qid) -> Promise`.
  - In `markdown-unsent.js`: `answersText(row) -> string` and `unsentPanel(row, { call, discard }) -> HTMLElement` with class `unsent`.
  - In `artifacts.js`: `unsentAnswers(card, id)`, which `entries.js` calls for a Markdown card that is not live.

- [x] **Step 1: Write the failing tests**

```python
async def test_an_accepted_send_is_answered_after_the_page_closed(world):
    # tests/test_artifact_revisions.py: send, artifact_close, the same nonce again:
    assert again["accepted"] is True
    # A nonce never seen still raises OpError with code "not_live".


def test_a_closed_page_offers_its_unsent_answers(server, browser):
    # Cut, fill "4", Send; the agent closes the page from another context; restore.
    panel = page.locator(".acard .unsent")
    expect(panel).to_contain_text("Not sent: the page was closed")
    expect(panel).to_contain_text('"qty": 4')
    assert panel.get_by_role("button").all_inner_texts() == ["Copy", "Send as message", "Discard"]
    panel.get_by_role("button", name="Send as message").click()
    expect(page.locator(".row.user", has_text='"qty": 4')).to_have_count(1)
    expect(panel).to_have_count(0)
    unqueued(page)


def test_an_archived_session_offers_its_unsent_answers(server, browser):
    # Cut, fill "4", archive from another context, restore at #fleet: the toast
    # asks; Open goes to #read=<key>; the panel says "the session is archived".
    # Send as message reopens the session and the message is in it.


def test_discard_is_the_only_way_to_drop_them_by_hand(server, browser):
    # Copy puts answersText on the clipboard and keeps the row, also after a
    # reload; Discard removes the panel and the row.


def test_a_send_that_arrived_is_not_offered_again(server, page):
    # Swallow the markdown.send reply and cut; close the page from another
    # context; restore: no .unsent, no row, one message (Review Focus 5).
```

- [x] **Step 2: Run them and see them fail**

Run: `uv run pytest -q tests/test_artifact_revisions.py -k accepted_send && uv run pytest -q tests/test_artifact_offline_open_browser.py -k "offers or discard or offered_again"`
Expected: FAIL; the server test with `not_live`.

- [x] **Step 3: Implement the server side**

In `markdown.send`, resolve with `reading=True`. If the page is not live, answer the stored receipt when that nonce was accepted for the same content, and raise `not_live` otherwise. Reuse `reserve`'s comparison, so a nonce that names other content is still `nonce_conflict`. Never reserve on a closed page.

- [x] **Step 4: Implement the client side**

- `flush()` maps `not_live` to `why: "closed"`, `archived` to `"archived"`, and `no_session` and `no_artifact` to `"missing"`. The row stays. Later rounds skip `closed` and `missing`, and try `archived` again, since the session may have been reopened.
- `answersText(row)`: a first line `Unsent answers from "<title>" (<id>, revision <n>):`, the response as indented JSON in a `json` fence (the whole state when it has no `response`), then each of the three files that differs from the confirmed one, whole, in a fence named after it. A queued attachment adds `An attached file was not included.`
- The panel shows its reason (`Not sent: the page was closed` / `the session is archived` / `the session no longer exists`), the text in a scrolling `pre`, and the three buttons. Without a session there is no `Send as message`, and while offline that button is marked `needs-net`.
- `Send as message` stores a `message_nonce` in the row first, so pressing again after a lost reply does not deliver twice. For `archived` it calls `session.reopen`. Then `session.send` with `{text, nonce}`, and the row is discarded only on success. A failure shows its message in the panel.
- Where the panel goes: on a closed card, after the `.done` line. In an archived session the entry still says `live`, so `markdownStage` draws the panel in the stage, or today's message when nothing waits. For `missing` there is no card: the toast's action opens it with `choose()` from `dialog.js`, once per page load until it is discarded.
- `changed()` redraws the panels of the cards on screen.

- [x] **Step 5: Run both files and `tests/test_artifact_history_browser.py`.** Expected: PASS.

- [x] **Step 6: Commit** `feat(artifacts): offer the answers a closed page could not take (#1312)`

---

### Task 6: Documents, proof and hand-over

**Files:**
- Modify: `DESIGN.md` ("The device keeps what it saw", "A page's state outlives the connection", the `markdown-card.js` paragraph), `src/aegis/help/artifacts.md` ("Edit and send", "Pages written with no connection"), `src/aegis/help/phone.md` ("Without a connection"), the spec's status line
- Create: `changelog.d/1312-artifact-offline-open.added.md`

- [x] **Step 1: Correct every sentence this change makes false**

- `help/artifacts.md`: "Keep the tab open until the save finishes. Reloading that tab recovers the queue." Say instead that answers and Sends wait on the device, also with the app closed, and describe the closed-page panel.
- `help/phone.md`: "A browser whose sign-in stops working forgets everything it kept." Add the exception, and say that a page with unsent answers stays readable on that device until they are sent or discarded.
- `help/phone.md`: which pages open offline: those opened before on this device, in one of the twenty sessions it keeps.
- `DESIGN.md`: the two new stores, one owner per queue (Web Locks) and why, write before send, what `clearDevice` keeps, and "in tab storage".
- Spec: status "part 1 implemented, part 2 proposed", and its English translation for the PR, as its first lines promise.

- [x] **Step 2: Run the gates for what changed**

Run: `make lint-docs && make changelog-check && uv run pytest -q tests/test_help_pages.py tests/test_labels.py tests/test_policy_names.py tests/test_artifact_revisions.py && uv run pytest -q tests/test_artifact_offline_open_browser.py`
Expected: all pass.

- [x] **Step 3: Exercise it against a fresh `aegis serve`** started after the last commit, at 1440 and 390 px: the saved copy, a waiting Send, a conflict after a reconnect, the closed-page panel and the archived one. Keep one screenshot of each for the PR.

- [x] **Step 4: Commit** `docs(artifacts): describe pages that open offline (#1312)`

- [x] **Step 5: Hand over, without pushing or merging**

- The branch is stacked on #1311. AGENTS.md forbids a PR on another PR's branch, so this one opens after #1311 merges, rebased on `origin/main`.
- Joining `udl/deploy` and the test on the person's own Android phone come before calling part 1 good. Both are the person's decision.
- Say in the PR that going back to an older build leaves the device store unused (the older code cannot open version 3) until the newer one returns. Nothing is deleted.
