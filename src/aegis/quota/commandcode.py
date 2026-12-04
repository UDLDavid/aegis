"""Live Command Code quota — the monthly, 5-hour and weekly windows.

A connection agent points Claude Code at Command Code's Anthropic-shaped
endpoint (``https://api.commandcode.ai/provider``). The plan behind that
endpoint paces its monthly credits through two rolling windows, a 5-hour cap
and a weekly cap, and the account reports both on
``/alpha/billing/credits``: each window's ``used`` and ``cap`` in credits, and
its ``resetAt`` in unix milliseconds. That payload also names what remains of
the monthly pool but not its size, so the module asks
``/alpha/billing/subscriptions`` which plan is active and maps it through the
vendor CLI's own table. This module reads the agent's key, asks the endpoints,
and hands back the same ``QuotaSnapshot`` the other providers produce, so the
service and the gauges stay generic.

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
SUBSCRIPTION_URL = "https://api.commandcode.ai/alpha/billing/subscriptions"
# The payload's window names, and the kinds the bars draw, in display order.
WINDOW_KINDS = (("five_hour", "fiveHour"), ("weekly", "weekly"))
FIVE_HOUR_S = 5 * 3600
WEEK_S = 7 * 86400
# The monthly pool a plan buys, as the vendor's own CLI maps planId to credits
# (`command-code` dist, 2026-12-04). The credits payload names only what
# remains; without the plan there is no denominator, so an unknown plan draws
# no month rather than a guessed percent.
PLAN_CREDITS: dict[str, float] = {
    "individual-go": 10.0,
    "individual-go-v1": 10.0,
    "individual-goat": 70.0,
    "individual-pro": 30.0,
    "individual-pro-v1": 80.0,
    "individual-provider": 15.0,
    "individual-max": 150.0,
    "individual-ultra": 300.0,
    "teams-pro": 40.0,
}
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


def _time(raw) -> datetime | None:
    """An ISO timestamp from the subscription, or None when unreadable."""
    if not isinstance(raw, str) or not raw:
        return None
    try:
        got = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return (
        got.astimezone(timezone.utc) if got.tzinfo else got.replace(tzinfo=timezone.utc)
    )


def parse_subscription(payload) -> tuple[str | None, datetime | None, float | None]:
    """The active plan, its reset time, and its span, from a subscription.

    A plan that is not active is no plan: the month is not drawn from a
    cancelled or unpaid period. The span is the vendor's own period, which is
    28, 30 or 31 days, so pace must not assume a fixed month.
    """
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict) or data.get("status") != "active":
        return None, None, None
    plan = data.get("planId")
    if not isinstance(plan, str) or not plan:
        plan = None
    end = _time(data.get("currentPeriodEnd"))
    start = _time(data.get("currentPeriodStart"))
    span = (end - start).total_seconds() if start and end and end > start else None
    return plan, end, span


def _monthly_window(payload: dict, subscription) -> QuotaWindow | None:
    """The month's bar: the plan's pool against what remains of it.

    The credits payload names ``monthlyCredits`` (what is left) and the
    subscription names the plan; the CLI's own projection uses the larger of
    the plan's pool and what remains, plus purchased and free credits, so a
    bonus never reads as a spend. No plan table entry means no denominator and
    therefore no bar.
    """
    plan, resets_at, span = parse_subscription(subscription)
    pool = PLAN_CREDITS.get(plan) if plan else None
    if pool is None:
        return None
    credits = payload.get("credits") if isinstance(payload, dict) else None
    if not isinstance(credits, dict):
        return None
    monthly = _number(credits.get("monthlyCredits"))
    if monthly is None:
        return None
    monthly = max(monthly, 0.0)
    purchased = max(_number(credits.get("purchasedCredits")) or 0.0, 0.0)
    free = max(_number(credits.get("freeCredits")) or 0.0, 0.0)
    remaining = monthly + purchased + free
    total = max(pool, monthly) + purchased + free
    if total <= 0:
        return None
    percent = max(0.0, min(100.0, (total - remaining) / total * 100))
    return QuotaWindow(
        kind="monthly",
        percent=percent,
        severity=_severity(percent, None),
        resets_at=resets_at,
        is_active=True,
        span_s=span,
    )


def parse_credits(payload: dict, *, now: float, subscription=None) -> QuotaSnapshot:
    """Build a snapshot from ``windowLimits``, one window per cap.

    A window with no cap, or no usable ``used``, is dropped rather than
    guessed at: the shape is not contractual. ``exceeded`` wins over the
    percent, because the endpoint is the one that knows. The month is added
    when ``subscription`` names a plan this module knows.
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
    month = _monthly_window(payload, subscription)
    if month is not None:
        windows.append(month)
    return QuotaSnapshot(windows=tuple(windows), fetched_at=now)


def _get_json(url: str, key: str, *, timeout: float, open_url) -> dict:
    request = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {key}",
            "Accept": "application/json",
            # The service sits behind Cloudflare, which rejects urllib's
            # default agent; identify honestly rather than spoofing.
            "User-Agent": _user_agent(),
        },
    )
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
    return payload


def fetch_usage(
    key: str, *, timeout: float = 10.0, opener=None, now: float | None = None
) -> QuotaSnapshot:
    """Ask both endpoints. Blocking — callers run it off the event loop.

    ``opener`` is the injection seam for tests; it defaults to
    ``urllib.request.urlopen``. A subscription read that fails only costs the
    month's bar: the two rolling windows are still the account's.
    """
    open_url = opener or urllib.request.urlopen
    payload = _get_json(URL, key, timeout=timeout, open_url=open_url)
    try:
        subscription = _get_json(
            SUBSCRIPTION_URL, key, timeout=timeout, open_url=open_url
        )
    except QuotaError:
        subscription = None
    return parse_credits(
        payload,
        subscription=subscription,
        now=boot_clock() if now is None else now,
    )


PROVIDER = QuotaProvider(
    name="commandcode",
    label="Command Code",
    # A connection runs Claude Code against this endpoint, so a turn end on
    # such a session is what should refresh it (Quota.turn_ended guards it).
    harness="claude-code",
    bar_windows=(("five_hour", "5 hours"), ("weekly", "week"), ("monthly", "month")),
    fetch=fetch_usage,
    read_token=read_key,
    account=read_key,  # one key, one account
    window_spans={"five_hour": FIVE_HOUR_S, "weekly": WEEK_S},
)
