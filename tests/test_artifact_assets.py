"""The files an artifact page publishes with it (#1312): video, audio and images
in the draft's ``assets/`` folder."""

import asyncio
import hashlib
import struct
import threading
from pathlib import Path

import httpx
import pytest

from aegis.markdown_artifacts import compatible
from aegis.ops import Caller, OpError

from .conftest import until
from .test_agents import mcp, turn
from .test_artifacts_e2e import arts, ok, world  # noqa: F401

CLIP = (Path(__file__).parent / "fixtures" / "clip.mp4").read_bytes()
MB = 1024 * 1024
VIDEO = '<video data-asset="{}" controls playsinline></video>'


def clip(n: int, size: int = 0) -> bytes:
    """The fixture followed by an MP4 ``free`` box holding ``n`` and ``size``
    zero bytes: different contents and sizes that all play."""
    box = struct.pack(">I4sI", 12 + size, b"free", n) + bytes(size)
    return CLIP + box


def page(*names: str) -> str:
    return "# Report\n\n" + "\n\n".join(VIDEO.format(n) for n in names) + "\n"


async def new_page(w):
    a = await w.spawn()
    made = ok(await turn(a, mcp("artifact_create", title="Report", format="markdown")))
    return a, made


def folder(made) -> Path:
    path = Path(made["assets"])
    path.mkdir(exist_ok=True)
    return path


def write(made, md: str, **files: bytes) -> None:
    Path(made["paths"]["md"]).write_text(md)
    for name, data in files.items():
        (folder(made) / f"{name}.mp4").write_bytes(data)


def stored(w) -> set[str]:
    root = w.app.roots.state_root / "files"
    return {p.name for p in root.iterdir()} if root.is_dir() else set()


def caller(w, a, made):
    ref = dict(log_id=a.log_id, artifact_id=made["id"])

    async def call(op, **params):
        return await w.app.registry.call(op, ref | params, Caller("user"))

    return call


async def get(w, url: str) -> httpx.Response:
    async with httpx.AsyncClient() as client:
        return await client.get(w.base + url)


async def test_a_page_lists_its_files_in_order(world):  # noqa: F811
    a, made = await new_page(world)
    assets = Path(made["assets"])
    assert assets.is_absolute() and assets.name == "assets" and assets.is_dir()
    odd = "vídeo 1 #2 50%.mp4"
    contents = {odd: clip(1), "b.mp4": clip(2), "left.mp4": clip(3)}
    for name, data in contents.items():
        (assets / name).write_bytes(data)
    # A fenced example names nothing.
    Path(made["paths"]["md"]).write_text(
        page(odd, "b.mp4", odd) + "\n```html\n" + VIDEO.format("left.mp4") + "\n```\n"
    )
    sent = ok(await turn(a, mcp("artifact_send", id=made["id"], revision=0)))
    total = len(clip(1)) + len(clip(2))
    assert sent["assets"] == {"count": 2, "bytes": total, "unused": ["left.mp4"]}
    read = await caller(world, a, made)("markdown.read")
    assert [f["name"] for f in read["assets"]] == [odd, "b.mp4"]
    assert read["assets"][1]["sha256"] == hashlib.sha256(clip(2)).hexdigest()
    assert read["assets"][1]["size"] == len(clip(2))
    assert read["assets"][1]["type"] == "video/mp4"
    for f in read["assets"]:
        r = await get(world, f["url"])
        assert r.status_code == 200 and r.content == contents[f["name"]]
    agent = ok(await turn(a, mcp("artifact_read", id=made["id"])))
    assert agent["assets"] == read["assets"]


async def test_a_file_the_script_names_is_published(world):  # noqa: F811
    a, made = await new_page(world)
    write(made, page("b.mp4"), b=clip(2), c=clip(3))
    Path(made["paths"]["js"]).write_text('const next = "c.mp4";\n')
    ok(await turn(a, mcp("artifact_send", id=made["id"], revision=0)))
    read = await caller(world, a, made)("markdown.read")
    assert [f["name"] for f in read["assets"]] == ["b.mp4", "c.mp4"]


