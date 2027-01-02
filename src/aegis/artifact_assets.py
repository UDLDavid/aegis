"""The video, audio and image files a Markdown artifact publishes with it.

The agent leaves them in the draft's ``assets/`` folder and names them with
``data-asset``. Publishing copies each into the sent-files store (``files``), so
``/files``, ``/via`` and the host policy serve it with no route of its own, and
the page's database lists the files of each revision.

- A file is copied once per page: the same content, under any name and in any
  later revision, reuses the copy. Another page has its own, so closing a page
  can delete its files without counting who else uses them.
- A name means one content for the life of the page: a device keeps what it
  downloaded, so changed content needs a new name.
- ``prepare`` checks everything before the first copy and hashes what it copied;
  a publish that is refused or fails leaves no copy behind (``discard``).
- A page's files end with it: closing it, or archiving its session, deletes the
  copies and the draft's ``assets/`` folder (``drop``, ``drop_session``). The
  rows stay, so a read says which files are gone (``url`` is None) and a
  reopened page publishes them again.
- Everything that copies, hashes or deletes blocks on the disk, so callers run
  it in a thread.
"""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

from . import artifacts, files
from .ops import OpError

MB = 1024 * 1024
MAX_FILE = 20 * MB
MAX_PAGE = 200 * MB
MAX_FILES = 500
MAX_NAME = 120

TYPES = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".webm": "video/webm",
    ".mov": "video/quicktime",
    ".ogv": "video/ogg",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".ogg": "audio/ogg",
    ".opus": "audio/ogg",
    ".wav": "audio/wav",
    ".flac": "audio/flac",
    ".aac": "audio/aac",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".avif": "image/avif",
    ".svg": "image/svg+xml",
}

SCHEMA = """CREATE TABLE IF NOT EXISTS assets
    (revision INTEGER, position INTEGER, name TEXT, sha256 TEXT, size INTEGER,
     type TEXT, file_id TEXT, stored TEXT, PRIMARY KEY (revision, name))"""
COLUMNS = ("name", "sha256", "size", "type", "file_id", "stored")


@dataclass
class Prepared:
    """What one publish will record: a row per file in the page's order, the
    file ids copied for it, and the names in the folder the page does not use."""

    rows: list[dict] = field(default_factory=list)
    new: list[str] = field(default_factory=list)
    unused: list[str] = field(default_factory=list)


def folder(session, a) -> Path:
    return artifacts.draft_dir(session.drafts, a.id) / "assets"


def fragment(text: str):
    """A page's Markdown as parsed HTML, so that a fenced example is text. Plain
    paragraphs and headings are marked ``data-markdown-prose``."""
    from html5lib import parseFragment
    from markdown_it import MarkdownIt

    md = MarkdownIt("commonmark", {"html": True})
    tokens = md.parse(text)
    for token in tokens:
        if token.type in ("paragraph_open", "heading_open"):
            token.attrSet("data-markdown-prose", "")
    html = md.renderer.render(tokens, md.options, {})
    return parseFragment(html, namespaceHTMLElements=False, scripting=True)


def named(md: str) -> list[str]:
    """The files the page's media elements ask for, in document order."""
    return list(
        dict.fromkeys(
            node.get("data-asset")
            for node in fragment(md).iter()
            if node.tag in ("video", "audio", "img") and "data-asset" in node.attrib
        )
    )


def _checked(directory: Path, name: str) -> int:
    """The size of a named file, or the error that refuses the publish."""
    if (
        not name
        or name.startswith(".")
        or "/" in name
        or "\0" in name
        or len(name) > MAX_NAME
    ):
        raise OpError(
            "bad_asset",
            f"{name!r}: name a file in assets/, not starting with a dot, "
            f"of at most {MAX_NAME} characters",
        )
    if Path(name).suffix.lower() not in TYPES:
        raise OpError(
            "asset_type", f"{name}: accepted types are {', '.join(sorted(TYPES))}"
        )
    path = directory / name
    if path.is_symlink():
        raise OpError("bad_asset", f"{name} is a symbolic link; copy the file")
    if not path.exists():
        raise OpError("no_asset", f"{name} is not in {directory}")
    if not path.is_file():
        raise OpError("bad_asset", f"{name} is not a regular file")
    size = path.stat().st_size
    _fits(name, size)
    return size


