"""Live Command Code quota — the 5-hour and weekly windows.

A connection agent points Claude Code at Command Code's Anthropic-shaped
endpoint (``https://api.commandcode.ai/provider``). The plan behind that
endpoint paces its monthly credits through two rolling windows, a 5-hour cap
and a weekly cap, and the account reports both on
``/alpha/billing/credits``: each window's ``used`` and ``cap`` in credits, and
its ``resetAt`` in unix milliseconds. This module reads the agent's key, asks
the endpoint, and hands back the same ``QuotaSnapshot`` the other providers
produce, so the service and the gauges stay generic.

The endpoint is undocumented (the CLI's own ``/usage`` reads it) and may
change or vanish. Every failure path here degrades to a note on the gauges;
nothing raises into the caller.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from .core import (
    QuotaError,
    QuotaProvider,
    QuotaSnapshot,
    QuotaWindow,
    _severity,
    boot_clock,
)

URL = "https://api.commandcode.ai/alpha/billing/credits"
# The payload's window names, and the kinds the bars draw, in display order.
WINDOW_KINDS = (("five_hour", "fiveHour"), ("weekly", "weekly"))
FIVE_HOUR_S = 5 * 3600
WEEK_S = 7 * 86400
# The environment variable a test or a host can set when no agent holds the key.
KEY_ENV = "AEGIS_COMMANDCODE_KEY"


def _user_agent() -> str:
    try:
        from importlib.metadata import version

        return f"aegis/{version('aegis-harness')}"
    except Exception:  # noqa: BLE001 — an unknown version must not block a read
        return "aegis/0"


def read_key() -> str | None:
    """The key from ``AEGIS_COMMANDCODE_KEY``, or None.

    A connection agent's key is the usual source, but the provider is built
    before the config is, so ``Quota`` reads it through a ``token_readers``
    override (see ``key_from_agents``); this is the standalone answer.
    """
    key = os.environ.get(KEY_ENV, "").strip()
    return key or None


def key_from_agents(agents) -> str | None:
    """The first Command Code connection's key, read from its ``api_key_file``.

    ``agents`` is the config's runtime agents. Only an agent pointed at
    ``commandcode.ai`` counts, so another connection's key is never sent to
    this account. A missing or unreadable file is skipped, not raised.
    """
    for agent in agents:
        host = urlsplit(getattr(agent, "base_url", "") or "").hostname or ""
        path = getattr(agent, "api_key_file", "") or ""
        if not path or not (
            host == "commandcode.ai" or host.endswith(".commandcode.ai")
        ):
            continue
        try:
            key = Path(path).expanduser().read_text().strip()
        except OSError:
            continue
        if key:
            return key
    return None


def _reset_at(raw) -> datetime | None:
    """``resetAt`` is unix milliseconds; some future payload may send seconds."""
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    seconds = float(raw) / (1000.0 if raw > 1e11 else 1.0)
    try:
        return datetime.fromtimestamp(seconds, timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def _number(raw) -> float | None:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    return float(raw)


def parse_credits(payload: dict, *, now: float) -> QuotaSnapshot:
    """Build a snapshot from ``windowLimits``, one window per cap.

    A window with no cap, or no usable ``used``, is dropped rather than
    guessed at: the shape is not contractual. ``exceeded`` wins over the
    percent, because the endpoint is the one that knows.
    """
    limits = payload.get("windowLimits") if isinstance(payload, dict) else None
    if not isinstance(limits, dict):
        return QuotaSnapshot(windows=(), fetched_at=now)

    windows: list[QuotaWindow] = []
    for kind, field in WINDOW_KINDS:
        raw = limits.get(field)
        if not isinstance(raw, dict):
            continue
        used = _number(raw.get("used"))
        cap = _number(raw.get("cap"))
        if used is None or cap is None or cap <= 0:
            continue
        percent = used / cap * 100
        severity = (
            "critical" if raw.get("exceeded") is True else _severity(percent, None)
        )
        windows.append(
            QuotaWindow(
                kind=kind,
                percent=percent,
                severity=severity,
                resets_at=_reset_at(raw.get("resetAt")),
                is_active=True,
                span_s=FIVE_HOUR_S if kind == "five_hour" else WEEK_S,
            )
        )
    return QuotaSnapshot(windows=tuple(windows), fetched_at=now)


def fetch_usage(
    key: str, *, timeout: float = 10.0, opener=None, now: float | None = None
) -> QuotaSnapshot:
    """Ask the endpoint. Blocking — callers run it off the event loop.

    ``opener`` is the injection seam for tests; it defaults to
    ``urllib.request.urlopen``.
    """
    request = urllib.request.Request(
        URL,
        headers={
            "Authorization": f"Bearer {key}",
            "Accept": "application/json",
            # The service sits behind Cloudflare, which rejects urllib's
            # default agent; identify honestly rather than spoofing.
            "User-Agent": _user_agent(),
        },
    )
    open_url = opener or urllib.request.urlopen
    try:
        with open_url(request, timeout=timeout) as response:
            payload = json.loads(response.read())
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            kind = "unauthorized"
        elif exc.code == 429:
            kind = "rate_limited"
        else:
            kind = "unreachable"
        raise QuotaError(kind) from exc
    except Exception as exc:  # noqa: BLE001 — every other failure is the same
        raise QuotaError("unreachable") from exc
    if not isinstance(payload, dict):
        raise QuotaError("unreachable")
    return parse_credits(payload, now=boot_clock() if now is None else now)


PROVIDER = QuotaProvider(
    name="commandcode",
    label="Command Code",
    # A connection runs Claude Code against this endpoint, so a turn end on
    # such a session is what should refresh it (Quota.turn_ended guards it).
    harness="claude-code",
    bar_windows=(("five_hour", "5 hours"), ("weekly", "week")),
    fetch=fetch_usage,
    read_token=read_key,
    account=read_key,  # one key, one account
    window_spans={"five_hour": FIVE_HOUR_S, "weekly": WEEK_S},
)