async def test_a_clip_only_the_script_names_is_not_dropped_silently(world):  # noqa: F811
    a, made = await new_page(world)
    write(made, "# Report\n", a=clip(1))
    Path(made["paths"]["js"]).write_text('const first = "a.mp4";\n')
    ok(await turn(a, mcp("artifact_send", id=made["id"], revision=0)))
    # A closed page or an archived session leaves no assets/ folder.
    await end(world, "session.close", a.log_id)
    await end(world, "session.reopen", a.log_id)
    a = world.session(a.log_id)
    call = caller(world, a, made)

    answer = await turn(a, mcp("artifact_update", id=made["id"], revision=1))

    assert "no_asset" in answer and "a.mp4" in answer
    assert (await call("markdown.read"))["revision"] == 1
    write(made, "# Report\n", a=clip(1))
    ok(await turn(a, mcp("artifact_update", id=made["id"], revision=1)))
    assert [f["name"] for f in (await call("markdown.read"))["assets"]] == ["a.mp4"]


@pytest.mark.parametrize("new", ["new-a.mp4", "take 2 a.mp4"])
async def test_a_renamed_clip_is_not_taken_for_the_old_one(world, new):  # noqa: F811
    a, made = await new_page(world)
    write(made, "# Report\n", a=clip(1))
    Path(made["paths"]["js"]).write_text('const first = "a.mp4";\n')
    ok(await turn(a, mcp("artifact_send", id=made["id"], revision=0)))
    (folder(made) / "a.mp4").unlink()
    (folder(made) / new).write_bytes(clip(2))
    Path(made["paths"]["js"]).write_text(f'const first = "{new}";\n')
    ok(await turn(a, mcp("artifact_update", id=made["id"], revision=1)))
    read = await caller(world, a, made)("markdown.read")
    assert [f["name"] for f in read["assets"]] == [new]


def build(made, case: str) -> str:
    """Lay out one refused case beside a good clip; returns the page."""
    assets = folder(made)
    (assets / "good.mp4").write_bytes(clip(0))

    def sparse(name: str, size: int) -> str:
        with (assets / name).open("wb") as f:
            f.truncate(size)
        return name

    if case == "missing":
        names = ["gone.mp4"]
    elif case == "symlink":
        (assets / "link.mp4").symlink_to(assets / "good.mp4")
        names = ["link.mp4"]
    elif case == "folder_symlink":
        real = assets.parent / "elsewhere"
        assets.rename(real)
        assets.symlink_to(real, target_is_directory=True)
        names = []
    elif case == "directory":
        (assets / "dir.mp4").mkdir()
        names = ["dir.mp4"]
    elif case in ("subfolder", "hidden", "long"):
        names = [
            dict(subfolder="sub/a.mp4", hidden=".a.mp4", long="a" * 117 + ".mp4")[case]
        ]
        if case != "subfolder":
            (assets / names[0]).write_bytes(clip(1))
    elif case == "type":
        (assets / "notes.txt").write_text("notes")
        names = ["notes.txt"]
    elif case == "large":
        names = [sparse("big.mp4", 20 * MB + 1)]
    elif case == "total":
        names = [sparse(f"s{i}.mp4", 19 * MB) for i in range(11)]
    else:
        names = [sparse(f"f{i}.mp4", 1) for i in range(500)]
    return page("good.mp4", *names)


@pytest.mark.parametrize(
    "case, code, says",
    [
        ("missing", "no_asset", ["gone.mp4"]),
        ("symlink", "bad_asset", ["link.mp4"]),
        ("folder_symlink", "bad_asset", ["assets"]),
        ("directory", "bad_asset", ["dir.mp4"]),
        ("subfolder", "bad_asset", ["sub/a.mp4"]),
        ("hidden", "bad_asset", [".a.mp4"]),
        ("long", "bad_asset", ["120"]),
        ("type", "asset_type", ["notes.txt"]),
        ("large", "asset_too_large", ["big.mp4", "20 MB"]),
        ("total", "assets_too_large", ["s10.mp4", "200 MB"]),
        ("count", "too_many_assets", ["f499.mp4", "500"]),
    ],
)
async def test_a_refused_file_publishes_nothing(world, case, code, says):  # noqa: F811
    a, made = await new_page(world)
    Path(made["paths"]["md"]).write_text(build(made, case))
    before = stored(world)
    answer = await turn(a, mcp("artifact_send", id=made["id"], revision=0))
    assert code in answer
    assert all(s in answer for s in says), answer
    assert stored(world) == before and arts(a) == []
    assert a.artifacts.get(made["id"]).status == "draft"