def _fits(name: str, size: int) -> None:
    if size > MAX_FILE:
        raise OpError(
            "asset_too_large",
            f"{name} is {size} bytes; the limit is {MAX_FILE // MB} MB per file",
        )


def _page_fits(name: str, total: int) -> None:
    if total > MAX_PAGE:
        raise OpError(
            "assets_too_large",
            f"{name} takes the page to {total} bytes; "
            f"the limit is {MAX_PAGE // MB} MB per page",
        )


def _digest(path: Path) -> tuple[str, int]:
    """The SHA-256 of a file and the bytes it was taken over. Reading stops
    past ``MAX_FILE``, so a file that keeps growing ends too."""
    digest, size = hashlib.sha256(), 0
    try:
        with path.open("rb") as f:
            while size <= MAX_FILE and (block := f.read(MB)):
                digest.update(block)
                size += len(block)
    except OSError as e:
        raise OpError("unreadable", f"cannot read {path.name}: {e}") from e
    return digest.hexdigest(), size


def _published(database: Path) -> list[tuple]:
    """Every (name, sha256, file_id, stored, latest) the page has published;
    ``latest`` marks the files of its last revision."""
    if not database.is_file():
        return []
    with closing(sqlite3.connect(database)) as db, db:
        db.execute(SCHEMA)
        return db.execute(
            "SELECT name,sha256,file_id,stored,"
            "revision=(SELECT max(revision) FROM sources) "
            "FROM assets ORDER BY revision"
        ).fetchall()


def _gone(js: str, present: list[str], last: list[str]) -> list[str]:
    """The files of the last revision that ``js`` still names and the folder no
    longer has: a reopened page has no folder, and publishing without them would
    make every device delete them."""
    # A new name may contain an old one ("new-a.mp4"), so those go first.
    for name in sorted(present, key=lambda n: -len(n)):
        js = js.replace(name, "\n")
    return [name for name in last if name not in present and name in js]


def prepare(session, a, md: str, js: str) -> Prepared:
    """Check the files the page names in ``md``, then those in the folder whose
    name appears in ``js``, and copy the ones the page does not have yet. A file
    of the last revision that ``js`` still names must be in the folder."""
    from .markdown_artifacts import path_for

    directory = folder(session, a)
    if directory.is_symlink():
        raise OpError("bad_asset", "assets/ is a symbolic link; make it a folder")
    present = (
        sorted(p.name for p in directory.iterdir() if not p.name.startswith("."))
        if directory.is_dir()
        else []
    )
    names = named(md)
    names += [n for n in present if n in js and n not in names]
    published = _published(path_for(session, a))
    last = [row[0] for row in published if row[4]]
    names += [n for n in _gone(js, present, last) if n not in names]
    out = Prepared(unused=[n for n in present if n not in names])

    # A first look at the sizes, so that a page over a limit is not even read.
    total = 0
    for position, name in enumerate(names, 1):
        if position > MAX_FILES:
            raise OpError(
                "too_many_assets",
                f"{name} is file {position}; a page holds at most {MAX_FILES} files",
            )
        total += _checked(directory, name)
        _page_fits(name, total)

    contents: dict[str, set[str]] = {}
    copies: dict[str, tuple[str, str]] = {}
    for name, sha256, file_id, stored, _ in published:
        contents.setdefault(name, set()).add(sha256)
        copies[sha256] = (file_id, stored)
    # A file still being written may have grown since: what is recorded, and
    # held to the limits, is the size of the bytes hashed, which the copy must
    # match.
    digests, sizes, total = {}, {}, 0
    for name in names:
        digests[name], sizes[name] = _digest(directory / name)
        _fits(name, sizes[name])
        total += sizes[name]
        _page_fits(name, total)
        if name in contents and digests[name] not in contents[name]:
            raise OpError(
                "asset_changed",
                f"{name} has other content than the one this page published; "
                "give the new content a new name",
            )

    root = session.state_root
    try:
        for name in names:
            sha256 = digests[name]
            copy = copies.get(sha256)
            if copy is None or files.find(root, *copy) is None:
                try:
                    rec = files.store(root, directory / name, log_id=session.log_id)
                except files.FileError as e:
                    raise OpError(e.code, f"{name}: {e.message}") from e
                out.new.append(rec["file_id"])
                copy = copies[sha256] = (rec["file_id"], rec["name"])
                # What is served is the copy: a file still being written would
                # give devices bytes they can never accept.
                if _digest(root / "files" / copy[0] / copy[1])[0] != sha256:
                    raise OpError("asset_changed", f"{name} changed while it was read")
            out.rows.append(
                dict(
                    name=name,
                    sha256=sha256,
                    size=sizes[name],
                    type=TYPES[Path(name).suffix.lower()],
                    file_id=copy[0],
                    stored=copy[1],
                )
            )
    except BaseException:
        discard(root, out)
        raise
    return out


