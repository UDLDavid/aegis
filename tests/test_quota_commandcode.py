"""Command Code's usage windows, and the key a connection agent holds.

The payload is captured from a live GET against
``https://api.commandcode.ai/alpha/billing/credits`` on a GOAT plan
(2026-12-04). The endpoint is undocumented; every failure path here must
degrade to a note on the gauges, never raise into the caller.
"""

from __future__ import annotations

import json
import urllib.error
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from aegis.quota import Quota
from aegis.quota.commandcode import (
    SUBSCRIPTION_URL,
    URL,
    fetch_usage,
    key_from_agents,
    parse_credits,
    read_key,
)
from aegis.quota.core import QuotaError, QuotaProvider, QuotaSnapshot

# Captured verbatim from a live GET, credits rounded to the fields read.
LIVE = {
    "credits": {
        "belowThreshold": False,
        "creditThreshold": 0,
        "monthlyCredits": 69.1263067656,
        "purchasedCredits": 0,
        "freeCredits": 0,
    },
    "windowLimits": {
        "limited": True,
        "exceeded": None,
        "fiveHour": {
            "used": 0.0791916804,
            "cap": 14,
            "exceeded": False,
            "resetAt": 1796370012703,
        },
        "weekly": {
            "used": 0.8736932344,
            "cap": 35,
            "exceeded": False,
            "resetAt": 1796936282117,
        },
    },
}

# Captured from the same account's GET on /alpha/billing/subscriptions.
SUBSCRIPTION = {
    "success": True,
    "data": {
        "planId": "individual-goat",
        "status": "active",
        "currentPeriodStart": "2026-12-03T20:57:26.000Z",
        "currentPeriodEnd": "2027-01-03T20:57:26.000Z",
    },
}


class _Resp:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _reset(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, timezone.utc)


def test_parse_reads_both_windows_as_percent_of_their_caps():
    snap = parse_credits(LIVE, now=5.0)
    five = snap.window("five_hour")
    week = snap.window("weekly")
    assert five is not None and week is not None
    assert five.percent == pytest.approx(0.0791916804 / 14 * 100)
    assert week.percent == pytest.approx(0.8736932344 / 35 * 100)
    assert five.resets_at == _reset(1796370012703)
    assert week.resets_at == _reset(1796936282117)
    assert five.severity == week.severity == "normal"
    assert snap.fetched_at == 5.0


def test_an_exceeded_window_is_critical_whatever_its_percent():
    payload = json.loads(json.dumps(LIVE))
    payload["windowLimits"]["weekly"]["exceeded"] = True
    week = parse_credits(payload, now=0.0).window("weekly")
    assert week is not None
    assert week.severity == "critical"


def test_a_window_with_no_cap_or_no_used_is_dropped_rather_than_guessed():
    payload = {
        "windowLimits": {
            "fiveHour": {"used": 1.0, "cap": 0, "resetAt": 1796370012703},
            "weekly": {"cap": 35, "resetAt": 1796936282117},
        }
    }
    snap = parse_credits(payload, now=0.0)
    assert snap.window("five_hour") is None
    assert snap.window("weekly") is None


def test_no_window_limits_is_an_empty_snapshot():
    snap = parse_credits({"credits": {}}, now=0.0)
    assert snap.windows == ()
    assert snap.fetched_at == 0.0


def test_parse_reads_the_month_from_the_plan_and_what_remains():
    snap = parse_credits(LIVE, now=0.0, subscription=SUBSCRIPTION)
    month = snap.window("monthly")
    assert month is not None
    spent = 70 - LIVE["credits"]["monthlyCredits"]
    assert month.percent == pytest.approx(spent / 70 * 100)
    assert month.severity == "normal"
    assert month.resets_at == datetime(2027, 1, 3, 20, 57, 26, tzinfo=timezone.utc)
    assert month.span_s == 31 * 86400


def test_an_inactive_or_unknown_plan_draws_no_month():
    for plan, status in (
        ("individual-goat", "canceled"),
        ("mystery-plan", "active"),
    ):
        sub = json.loads(json.dumps(SUBSCRIPTION))
        sub["data"]["planId"] = plan
        sub["data"]["status"] = status
        snap = parse_credits(LIVE, now=0.0, subscription=sub)
        assert snap.window("monthly") is None
        assert snap.window("five_hour") is not None


def test_purchased_credits_count_towards_the_pool_not_as_spend():
    payload = json.loads(json.dumps(LIVE))
    payload["credits"]["purchasedCredits"] = 5.0
    month = parse_credits(payload, now=0.0, subscription=SUBSCRIPTION).window("monthly")
    assert month is not None
    spent = 70 - LIVE["credits"]["monthlyCredits"]
    assert month.percent == pytest.approx(spent / 75 * 100)


