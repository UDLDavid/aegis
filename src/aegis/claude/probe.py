"""Helpers for a Claude Code agent on an account of its own (connection.py).

``file_problem`` checks a key file the way a secret must be kept (0600, the
server's user); ``ask`` runs one short request through Claude Code itself in a
scratch config directory, which ``aegis doctor --probe`` uses to check that a
connection's endpoint answers. aegis keeps no Claude sign-in of its own.
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
import tempfile
from collections.abc import Mapping
from pathlib import Path

from .. import launch

PROBE_TIMEOUT_S = 60.0


def file_problem(path: Path) -> str | None:
    """Why a key file must not be used, or None when it may. A missing
    file is not a problem here; the caller says whether it needs one."""
    try:
        st = path.stat()
    except FileNotFoundError:
        return None
    except OSError as e:
        return f"{path}: {e.strerror}"
    if st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) & 0o077:
        return f"{path} must be mode 0600, owned by the server's user"
    return None


async def ask(
    binary: str, model: str, env: Mapping[str, str], timeout: float = PROBE_TIMEOUT_S
) -> dict | str:
    """One short request to Claude Code with ``env``, no tools and no
    settings, in a scratch config directory removed afterwards: its JSON
    result, or why there is none. The caller reads ``is_error``."""
    with tempfile.TemporaryDirectory(prefix="aegis-claude-probe-") as scratch:
        try:
            proc = await launch.child(
                [
                    binary,
                    "-p",
                    "--model",
                    model,
                    "--output-format",
                    "json",
                    "--tools",
                    "",
                    "--setting-sources",
                    "",
                ],
                via=launch.resolve_via(),
                cwd=scratch,
                env={**env, "CLAUDE_CONFIG_DIR": scratch},
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
        except OSError as e:
            return f"could not run {binary}: {e.strerror}"
        try:
            out, _ = await asyncio.wait_for(
                proc.communicate(b"Reply with the word ok."), timeout
            )
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return f"Claude Code did not answer in {timeout:g}s"
    try:
        res = json.loads(out)
    except ValueError:
        return f"Claude Code exited with code {proc.returncode} and no answer"
    if not isinstance(res, dict):
        return "Claude Code gave no answer"
    return res
