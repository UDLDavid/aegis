# Videos inside artifact pages, playable offline: implementation plan (part 2 of #1312)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An agent puts video, audio and image files inside a Markdown artifact; the device downloads them by itself, plays them in the page with or without a connection, and removes them when they are no longer needed.

**Architecture:** Publishing copies each named file once into the existing sent-files store, so `/files`, `/via` and the host policy serve it with no new route, and the page's database lists the files of each revision. In the browser a DOM-free module, `markdown-media.js`, downloads them into two new stores of the device database and hands each one, as a `Blob`, to the page's frame when the frame asks for it. The frame makes its own `blob:` address. Cleanup works on those two stores only, so it cannot reach an answer.

**Tech Stack:** Python 3.13, SQLite, Starlette; plain ES modules, IndexedDB, Web Locks, BroadcastChannel; pytest with Playwright and headless Chromium. No new dependency.

**Spec:** `docs/superpowers/specs/2027-01-01-artifact-assets-design.html` (Spanish), "Segunda parte" under "Entrega". Part 1: `docs/superpowers/plans/2027-01-01-artifact-offline-open.md`; read its departures too.

## Global Constraints

- At most 20 MB per file, 200 MB per page and 500 files. MB is 1024 × 1024 bytes, as in `files.MAX_BYTES`. Sources stay at 256 KiB.
- A publish is refused with a clear error, and leaves nothing behind, if a named file is missing, is a symbolic link, is not of an accepted type or is over a limit.
- A new version does not duplicate what did not change. Changing a clip's content requires a new name.
- A clip counts only if it arrives whole and its SHA-256 matches. Each one plays as soon as it arrives.
- The frame's policy gains `media-src blob:` and `img-src blob:` and nothing else. It keeps its opaque origin and has no network access.
- A clip can be played full screen (the person's decision, 2027-01-01). The frame element gains `allow="fullscreen"`; its `sandbox` stays `allow-scripts` and the policy is as above.
- Clips are deleted when the server accepts a Send and nothing is pending; when the page is closed or the session archived; after 7 days without opening the page; and, over 300 MB in all, those of the page used longest ago. Deleted clips are not downloaded again until the person asks.
- Unsent answers are never deleted by any of this. A rejected browser token removes the clips and keeps the answers.
- The card always says how much space the page takes. If the device cannot store, the card says so and the page works with a connection.
- The device database goes to version 4 and creates every store that is missing.
- No emoji, no icon-like Unicode, no SVG written into a page. Every layout is checked at 1440 px and 390 px. Reference phone: Chrome on Android.
- Code, comments, docs and commits in English. Conventional commits, one per task, `git commit -- <paths>`, never amend.

**Before Task 1:** run `uv sync --python 3.13` in the worktree. The browser test files share no state, so run two at a time, side by side, and no more: they start real browsers.

## Review Focus

1. The agent adds clips to a page that already has answers: the answers stay. Today they are erased. (Task 1)
2. Clips are downloading over a slow link while the person answers: the answers are saved, and the socket is not dropped as stalled. (Task 5)
3. Someone reviews offline for more than a week, opening the page every day: the seven-day rule does not take the clips they are using. (Task 6)
4. A clip this device cannot decode: the card names it, and the other clips and the answers keep working. (Task 4)
5. File names with accents, spaces, `#` or `%`: they publish, download and play. (Tasks 1 and 4)

## What was measured (2027-01-01, Chromium 153; playback in both the headless shell the tests use and the full browser)

The frame under test was built as `artifact-runtime.js` builds it: `srcdoc`, `sandbox="allow-scripts"`, `default-src 'none'`.

| Question | Result |
|---|---|
| A `blob:` address made by the host | Fails in the frame: "Media load rejected by URL safety check" |
| A `Blob` posted to the frame, address made there | Video (H.264/AAC and WebM) plays and seeks; audio loads and seeks; images show |
| The same under today's policy, or by `http:` address | Blocked by `media-src` |
| `Range` | Not needed: seeking in a `blob:` address reads the local copy |
| The pilot page's real clips: 40 files, 40,049,341 bytes, largest 4.9 MB | All 40 stored, browser closed and reopened offline, all played and seeked in the frame |
| 200 blobs of 1 MB in IndexedDB | 3 s to write, 24 ms to list, 47 ms to delete 160 |
| SHA-256 of 20 MB | 165 ms |
| Device full | The transaction aborts with `QuotaExceededError`; smaller writes still work |
| A clip deleted while a page holds it | It goes on playing; its space is freed once no page holds it |
| 500 players loaded at once | Renderer at 1,044 MB. Loaded only near the screen: 546 MB |
| Three default `fetch` calls for one file | One reaches the server: the browser keeps a second copy of its own. `cache: "no-store"` keeps none |
| `document.fullscreenEnabled` in the frame | `false`; `true`, and `requestFullscreen()` succeeds with the origin still `null`, with `allow="fullscreen"` or `allowfullscreen` on the iframe |
| `compatible()` on both real pages, one `<video data-asset>` added inside a card | `False` on both: the answers would be reset |

Not measured: Chrome on Android itself (decoding, storage quota, eviction). Task 7's phone test covers it.

## The two real pages

Facts read from the server's state, without changing it:

| | `art-f801f92a` (pilot) | `art-5123694f` (27 cases) |
|---|---|---|
| Session | `calm-cerf-12`, open | `golden-cinco-temas`, archived and handed off to `calm-cerf-12` |
| Clips | 40, 40.0 MB, in three HTML files (53 MB as base64) | 46, 14.9 MB, in three HTML files |
| `<video>` in the page | none | none |
| Answers so far | none | none |

- **Neither works offline as sent.** The page itself opens offline once it has been opened on the phone with part 1 installed, but its clips live in other files that nothing keeps. Both must be republished with the clips inside.
- **The pilot** can be republished in the same card: `artifact_update` with its clips in `assets/`. It has no answers to lose.
- **The 27 cases** need a new artifact from `calm-cerf-12`: `session.reopen` refuses a handed-off session (`handed_off`, `registry.py`), so the old card can never take an answer.
- **Both fit.** The largest clip is a quarter of the file limit, and the two together are 55 MB of the 300 MB a device keeps.

## Where this plan departs from the spec, and why

- **Files are kept once per page, not once per session.** Closing a page can then delete its files without counting who else uses them. Two pages with the same clip store it twice.
- **Adding clips keeps answers only after a server change.** The spec says they are kept; `compatible()` erases them today. Task 1 makes it ignore elements with `data-asset`. A new wrapper element around a clip, or a change to `artifact.js`, still resets them, as for any other field change.
- **"Half-done downloads" need no cleanup on the device.** A clip is written only once it is whole. What is removed at start is clips no page claims.
- **The seven days count from `used_at`, not from the page copy's `opened_at`.** `opened_at` is not written when a page opens offline, and is written when a queue goes out with nobody looking.
- **The server keeps a page's replaced files until the page closes.** The 200 MB limit is per version, so a page whose clips are changed often can hold more on the server.
- **Clips play full screen.** The spec gives the frame only the two `blob:` sources. The person asked for full screen too (2027-01-01), so the iframe element also gains `allow="fullscreen"`. Neither the sandbox nor the policy changes for it.
- **Archiving deletes the server's copy for good.** Reopening the session brings the page back without its clips. The card says so and the agent has to publish them again. A handoff archives the old session by itself, so it deletes them too.

## File Structure

| File | Responsibility |
|---|---|
| `src/aegis/artifact_assets.py` (create) | A page's files on the server: checks, copies, the list per revision, deletion |
| `src/aegis/markdown_artifacts.py` (modify) | Publishes and lists files with the sources; `compatible()` ignores them |
| `src/aegis/artifact_ops.py`, `src/aegis/registry.py` (modify) | Prepare before a publish; delete on close and on archive |
| `src/aegis/client/js/devicestore.js` (modify) | Version 4: stores `mdclips` and `mdmedia` |
| `src/aegis/client/js/markdown-media.js` (create) | One page's clips on this device: download, hand over, remove, sweep. No DOM |
| `src/aegis/client/js/markdown-bootstrap.js`, `artifact-runtime.js` (modify) | The frame's side: ask for a clip near the screen, make its address |
| `src/aegis/client/js/markdown-card.js`, `client.css` (modify) | The media line and its buttons |
| `src/aegis/client/js/markdown-queue.js`, `artifacts.js`, `app.js`, `entries.js` (modify) | Carry the list with the page copy; wire reconnect, Send, close, archive |
| `tests/fixtures/clip.mp4` (create) | 1 s, 160 × 120, H.264, about 5 KB |
| `tests/test_artifact_assets.py`, `tests/test_artifact_media_browser.py` (create) | Every test of this plan |

**Slices for workers:** A = Tasks 1-2 (server). B = Tasks 3-5 (download and play). C = Tasks 6-7 (cleanup, documents, proof). In that order, one at a time.

---

### Task 1: An agent publishes files with a page

**Files:**
- Create: `src/aegis/artifact_assets.py`, `tests/fixtures/clip.mp4`, `tests/test_artifact_assets.py`
- Modify: `src/aegis/markdown_artifacts.py` (`draft`, `database`, `snapshot`, `compatible`, `publish`), `src/aegis/artifact_ops.py` (`send`, `update`)

**Interfaces:**
- Produces, from `artifact_assets.py`:
  - `MAX_FILE = 20 * 1024 * 1024`, `MAX_PAGE = 200 * 1024 * 1024`, `MAX_FILES = 500`
  - `TYPES: dict[str, str]`, lower-case suffix to MIME type: `.mp4 .m4v .webm .mov .ogv .mp3 .m4a .ogg .opus .wav .flac .aac .png .jpg .jpeg .gif .webp .avif .svg`
  - `folder(session, a) -> Path`: `assets/` inside the draft folder
  - `prepare(session, a, md: str, js: str) -> Prepared`: checks, hashes and copies what is new. Blocking; called through `asyncio.to_thread`. `Prepared` has `rows: list[dict]` (`name, sha256, size, type, file_id, stored`), `new: list[str]` (file ids copied now) and `unused: list[str]`
  - `discard(state_root, prepared)`: removes the copies in `new`
  - `record(db, revision, rows)`, `inherit(db, base, revision)`, `listing(state_root, db, revision) -> list[dict]`
- Produces on the wire: `markdown.read` and `artifact_read` carry `assets: [{name, size, sha256, type, url}]`, in the page's order. `url` is `files.url(...)`, or `null` when the server no longer has the file. The key is absent when the page has no files, so today's exact comparisons still hold.
- `artifact_create` also answers `assets`, the folder's absolute path. `artifact_send` and `artifact_update` also answer `assets: {count, bytes, unused}` when there are any.

- [x] **Step 1: Make the fixture**

```bash
ffmpeg -f lavfi -i testsrc=size=160x120:rate=10:duration=1 -c:v libx264 -pix_fmt yuv420p -movflags +faststart tests/fixtures/clip.mp4
```

`clip(n, size=0) -> bytes` in `tests/test_artifact_assets.py` returns it followed by an MP4 `free` box holding `n` and `size` zero bytes: different contents and sizes that all play (measured).

- [x] **Step 2: Write the failing tests**

They use `world`, `turn`, `mcp` and `ok` as `tests/test_artifact_revisions.py` does.

```python
VIDEO = '<video data-asset="{}" controls playsinline></video>'

async def test_a_page_lists_its_files_in_order(world):
    # assets/ holds "b.mp4", "vídeo 1 #2 50%.mp4" and "left.mp4"; the page names
    # the accented one first, then b.mp4.
    assert sent["assets"] == {"count": 2, "bytes": total, "unused": ["left.mp4"]}
    read = await call("markdown.read", ref)
    assert [f["name"] for f in read["assets"]] == ["vídeo 1 #2 50%.mp4", "b.mp4"]
    assert read["assets"][1]["sha256"] == hashlib.sha256(clip(2)).hexdigest()
    # GET each url through the app: 200 and the same bytes.

@pytest.mark.parametrize("case, code", [
    ("missing", "no_asset"), ("symlink", "bad_asset"), ("folder_symlink", "bad_asset"),
    ("directory", "bad_asset"), ("sub/a.mp4", "bad_asset"), ("notes.txt", "asset_type"),
    ("one byte over 20 MB", "asset_too_large"), ("over 200 MB", "assets_too_large"),
    ("501 files", "too_many_assets"),
])
async def test_a_refused_file_publishes_nothing(world, case, code):
    # Sparse files (truncate) for the sizes. The answer names the file and the limit.
    assert code in answer and name in answer
    assert listdir(state / "files") == before  # and the page is still a draft

async def test_a_new_version_copies_only_what_changed(world):
    # r1: a, b. r2: a, c.
    assert url(r2, "a.mp4") == url(r1, "a.mp4")
    assert len(new_folders) == 1
    # A person's markdown.save on r2 keeps the same list in r3.

async def test_changed_content_needs_a_new_name(world):
    # r2 with other bytes under "a.mp4": asset_changed, and r1 is still current.

async def test_a_conflict_leaves_no_copies(world):
    # artifact_update on an old base with a new clip: error conflict, files unchanged.

def test_adding_a_clip_keeps_the_answers():
    # compatible(old, new) is True with VIDEO added inside a card before .opts, as
    # its own block, and removed again; False when a <input> is added with it.
```

- [x] **Step 3: Run them and see them fail**

Run: `uv run pytest -q tests/test_artifact_assets.py`
Expected: FAIL.

- [x] **Step 4: Implement**

- **Which files:** every `data-asset` of a `video`, `audio` or `img` element in the Markdown, in document order, parsed as `compatible()` parses it, so a fenced example does not count. Then the files in the folder whose name appears in `artifact.js`. The rest of the folder is `unused` and is not published.
- **Names:** one path component, not starting with a dot, at most 120 characters.
- **Table:** `assets (revision, position, name, sha256, size, type, file_id, stored, PRIMARY KEY (revision, name))`, created in `database()`. `stored` is the name the copy has in the files store, since two names with the same content share one copy.
- **Copies:** `files.store(state_root, path, log_id=session.log_id)`. A fingerprint the page already has reuses its `file_id` if that file still exists, and is copied again if it does not.
- **Changed content:** the same name with another fingerprint in any earlier revision is refused.
- **Order:** `prepare` runs in a thread before `publish`, which records the rows in the revision's own transaction. On a conflict or any exception, `discard`. Hash and copy never run on the event loop.
- A person's save calls `inherit` and never checks names: nothing about a file may block an edit.
- `compatible()` drops elements with `data-asset`, wherever they are, and keeps the text after them.

- [x] **Step 5: Run them and see them pass**, with `tests/test_artifact_revisions.py`, `tests/test_artifacts_e2e.py` and `tests/test_artifact_bridge_browser.py -k stable_fields`.

- [x] **Step 6: Commit** `feat(artifacts): publish video, audio and image files with a page (#1312)`

---

### Task 2: The server deletes a page's files when it ends

**Files:**
- Modify: `src/aegis/artifact_assets.py`, `src/aegis/artifact_ops.py` (`close`), `src/aegis/registry.py` (`close`)
- Test: `tests/test_artifact_assets.py`

**Interfaces:**
- Produces: `drop(state_root, drafts: Path, log_id, artifact_id)` and `drop_session(state_root, drafts: Path, log_id)`. Both remove `files/<file_id>`, `file-sessions/<file_id>` and the draft's `assets/` folder, keep the table's rows, and never raise for a file already gone.

- [x] **Step 1: Write the failing tests**

```python
async def test_closing_a_page_deletes_its_files(world):
    # Two pages with one clip each, plus a file_send of the same clip. Close the first:
    assert get(first_url).status_code == 404
    assert get(second_url).status_code == 200 and get(sent_url).status_code == 200
    assert not (draft / "assets").exists() and (draft / "artifact.md").exists()

async def test_archiving_deletes_them_and_reopening_says_so(world):
    # Archive, reopen: markdown.read works and its asset has url None.
    # The agent puts the clip back and publishes r2: the url is served again.

async def test_a_failed_delete_does_not_stop_an_archive(world, monkeypatch):
    # drop_session raises OSError: the session is archived and the error is logged.
```

- [x] **Step 2: Run them and see them fail.** Run: `uv run pytest -q tests/test_artifact_assets.py -k "closing or archiving or failed_delete"`

- [x] **Step 3: Implement.** `artifact.close` calls `drop` in a thread once the close is recorded. `Registry.close` calls `drop_session` in a thread after it has published the archive row, inside `try` with `log.exception`. A handoff archives through the same function, so it needs nothing of its own.

- [x] **Step 4: Run the whole file and `tests/test_artifacts_e2e.py`.** Expected: PASS.

- [x] **Step 5: Commit** `feat(artifacts): delete a page's files when it closes or its session is archived (#1312)`

---

### Task 3: The device store holds clips

**Files:**
- Modify: `src/aegis/client/js/devicestore.js`
- Create: `tests/test_artifact_media_browser.py`

**Interfaces:**
- Produces, none ever rejecting:
  - Store `mdclips`, key `<page>\n<sha256>`, index `page`: `{key, id, page, sha256, name, size, blob}`
  - Store `mdmedia`, key `<page>`: `{key, id, page, title, want: [sha256], gone: [sha256], why, used_at}`. `why` is `""`, `"sent"`, `"person"`, `"age"` or `"space"`
  - `mdMediaOpen(key, id, {title, want}) -> Promise<row|null>`: creates or updates the row, sets `used_at`, keeps in `gone` only what is still in `want`, and deletes the page's clips that `want` no longer has
  - `mdClipPut(key, id, {sha256, name, size, blob}) -> Promise<"kept"|"unwanted"|"refused">`: one transaction over both stores; `unwanted` when the row is gone or the clip is not in `want` or is in `gone`; `refused` when the device will not store it
  - `mdClipsFor(key, id) -> Promise<clip[]>`, `mdMediaAll() -> Promise<(row & {bytes})[]>`, oldest `used_at` first
  - `mdMediaDrop(key, id, why) -> Promise`: deletes the page's clips and, in the same transaction, sets `gone = want` and `why`; `why` null deletes the row too
  - `mdMediaAgain(key, id) -> Promise`: empties `gone` and `why`

- [x] **Step 1: Write the failing tests**

```python
def test_a_version_3_database_gains_the_clip_stores(server, page):
    # A version 3 database made by hand with one mdqueue row: after the upgrade the
    # row is there and mdClipPut answers "kept".

def test_a_clip_nobody_wants_is_not_stored(server, page):
    # No row: "unwanted". Dropped while it was downloading: "unwanted", and no clip.

def test_a_refused_token_removes_clips_and_keeps_answers(server, page):
    # clearDevice(): mdclips and mdmedia empty, mdqueue kept.

def test_a_full_device_answers_refused(server, page):
    # CDP Storage.overrideQuotaForOrigin below the clip's size: "refused", and
    # mdQueuePut still answers true.
```

- [x] **Step 2: Run them and see them fail.** Run: `uv run pytest -q tests/test_artifact_media_browser.py`

- [x] **Step 3: Implement.** `VERSION = 4`. `run()` accepts a list of stores. `clearDevice` also clears `mdclips` and `mdmedia`. Update the module's head comment.

- [x] **Step 4: Run them and see them pass**, with `tests/test_artifact_offline_open_browser.py -k "database or refused_token or blocking_tab or fifty"`.

- [x] **Step 5: Commit** `feat(client): keep a page's clips on the device (#1312)`

---

### Task 4: Clips download and play in the page

**Files:**
- Create: `src/aegis/client/js/markdown-media.js`
- Modify: `markdown-bootstrap.js`, `artifact-runtime.js:13`, `markdown-card.js`, `markdown-queue.js` (`open`, `keepCopy`, `clash`, `reached`), `artifacts.js` (`setup`), `app.js` (its `artifacts.setup` call), `src/aegis/client/css/client.css`
- Test: `tests/test_artifact_media_browser.py`

**Interfaces:**
- Consumes: Task 1's `assets`, Task 3's accessors.
- Produces, from `markdown-media.js`:
  - `setupMedia({ base })`: `base(key) -> string` is `""` or `/via/<server>`
  - `openMedia(key, id, title, assets) -> Media|null`: null without files. One per page and tab, shared by card, viewer and pane
  - `Media`: `status: {state, done, total, bytes, of, held, failed: [name]}` with `state` one of `loading`, `waiting`, `ready`, `deleted`, `missing`, `unkept`; `why`; `take(name) -> Promise<Blob|null>` (moves the clip to the front of the queue and resolves when it arrives; null for a name the page does not list or the server no longer has); `listen(fn) -> stop`; `again()`; `remove()`
- `Model.assets`: the list of the page as last read. `keepCopy` stores it, so the page copy has it offline.
- The frame element of `interactive()` (`artifact-runtime.js`) gains `allow="fullscreen"`, set before `srcdoc`. `sandbox` stays `allow-scripts`, with no `allow-same-origin`.
- Frame protocol: frame to host `{capability, action: "asset", name}` and `{capability, action: "asset-error", name}`; host to frame `{action: "asset", name, blob}`, with `blob` null when there is none.

- [x] **Step 1: Write the failing tests**

`media(pg, srv, clips: dict[str, bytes], md=None)` creates and publishes a page with one `VIDEO` per clip. `plays(pg, name)` runs in the frame: it mutes and plays the element, waits until `currentTime > 0`, seeks to 0.5 and waits for `seeked`.

```python
def test_clips_download_by_themselves_and_play(server, page):
    # Three clips, one named "vídeo 1 #2 50%.mp4" (Review Focus 5):
    expect(page.locator(".markdown-media")).to_contain_text("Media on this device · 3.0 MB")
    for name in clips: plays(page, name)

def test_a_clip_plays_before_the_rest_arrive(server, page):
    # Route the other downloads and hold them: the first plays, and the line says
    # "Media: 1 of 3 · 1.0 of 3.0 MB".

def test_a_damaged_clip_is_not_kept(server, page):
    # A route answers one clip cut short, then with one byte changed: neither is
    # stored; answered whole, it is, and it plays.

def test_a_clip_that_cannot_be_decoded_is_named(server, page):
    # "bad.mp4" holds 1000 zero bytes (Review Focus 4):
    expect(line).to_contain_text("bad.mp4 cannot be played on this device")
    # The other clip plays, and an answer is saved.

def test_only_clips_near_the_screen_are_loaded(server, page):
    # 60 clips: fewer than 15 elements have a src; scrolled to the end, the last plays.

def test_an_element_added_by_the_script_gets_its_clip(server, page):
    # artifact.js creates <video data-asset="b.mp4"> after a click.

def test_the_frame_still_has_no_network(server, page):
    # In the frame, fetch(), an <img> and a <video> with this server's http address
    # all fail; the CSP meta holds exactly the two new sources.

def test_a_clip_plays_full_screen(server, page):
    # In the frame, a click on a button the page's script made calls
    # requestFullscreen() on the clip (it needs a user gesture): it resolves,
    # document.fullscreenElement is the video, it plays, and exitFullscreen() returns.
    # self.origin is still "null"; the iframe's sandbox is exactly "allow-scripts"
    # and its allow is "fullscreen".

def test_a_linked_servers_clips_come_through_it(linked, browser):
    # A page on beta seen from alpha: its requests start with /via/beta/files/.
```

- [x] **Step 2: Run them and see them fail.** Run: `uv run pytest -q tests/test_artifact_media_browser.py -k "clip or frame"`

- [x] **Step 3: Implement**

- **Policy:** `img-src data: blob:; media-src blob:`.
- **Full screen:** `frame.allow = "fullscreen"` in `interactive()`, before `srcdoc` is set (the permission is read when the frame loads). The native controls of `<video controls>` then show their full-screen button; the page writes nothing for it. Redrawing the media line must not move or rebuild the frame, which would end full screen.
- **In the frame** (`bootstrap` stays self-contained; it is serialized): an `IntersectionObserver` with `rootMargin: "200% 0px"` asks once for each `video`, `audio` or `img` with `data-asset`; a `MutationObserver` adds the ones the script creates. On a blob, set `src` to `URL.createObjectURL(blob)`. `data-asset-state` is `waiting`, `ready` or `missing`, and a style placed before the author's gives the first and last a dashed outline and a minimum height of 48 px. Never detach: 500 elements loaded near the screen only are within what was measured.
- **Download:** wait for the page copy to be stored, then `mdMediaOpen`, then three lanes in the page's order with `fetch(base + url, { cache: "no-store" })`. Read the body by chunks for the progress, check size and SHA-256, then `mdClipPut`.
- **One tab downloads:** hold the Web Lock `aegis.media.<page>`; announce each stored clip on `BroadcastChannel` `aegis.media`, and list what is stored again after taking the lock.
- **A device that refuses:** `state = "unkept"`; from then on only clips the frame asks for are downloaded, held in memory.
- **The line** is a `div.markdown-media` with `role="status"` under the toolbar, redrawn at most four times a second. Sizes: one decimal under 10 MB, none above. Copy:

| State | Text | Button |
|---|---|---|
| loading | `Media: 34 of 244 · 12 of 45 MB` | `Delete from this device` |
| waiting | the same, then ` · goes on when the connection is back` | `Delete from this device` |
| ready | `Media on this device · 45 MB` | `Delete from this device` |
| deleted | `Media deleted from this device` + reason + ` · 45 MB to download` | `Download again` |
| missing | `The server no longer has this page's media. Ask the agent to publish it again.` | none |
| unkept | `This device cannot keep the media. It plays while you are connected.` | none |

`deleted` shows when a clip is in `gone` and nothing is left to download. A new version's new clips still download by themselves; the ones in `gone` wait for the button.

Reasons: ` after your Send`, ` after 7 days without opening it`, ` to make room`, and nothing for the person's own.

- [x] **Step 4: Run them and see them pass**, with `tests/test_artifact_bridge_browser.py`, `tests/test_markdown_conflicts_browser.py` and `tests/test_markdown_layout_browser.py`.

- [x] **Step 5: Commit** `feat(artifacts): play a page's clips from the device (#1312)`

---

### Task 5: Clips survive cuts, closed apps and slow links

**Files:**
- Modify: `markdown-media.js`, `artifacts.js` (`queueCall`, `flushMarkdown`), `markdown-card.js`
- Test: `tests/test_artifact_media_browser.py`

**Interfaces:**
- Consumes: `Media`, `artifacts.flushMarkdown(own)`.
- Produces: `resumeMedia(own)`, called at the start of `flushMarkdown`; `movedAt() -> number`, when the last clip byte arrived.

- [x] **Step 1: Write the failing tests**

`Net` cuts only the socket; here `context.set_offline(True)` cuts the downloads too.

```python
def test_clips_play_offline_after_the_app_was_closed(server, browser):
    # Ready; wait_for_device_copy; close the tab; server.stop(). In a new tab every
    # clip plays and an answer is queued. server.start(): the answer arrives.

def test_a_cut_download_goes_on_with_what_is_missing(server, browser):
    # Cut after 2 of 5 clips: "2 of 5 … goes on when the connection is back". Both
    # play. Restored, on another screen: 5 stored, and the 2 kept were not requested
    # again.

def test_a_download_that_stalls_is_tried_again(server, page):
    # A route that never answers one clip: the others arrive, and after 30 s without
    # a byte that one is requested again.

def test_answers_are_saved_while_clips_download_slowly(server, page):
    # CDP Network.emulateNetworkConditions at 50 KB/s and one 1 MB clip; the reply to
    # markdown.state is held 12 s (Review Focus 2): one socket all along, "Saved r1".
    # With no clip moving, the same wait still drops the socket, as in part 1.

def test_two_tabs_download_once(server, browser):
    # Two tabs of one context on the same page: one request per clip, and both play.

def test_a_new_version_downloads_only_what_changed(server, browser):
    # r2 drops a, keeps b, adds c: only c is requested, and a is gone from mdclips.
```

- [x] **Step 2: Run them and see them fail.** Run: `uv run pytest -q tests/test_artifact_media_browser.py -k "offline or cut or stalls or slowly or two_tabs or new_version"`

- [x] **Step 3: Implement**

- A download with no byte for 30 s is aborted. A failed clip goes to the end of the queue; when a round ends with failures, the next starts on `resumeMedia` or 15 s later while the server is reachable.
- A 404 marks that clip missing and is not retried until the page is read again.
- A download goes on while the tab lives, whatever screen it shows.
- `queueCall`'s stall timer, when it fires: if a clip byte arrived in the last 5 s and the call has waited less than 60 s, it waits another 5 s instead of dropping the socket. A link that is delivering clips is slow, not dead.
- The first stored clip asks for persistent storage, once per page load, as the queue does.

- [x] **Step 4: Run the whole file, and `tests/test_artifact_offline_open_browser.py -k "stalled or slow"`.** Expected: PASS.

- [x] **Step 5: Commit** `feat(artifacts): resume a page's clips and keep answers first on a slow link (#1312)`

---

### Task 6: The device cleans up by itself

**Files:**
- Modify: `markdown-media.js`, `markdown-queue.js` (`setupQueues`, `drain`), `artifacts.js`, `app.js` (`sessionHandlers`), `entries.js` (the closed card)
- Test: `tests/test_artifact_media_browser.py`

**Interfaces:**
- Produces:
  - `setupQueues` takes `accepted(key, id)`, called when `drain` ends with a Send accepted, nothing pending, and no other row of the page on the device
  - `dropMedia(key, id, why)`: stops its downloads, calls `mdMediaDrop`, tells the other tabs over `aegis.media`
  - `sweepMedia()`: once per page load, before the first download. `KEEP_MS = 7 * 24 * 3600 * 1000`, `KEEP_BYTES = 300 * 1024 * 1024`
  - `artifacts.sessionsChanged(own, has)`: drops the media of every page whose session `own` accepts and `has` does not

- [x] **Step 1: Write the failing tests**

Ages and totals are made by writing rows with an old `used_at`, or a large `size` beside a small blob: the rules read those fields.

```python
def test_an_accepted_send_deletes_the_clips(server, page):
    expect(line).to_contain_text("Media deleted from this device after your Send")
    # A reload requests no clip. "Download again" does, and they play.

def test_a_send_with_answers_still_waiting_keeps_them(server, browser):
    # Another tab's row for the page is on the device: the clips stay.

def test_a_send_that_goes_out_from_the_fleet_deletes_them(server, browser):
    # Send pressed offline, tab closed, restored at #fleet: after the toast
    # "Sent: Report", mdclips is empty without opening the page.

def test_closing_the_page_or_archiving_deletes_them(server, browser, how):
    # how: "close" with the card on screen; "archive" from another context while this
    # device was away. Unsent answers are still offered afterwards.

def test_seven_days_unopened_deletes_and_offline_use_counts(server, browser):
    # used_at 8 days ago: gone at start. Opened offline a day ago, with the page
    # copy's opened_at 9 days old: kept (Review Focus 3).

def test_over_300_mb_the_page_used_longest_ago_goes(server, page):
    # Pages of 150, 120 and, on opening, 60 MB: only the first loses its clips.
    # The page being opened never does.

def test_clips_no_page_claims_go_at_start(server, page):
    # One clip with no mdmedia row and one outside its row's `want`: both are gone
    # after a reload, and a claimed clip is still there.

def test_delete_from_this_device_stops_the_download(server, browser):
    # Pressed at 1 of 3 in one of two tabs: both say deleted, nothing is stored later.

def test_no_cleanup_touches_an_answer(server, browser):
    # Each rule in turn with a queued answer: mdQueueAll is the same before and after.
```

- [x] **Step 2: Run them and see them fail.** Run: `uv run pytest -q tests/test_artifact_media_browser.py -k "delete or keeps or seven or over_300 or claims or cleanup"`

- [x] **Step 3: Implement**

- `sweepMedia`: clips with no `mdmedia` row, or not in its `want`, then pages past `KEEP_MS`. A page open in this tab is never swept.
- Space: before a page's first download, add what it wants to what the others hold, and `dropMedia(..., "space")` from the oldest `used_at` until it fits.
- `mdMediaOpen` runs on every mount, offline too, so `used_at` is the last time the person opened the page.
- Archive: a `sessions` snapshot, or a `remove` patch, calls `sessionsChanged`. Close: drawing a Markdown card that is not live calls `dropMedia(key, id, null)`.
- After a Send the page on screen keeps playing what it holds. The device gets the space back when the page is left.

- [x] **Step 4: Run the whole file, then `tests/test_artifact_offline_open_browser.py` and `tests/test_artifact_delivery_browser.py` side by side.** Expected: PASS.

- [x] **Step 5: Commit** `feat(artifacts): remove a page's clips when they are no longer needed (#1312)`

---

### Task 7: Documents, proof and hand-over

**Files:**
- Modify: `src/aegis/mcp.py` (`ARTIFACTS`) and its hashes in `tests/test_mcp_primer.py`, the docstrings of `artifact_create` and `artifact_send`, `src/aegis/help/artifacts.md` (new section "Videos, audio and images in a page"), `src/aegis/help/phone.md`, `DESIGN.md`, the spec, `tests/test_live.py`
- Create: `changelog.d/1312-artifact-videos.added.md`

- [x] **Step 1: Write what changed**

- **Agents:** put files in the folder `assets` names, write `<video data-asset="clip01.mp4" controls playsinline>`, then publish; the limits; a new name for new content; H.264 with AAC in MP4 plays everywhere; adding clips keeps the answers if `artifact.js` and the fields stay the same and no wrapper is added; a page published before this is updated by making `assets/` beside its `artifact.md`.
- **People:** that a clip plays full screen from its own controls, the media line, when clips are deleted, and that a Send deletes them, so send when finished.
- **Spec:** status "implemented", the departures above, and its English translation for the PR.

- [x] **Step 2: Add the live case** `test_real_claude_publishes_a_clip` to `tests/test_live.py`: asked for a page that shows a given MP4, the real agent publishes one whose `markdown.read` lists it. Run it alone with `-k`.

- [x] **Step 3: Run the gates for what changed**

Run: `make lint-docs && make changelog-check && uv run pytest -q tests/test_help_pages.py tests/test_labels.py tests/test_mcp_primer.py tests/test_artifact_assets.py`
Expected: all pass.

- [x] **Step 4: Rehearse the real case** on a fresh server through `aegis-dev` (`know-how/smoke-testing.md`), never the person's own. Copy the pilot's source and its 40 clips out of `~/.aegis/state`, reading only. Publish them as one page; at 390 px let it download, stop the server, close the browser, reopen, play all 40, answer all 27, start the server, and read the 27 answers in the agent's message. Screenshots at 1440 and 390 px of: downloading, waiting, ready, deleted after a Send, and a device that cannot store.

- [x] **Step 5: Commit** `docs(artifacts): describe videos inside a page (#1312)`

- [ ] **Step 6: Hand over, without pushing, merging or deploying**

- The branch is stacked on part 1. Its PR opens after part 1 merges, rebased on `origin/main`. Joining `udl/deploy` and installing are the person's decision.
- **After it is installed**, tell `calm-cerf-12` with `peer_handoff`: videos go inside the page, up to 20 MB each, 200 MB and 500 files a page; republish `art-f801f92a` with `artifact_update`, and the 27 cases as a new artifact.
- **Part 2 is good when the person has done this on their phone:** open each page with a connection until it says "Media on this device", turn on airplane mode, close and reopen aegis, watch and answer, turn airplane mode off, and see the Send arrive.
- Going back to an older build leaves the device store unused until the newer one returns, as in part 1.

## Departures found while building Tasks 3-5

- **The frame's `IntersectionObserver` names its root (`root: document`).** Measured: with the implicit root a sandboxed frame gets no `rootMargin`.
- **A deleted clip's `take` stays pending**, so the frame shows it waiting and it plays as soon as the person presses `Download again`, with no reload.
- **The media line also says `N MB on this device`, with the delete button,** in the deleted, missing and unkept states when clips are stored, so the card always says what the page takes.
- **Beyond the listed interface:** `openMedia` takes a fifth argument, `after`; `Media` has `synced`, `broken(name)`, `resume()`, `stop()` and `heard()`; `setupMedia` also takes `reachable(key)`; `devicestore.js` has `mdClipGet`.
- **The list a model holds is `undefined`, not empty, when this device does not know it** (a copy kept before pages had files); only an empty list removes clips.
- **A 404 is asked for again only when the page is next shown or its list changes.**
- **A clip whose server copy is damaged is downloaded again every 15 s** while the tab lives; there is no backoff.
- **In a second tab the line counts stored clips only:** it shows no bytes in flight and does not hear the downloading tab's failures.

## Departures found while building Tasks 6-7

- **`dropMedia` marks the row before it stops the downloads**, and a tab that gets a page's download reads the row first. In the other order the tab waiting for the Web Lock fetched the same clips again before it heard of the deletion.
- **The seven days and the space rule take only pages that hold bytes,** so a page whose clips never arrived is not marked as deleted.
- **The space check runs at the start of every download round,** under the page's lock, not only before the first.
- **The sweep runs when the app starts,** before any page is on screen: opening the app straight on a page unused for 8 days finds its clips gone.
- **A page closed or archived is forgotten in every tab** (`forgotten` on `aegis.media`), not only dropped, or a tab still downloading it would bring its row back.
- **On a device that stores nothing, a cleanup changes nothing:** its clips go on coming into memory. Without this a Send left the not yet loaded clips waiting, with no button to get them.
- **`Send as message` deletes no clips.** Only a Send accepted from the page's own queue does.
- **A message written offline takes the room of clips,** as an answer does (`outboxAppend`); appends and discards of one draft now go one at a time.
- **Beyond the listed interface:** `devicestore.js` has `mdMediaGet` and `mdMediaSweep`; `artifacts.js` has `forgetMedia`.
- **`test_real_claude_publishes_a_clip`, like every live case here, needs a signed-in claude,** which `tests/conftest.py` hides: on the VPS it was run once with `CLAUDE_CONFIG_DIR` removed for the run.
- **The rehearsal ran `aegis serve` straight from the worktree** with the fake claude publishing, not through `aegis-dev`, and covered both real pages: 40 of 40 and 46 of 46 clips played with the server stopped and the browser reopened, and all 27 answers of each arrived on return.

## Departures found in review

- **The space rule runs once the server answers a clip of the round,** not at its start: offline it deleted another page's clips for ones that could not come.
- **A use is not only an opening.** `take` and any change of the screen's visibility write `used_at`, at most once a minute (`mdMediaUsed`): a tab left open for a week looked unused to the sweep of a reload or of another tab.
- **A page closed unseen is asked about** with `markdown.read` when its server's sessions arrive (`sessionsChanged`), for each page with clips stored.

## Left out on purpose

- **Resuming inside a clip.** A cut clip starts again; the spec resumes per clip.
- **Converting videos**, a poster while a clip downloads, and a setting for mobile data.
- **Sending parked answers from a handed-off session.** "Send as message" calls `session.reopen`, which refuses it. It is a gap of part 1 and deserves its own issue.