def test_fetch_asks_for_the_credits_and_the_subscription():
    urls: list[str] = []

    def opener(req, timeout=None):
        urls.append(req.full_url)
        body = LIVE if req.full_url == URL else SUBSCRIPTION
        return _Resp(json.dumps(body).encode())

    snap = fetch_usage("cc-key", opener=opener, now=3.0)
    assert urls == [URL, SUBSCRIPTION_URL]
    assert snap.window("five_hour") is not None
    assert snap.window("monthly") is not None


def test_a_subscription_failure_still_yields_the_rolling_windows():
    def opener(req, timeout=None):
        if req.full_url == SUBSCRIPTION_URL:
            raise urllib.error.HTTPError("u", 500, "no", {}, None)
        return _Resp(json.dumps(LIVE).encode())

    snap = fetch_usage("cc-key", opener=opener, now=3.0)
    assert snap.window("five_hour") is not None
    assert snap.window("weekly") is not None
    assert snap.window("monthly") is None


def test_fetch_sends_the_key_as_bearer_and_an_honest_user_agent():
    seen = {}

    def opener(req, timeout=None):
        seen["auth"] = req.get_header("Authorization")
        seen["ua"] = req.get_header("User-agent")
        return _Resp(json.dumps(LIVE).encode())

    snap = fetch_usage("cc-key", opener=opener, now=3.0)
    assert seen["auth"] == "Bearer cc-key"
    assert seen["ua"] and "urllib" not in seen["ua"]
    assert snap.window("five_hour") is not None


@pytest.mark.parametrize(
    ("code", "kind"),
    [(401, "unauthorized"), (403, "unauthorized"), (429, "rate_limited")],
)
def test_fetch_maps_the_endpoint_saying_no(code, kind):
    def opener(req, timeout=None):
        raise urllib.error.HTTPError("u", code, "no", {}, None)

    with pytest.raises(QuotaError) as exc:
        fetch_usage("cc-key", opener=opener)
    assert exc.value.kind == kind


def test_fetch_maps_a_broken_body_to_unreachable():
    def opener(req, timeout=None):
        return _Resp(b'{"windowLimits": ')

    with pytest.raises(QuotaError) as exc:
        fetch_usage("cc-key", opener=opener)
    assert exc.value.kind == "unreachable"


def test_read_key_prefers_the_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("AEGIS_COMMANDCODE_KEY", "from-env")
    assert read_key() == "from-env"


def test_read_key_is_none_without_one(monkeypatch):
    monkeypatch.delenv("AEGIS_COMMANDCODE_KEY", raising=False)
    assert read_key() is None


def _agents(*items):
    return tuple(SimpleNamespace(**item) for item in items)


def test_key_from_agents_reads_the_commandcode_agents_key_file(tmp_path):
    key = tmp_path / "commandcode.key"
    key.write_text("cc-key\n")
    agents = _agents(
        {
            "base_url": "https://opencode.ai/inference/go/anthropic",
            "api_key_file": str(tmp_path / "other.key"),
        },
        {
            "base_url": "https://api.commandcode.ai/provider",
            "api_key_file": str(key),
        },
    )
    assert key_from_agents(agents) == "cc-key"


def test_key_from_agents_ignores_other_endpoints_and_missing_files(tmp_path):
    missing = tmp_path / "gone.key"
    agents = _agents(
        {
            "base_url": "https://api.commandcode.ai/provider",
            "api_key_file": str(missing),
        },
        {
            "base_url": "https://api.commandcode.ai/provider",
            "api_key_file": "",
        },
        {
            "base_url": "https://example.test/provider",
            "api_key_file": str(missing),
        },
    )
    assert key_from_agents(agents) is None


def test_quota_reads_a_connection_key_through_its_reader_override():
    class Stub:
        def __init__(self) -> None:
            self.tokens = []

        def fetch(self, token):
            self.tokens.append(token)
            return QuotaSnapshot(windows=(), fetched_at=0.0)

    stub = Stub()
    provider = QuotaProvider(
        name="commandcode",
        label="Command Code",
        harness="claude-code",
        bar_windows=(),
        fetch=stub.fetch,
        read_token=lambda: None,
    )
    quota = Quota(
        lambda *a: None,
        providers=(provider,),
        token_readers={"commandcode": lambda: "cc-key"},
        cache=None,
    )
    import asyncio

    asyncio.run(quota.services["commandcode"].refresh(force=True))
    assert stub.tokens == ["cc-key"]