def _delete(state_root: Path, file_id: str) -> None:
    shutil.rmtree(state_root / "files" / file_id, ignore_errors=True)
    (state_root / files.SESSIONS / file_id).unlink(missing_ok=True)


def discard(state_root: Path, prepared: Prepared) -> None:
    """Remove the copies made for a publish that did not happen."""
    for file_id in prepared.new:
        _delete(state_root, file_id)


def drop(state_root: Path, drafts: Path, log_id: str, artifact_id: str) -> None:
    """Delete a page's copies and its draft's ``assets/``. The rows stay, and
    what is already gone is no error."""
    from .markdown_artifacts import pages

    database = pages(state_root, log_id) / f"{artifact_id}.db"
    for _, _, file_id, *_ in _published(database):
        _delete(state_root, file_id)
    shutil.rmtree(artifacts.draft_dir(drafts, artifact_id) / "assets", True)


def drop_session(state_root: Path, drafts: Path, log_id: str) -> None:
    """``drop`` every page of a session, drafts included: each has its database
    from the moment it is created."""
    from .markdown_artifacts import pages

    for database in pages(state_root, log_id).glob("art-*.db"):
        drop(state_root, drafts, log_id, database.stem)


def record(db: sqlite3.Connection, revision: int, rows: list[dict]) -> None:
    db.executemany(
        "INSERT INTO assets VALUES (?,?,?,?,?,?,?,?)",
        [
            (revision, position, *[row[k] for k in COLUMNS])
            for position, row in enumerate(rows)
        ],
    )


def inherit(db: sqlite3.Connection, base: int, revision: int) -> None:
    """A person's save keeps the files of the revision it edits."""
    db.execute(
        "INSERT INTO assets SELECT ?,position,name,sha256,size,type,file_id,stored "
        "FROM assets WHERE revision=?",
        (revision, base),
    )


def listing(state_root: Path, db: sqlite3.Connection, revision: int) -> list[dict]:
    """A revision's files as the browser and the agent read them; ``url`` is
    None when the server no longer has the file."""
    return [
        dict(
            name=name,
            size=size,
            sha256=sha256,
            type=type_,
            url=files.url(file_id, stored)
            if files.find(state_root, file_id, stored)
            else None,
        )
        for name, sha256, size, type_, file_id, stored in db.execute(
            f"SELECT {','.join(COLUMNS)} FROM assets WHERE revision=? "
            "ORDER BY position",
            (revision,),
        )
    ]