async def test_a_new_version_copies_only_what_changed(world):  # noqa: F811
    a, made = await new_page(world)
    write(made, page("a.mp4", "b.mp4"), a=clip(1), b=clip(2))
    ok(await turn(a, mcp("artifact_send", id=made["id"], revision=0)))
    call = caller(world, a, made)
    first = (await call("markdown.read"))["assets"]
    before = stored(world)
    write(made, page("a.mp4", "c.mp4"), c=clip(3))
    sent = ok(await turn(a, mcp("artifact_update", id=made["id"], revision=1)))
    assert sent["assets"]["count"] == 2 and sent["assets"]["unused"] == ["b.mp4"]
    second = (await call("markdown.read"))["assets"]
    assert second[0]["url"] == first[0]["url"]
    assert len(stored(world) - before) == 1
    # A person's save keeps the same list, and never looks at the folder.
    (folder(made) / "a.mp4").unlink()
    saved = await call("markdown.save", revision=2, md=page("gone.mp4"), css="", js="")
    assert saved["revision"] == 3
    read = await call("markdown.read")
    assert read["revision"] == 3 and read["assets"] == second
    old = ok(await turn(a, mcp("artifact_read", id=made["id"], revision=1)))
    assert old["assets"] == first


async def test_changed_content_needs_a_new_name(world):  # noqa: F811
    a, made = await new_page(world)
    write(made, page("a.mp4"), a=clip(1))
    ok(await turn(a, mcp("artifact_send", id=made["id"], revision=0)))
    write(made, page("b.mp4", "a.mp4"), a=clip(9), b=clip(2))
    before = stored(world)
    answer = await turn(a, mcp("artifact_update", id=made["id"], revision=1))
    assert "asset_changed" in answer and "a.mp4" in answer
    assert stored(world) == before
    assert (await caller(world, a, made)("markdown.read"))["revision"] == 1


async def test_a_conflict_leaves_no_copies(world):  # noqa: F811
    a, made = await new_page(world)
    write(made, page("a.mp4"), a=clip(1))
    ok(await turn(a, mcp("artifact_send", id=made["id"], revision=0)))
    await caller(world, a, made)(
        "markdown.save", revision=1, md="# Mine", css="", js=""
    )
    write(made, page("a.mp4", "b.mp4"), b=clip(2))
    before = stored(world)
    said = ok(await turn(a, mcp("artifact_update", id=made["id"], revision=1)))
    assert said == dict(error="conflict", base=1, current=2)
    assert stored(world) == before


CARD = """# Review

<div class="card">
<h3>Case 1</h3>
<div class="opts">
<label><input type="radio" name="q1" value="yes"> Yes</label>
</div>
</div>
"""


def with_clip(before: str, after: str) -> str:
    opts = '<div class="opts">'
    return CARD.replace(opts, before + VIDEO.format("a.mp4") + after + opts)


@pytest.mark.parametrize(
    "md",
    [
        with_clip("", "\n"),  # a line of the card's own HTML block
        with_clip("\n", "\n\n"),  # its own block
        CARD.replace("# Review\n", "# Review\n\n" + VIDEO.format("a.mp4") + "\n"),
        CARD + "\n" + VIDEO.format("a.mp4") + "\n",
        CARD.replace("> Yes", '> <audio data-asset="a.mp3"></audio> Yes'),
        CARD.replace("<h3>", '<img data-asset="a.png" alt="x"><h3>'),
    ],
)
def test_adding_a_clip_keeps_the_answers(md):
    old, new = dict(md=CARD, css="", js=""), dict(md=md, css="", js="")
    assert md != CARD
    assert compatible(old, new) and compatible(new, old)


@pytest.mark.parametrize(
    "md",
    [
        with_clip("", '\n<input type="text" name="why">\n'),
        with_clip("", "Watch it first\n"),  # text after a clip still counts
        with_clip('<div class="clip">', "</div>\n"),  # a new wrapper
        with_clip("", "\n").replace('value="yes"', 'value="no"'),
    ],
)
def test_a_clip_does_not_hide_a_changed_field(md):
    old, new = dict(md=CARD, css="", js=""), dict(md=md, css="", js="")
    assert not compatible(old, new) and not compatible(new, old)


QUESTION = '<label><input type="radio" name="q1" value="yes"> {}</label>\n'


@pytest.mark.parametrize("tag", ["video", "audio"])
def test_a_clip_left_unclosed_does_not_hide_the_question(tag):
    """HTML5 ignores the slash in ``<video />``: what follows is inside it."""
    clip_ = f'<{tag} data-asset="a.mp4" />\n\n'
    old = dict(md=clip_ + QUESTION.format("Keep it?"), css="", js="")
    new = old | dict(md=clip_ + QUESTION.format("Delete it?"))
    assert not compatible(old, new) and not compatible(new, old)
    # Adding or removing it still changes no answer.
    bare = old | dict(md=QUESTION.format("Keep it?"))
    assert compatible(old, bare) and compatible(bare, old)


def test_the_sources_of_a_clip_go_with_it():
    sources = '<source src="x" type="video/mp4"><track src="y">'
    clip_ = f'<video data-asset="a.mp4">{sources}</video>\n'
    assert compatible(
        dict(md=CARD, css="", js=""), dict(md=CARD + "\n" + clip_, css="", js="")
    )


@pytest.mark.parametrize("html", [CARD, with_clip("", "\n"), CARD.strip() + "\n"])
def test_text_around_a_card_stays_free_on_a_page_with_clips(html):
    old = dict(md=html + VIDEO.format("a.mp4") + "\nFirst words.\n", css="", js="")
    new = old | dict(md=html + VIDEO.format("a.mp4") + "\nOther words.\n")
    assert compatible(old, new)
    old = dict(
        md=html + "First words.\n\n" + VIDEO.format("a.mp4") + "\n", css="", js=""
    )
    new = old | dict(md=html + "Other words.\n\n" + VIDEO.format("a.mp4") + "\n")
    assert compatible(old, new)
    assert compatible(old, old | dict(md=html + "Other words.\n"))


async def published(w, session=None, /, **files):
    """A published page naming each of ``files``; returns its session, what
    create answered and a person's calls on it."""
    a = session or await w.spawn()
    made = ok(await turn(a, mcp("artifact_create", title="Report", format="markdown")))
    write(made, page(*[f"{name}.mp4" for name in files]), **files)
    ok(await turn(a, mcp("artifact_send", id=made["id"], revision=0)))
    return a, made, caller(w, a, made)


async def url_of(call) -> str:
    return (await call("markdown.read"))["assets"][0]["url"]


async def end(w, op: str, log_id: str) -> None:
    await w.app.registry.call(op, dict(log_id=log_id), Caller("user"))


async def test_closing_a_page_deletes_its_files(world, tmp_path, caplog):  # noqa: F811
    a, first, call = await published(world, a=clip(1))
    _, _, other = await published(world, a, a=clip(1))
    (tmp_path / "a.mp4").write_bytes(clip(1))
    said = ok(await turn(a, mcp("file_send", paths=[str(tmp_path / "a.mp4")])))
    sent = said[0]["url"]
    gone, kept = await url_of(call), await url_of(other)
    draft = Path(first["assets"]).parent

    await turn(a, mcp("artifact_close", id=first["id"]))

    assert (await get(world, gone)).status_code == 404
    assert (await get(world, kept)).status_code == 200
    assert (await get(world, sent)).status_code == 200
    assert not (draft / "assets").exists() and (draft / "artifact.md").exists()
    read = ok(await turn(a, mcp("artifact_read", id=first["id"])))
    assert read["assets"][0]["url"] is None
    # Deleting what is already gone is not an error.
    await end(world, "session.close", a.log_id)
    assert (await get(world, kept)).status_code == 404
    assert "files" not in caplog.text


async def test_archiving_deletes_them_and_reopening_says_so(world):  # noqa: F811
    a, made, call = await published(world, a=clip(1))
    # A draft never published is unreachable once archived: its files go too.
    unsent = ok(await turn(a, mcp("artifact_create", title="B", format="markdown")))
    write(unsent, page("b.mp4"), b=clip(2))
    url = await url_of(call)

    await end(world, "session.close", a.log_id)

    assert (await get(world, url)).status_code == 404
    assert not Path(made["assets"]).exists() and not Path(unsent["assets"]).exists()
    assert Path(unsent["paths"]["md"]).exists()

    await end(world, "session.reopen", a.log_id)
    a = world.session(a.log_id)
    assert await url_of(call) is None
    write(made, page("a.mp4"), a=clip(1))
    ok(await turn(a, mcp("artifact_update", id=made["id"], revision=1)))
    url = await url_of(call)
    assert (await get(world, url)).content == clip(1)


async def test_a_draft_from_before_a_restart_goes_with_its_session(world):  # noqa: F811
    a, made = await new_page(world)
    write(made, page("a.mp4"), a=clip(1))

    await world.restart()  # the board forgets drafts
    await end(world, "session.close", a.log_id)

    assert not Path(made["assets"]).exists()
    assert Path(made["paths"]["md"]).exists()


async def test_a_failed_delete_does_not_stop_an_archive(
    world,  # noqa: F811
    monkeypatch,
    caplog,
):
    from aegis import artifact_assets

    def broken(*args, **kwargs):
        raise OSError("disk gone")

    a, _, _ = await published(world, a=clip(1))
    monkeypatch.setattr(artifact_assets, "drop_session", broken)
    await end(world, "session.close", a.log_id)
    assert a.log_id in world.app.sessions.archived
    assert "disk gone" in caplog.text


@pytest.mark.parametrize("how", ["artifact_close", "draft_close", "session.close"])
async def test_a_page_ended_while_its_files_are_copied(world, monkeypatch, how):  # noqa: F811
    from aegis import artifact_assets

    a, made = await new_page(world)
    write(made, page("a.mp4"), a=clip(1))
    agent = Caller("agent", a.log_id)
    call = world.app.registry.call
    if how == "artifact_close":
        await call("artifact.send", dict(id=made["id"], revision=0), agent)
        write(made, page("a.mp4", "b.mp4"), b=clip(2))
    before = stored(world)
    copied, ended = threading.Event(), threading.Event()
    real = artifact_assets.prepare

    def slow(*args):
        out = real(*args)
        copied.set()
        assert ended.wait(10)
        return out

    monkeypatch.setattr(artifact_assets, "prepare", slow)
    op = "artifact.update" if how == "artifact_close" else "artifact.send"
    publishing = asyncio.create_task(
        call(op, dict(id=made["id"], revision=int(how == "artifact_close")), agent)
    )
    await until(copied.is_set, timeout=10, what="the copies")
    if how == "session.close":
        await end(world, how, a.log_id)
    else:
        await call("artifact.close", dict(id=made["id"]), agent)
    ended.set()
    with pytest.raises(OpError) as err:
        await publishing
    assert err.value.code == "not_live"
    assert stored(world) <= before


def still_written(monkeypatch, extra: int) -> None:
    """Every file grows by ``extra`` bytes right after its size is checked, as
    one ffmpeg is still writing does."""
    from aegis import artifact_assets

    real = artifact_assets._checked

    def grows(directory, name):
        size = real(directory, name)
        with (directory / name).open("ab") as f:
            f.write(bytes(extra))
        return size

    monkeypatch.setattr(artifact_assets, "_checked", grows)


@pytest.mark.parametrize("reused", [False, True])
async def test_the_listed_size_is_that_of_the_copy(world, monkeypatch, reused):  # noqa: F811
    a, made = await new_page(world)
    write(made, page("a.mp4"), a=clip(1))
    if reused:  # the copy of the grown content is already there
        write(made, page("a.mp4"), a=clip(1) + bytes(7))
        ok(await turn(a, mcp("artifact_send", id=made["id"], revision=0)))
        write(made, page("a.mp4"), a=clip(1))
    still_written(monkeypatch, 7)
    op = "artifact_update" if reused else "artifact_send"
    sent = ok(await turn(a, mcp(op, id=made["id"], revision=int(reused))))
    (listed,) = (await caller(world, a, made)("markdown.read"))["assets"]
    served = (await get(world, listed["url"])).content
    assert listed["size"] == len(served) == len(clip(1)) + 7
    assert listed["sha256"] == hashlib.sha256(served).hexdigest()
    assert sent["assets"]["bytes"] == len(served)


@pytest.mark.parametrize(
    "limit,names,code",
    [
        ("MAX_FILE", ["a"], "asset_too_large"),
        ("MAX_PAGE", ["a", "b"], "assets_too_large"),
    ],
)
async def test_a_file_that_grows_past_a_limit_is_refused(
    world,  # noqa: F811
    monkeypatch,
    limit,
    names,
    code,
):
    from aegis import artifact_assets

    a, made = await new_page(world)
    files = {name: clip(i) for i, name in enumerate(names)}
    write(made, page(*[f"{name}.mp4" for name in names]), **files)
    monkeypatch.setattr(artifact_assets, limit, sum(map(len, files.values())))
    still_written(monkeypatch, 7)
    before = stored(world)
    answer = await turn(a, mcp("artifact_send", id=made["id"], revision=0))
    assert code in answer
    assert stored(world) == before and arts(a) == []
