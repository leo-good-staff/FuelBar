from __future__ import annotations

import hashlib
import json
from datetime import datetime
import math
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import reset_radar

NOW = 1798500000.0


def utc(ts: float) -> str:
    from datetime import datetime, timezone

    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def gauge(
    period_id: str | None = "week",
    period: str = "周",
    minutes: int | None = 10080,
    remaining: float = 80.0,
    reset: float | None = NOW + 7200,
) -> dict:
    return {
        "period_id": period_id,
        "period": period,
        "window_minutes": minutes,
        "remaining_pct": remaining,
        "resets_at": utc(reset) if reset is not None else None,
    }


def channel(gauges: list[dict], *, cid: str = "codex", accounts=None) -> dict:
    return {
        "id": cid,
        "provider": cid,
        "detected": True,
        "status": "ok",
        "gauges": gauges,
        **({"accounts": accounts} if accounts is not None else {}),
    }


def evaluate(doc, events=None, state=None):
    return reset_radar.evaluate_radar_snapshot(doc, events or [], state, now=NOW)


@pytest.mark.parametrize(
    ("window", "pid"),
    [
        (gauge(minutes=360), "week"),
        (gauge(minutes=361), "week"),
        (gauge(minutes=1440), "week"),
        (gauge(period_id="5h", period="周", minutes=10080), "5h"),
        (gauge(period_id=None, period="5h", minutes=None), "5h"),
        (gauge(period_id="day", period="周", minutes=43200), "day"),
        (gauge(period_id="day", period="日", minutes=None), "day"),
    ],
)
def test_short_and_day_windows_are_display_only(window, pid):
    radar, _ = evaluate({"channels": [channel([window])]})
    account = radar["channels"]["codex"]["accounts"]["default"]
    assert account["gauges"] == {pid: utc(NOW + 7200)}
    assert radar["ao_surge"]["quota_buckets"] == {}


@pytest.mark.parametrize(
    ("cid", "window", "ao_provider", "slot"),
    [
        ("codex", gauge(), "codex", "weekly"),
        ("kimi", gauge(), "kimi-code", "weekly"),
        ("workbuddy", gauge(), "codebuddy", "weekly"),
        ("alibabatokenplan", gauge(period_id="month", period="月", minutes=43200), "bailian", "monthly"),
    ],
)
def test_long_windows_project_to_mapped_ao_bucket(cid, window, ao_provider, slot):
    radar, _ = evaluate({"channels": [channel([window], cid=cid)]})
    expected = {"weekly": None, "monthly": None}
    expected[slot] = utc(NOW + 7200)
    assert radar["ao_surge"]["quota_buckets"] == {f"{ao_provider}::default": expected}


@pytest.mark.parametrize("remaining", [0.0, 5.0])
def test_long_window_requires_more_than_five_percent(remaining):
    radar, _ = evaluate({"channels": [channel([gauge(remaining=remaining)])]})
    assert radar["ao_surge"]["quota_buckets"] == {}


def test_long_window_requires_future_reset_and_finite_percentage():
    radar, _ = evaluate({"channels": [channel([gauge(reset=NOW), gauge(remaining=math.inf)])]})
    assert radar["ao_surge"]["quota_buckets"] == {}


def test_idle_five_hour_requires_full_and_no_reset():
    radar, _ = evaluate(
        {"channels": [channel([gauge(period_id="5h", period="5h", minutes=300, remaining=99.95, reset=None)])]}
    )
    assert radar["channels"]["codex"]["accounts"]["default"]["idle_5h_ready"] is True


@pytest.mark.parametrize(("remaining", "reset"), [(99.94, None), (100.0, NOW + 60)])
def test_idle_five_hour_rejects_partial_or_active(remaining, reset):
    radar, _ = evaluate(
        {"channels": [channel([gauge(period_id="5h", period="5h", minutes=300, remaining=remaining, reset=reset)])]}
    )
    assert radar["channels"]["codex"]["accounts"]["default"]["idle_5h_ready"] is False


def test_multisession_claim_change_does_not_mark_just_reset():
    digest_a = hashlib.sha256(b"account-a").hexdigest()
    digest_b = hashlib.sha256(b"account-b").hexdigest()
    old_accounts = [{"account_key": "acc_0123456789ab", "claim_digest": digest_a, "gauges": [gauge(remaining=50.0)]}]
    _, old_state = evaluate({"channels": [channel([], accounts=old_accounts)]})
    accounts = [{"account_key": "acc_0123456789ab", "claim_digest": digest_b, "gauges": [gauge(remaining=90.0)]}]
    radar, _ = evaluate({"channels": [channel([], accounts=accounts)]}, state=old_state)
    account = radar["channels"]["codex"]["accounts"]["acc_0123456789ab"]
    assert account["just_reset_until"] is None


def rss_item(guid: str, text: str, *, pub_date: str = "Tue, 29 Dec 2026 05:00:00 UTC") -> str:
    return f"<item><guid>{guid}</guid><pubDate>{pub_date}</pubDate><title>{text}</title></item>"


def rss_document(*items: str, declaration: str = "") -> bytes:
    return (declaration + "<rss><channel>" + "".join(items) + "</channel></rss>").encode("utf-8")


RSS_URL = "https://reset-tracker.com/feed.xml"
STATUS_URL = "https://reset-tracker.com/api/v1/status.json"
BEFORE_RESET = datetime.fromisoformat("2026-12-29T15:00:00Z").timestamp()
AFTER_RESET = datetime.fromisoformat("2026-12-30T03:03:00Z").timestamp()
TARGET = "2026-12-30T08:00:00Z"


def status_document(**products):
    return json.dumps({"schemaVersion": "1.0", "products": products}).encode()


def scheduled_product(*, published="2026-12-29T00:58:05+00:00", exact=None, estimate=TARGET, kind="reset"):
    return {"scheduledReset": {
        "kind": kind, "scheduledAt": exact, "estimatedWindowEnd": estimate, "publishedAt": published,
    }}


@pytest.mark.parametrize("exact,estimate", [
    (None, "2026-12-30T08:00:00+00:00"),
    ("2026-12-30T17:00:00+09:00", "2026-12-30T09:00:00Z"),
    ("2026-12-30T07:00:00", TARGET),
], ids=["estimated", "exact", "invalid-exact"])
def test_status_schedule_lights_card_and_surge(monkeypatch, exact, estimate):
    raw = rss_document(rss_item("codex:reset:2026-12-28", "Codex reset", pub_date="Mon, 28 Dec 2026 00:04:56 GMT"))
    document = status_document(codex=scheduled_product(exact=exact, estimate=estimate))
    install_fake_opener(monkeypatch, {
        RSS_URL: FakeResponse(raw),
        STATUS_URL: FakeResponse(b"\xef\xbb\xbf" + document),
        "https://theresetwars.com/api/resets.json": FakeResponse(b"[]"),
    })
    events, status, _ = reset_radar.fetch_external_events(now=BEFORE_RESET)
    assert status == "ok"
    radar, state = reset_radar.evaluate_radar_snapshot({"channels": [channel([])]}, events, None, now=BEFORE_RESET)
    assert radar["channels"]["codex"]["official_event"] == {
        "event_id": "codex:advance_notice:2026-12-29", "kind": "advance_notice",
        "published_at": "2026-12-29T00:58:05Z",
        "target_at": TARGET, "occurred_at": None,
    }
    assert radar["ao_surge"]["providers"] == {"codex": {"target_at": TARGET, "kind": "advance_notice"}}
    assert state["external_events"] == [{
        "event_id": "codex:advance_notice:2026-12-29", "kind": "advance_notice", "providers": ["codex"],
        "published_at": "2026-12-29T00:58:05Z", "scheduled_reset_at": TARGET,
        "redeem_deadline_at": None, "occurred_at": None, "source": "status",
    }]


def test_tbd_projection_priority_expiry_and_provider_gating():
    latest = {"scheduledReset": {"publishedAt": utc(NOW)}}
    prior = scheduled_product(estimate=None, published=utc(NOW - 1))
    prior.update(latestResetAt=utc(NOW), latestEvent={"type": "banked", "deadlineAt": utc(NOW + 30)})
    events = reset_radar.parse_status_json(status_document(codex=latest, openai=prior, claude=latest), now=NOW)
    assert len(events) == 3
    radar, state = evaluate(None, events)
    notice = {"kind": "advance_notice_tbd", "target_at": None, "until_at": utc(NOW + 129600)}
    assert radar["ao_surge"]["providers"] == {"codex": notice}
    assert radar["channels"]["codex"]["official_event"] == {
        **notice, "occurred_at": None, "published_at": utc(NOW),
        "event_id": f"codex:advance_notice_tbd:{utc(NOW)[:10]}"}
    assert "claude-code" not in radar["channels"]
    native, _ = evaluate({"channels": [channel([], cid="claude-code")]}, events)
    assert native["ao_surge"]["providers"]["claude-code"] == notice
    timed = reset_radar.parse_status_json(status_document(codex=scheduled_product(exact=utc(NOW + 90))), now=NOW)
    assert evaluate(None, events + timed)[0]["ao_surge"]["providers"]["codex"]["kind"] == "advance_notice"
    for offset in (129600, 129601):
        expired, _ = reset_radar.evaluate_radar_snapshot(None, state["external_events"], None, now=NOW + offset)
        assert expired["channels"] == {} and expired["ao_surge"]["providers"] == {}
    for invalid in ({"published_at": utc(NOW + 1)}, {"until_at": utc(NOW + 129601)}, {"until_at": None}):
        assert evaluate(None, [{**state["external_events"][0], **invalid}])[1]["external_events"] == []


@pytest.mark.parametrize("published", [None, "invalid", utc(NOW)[:-1], utc(NOW + 1), utc(NOW - 129600)])
def test_tbd_rejects_unknown_future_or_expired_publication(published):
    raw = status_document(codex=scheduled_product(published=published, estimate=None))
    assert reset_radar.parse_status_json(raw, now=NOW) == []


@pytest.mark.parametrize("field", ["publishedAt", "latestResetAt", "completedAt", "announcedAt"])
@pytest.mark.parametrize("delay", [3, 300, 301])
def test_tbd_clock_skew_rechecks_without_losing_other_products(monkeypatch, field, delay):
    future = utc(NOW + delay)
    product = scheduled_product(published=future if field == "publishedAt" else utc(NOW), estimate=None)
    if field == "latestResetAt":
        product[field] = future
    elif field != "publishedAt":
        product["latestEvent"] = {"type": "global", field: future}
    raw = status_document(codex=product, google={"latestResetAt": utc(NOW)})
    state = {}
    for now in (NOW, NOW + 900):
        opener, _ = install_fake_opener(monkeypatch, {
            RSS_URL: FakeResponse(rss_document()),
            STATUS_URL: FakeResponse(raw, headers={"ETag": "a", "Last-Modified": "b"}),
            "https://theresetwars.com/api/resets.json": FakeResponse(b"[]"),
        })
        events, status, cache = reset_radar.fetch_external_events(now=now, prev_state=state)
        assert status == "ok"
        radar, state = reset_radar.evaluate_radar_snapshot(None, events, state, now=now)
        state["http_cache"] = cache
        assert radar["channels"]["agy-gemini"]["official_event"]["kind"] == "recent_reset"
        expected_notice = now >= NOW + delay if field == "publishedAt" else now < NOW + delay
        assert ("codex" in radar["ao_surge"]["providers"]) == expected_notice
        if delay == 301:
            assert cache["status"]["etag"] and cache["status"]["last_resets"]
            break
        if now == NOW:
            assert set(cache) == {"rss", "json"}
        else:
            request, = [req for req, _ in opener.calls if req.full_url == STATUS_URL]
            assert not request.get_header("If-None-Match") and not request.get_header("If-Modified-Since")
            assert cache["status"]["last_modified"] and cache["status"]["last_resets"]


def test_tbd_fulfilled_at_publication_and_banked_clock_skew(monkeypatch):
    notice = scheduled_product(published=utc(NOW), estimate=None)
    raw = status_document(codex={**notice, "latestResetAt": utc(NOW)},
                          google={**notice, "latestResetAt": utc(NOW + 3), "latestEvent": {"type": "banked"}})
    install_fake_opener(monkeypatch, {
        RSS_URL: FakeResponse(rss_document()), STATUS_URL: FakeResponse(raw, headers={"ETag": "a"}),
        "https://theresetwars.com/api/resets.json": FakeResponse(b"[]"),
    })
    events, status, cache = reset_radar.fetch_external_events(now=NOW)
    assert status == "ok" and cache["status"]["etag"]
    radar, _ = evaluate(None, events)
    assert set(radar["ao_surge"]["providers"]) == {"agy-gemini", "agy-claude"}
    assert radar["channels"]["codex"]["official_event"]["kind"] == "recent_reset"


def test_status_stale_schedule_with_rss_reset_and_later_announcement():
    feed = rss_document(rss_item("codex:reset:2026-12-30", "Codex reset", pub_date="Wed, 30 Dec 2026 01:37:03 GMT"))
    resets = reset_radar.parse_rss_feed(feed, now=AFTER_RESET)
    stale = reset_radar.parse_status_json(status_document(codex=scheduled_product()), now=AFTER_RESET)
    assert len(stale) == 1
    radar, state = reset_radar.evaluate_radar_snapshot(None, stale + resets, None, now=AFTER_RESET)
    assert radar["channels"]["codex"]["official_event"] == {
        "kind": "recent_reset", "event_id": "codex:reset:2026-12-30",
        "published_at": "2026-12-30T01:37:03Z",
        "occurred_at": "2026-12-30T01:37:03Z", "target_at": None,
    }
    assert "codex" not in radar["ao_surge"]["providers"]
    assert state["external_events"] == resets
    raw = status_document(codex=scheduled_product(published="2026-12-30T02:30:00Z"))
    fresh = reset_radar.parse_status_json(raw, now=AFTER_RESET)
    radar, _ = reset_radar.evaluate_radar_snapshot(None, resets + stale + fresh, state, now=AFTER_RESET)
    assert radar["channels"]["codex"]["official_event"]["event_id"] == "codex:advance_notice:2026-12-30"
    assert radar["ao_surge"]["providers"]["codex"] == {"target_at": TARGET, "kind": "advance_notice"}


@pytest.mark.parametrize("cached_source", ["rss", "status", "rss_tbd"])
def test_status_cached_reset_outlives_card_when_other_source_refreshes(monkeypatch, cached_source):
    import urllib.error

    if cached_source.startswith("rss"):
        url, other_url = RSS_URL, STATUS_URL
        reset = rss_document(rss_item("codex:reset:2026-12-30", "Codex reset", pub_date="Wed, 30 Dec 2026 01:37:03 GMT"))
        notice = status_document(codex=scheduled_product(estimate=None if cached_source == "rss_tbd" else TARGET))
    else:
        url, other_url = STATUS_URL, RSS_URL
        reset = status_document(codex={"latestResetAt": "2026-12-30T01:37:03.000+00:00"})
        notice = rss_document(rss_item("codex:advance_notice:2026-12-29", TARGET))
    state = {}
    for clock in ("03:03", "07:38", "07:53"):
        now = datetime.fromisoformat(f"2026-12-30T{clock}:00Z").timestamp()
        response = (FakeResponse(reset, headers={"ETag": "reset"}) if not state
                    else urllib.error.HTTPError(url, 304, "Not Modified", None, None))
        opener, _ = install_fake_opener(monkeypatch, {
            url: response, other_url: FakeResponse(notice),
            "https://theresetwars.com/api/resets.json": FakeResponse(b"[]"),
        })
        events, status, cache = reset_radar.fetch_external_events(now=now, prev_state=state)
        assert status == "ok"
        assert cache[cached_source.removesuffix("_tbd")]["last_resets"][0]["occurred_at"] == "2026-12-30T01:37:03Z"
        if state:
            request, = [req for req, _ in opener.calls if req.full_url == url]
            assert request.get_header("If-None-Match") == "reset"
        radar, state = reset_radar.evaluate_radar_snapshot(None, events, state, now=now)
        state["http_cache"] = cache
        assert radar["ao_surge"]["providers"] == {}
        if clock != "03:03":
            assert radar["channels"] == {}


def test_upcoming_reset_filters_only_fulfilled_providers_before_history_pruning():
    notice = rss_document(rss_item("google:advance_notice:2026-12-29", TARGET, pub_date="Tue, 29 Dec 2026 05:00:00 GMT"))
    events = reset_radar.parse_rss_feed(notice, now=BEFORE_RESET)
    for field in ("occurred_at", "scheduled_reset_at"):
        reset = {"kind": "global", "event_id": "fulfilled", "providers": ["agy-gemini"], field: "2026-12-29T05:00:00Z"}
        earlier = {**reset, "event_id": "previous", field: "2026-12-29T04:59:59Z"}
        radar, state = reset_radar.evaluate_radar_snapshot(None, events + [reset, earlier], None, now=BEFORE_RESET)
        assert set(radar["ao_surge"]["providers"]) == {"agy-claude"}
        assert state["external_events"] == [{**events[0], "providers": ["agy-claude"]}]


@pytest.mark.parametrize("age", [21600, 21601])
def test_upcoming_missing_publication_only_suppressed_for_six_hours(age):
    raw = status_document(codex=scheduled_product(published="invalid"))
    notices = reset_radar.parse_status_json(raw, now=AFTER_RESET)
    assert notices[0]["published_at"] is None
    assert notices[0]["event_id"] == "codex:advance_notice:2026-12-30"
    reset = {"kind": "global", "providers": ["codex"], "event_id": "reset", "occurred_at": utc(AFTER_RESET - age)}
    radar, _ = reset_radar.evaluate_radar_snapshot(None, notices + [reset], None, now=AFTER_RESET)
    assert ("codex" in radar["ao_surge"]["providers"]) == (age > 21600)
    rss = rss_document(rss_item("codex:advance_notice:2026-12-30", TARGET, pub_date=""))
    events = reset_radar.parse_rss_feed(rss, now=AFTER_RESET)
    radar, _ = reset_radar.evaluate_radar_snapshot(None, events + [reset], None, now=AFTER_RESET)
    assert radar["ao_surge"]["providers"]["codex"]["target_at"] == TARGET


def test_upcoming_lab_mapping_and_native_detection():
    raw = status_document(antigravity=scheduled_product(), grok=scheduled_product(), unknown=scheduled_product(),
                          codex=None, other={"scheduledReset": None})
    events = reset_radar.parse_status_json(raw, now=BEFORE_RESET)
    assert [event["event_id"] for event in events] == ["antigravity:advance_notice:2026-12-29"]
    radar, _ = reset_radar.evaluate_radar_snapshot(None, events, None, now=BEFORE_RESET)
    assert set(radar["channels"]) == set(radar["ao_surge"]["providers"]) == {"agy-gemini", "agy-claude"}
    native = reset_radar.parse_status_json(status_document(claude=scheduled_product()), now=BEFORE_RESET)
    agy = channel([], cid="agy-claude")
    for doc in (None, {"channels": [agy, {"id": "claude-code", "detected": False}]}):
        radar, state = reset_radar.evaluate_radar_snapshot(doc, native, None, now=BEFORE_RESET)
        assert "claude-code" not in radar["channels"]
        assert radar["ao_surge"]["providers"] == {}
    doc = {"channels": [agy, channel([], cid="claude-code")]}
    radar, _ = reset_radar.evaluate_radar_snapshot(doc, state["external_events"], state, now=BEFORE_RESET)
    assert radar["channels"]["agy-claude"]["official_event"] is None
    assert radar["channels"]["claude-code"]["official_event"]["event_id"] == "claude-code:advance_notice:2026-12-29"
    assert radar["ao_surge"]["providers"] == {"claude-code": {"target_at": TARGET, "kind": "advance_notice"}}


@pytest.mark.parametrize("kind", [None, "global", "advance_notice"])
def test_status_product_key_precedes_name_and_name_is_fallback(kind):
    product = scheduled_product(published="2026-12-29T16:00+01:00", kind=kind)
    raw = status_document(codex={**product, "name": "Claude"}, alias={**product, "name": "Antigravity"},
                          openai=scheduled_product(estimate="2026-12-30T09:00:00Z"))
    events = reset_radar.parse_status_json(raw, now=BEFORE_RESET)
    assert [event["event_id"] for event in events] == [
        "codex:advance_notice:2026-12-29", "antigravity:advance_notice:2026-12-29",
    ]
    assert events[0]["published_at"] == "2026-12-29T15:00:00Z"
    assert events[0]["providers"] == ["codex"]
    assert events[0]["scheduled_reset_at"] == TARGET


@pytest.mark.parametrize("target", ["2026-12-30", "2026-12-30T08:00:00", "2026-12-29T15:00Z", "2026-12-29T14:59Z"])
def test_status_rejects_inexact_or_expired_targets(target):
    raw = status_document(codex=scheduled_product(estimate=target), google=scheduled_product(exact="2026-12-29T15:00Z"))
    assert reset_radar.parse_status_json(raw, now=BEFORE_RESET) == []


@pytest.mark.parametrize("prefix", [b"\xff\xfe", b"\xfe\xff", b"\x00\x00\xfe\xff", b"\x00", b"\xff"])
def test_status_rejects_ambiguous_encoding(prefix):
    with pytest.raises(ValueError):
        reset_radar.parse_status_json(prefix + status_document(), now=BEFORE_RESET)


def test_status_requires_bytes():
    with pytest.raises(TypeError):
        reset_radar.parse_status_json("{}", now=BEFORE_RESET)


@pytest.mark.parametrize("raw", [b"[]", b"{}", b'{"products": null}', b'{"products": []}'])
def test_status_invalid_products_degrades_only_this_source(monkeypatch, raw):
    with pytest.raises(ValueError, match="status JSON products must be an object"):
        reset_radar.parse_status_json(raw, now=AFTER_RESET)
    feed = rss_document(rss_item("codex:advance_notice:2026-12-29", TARGET))
    install_fake_opener(monkeypatch, {
        RSS_URL: FakeResponse(feed), STATUS_URL: FakeResponse(raw),
        "https://theresetwars.com/api/resets.json": FakeResponse(b"[]"),
    })
    events, status, cache = reset_radar.fetch_external_events(now=AFTER_RESET)
    assert status == "degraded"
    assert set(cache) == {"rss", "json"}
    assert [event["scheduled_reset_at"] for event in events] == [TARGET]


@pytest.mark.parametrize("stamp,expected", [
    ("2026-12-30T01:37:03.000+00:00", "2026-12-30T01:37:03Z"),
    ("2026-12-28T21:11:06.622000+00:00", "2026-12-28T21:11:06Z"),
    ("2026-12-28T00:04:56.000Z", "2026-12-28T00:04:56Z"),
    ("2026-12-28T00:04:56.1Z", "2026-12-28T00:04:56Z"),
    ("2026-12-28T00:04:56.123456789Z", "2026-12-28T00:04:56Z"),
    ("2026-12-28T00:04:56.1234567890Z", None),
])
def test_external_fractional_seconds_require_one_to_nine_digits(stamp, expected):
    raw = json.dumps([{"id": "fraction", "lab": "codex", "type": "global", "atUtc": stamp}]).encode()
    event, = reset_radar.parse_resets_json(raw, now=AFTER_RESET)
    assert event["occurred_at"] == expected


@pytest.mark.parametrize("published", ["2026-12-29T00:58:05+00:00", "2026-12-30T01:37:03Z"])
def test_status_fulfilled_schedule_suppressed_even_when_rss_fails(monkeypatch, published):
    product = scheduled_product(published=published)
    product.update(latestResetAt="2026-12-30T01:37:03.000+00:00",
                   latestEvent={"type": "reset", "announcedAt": "2026-12-30T01:37:03+00:00"})
    install_fake_opener(monkeypatch, {
        RSS_URL: TimeoutError(), STATUS_URL: FakeResponse(status_document(codex=product)),
        "https://theresetwars.com/api/resets.json": FakeResponse(b"[]"),
    })
    events, status, _ = reset_radar.fetch_external_events(now=AFTER_RESET)
    assert status == "degraded"
    assert {event["kind"] for event in events} == {"global", "advance_notice"}
    radar, state = reset_radar.evaluate_radar_snapshot(None, events, None, now=AFTER_RESET, external_status=status)
    assert radar["channels"]["codex"]["official_event"] == {
        "kind": "recent_reset", "event_id": "codex:reset:2026-12-30",
        "published_at": "2026-12-30T01:37:03Z",
        "occurred_at": "2026-12-30T01:37:03Z", "target_at": None,
    }
    assert radar["ao_surge"]["providers"] == {}
    assert [event["kind"] for event in state["external_events"]] == ["global"]


def test_status_latest_reset_uses_first_available_confirmed_timestamp():
    raw = status_document(
        codex={"latestResetAt": "2026-12-30T01:37:03.000+00:00", "latestEvent": None},
        antigravity={"latestEvent": {"type": "global", "completedAt": "2026-12-28T21:11:06.622000+00:00",
                                     "announcedAt": "2026-12-28T00:04:56.000Z"}},
        claude={"latestEvent": {"type": "reset", "announcedAt": "2026-12-28T00:04:56.000Z"}},
        openai={"latestResetAt": TARGET}, google={"latestResetAt": utc(BEFORE_RESET), "latestEvent": {"type": "other"}},
    )
    events = reset_radar.parse_status_json(raw, now=AFTER_RESET)
    assert [(e["event_id"], e["occurred_at"]) for e in events] == [
        ("codex:reset:2026-12-30", "2026-12-30T01:37:03Z"),
        ("antigravity:reset:2026-12-28", "2026-12-28T21:11:06Z"),
        ("claude-code:reset:2026-12-28", "2026-12-28T00:04:56Z"),
    ]
    assert all(e["kind"] == "global" and e["source"] == "status" for e in events)


def test_status_fractional_reset_not_confirmed_until_it_occurs():
    raw = status_document(codex={"latestResetAt": "2026-12-30T03:03:00.622000+00:00"})
    assert reset_radar.parse_status_json(raw, now=AFTER_RESET + 0.621) == []
    event, = reset_radar.parse_status_json(raw, now=AFTER_RESET + 0.622)
    assert event["occurred_at"] == "2026-12-30T03:03:00Z"


@pytest.mark.parametrize("deadline", [
    {"redeemDeadlineAt": TARGET}, {"deadlineAt": TARGET}, {"summary": "Redeem by Dec 30, 16:00 UTC+8"},
])
def test_status_banked_issue_never_fulfills_an_unrelated_schedule(deadline):
    product = scheduled_product()
    product.update(latestResetAt="2026-12-30T01:37:03.000+00:00",
                   latestEvent={"type": "banked", "at": "2026-12-30", "announcedAt": "2026-12-30T01:37:03Z", **deadline})
    events = reset_radar.parse_status_json(status_document(claude=product), now=AFTER_RESET)
    assert sorted(event["kind"] for event in events) == ["advance_notice", "banked"]
    banked, = [e for e in events if e["kind"] == "banked"]
    assert banked["event_id"] == "claude-code:banked:2026-12-30"
    assert banked["redeem_deadline_at"] == TARGET
    assert banked["occurred_at"] is banked["scheduled_reset_at"] is None
    doc = {"channels": [channel([], cid="claude-code")]}
    radar, _ = reset_radar.evaluate_radar_snapshot(doc, events, None, now=AFTER_RESET)
    assert radar["channels"]["claude-code"]["official_event"]["kind"] == "advance_notice"
    assert radar["ao_surge"]["providers"] == {"claude-code": {"target_at": TARGET, "kind": "advance_notice"}}
    radar, _ = reset_radar.evaluate_radar_snapshot(doc, [banked], None, now=AFTER_RESET)
    assert radar["channels"]["claude-code"]["official_event"]["kind"] == "banked_deadline"
    assert radar["channels"]["claude-code"]["official_event"]["published_at"] == "2026-12-30T01:37:03Z"
    assert radar["ao_surge"]["providers"] == {}


@pytest.mark.parametrize("kind", ["banked", "other"])
def test_status_excludes_non_reset_schedules_and_expired_banked_deadlines(kind):
    product = scheduled_product(kind=kind)
    product.update(latestResetAt=utc(BEFORE_RESET), latestEvent={"type": "banked", "deadlineAt": utc(AFTER_RESET)})
    events = reset_radar.parse_status_json(status_document(codex=product), now=AFTER_RESET)
    assert events == []
    radar, _ = reset_radar.evaluate_radar_snapshot(None, events, None, now=AFTER_RESET)
    assert radar["channels"] == radar["ao_surge"]["providers"] == {}


def test_status_yearless_banked_summary_needs_event_date():
    latest = {"type": "banked", "announcedAt": utc(BEFORE_RESET), "summary": "Redeem by Dec 30, 16:00 UTC+8"}
    raw = status_document(codex={"latestEvent": latest})
    assert reset_radar.parse_status_json(raw, now=AFTER_RESET) == []


@pytest.mark.parametrize("estimate", [TARGET, None])
def test_status_only_sanitized_details_reach_events_and_disk(tmp_path, monkeypatch, capsys, estimate):
    import time

    monkeypatch.setenv("AI_QUOTA_HOME", str(tmp_path))
    monkeypatch.setattr(time, "time", lambda: BEFORE_RESET)
    product = scheduled_product(estimate=estimate)
    handle, link, text = "fixture_author", "https://example.invalid/post", "@sample Tomorrow = Reset"
    product["scheduledReset"].update(author=handle, url=link, text=text)
    product.update(latestResetAt="2026-12-29T00:00:00Z", latestEvent={
        "type": "reset", "source": link, "sourceName": handle, "originalPosts": ["raw post"], "summary": "fixture summary",
    })
    raw = status_document(codex=product)
    events = reset_radar.parse_status_json(raw, now=BEFORE_RESET)
    install_fake_opener(monkeypatch, {
        RSS_URL: FakeResponse(rss_document()), STATUS_URL: FakeResponse(raw, headers={"ETag": "test"}),
        "https://theresetwars.com/api/resets.json": FakeResponse(b"[]"),
    })
    assert reset_radar.main(["once"]) == 0
    radar = (tmp_path / "reset-radar.json").read_text()
    state = (tmp_path / "reset-radar-state.json").read_text()
    assert json.loads(radar)["ao_surge"]["providers"]["codex"]["target_at"] == estimate
    reset, = json.loads(state)["http_cache"]["status"]["last_resets"]
    assert reset["kind"] == "global" and not {"summary", "url"} & reset.keys()
    for notice in (events[-1], json.loads(state)["external_events"][0], json.loads(radar)["channels"]["codex"]["official_event"]):
        assert notice["summary"] == "Tomorrow = Reset"
        assert "url" not in notice
    log = capsys.readouterr()
    for marker in (handle, link, "@sample", "raw post", "fixture summary", "originalPosts"):
        assert marker not in repr(events) + radar + state + log.out + log.err


POST_ID = "1234567890" + "123456789"
POST_URL = f"https://x.com/example/status/{POST_ID}"
PRODUCT_URL = "https://reset-tracker.com/codex"
RESETS_URL = "https://theresetwars.com/api/resets.json"


def notice_product(text, url=None, *, estimate=TARGET, published="2026-12-29T00:58:05Z"):
    product = scheduled_product(estimate=estimate, published=published)
    product["scheduledReset"].update(text=text, url=url)
    return product


def parse_notice(product):
    event, = reset_radar.parse_status_json(status_document(codex=product), now=BEFORE_RESET)
    return event


@pytest.mark.parametrize("text,expected", [
    ("@sample Tomorrow = Reset", "Tomorrow = Reset"),
    ("  Re\u202eset\t@one \r\n@two  so\x01on\u200b ", "Reset soon"),
    ("mytoken = Reset", "mytoken = Reset"),
    ("next-token = Reset", "next-token = Reset"),
    ("@only", None), ("one@two", None), (["text"], None), ("", None),
    *(("🚀" * count, "🚀" * min(count, 160)) for count in (159, 160, 161)),
])
def test_notice_plain_text_and_unicode_scalar_limit(text, expected):
    event = parse_notice(notice_product(text, POST_URL))
    if expected is None:
        assert "summary" not in event
    else:
        assert event["summary"] == expected
    assert event["url"] == POST_URL


@pytest.mark.parametrize("key", [
    "apiKey", "api_key", "api-key", "secret", "token", "password", "passwd", "pwd", "auth",
    "credential", "accessKey", "access_key", "access-key", "clientSecret", "client_secret", "client-secret",
])
@pytest.mark.parametrize("separator", [":", "="])
def test_notice_secret_assignments_discard_whole_summary(key, separator):
    for spelling in (key.lower(), key.upper(), key.swapcase()):
        text = "r" * 156 + " " + spelling + " \t" + separator + " sample"
        assert "summary" not in parse_notice(notice_product(text))


@pytest.mark.parametrize("sensitive", [
    "sample" + "@example.invalid", "https://example.invalid", "www.example.invalid", "example.org/news",
    "BeArEr sample", "sk-" + "sample_value", "sess_" + "sample_value", "ghp_" + "sample" * 5,
    "github_pat_" + "sample" * 5, "eyJ" + "sample_header.sample_body.sample_signature", "a1" * 8,
    "se\u202ecret: sample",
])
def test_notice_sensitive_tail_after_scalar_limit(sensitive):
    text = "🚀" * 161 + " Other = " + sensitive
    assert "summary" not in parse_notice(notice_product(text))


def test_sensitive_notice_omitted_from_events_files_and_logs(tmp_path, monkeypatch, capsys):
    import time

    monkeypatch.setenv("AI_QUOTA_HOME", str(tmp_path))
    monkeypatch.setattr(time, "time", lambda: BEFORE_RESET)
    sensitive = ["person" + "@example.invalid", "Other = " + "ghp_" + "sample" * 4, "api-key: sample"]
    raw = status_document(**{
        name: notice_product("@someone " + "x" * 161 + " " + text, "https://x.com/%74oken%3Dsample")
        for name, text in zip(("codex", "google", "claude"), sensitive)
    })
    events = reset_radar.parse_status_json(raw, now=BEFORE_RESET)
    assert len(events) == 3 and all(not {"summary", "url"} & event.keys() for event in events)
    install_fake_opener(monkeypatch, {
        STATUS_URL: FakeResponse(raw), RSS_URL: FakeResponse(rss_document()), RESETS_URL: FakeResponse(b"[]"),
    })
    assert reset_radar.main(["once", "--json"]) == 0
    log = capsys.readouterr()
    files = (tmp_path / "reset-radar.json").read_text() + (tmp_path / "reset-radar-state.json").read_text()
    for marker in (*sensitive, "@someone", "https://", "sample", "x" * 160):
        assert marker not in repr(events) + files + log.out + log.err


@pytest.mark.parametrize("url", [
    PRODUCT_URL, "https://theresetwars.com/resets", POST_URL, POST_URL.replace("x.com", "twitter.com"),
])
def test_notice_source_url_precedence_and_query_removal(url):
    product = notice_product("Reset", url + "?tracking=drop#section")
    product["pageUrl"] = "https://x.com/fallback"
    assert parse_notice(product)["url"] == url
    product["scheduledReset"].pop("url")
    product["pageUrl"] = url + "#drop"
    assert parse_notice(product)["url"] == url
    scheme, _, host, path = url.split("/", 3)
    uppercase = f"{scheme.upper()}//{host.upper()}/{path}"
    assert parse_notice(notice_product("Reset", uppercase))["url"].lower() == url


@pytest.mark.parametrize("url", [
    None, 12, "//x.com/post", "http://x.com/post", "https://x.com.fake/post", "https://%78.com/post",
    "https://reset-tracKer.com/", "https://name@x.com/", "https://x.com:443/", "https://[bad",
    "https://x.com/\tpost", "https://x.com/a b", "https://x.com/\\post", "https://x.com/\u202e",
    "https://x.com/%0a", "https://x.com/%E2%80%AE", "https://x.com/%5c", "https://x.com/%250A",
    "https://x.com/%ff", "https://x.com/%0G", "https://x.com/post?drop=%0d",
    "https://x.com/user%40example.invalid", "https://x.com/to%6ben%3Dsample",
    "https://x.com/" + "sk-" + "sample_value", "https://x.com/else/" + POST_ID,
    POST_URL.replace("x.com", "reset-tracker.com"), POST_URL + "a", POST_URL + "/other",
    POST_URL.replace("example", "ab" * 8),
])
def test_notice_unsafe_url_falls_back_or_is_omitted(url):
    product = notice_product("Reset", url)
    assert "url" not in parse_notice(product)
    assert parse_notice({**product, "pageUrl": PRODUCT_URL})["url"] == PRODUCT_URL


@pytest.mark.parametrize("estimate,other", [(TARGET, "2026-12-30T09:00:00Z"), (None, None)])
def test_notice_same_day_replacement_is_whole_and_routing_is_unchanged(estimate, other):
    loser = notice_product("Old", POST_URL, estimate=other, published="2026-12-29T00:30:00Z")
    winner = notice_product("New", estimate=estimate)
    for products in (dict(openai=loser, codex=winner), dict(codex=winner, openai=loser)):
        event, = reset_radar.parse_status_json(status_document(**products), now=BEFORE_RESET)
        assert event["summary"] == "New" and "url" not in event
    doc = {"channels": [channel([gauge(reset=BEFORE_RESET + 7200)])]}
    baseline = parse_notice(scheduled_product(estimate=estimate))
    rich = {**event, "url": POST_URL}
    reset = {"source": "rss", "event_id": "reset", "providers": ["codex"], "kind": "global",
             "occurred_at": event["published_at"]}
    for now, extra in ((BEFORE_RESET, []), (BEFORE_RESET, [reset]), (BEFORE_RESET + 129600, [])):
        plain, _ = reset_radar.evaluate_radar_snapshot(doc, [baseline, *extra], None, now=now)
        detailed, _ = reset_radar.evaluate_radar_snapshot(doc, [rich, *extra], None, now=now)
        assert plain["ao_surge"] == detailed["ao_surge"]
        if extra or now != BEFORE_RESET:
            assert plain == detailed and not detailed["ao_surge"]["providers"]


def test_same_day_notice_dedup_precedes_second_precision_expiry():
    now = BEFORE_RESET + 0.1
    early = notice_product("First", POST_URL, estimate="2026-12-29T15:00:00.900Z")
    later = notice_product("Second", PRODUCT_URL)
    events = reset_radar.parse_status_json(status_document(openai=later, codex=early), now=now)
    assert [event["scheduled_reset_at"] for event in events] == ["2026-12-29T15:00:00Z"]
    radar, _ = reset_radar.evaluate_radar_snapshot(None, events, None, now=now)
    assert not radar["ao_surge"]["providers"]


def test_later_status_cannot_enrich_winning_rss_or_undetected_provider():
    rss = rss_document(rss_item("codex:advance_notice:2026-12-29", "2026-12-29T18:00:00Z", pub_date=""))
    product = notice_product("Later", POST_URL)
    events = reset_radar.parse_status_json(status_document(codex=product, claude=product), now=BEFORE_RESET)
    events.extend(reset_radar.parse_rss_feed(rss, now=BEFORE_RESET))
    radar, _ = reset_radar.evaluate_radar_snapshot(None, events, None, now=BEFORE_RESET)
    assert set(radar["channels"]) == set(radar["ao_surge"]["providers"]) == {"codex"}
    assert radar["channels"]["codex"]["official_event"] == {
        "kind": "advance_notice", "target_at": "2026-12-29T18:00:00Z",
        "event_id": "codex:advance_notice:2026-12-29", "occurred_at": None,
    }


def test_decode_rss_accepts_utf8_bom_and_ascii_declaration():
    raw = b'\xef\xbb\xbf<?xml version="1.0" encoding="us-ascii"?><rss />'
    assert reset_radar.decode_and_guard_rss_xml(raw).startswith("<?xml")


@pytest.mark.parametrize(
    "raw",
    [
        b"<rss>\x00</rss>",
        b"\xff\xfe<\x00r\x00s\x00s\x00/\x00>\x00",
        b"\xfe\xff\x00<\x00r\x00s\x00s\x00/\x00>",
        b"\xff\xfe\x00\x00<\x00\x00\x00r\x00\x00\x00s\x00\x00\x00s\x00\x00\x00/\x00\x00\x00>\x00\x00\x00",
        b"\x00\x00\xfe\xff\x00\x00\x00<\x00\x00\x00r\x00\x00\x00s\x00\x00\x00s\x00\x00\x00/\x00\x00\x00>",
        b'<?xml version="1.0" encoding="utf-16"?><rss />',
        b'<?xml version="1.0" encoding="latin1"?><rss />',
        b"<rss>\xff</rss>",
    ],
)
def test_decode_rss_rejects_ambiguous_or_non_utf8_bytes(raw):
    with pytest.raises((UnicodeDecodeError, ValueError)):
        reset_radar.decode_and_guard_rss_xml(raw)


@pytest.mark.parametrize("attack", ["<!DOCTYPE", "<!dOcTyPe", "<!ENTITY", "<!eNtItY"])
def test_rss_xxe_is_blocked_before_parser_on_same_text(monkeypatch, attack):
    import xml.etree.ElementTree as ET

    calls = []
    monkeypatch.setattr(ET, "fromstring", lambda text: calls.append(text))
    with pytest.raises(ValueError):
        reset_radar.parse_rss_feed(rss_document(attack), now=NOW)
    assert calls == []


def test_rss_maps_advance_notice_without_retaining_post_url():
    target = utc(NOW + 3600)
    raw = rss_document(rss_item("openai/codex:advance_notice:2026-12-29:https://reset-tracker.com/p", f"Codex reset at {target}"))
    events = reset_radar.parse_rss_feed(raw, now=NOW)
    assert len(events) == 1
    event = events[0]
    assert event["event_id"] == "openai/codex:advance_notice:2026-12-29"
    assert event["providers"] == ["codex"]
    assert event["scheduled_reset_at"] == target
    assert event["occurred_at"] is None
    assert event["redeem_deadline_at"] is None
    assert "http" not in repr(event)


def test_rss_keeps_antigravity_banked_and_claude_code_notice_separate():
    target = utc(NOW + 7200)
    raw = rss_document(
        rss_item("google/antigravity:banked:2026-12-29:https://reset-tracker.com/b", f"Redeem by {target}"),
        rss_item("anthropic/claude:advance_notice:2026-12-29:https://reset-tracker.com/a", target),
    )
    events = reset_radar.parse_rss_feed(raw, now=NOW)
    assert len(events) == 2
    assert events[0]["providers"] == ["agy-gemini", "agy-claude"]
    assert events[0]["redeem_deadline_at"] == target
    assert events[0]["scheduled_reset_at"] is None
    assert events[1]["providers"] == ["claude-code"]
    assert events[1]["event_id"] == "anthropic/claude:advance_notice:2026-12-29"
    assert events[1]["scheduled_reset_at"] == target


@pytest.mark.parametrize(("lab", "action"), [("anthropic", "global"), ("claude-code", "reset")])
def test_rss_claude_resets_only_map_to_native_channel(lab, action):
    event_id = f"{lab}:{action}:2026-12-29"
    raw = rss_document(rss_item(event_id, f"@ClaudeDevs reset at {utc(NOW - 60)}"))
    events = reset_radar.parse_rss_feed(raw, now=NOW)
    assert len(events) == 1
    assert events[0]["providers"] == ["claude-code"]
    assert events[0]["event_id"] == event_id
    assert events[0]["kind"] == "global"
    assert events[0]["occurred_at"] == utc(NOW - 60)


@pytest.mark.parametrize("text", ["Reset on 2026-12-29", "Reset at 2026-12-29T18:00:00"])
def test_rss_date_only_and_naive_times_are_not_targets(text):
    raw = rss_document(rss_item("openai/codex:advance_notice:2026-12-29:https://reset-tracker.com/p", text))
    event = reset_radar.parse_rss_feed(raw, now=NOW)[0]
    assert event["scheduled_reset_at"] is None


def test_rss_global_separates_future_schedule_and_past_occurrence():
    future = utc(NOW + 3600)
    past = utc(NOW - 60)
    raw = rss_document(
        rss_item("openai/codex:global:2026-12-29:https://reset-tracker.com/f", future),
        rss_item("openai/codex:global:2026-12-28:https://reset-tracker.com/p", past),
    )
    events = reset_radar.parse_rss_feed(raw, now=NOW)
    assert events[0]["scheduled_reset_at"] == future
    assert events[0]["occurred_at"] is None
    assert events[1]["scheduled_reset_at"] is None
    assert events[1]["occurred_at"] == past


def test_rss_duplicate_guid_is_emitted_once_and_pubdate_is_not_a_target():
    duplicate = rss_item(
        "openai/codex:advance_notice:2026-12-29:https://reset-tracker.com/p",
        "Reset on 2026-12-29",
        pub_date="Tue, 29 Dec 2026 18:00:00 UTC",
    )
    events = reset_radar.parse_rss_feed(rss_document(duplicate, duplicate), now=NOW)
    assert len(events) == 1
    assert events[0]["scheduled_reset_at"] is None
    assert events[0]["published_at"] == "2026-12-29T18:00:00Z"


@pytest.mark.parametrize("action", ["reset", "global"])
def test_rss_live_reset_uses_past_publication_for_six_hour_card_only(action):
    from datetime import datetime

    now = datetime.fromisoformat("2026-12-28T22:00:00Z").timestamp()
    occurred = "2026-12-28T21:11:06Z"
    event_id = f"antigravity:{action}:2026-12-28"
    raw = rss_document(
        f"<item><guid>{event_id}:https://example.invalid/post</guid>"
        "<pubDate>Mon, 28 Dec 2026 21:11:06 GMT</pubDate><title>Antigravity reset</title>"
        "<description>Public reset announcement. Applies to: Paid users.</description></item>"
    )
    events = reset_radar.parse_rss_feed(raw, now=now)
    assert len(events) == 1
    assert events[0]["kind"] == "global"
    assert events[0]["published_at"] == events[0]["occurred_at"] == occurred
    assert events[0]["scheduled_reset_at"] is events[0]["redeem_deadline_at"] is None
    radar, state = reset_radar.evaluate_radar_snapshot(None, events, None, now=now)
    assert radar["ao_surge"]["providers"] == {}
    for provider in ("agy-gemini", "agy-claude"):
        assert radar["channels"][provider]["official_event"] == {
            "event_id": event_id, "kind": "recent_reset", "target_at": None, "occurred_at": occurred,
            "published_at": occurred,
        }
    expired, _ = reset_radar.evaluate_radar_snapshot(
        None, state["external_events"], state, now=datetime.fromisoformat(occurred).timestamp() + 21601
    )
    assert expired["channels"] == expired["ao_surge"]["providers"] == {}


@pytest.mark.parametrize("action", ["reset", "global", "advance_notice", "banked"])
def test_rss_live_future_publication_never_becomes_a_target(action):
    raw = rss_document(rss_item(f"codex:{action}:2026-12-29", "Public reset announcement."))
    events = reset_radar.parse_rss_feed(raw, now=NOW)
    assert len(events) == 1
    assert events[0]["published_at"] == "2026-12-29T05:00:00Z"
    assert events[0]["occurred_at"] is events[0]["scheduled_reset_at"] is events[0]["redeem_deadline_at"] is None
    radar, _ = evaluate(None, events)
    assert radar["channels"] == radar["ao_surge"]["providers"] == {}


@pytest.mark.parametrize(
    ("text", "deadline"),
    [
        ("Dec 24, 2026, 11:59 PM PT (Dec 25, 15:59 UTC+8)", "2026-12-25T07:59:00Z"),
        ("Jan 3, 2027, 4 PM PT (Jan 4, 08:00 UTC+8)", "2027-01-04T00:00:00Z"),
        ("Dec 25, 2026 15:59 UTC-08:00", "2026-12-25T23:59:00Z"),
        ("December 25, 2026, 11:59:03 PM UTC", "2026-12-25T23:59:03Z"),
        ("Dec 25 12:30 AM Z", "2026-12-25T00:30:00Z"),
        ("Dec 25, 15:59 +05:30", "2026-12-25T10:29:00Z"),
        ("Dec 25, 15:59 UTC+0530", "2026-12-25T10:29:00Z"),
    ],
)
def test_rss_live_banked_deadline_lights_codex_and_detected_claude_code_only(text, deadline):
    from datetime import datetime

    now = datetime.fromisoformat("2026-12-22T00:00:00Z").timestamp()
    raw = rss_document(
        "<item><guid>codex:banked:2026-12-21:https://example.invalid/post</guid>"
        "<pubDate>Mon, 21 Dec 2026 12:00:00 GMT</pubDate><title>Reset credit</title>"
        f"<description>redeemable by {text}</description></item>",
        rss_item("claude:banked:2026-12-21:https://example.invalid/other", text),
    )
    events = reset_radar.parse_rss_feed(raw, now=now)
    assert len(events) == 2
    assert events[0]["redeem_deadline_at"] == deadline
    assert events[0]["scheduled_reset_at"] is events[0]["occurred_at"] is None
    assert events[1]["providers"] == ["claude-code"]
    assert events[1]["redeem_deadline_at"] == deadline
    radar, state = reset_radar.evaluate_radar_snapshot(None, events, None, now=now)
    assert set(radar["channels"]) == {"codex"}
    assert radar["channels"]["codex"]["official_event"] == {
        "event_id": "codex:banked:2026-12-21", "kind": "banked_deadline", "target_at": deadline, "occurred_at": None,
        "published_at": "2026-12-21T12:00:00Z",
    }
    assert radar["ao_surge"]["providers"] == {}
    codex_event = radar["channels"]["codex"]["official_event"]
    native = channel([], cid="claude-code")
    doc = {"channels": [channel([]), native, channel([], cid="agy-claude")]}
    radar, _ = reset_radar.evaluate_radar_snapshot(doc, state["external_events"], state, now=now)
    assert radar["channels"]["codex"]["official_event"] == codex_event
    assert radar["channels"]["claude-code"]["official_event"] == {
        "event_id": "claude:banked:2026-12-21", "kind": "banked_deadline", "target_at": deadline, "occurred_at": None,
    }
    assert radar["channels"]["agy-claude"]["official_event"] is None
    assert radar["ao_surge"]["providers"] == {}

    native["detected"] = False
    radar, _ = reset_radar.evaluate_radar_snapshot(doc, events, None, now=now)
    assert "claude-code" not in radar["channels"]
    assert radar["ao_surge"]["providers"] == {}


@pytest.mark.parametrize("text", [
    "Dec 24, 2026, 11:59 PM PT", "Jan 4, 4 PM UTC", "Jan 4, 2027", "Jan 4, 08:00",
    "Jan 4, 08:00 UTC+08:60", "Jan 4, 08:00 UTC+25", "Jan 4, 08:00 UTC+", "Feb 30, 2027, 08:00 UTC",
])
def test_rss_live_invalid_text_and_past_publication_cannot_create_targets(text):
    raw = rss_document(*(
        rss_item(f"codex:{action}:2026-12-21", text, pub_date="Mon, 21 Dec 2026 12:00:00 GMT")
        for action in ("advance_notice", "banked")
    ))
    events = reset_radar.parse_rss_feed(raw, now=NOW)
    assert len(events) == 2
    for event in events:
        assert event["occurred_at"] is event["scheduled_reset_at"] is event["redeem_deadline_at"] is None
    radar, _ = evaluate(None, events)
    assert radar["channels"] == radar["ao_surge"]["providers"] == {}


@pytest.mark.parametrize("lab", ["anthropic", "claude", "anthropic/claude", "claude-code"])
def test_json_global_banked_and_anthropic_rules(lab):
    future = utc(NOW + 3600)
    past = utc(NOW - 60)
    import json

    raw = json.dumps(
        [
            {"id": "global-future", "lab": "openai/codex", "type": "global", "atUtc": future},
            {"id": "global-past", "lab": "openai/codex", "type": "global", "atUtc": past},
            {
                "id": "banked-card",
                "lab": "google/antigravity",
                "type": "banked",
                "atUtc": past,
                "text": f"Redeem by {future}",
            },
            {"id": "native", "lab": lab, "type": "global", "atUtc": future},
            {"id": "ignored", "lab": "claude-other", "type": "global", "atUtc": future},
        ]
    ).encode()
    events = reset_radar.parse_resets_json(raw, now=NOW)

    assert [event["event_id"] for event in events] == ["global-future", "global-past", "banked-card", "native"]
    assert events[0]["scheduled_reset_at"] == future
    assert events[1]["occurred_at"] == past
    assert events[2]["redeem_deadline_at"] == future
    assert events[2]["scheduled_reset_at"] is None
    assert events[3]["providers"] == ["claude-code"]
    assert events[3]["scheduled_reset_at"] == future

    native = channel([], cid="claude-code")
    doc = {"channels": [native, channel([], cid="agy-claude")]}
    radar, _ = evaluate(doc, [events[3]])
    assert radar["channels"]["claude-code"]["official_event"]["event_id"] == "native"
    assert radar["channels"]["agy-claude"]["official_event"] is None
    assert radar["ao_surge"]["providers"] == {"claude-code": {"target_at": future, "kind": "advance_notice"}}
    native["detected"] = False
    for snapshot in (None, doc):
        radar, _ = evaluate(snapshot, [events[3]])
        assert "claude-code" not in radar["channels"]
        assert radar["ao_surge"]["providers"] == {}


def test_no_snapshot_preserves_codex_and_antigravity_notices_alongside_claude_events():
    codex, google = utc(NOW + 7200), utc(NOW + 10800)
    raw = rss_document(
        rss_item("codex:advance_notice:2026-12-29", codex),
        rss_item("google:advance_notice:2026-12-29", google),
        rss_item("claude:advance_notice:2026-12-29", f"@ClaudeDevs reset at {utc(NOW + 3600)}"),
        rss_item("claude:banked:2026-12-29", f"@ClaudeDevs redeem by {utc(NOW + 600)}"),
    )
    radar, state = evaluate(None, reset_radar.parse_rss_feed(raw, now=NOW))
    targets = {"codex": codex, "agy-gemini": google, "agy-claude": google}
    assert set(radar["channels"]) == set(targets)
    assert radar["ao_surge"]["providers"] == {
        cid: {"kind": "advance_notice", "target_at": target} for cid, target in targets.items()
    }
    for cid, target in targets.items():
        official = radar["channels"][cid]["official_event"]
        assert official["kind"] == "advance_notice"
        assert official["target_at"] == target
    assert {e["kind"] for e in state["external_events"] if e["providers"] == ["claude-code"]} == {
        "advance_notice", "banked",
    }


def test_claude_events_stay_cached_until_detected_then_notice_takes_priority():
    future, deadline = utc(NOW + 3600), utc(NOW + 600)
    raw = rss_document(
        rss_item("anthropic/claude:advance_notice:2026-12-29", f"@ClaudeDevs reset at {future}"),
        rss_item("claude:banked:2026-12-29", f"@ClaudeDevs redeem by {deadline}"),
    )
    events = reset_radar.parse_rss_feed(raw, now=NOW)
    agy = channel([], cid="agy-claude")
    hidden = {"id": "claude-code", "detected": False}
    for doc in (None, {"channels": [agy]}, {"channels": [agy, hidden]}):
        radar, state = evaluate(doc, events)
        assert "claude-code" not in radar["channels"]
        assert radar["ao_surge"]["providers"] == {}
        assert {e["kind"]: e["providers"] for e in state["external_events"]} == {
            "advance_notice": ["claude-code"], "banked": ["claude-code"],
        }

    for native in (channel([], cid="claude-code"), {"id": "claude-code"}):
        radar, _ = evaluate({"channels": [agy, native]}, state["external_events"], state)
        assert radar["channels"]["claude-code"]["official_event"] == {
            "event_id": "anthropic/claude:advance_notice:2026-12-29", "kind": "advance_notice",
            "target_at": future, "occurred_at": None,
        }
        assert radar["channels"]["agy-claude"]["official_event"] is None
        assert radar["ao_surge"]["providers"] == {"claude-code": {"target_at": future, "kind": "advance_notice"}}


def test_json_banked_requires_explicit_future_deadline_not_issue_time():
    import json

    raw = json.dumps(
        [
            {
                "id": "banked-date",
                "lab": "google/antigravity",
                "type": "banked",
                "atUtc": utc(NOW + 3600),
                "text": "Redeem on 2026-12-29",
            },
            {
                "id": "banked-structured",
                "lab": "google/antigravity",
                "type": "banked",
                "atUtc": utc(NOW - 3600),
                "redeem_deadline_at": utc(NOW + 7200),
            },
        ]
    ).encode()
    events = reset_radar.parse_resets_json(raw, now=NOW)
    assert events[0]["redeem_deadline_at"] is None
    assert events[1]["redeem_deadline_at"] == utc(NOW + 7200)


def test_json_event_id_removes_long_url_hex_and_email():
    import json
    import re

    long_hex = "ab" * 16
    email = "person" + "@" + "example.invalid"
    event_id = f"https://reset-tracker.com/p/{long_hex}/{email}"
    raw = json.dumps([{"id": event_id, "lab": "openai/codex", "type": "global", "atUtc": utc(NOW - 1)}]).encode()
    event = reset_radar.parse_resets_json(raw, now=NOW)[0]
    assert "http" not in event["event_id"]
    assert "@" not in event["event_id"]
    assert re.search(r"[0-9a-fA-F]{16}", event["event_id"]) is None


def test_external_projection_separates_surge_banked_and_recent():
    future = utc(NOW + 3600)
    past = utc(NOW - 60)
    events = reset_radar.parse_rss_feed(
        rss_document(
            rss_item("openai:advance_notice:2026-12-29:https://reset-tracker.com/p", future),
            rss_item("google:banked:2026-12-29:https://reset-tracker.com/b", future),
            rss_item("openai:global:2026-12-28:https://reset-tracker.com/g", past),
        ),
        now=NOW,
    )
    radar, state = evaluate(None, events)

    assert radar["ao_surge"]["providers"] == {"codex": {"target_at": future, "kind": "advance_notice"}}
    assert radar["channels"]["codex"]["official_event"] == {
        "event_id": "openai:advance_notice:2026-12-29",
        "kind": "advance_notice",
        "target_at": future,
        "occurred_at": None,
    }
    assert radar["channels"]["agy-claude"]["official_event"]["kind"] == "banked_deadline"
    assert radar["channels"]["agy-gemini"]["official_event"]["kind"] == "banked_deadline"
    assert sorted(state["external_events"], key=lambda event: event["event_id"]) == sorted(
        events, key=lambda event: event["event_id"]
    )


def test_recent_reset_expires_after_six_hours_and_old_schedule_is_ignored():
    recent = reset_radar.parse_resets_json(
        __import__("json").dumps(
            [
                {"id": "recent", "lab": "openai/codex", "type": "global", "atUtc": utc(NOW - 21600)},
                {"id": "old", "lab": "openai/codex", "type": "global", "atUtc": utc(NOW - 21601)},
            ]
        ).encode(),
        now=NOW,
    )
    radar, _ = evaluate(None, recent)
    assert radar["channels"]["codex"]["official_event"] == {
        "event_id": "recent",
        "kind": "recent_reset",
        "target_at": None,
        "occurred_at": utc(NOW - 21600),
    }
    assert radar["ao_surge"]["providers"] == {}


def test_same_claim_percentage_jump_and_reset_advance_mark_just_reset():
    digest = hashlib.sha256(b"same-account").hexdigest()
    accounts = [{"account_key": "acc_0123456789ab", "claim_digest": digest, "gauges": [gauge(remaining=50)]}]
    _, state = evaluate({"channels": [channel([], accounts=accounts)]})
    accounts[0]["gauges"] = [gauge(remaining=70)]
    radar, state = evaluate({"channels": [channel([], accounts=accounts)]}, state=state)
    account = radar["channels"]["codex"]["accounts"]["acc_0123456789ab"]
    assert account["just_reset_until"] == utc(NOW + 1800)

    accounts[0]["gauges"] = [gauge(remaining=71, reset=NOW + 7200 + 3601)]
    radar, _ = evaluate({"channels": [channel([], accounts=accounts)]}, state=state)
    assert radar["channels"]["codex"]["accounts"]["acc_0123456789ab"]["just_reset_until"] == utc(NOW + 1800)


def test_default_single_account_jump_is_detected_but_missing_multi_claim_is_not():
    _, state = evaluate({"channels": [channel([gauge(remaining=40)])]})
    radar, _ = evaluate({"channels": [channel([gauge(remaining=60)])]}, state=state)
    assert radar["channels"]["codex"]["accounts"]["default"]["just_reset_until"] == utc(NOW + 1800)

    accounts = [{"account_key": "acc_0123456789ab", "gauges": [gauge(remaining=40)]}]
    _, state = evaluate({"channels": [channel([], accounts=accounts)]})
    accounts[0]["gauges"] = [gauge(remaining=90)]
    radar, _ = evaluate({"channels": [channel([], accounts=accounts)]}, state=state)
    assert radar["channels"]["codex"]["accounts"]["acc_0123456789ab"]["just_reset_until"] is None


def test_shared_baseline_fixture_matches_frozen_sidecar_exactly():
    from datetime import datetime, timezone

    base = datetime(2026, 12, 29, 6, 0, tzinfo=timezone.utc).timestamp()
    digest_a = hashlib.sha256(b"shared-a").hexdigest()
    digest_b = hashlib.sha256(b"shared-b").hexdigest()
    doc = {
        "channels": [
            channel(
                [],
                accounts=[
                    {
                        "account_key": "acc_0123456789ab",
                        "claim_digest": digest_a,
                        "gauges": [
                            gauge(remaining=80, reset=base + 72000),
                            gauge(period_id="day", period="日", minutes=1440, remaining=40, reset=base + 21600),
                        ],
                    },
                    {
                        "account_key": "acc_fedcba987654",
                        "claim_digest": digest_b,
                        "gauges": [gauge(remaining=85, reset=base + 432000)],
                    },
                ],
            ),
            channel(
                [
                    gauge(remaining=70, reset=base + 410400),
                    gauge(period_id="5h", period="5h", minutes=300, remaining=100, reset=None),
                ],
                cid="agy-claude",
            ),
            channel(
                [gauge(period_id="month", period="月", minutes=43200, remaining=75, reset=base + 36000)],
                cid="alibabatokenplan",
            ),
        ]
    }
    events = reset_radar.parse_rss_feed(
        rss_document(
            rss_item("openai:advance_notice:2026-12-29:https://reset-tracker.com/p", "2026-12-29T18:00:00Z"),
            rss_item("google:banked:2026-12-29:https://reset-tracker.com/b", "2026-12-29T20:00:00Z"),
        ),
        now=base,
    )
    radar, state = reset_radar.evaluate_radar_snapshot(doc, events, None, now=base)

    assert radar == {
        "schema_version": 1,
        "generated_at": "2026-12-29T06:00:00Z",
        "expires_at": "2026-12-29T06:15:00Z",
        "external_status": "ok",
        "channels": {
            "codex": {
                "official_event": {
                    "event_id": "openai:advance_notice:2026-12-29",
                    "published_at": "2026-12-29T05:00:00Z",
                    "kind": "advance_notice",
                    "target_at": "2026-12-29T18:00:00Z",
                    "occurred_at": None,
                },
                "accounts": {
                    "acc_0123456789ab": {
                        "gauges": {"week": "2026-12-30T02:00:00Z", "day": "2026-12-29T12:00:00Z"},
                        "just_reset_until": None,
                        "idle_5h_ready": False,
                    },
                    "acc_fedcba987654": {
                        "gauges": {"week": "2027-01-03T06:00:00Z"},
                        "just_reset_until": None,
                        "idle_5h_ready": False,
                    },
                },
            },
            "agy-claude": {
                "official_event": {
                    "event_id": "google:banked:2026-12-29",
                    "published_at": "2026-12-29T05:00:00Z",
                    "kind": "banked_deadline",
                    "target_at": "2026-12-29T20:00:00Z",
                    "occurred_at": None,
                },
                "accounts": {
                    "default": {
                        "gauges": {"week": "2027-01-03T00:00:00Z"},
                        "just_reset_until": None,
                        "idle_5h_ready": True,
                    }
                },
            },
            "alibabatokenplan": {
                "official_event": None,
                "accounts": {
                    "default": {
                        "gauges": {"month": "2026-12-29T16:00:00Z"},
                        "just_reset_until": None,
                        "idle_5h_ready": False,
                    }
                },
            },
        },
        "ao_surge": {
            "providers": {"codex": {"target_at": "2026-12-29T18:00:00Z", "kind": "advance_notice"}},
            "quota_buckets": {
                "codex::acc_0123456789ab": {"weekly": "2026-12-30T02:00:00Z", "monthly": None},
                "codex::acc_fedcba987654": {"weekly": "2027-01-03T06:00:00Z", "monthly": None},
                "agy-claude::default": {"weekly": "2027-01-03T00:00:00Z", "monthly": None},
                "bailian::default": {"weekly": None, "monthly": "2026-12-29T16:00:00Z"},
            },
        },
    }
    import re

    assert re.search(r"[0-9a-fA-F]{16}", repr(state)) is None
    assert re.search(r"https?://", repr(state)) is None


def test_atomic_write_uses_0600_replaces_file_and_leaves_no_temp(tmp_path):
    import json
    import stat

    path = tmp_path / "nested" / "reset-radar.json"
    reset_radar.write_radar_atomic(path, {"value": 1})
    reset_radar.write_radar_atomic(path, {"value": 2, "target": None})

    assert json.loads(path.read_text()) == {"value": 2, "target": None}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert [item.name for item in path.parent.iterdir()] == [path.name]


def test_atomic_write_rejects_symlink_without_touching_target(tmp_path):
    target = tmp_path / "target.json"
    target.write_text('{"keep":true}')
    path = tmp_path / "reset-radar.json"
    path.symlink_to(target)

    with pytest.raises(OSError):
        reset_radar.write_radar_atomic(path, {"replace": True})
    assert target.read_text() == '{"keep":true}'
    assert path.is_symlink()


def test_atomic_write_rejects_oversized_document(tmp_path):
    with pytest.raises(ValueError):
        reset_radar.write_radar_atomic(tmp_path / "reset-radar.json", {"data": "x" * 262144})


def compact_size(payload):
    return len(json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode())


def sized_sidecar(tmp_path, monkeypatch, size):
    """Fill a real snapshot with local accounts until its projected sidecar has the requested byte size."""
    import time

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("AI_QUOTA_HOME", str(tmp_path))
    monkeypatch.setattr(time, "time", lambda: BEFORE_RESET)
    raw = status_document(codex=notice_product("🚀 Reset", POST_URL), google=notice_product("Soon", PRODUCT_URL, estimate=None))
    events = reset_radar.parse_status_json(raw, now=BEFORE_RESET)
    fetches = []

    def fetch(**kwargs):
        fetches.append(kwargs["now"])
        return events, "ok", {}

    monkeypatch.setattr(reset_radar, "fetch_external_events", fetch)
    accounts = [{"account_key": "first"}]
    doc = {"channels": [channel([gauge(reset=BEFORE_RESET + 3600)]), channel([], cid="agy-claude"),
                        channel([], cid="local", accounts=accounts)]}

    def project():
        return reset_radar.evaluate_radar_snapshot(doc, events, None, now=BEFORE_RESET)[0]

    initial = compact_size(project())
    accounts.append({"account_key": "a0000"})
    count, padding = divmod(size - initial, compact_size(project()) - initial)
    accounts.extend({"account_key": f"a{i:04d}"} for i in range(1, count))
    for row in accounts[:padding]:
        row["account_key"] += "z"
    expected = project()
    assert compact_size(expected) == size and compact_size(doc) < 262144
    (tmp_path / "quota-snapshot.json").write_text(json.dumps(doc))
    writes = []
    write = reset_radar.write_radar_atomic

    def record_write(path, payload):
        if path.name == "reset-radar.json":
            writes.append(compact_size(payload))
        write(path, payload)

    monkeypatch.setattr(reset_radar, "write_radar_atomic", record_write)
    return expected, writes, fetches


@pytest.mark.parametrize("size", [262144, 262145])
def test_notice_public_capacity_exact_and_single_retry(tmp_path, monkeypatch, capsys, size):
    expected, writes, fetches = sized_sidecar(tmp_path, monkeypatch, size)
    assert reset_radar.main(["once", "--json"]) == 0
    if size > 262144:
        for name in ("codex", "agy-claude"):
            notice = expected["channels"][name]["official_event"]
            for key in ("published_at", "summary", "url"):
                del notice[key]
    public = tmp_path / "reset-radar.json"
    log = capsys.readouterr()
    assert not log.err and json.loads(log.out) == json.loads(public.read_text()) == expected
    assert writes == ([size] if size == 262144 else [size, compact_size(expected)])
    assert public.stat().st_size == writes[-1] <= 262144 and len(fetches) == 1
    assert POST_URL in (tmp_path / "reset-radar-state.json").read_text()


@pytest.mark.parametrize("existing", [True, False])
def test_notice_public_still_oversized_keeps_old_file_or_absence(tmp_path, monkeypatch, capsys, existing):
    public = tmp_path / "reset-radar.json"
    old = json.dumps(evaluate(None)[0], indent=2).encode()
    if existing:
        public.write_bytes(old)
    _, writes, fetches = sized_sidecar(tmp_path, monkeypatch, 264000)
    assert reset_radar.main(["once", "--json"]) == 1
    log = capsys.readouterr()
    assert log.out == "" and "public_sidecar_too_large" in log.err
    assert "https" not in log.err and "Reset" not in log.err
    assert len(writes) == 2 and 262144 < writes[1] < writes[0] and len(fetches) == 1
    assert public.read_bytes() == old if existing else not public.exists()


def test_notice_public_oversize_run_releases_lock_then_recovers(tmp_path, monkeypatch, capsys):
    import fcntl
    import signal
    import threading

    _, writes, fetches = sized_sidecar(tmp_path, monkeypatch, 264000)
    public = tmp_path / "reset-radar.json"
    waits = []

    def wait(stop, seconds):
        waits.append(seconds)
        with (tmp_path / "reset-radar.lock").open() as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if len(waits) == 1:
            assert not public.exists()
            (tmp_path / "quota-snapshot.json").unlink()
        else:
            stop.set()

    monkeypatch.setattr(signal, "signal", lambda *_: None)
    monkeypatch.setattr(threading.Event, "wait", wait)
    assert reset_radar.main(["run"]) == 0
    assert waits == [30, 30] and len(fetches) == 1
    assert len(writes) == 3 and writes[1] > 262144 >= writes[2]
    assert json.loads(public.read_text())["channels"]["codex"]["official_event"]["url"] == POST_URL
    assert capsys.readouterr().err.count("public_sidecar_too_large") == 1


@pytest.mark.parametrize("command", [["run"], ["once", "--json"]])
def test_notice_other_public_value_error_propagates_to_main(tmp_path, monkeypatch, capsys, command):
    import signal
    import threading

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("AI_QUOTA_HOME", str(tmp_path))
    monkeypatch.setattr(signal, "signal", lambda *_: None)
    monkeypatch.setattr(threading.Event, "wait", lambda *_: pytest.fail("unexpected retry"))
    monkeypatch.setattr(reset_radar, "fetch_external_events", lambda **kwargs: ([], "ok", {}))
    writes = []

    def fail_public(path, payload):
        if path.name == "reset-radar.json":
            writes.append(path)
            raise ValueError("invalid payload")

    monkeypatch.setattr(reset_radar, "write_radar_atomic", fail_public)
    assert reset_radar.main(command) == 1
    log = capsys.readouterr()
    assert len(writes) == 1 and log.out == "" and "public_sidecar_too_large" not in log.err


def test_private_capacity_drops_only_url_and_summary_before_pruning(tmp_path, monkeypatch):
    import time

    monkeypatch.setenv("AI_QUOTA_HOME", str(tmp_path))
    monkeypatch.setattr(time, "time", lambda: BEFORE_RESET)
    product = notice_product("Soon", PRODUCT_URL + "/" + "z" * 262144, estimate=None)
    install_fake_opener(monkeypatch, {
        STATUS_URL: FakeResponse(status_document(codex=product)), RSS_URL: FakeResponse(rss_document()),
        RESETS_URL: FakeResponse(b"[]"),
    })
    assert reset_radar.main(["once"]) == 0
    private = tmp_path / "reset-radar-state.json"
    event, = json.loads(private.read_text())["external_events"]
    assert private.stat().st_size <= 262144 and event["published_at"] == "2026-12-29T00:58:05Z"
    assert not {"summary", "url"} & event.keys()
    assert json.loads((tmp_path / "reset-radar.json").read_text())["ao_surge"]["providers"]["codex"]["target_at"] is None


class FakeResponse:
    def __init__(self, body: bytes, *, headers=None, chunks=None, status=200):
        self.body = body
        self.headers = headers or {}
        self.chunks = chunks
        self.status = status
        self.offset = 0
        self.read_sizes = []
        self.closed = False

    def read(self, size: int) -> bytes:
        self.read_sizes.append(size)
        if self.chunks is not None:
            return self.chunks.pop(0) if self.chunks else b""
        chunk = self.body[self.offset : self.offset + size]
        self.offset += len(chunk)
        return chunk

    def getheader(self, name):
        for key, value in self.headers.items():
            if key.lower() == name.lower():
                return value
        return None

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeRequest:
    def __init__(self, full_url, headers):
        self.full_url = full_url
        self.headers = headers

    def get_header(self, name):
        return next((value for key, value in self.headers.items() if key.lower() == name.lower()), None)


class FakeConnection:
    def __init__(self, factory, host, timeout):
        self.factory = factory
        self.base_url = f"https://{host}"
        self.timeout = timeout
        self.response = None
        self.sock = None

    def connect(self):
        self.sock = SocketStub()

    def request(self, method, path, headers=None):
        url = self.base_url + path
        response = self.factory.responses[url]
        self.factory.calls.append((FakeRequest(url, headers or {}), self.timeout))
        if isinstance(response, BaseException):
            raise response
        self.response = response
        self.sock = getattr(response, "sock", SocketStub())

    def getresponse(self):
        return self.response

    def close(self):
        if self.response is not None:
            self.response.close()


class FakeOpener:
    def __init__(self, responses):
        self.responses = {STATUS_URL: FakeResponse(status_document()), **responses}
        self.calls = []

    def open(self, request, timeout):
        self.calls.append((request, timeout))
        response = self.responses[request.full_url]
        if isinstance(response, BaseException):
            raise response
        return response

    def __call__(self, host, timeout, context):
        return FakeConnection(self, host, timeout)


def install_fake_opener(monkeypatch, responses):
    import http.client
    import urllib.request

    opener = FakeOpener(responses)
    monkeypatch.setattr(http.client, "HTTPSConnection", opener)
    monkeypatch.setattr(reset_radar, "_DeadlineHTTPSConnection", opener, raising=False)
    captured = {}

    def build_opener(*handlers):
        captured["handlers"] = handlers
        return opener

    monkeypatch.setattr(urllib.request, "build_opener", build_opener)
    return opener, captured


def test_fetch_uses_empty_proxy_handler_and_whitelisted_sources(monkeypatch):
    import json
    import urllib.request

    future = utc(NOW + 3600)
    rss = rss_document(rss_item("openai:advance_notice:2026-12-29:https://reset-tracker.com/p", future))
    responses = {
        "https://reset-tracker.com/feed.xml": FakeResponse(rss),
        STATUS_URL: FakeResponse(status_document()),
        "https://theresetwars.com/api/resets.json": FakeResponse(json.dumps([]).encode()),
    }
    opener, captured = install_fake_opener(monkeypatch, responses)
    proxy_args = []
    original_proxy = urllib.request.ProxyHandler

    def proxy_handler(proxies=None):
        proxy_args.append(proxies)
        return original_proxy(proxies)

    monkeypatch.setattr(urllib.request, "ProxyHandler", proxy_handler)
    events, status, cache = reset_radar.fetch_external_events(now=NOW)

    assert proxy_args == [{}]
    assert status == "ok"
    assert len(events) == 1
    assert set(cache) == {"rss", "status", "json"}
    assert all(req.get_header("Accept") == "application/rss+xml, application/json" for req, _ in opener.calls)
    assert {call[0].full_url for call in opener.calls} == set(responses)
    assert all(0 < call[1] <= 8.0 for call in opener.calls)


@pytest.mark.parametrize(("size", "expected_status"), [(524288, "ok"), (524289, "degraded")])
@pytest.mark.parametrize("url", [RSS_URL, STATUS_URL])
def test_fetch_enforces_exact_size_boundary(monkeypatch, size, expected_status, url):
    import json

    base = status_document() if url == STATUS_URL else b"<rss><channel></channel></rss>"
    body = base + b" " * (size - len(base))
    responses = {
        "https://reset-tracker.com/feed.xml": FakeResponse(rss_document()),
        url: FakeResponse(body),
        "https://theresetwars.com/api/resets.json": FakeResponse(json.dumps([]).encode()),
    }
    opener, _ = install_fake_opener(monkeypatch, responses)
    events, status, _ = reset_radar.fetch_external_events(now=NOW)

    assert status == expected_status
    assert events == []
    assert max(responses[url].read_sizes) <= 65536


def test_fetch_slow_stream_uses_monotonic_total_deadline(monkeypatch):
    import time

    rss = rss_document()
    responses = {
        "https://reset-tracker.com/feed.xml": FakeResponse(rss),
        "https://theresetwars.com/api/resets.json": FakeResponse(b"[]"),
    }
    install_fake_opener(monkeypatch, responses)
    ticks = iter([0.0] + [9.0] * 40)
    monkeypatch.setattr(time, "monotonic", lambda: next(ticks))
    events, status, _ = reset_radar.fetch_external_events(now=NOW)

    assert status == "degraded"
    assert events == []


@pytest.mark.parametrize("target", ["http://reset-tracker.com/feed.xml", "https://theresetwars.com/feed.xml"])
def test_fetch_rejects_cross_host_and_http_redirects(monkeypatch, target):
    responses = {
        "https://reset-tracker.com/feed.xml": FakeResponse(
            b"must-not-be-read", status=302, headers={"Location": target}
        ),
        "https://theresetwars.com/api/resets.json": FakeResponse(b"[]"),
    }
    opener, _ = install_fake_opener(monkeypatch, responses)
    events, status, _ = reset_radar.fetch_external_events(now=NOW)

    assert status == "degraded"
    assert events == []
    assert responses["https://reset-tracker.com/feed.xml"].read_sizes == []
    assert [call[0].full_url for call in opener.calls] == [
        "https://reset-tracker.com/feed.xml", STATUS_URL, "https://theresetwars.com/api/resets.json"
    ]


@pytest.mark.parametrize("revision", [None, 1, 2, 3, 4])
def test_status_cache_upgrade_and_reuse(monkeypatch, revision):
    import urllib.error

    headers = {"ETag": '"schedule"', "Last-Modified": "Tue, 29 Dec 2026 01:00:00 GMT"}
    bodies = {RSS_URL: rss_document(), STATUS_URL: status_document(codex=scheduled_product()),
              "https://theresetwars.com/api/resets.json": b"[]"}

    def serve_fresh():
        opener, _ = install_fake_opener(monkeypatch, {url: FakeResponse(body, headers=headers) for url, body in bodies.items()})
        return opener

    def serve_unchanged():
        opener, _ = install_fake_opener(monkeypatch, {
            url: urllib.error.HTTPError(url, 304, "Not Modified", None, None) for url in bodies
        })
        return opener

    serve_fresh()
    events, _, old_cache = reset_radar.fetch_external_events(now=BEFORE_RESET)
    for entry in old_cache.values():
        if revision is None:
            entry.pop("rev", None)
        else:
            entry["rev"] = revision
    if revision == 2:
        old_cache = {source: old_cache["rss"].copy() for source in ("rss", "html", "json")}
        events = [{**event, "source": "html"} for event in events]
    previous = {"http_cache": old_cache, "external_events": events}
    opener = serve_fresh()
    events, status, cache = reset_radar.fetch_external_events(now=BEFORE_RESET, prev_state=previous)
    assert all(req.get_header(header) is None for req, _ in opener.calls
               for header in ("If-None-Match", "If-Modified-Since"))
    assert status == "ok"
    assert {source: entry["rev"] for source, entry in cache.items()} == {"rss": 5, "status": 5, "json": 5}
    assert [event["source"] for event in events] == ["status"]
    serve_unchanged()
    assert reset_radar.fetch_external_events(now=BEFORE_RESET, prev_state=previous) == ([], "degraded", {})
    opener = serve_unchanged()
    state = {"http_cache": cache, "external_events": events}
    assert reset_radar.fetch_external_events(now=BEFORE_RESET, prev_state=state) == (events, "ok", cache)
    assert len(opener.calls) == 3
    for req, _ in opener.calls:
        assert req.get_header("If-None-Match") == headers["ETag"]
        assert req.get_header("If-Modified-Since") == headers["Last-Modified"]


def test_notice_disk_offline_and_same_source_304(tmp_path, monkeypatch, capsys):
    import re
    import time
    import urllib.error

    monkeypatch.setenv("AI_QUOTA_HOME", str(tmp_path))
    monkeypatch.setattr(time, "time", lambda: BEFORE_RESET)
    public = tmp_path / "reset-radar.json"
    private = tmp_path / "reset-radar-state.json"
    bodies = {
        STATUS_URL: status_document(codex=notice_product("@sample Re\u202eset", POST_URL + "?drop#fragment", estimate=None)),
        RSS_URL: rss_document(rss_item("google:advance_notice:2026-12-29:" + PRODUCT_URL, TARGET)),
        RESETS_URL: json.dumps([{"lab": "claude", "type": "global", "id": "native", "atUtc": TARGET,
                                 "text": "Do not copy", "url": PRODUCT_URL}]).encode(),
    }
    install_fake_opener(monkeypatch, {url: FakeResponse(body, headers={"ETag": "sample"}) for url, body in bodies.items()})

    def check_state():
        raw = private.read_text()
        assert re.findall(r'https?://[^"]+', raw) == [POST_URL]
        state = json.loads(raw)
        assert {entry["rev"] for entry in state["http_cache"].values()} == {5}
        events = {event["source"]: event for event in state["external_events"]}
        assert events["status"]["summary"] == "Reset" and events["status"]["url"] == POST_URL
        for source in ("rss", "json"):
            assert not {"summary", "url"} & events[source].keys()
        return state

    assert reset_radar.main(["once"]) == 0
    original = json.loads(public.read_text())
    state = check_state()
    reset = {"event_id": "old", "source": "rss", "kind": "global", "providers": ["codex"],
             "occurred_at": utc(BEFORE_RESET - 86400)}
    state["http_cache"]["rss"]["last_resets"] = [reset]
    contaminated = {**reset, "url": PRODUCT_URL, "summary": "Do not copy"}
    state["http_cache"]["rss"]["last_resets"] = [contaminated]
    private.write_text(json.dumps(state))
    state["http_cache"]["rss"]["last_resets"] = [reset]
    assert reset_radar.main(["once", "--offline"]) == 0
    assert check_state() == state
    assert json.loads(public.read_text())["channels"] == {}
    for event in state["external_events"]:
        if event["source"] != "status":
            event.update(summary="Do not copy", url=PRODUCT_URL)
    state["http_cache"]["rss"]["last_resets"] = [contaminated]
    private.write_text(json.dumps(state))
    install_fake_opener(monkeypatch, {url: urllib.error.HTTPError(url, 304, "Not Modified", None, None) for url in bodies})
    assert reset_radar.main(["once"]) == 0
    assert json.loads(public.read_text()) == original
    state = check_state()
    for event in state["external_events"]:
        if event["source"] == "status":
            event.update(summary="secret: sample", url="https://%78.com/invalid")
    private.write_text(json.dumps(state))
    assert reset_radar.main(["once"]) == 0
    assert json.loads(public.read_text())["ao_surge"] == original["ao_surge"]
    log = capsys.readouterr()
    for marker in ("Do not copy", "secret:", "https://", "@sample", "fragment"):
        assert marker not in public.read_text() + private.read_text() + log.out + log.err


def test_304_without_validators_cannot_reuse_notice(monkeypatch):
    import urllib.error

    install_fake_opener(monkeypatch, {STATUS_URL: urllib.error.HTTPError(STATUS_URL, 304, "Not Modified", None, None),
                                      RSS_URL: FakeResponse(rss_document()), RESETS_URL: FakeResponse(b"[]")})
    previous = {"http_cache": {"status": {"rev": 5}}, "external_events": [parse_notice(notice_product("Old", POST_URL))]}
    events, status, cache = reset_radar.fetch_external_events(now=BEFORE_RESET, prev_state=previous)
    assert status == "degraded" and "status" not in cache and events == []


def test_http_304_revalidates_cached_event_against_current_clock(monkeypatch):
    import urllib.error

    target = utc(NOW + 3600)
    raw = rss_document(rss_item("openai:advance_notice:2026-12-29:https://reset-tracker.com/p", target))
    first_responses = {
        "https://reset-tracker.com/feed.xml": FakeResponse(raw, headers={"ETag": "version-one"}),
        RESETS_URL: FakeResponse(b"[]", headers={"ETag": "resets-one"}),
    }
    install_fake_opener(monkeypatch, first_responses)
    events, status, cache = reset_radar.fetch_external_events(now=NOW)
    radar, state = reset_radar.evaluate_radar_snapshot(None, events, None, now=NOW, external_status=status)
    state["http_cache"] = cache
    assert radar["ao_surge"]["providers"]["codex"]["target_at"] == target

    second_responses = {
        url: urllib.error.HTTPError(url, 304, "Not Modified", None, None) for url in first_responses
    }
    opener, _ = install_fake_opener(monkeypatch, second_responses)
    events, status, _ = reset_radar.fetch_external_events(now=NOW + 3601, prev_state=state)
    radar, _ = reset_radar.evaluate_radar_snapshot(
        None, events, state, now=NOW + 3601, external_status=status
    )

    assert status == "ok"
    assert radar["ao_surge"]["providers"] == {}
    assert radar["channels"] == {}
    assert all(call[0].get_header("If-none-match") == "version-one" for call in opener.calls[:1])
    assert opener.calls[-1][0].get_header("If-None-Match") == "resets-one"


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "reset_radar.py"
PLUGIN_INSTALL = Path(__file__).resolve().parents[1] / "install.sh"
TOP_INSTALL = Path(__file__).resolve().parents[3] / "install.sh"


def isolated_env(home: Path, fake_bin: Path | None = None) -> dict:
    import os

    env = os.environ.copy()
    env.update(
        {
            "HOME": str(home),
            "AI_QUOTA_HOME": str(home / ".config" / "ai-quota-hud"),
            "PYTHON_BIN": sys.executable,
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )
    if fake_bin is not None:
        env["PATH"] = str(fake_bin) + os.pathsep + env["PATH"]
    return env


def run_once(home: Path):
    import subprocess

    return subprocess.run(
        [sys.executable, str(SCRIPT), "once", "--offline", "--json"],
        env=isolated_env(home),
        capture_output=True,
        text=True,
        timeout=10,
    )


def test_cli_once_offline_writes_sidecar_and_state_in_empty_home(tmp_path):
    import json
    import stat

    home = tmp_path / "home"
    config = home / ".config" / "ai-quota-hud"
    config.mkdir(parents=True)
    reset_at = __import__("time").time() + 7200
    (config / "quota-snapshot.json").write_text(
        json.dumps({"schema_version": 2, "channels": [channel([gauge(reset=reset_at)])]})
    )
    result = run_once(home)

    assert result.returncode == 0, result.stderr
    radar = json.loads(result.stdout)
    assert radar["external_status"] == "offline"
    assert radar["ao_surge"]["quota_buckets"]["codex::default"]["weekly"] == utc(reset_at)
    assert json.loads((config / "reset-radar.json").read_text()) == radar
    assert (config / "reset-radar-state.json").is_file()
    assert stat.S_IMODE((config / "reset-radar.json").stat().st_mode) == 0o600
    assert stat.S_IMODE((config / "reset-radar-state.json").stat().st_mode) == 0o600


def test_cli_once_rejects_symlinked_quota_snapshot(tmp_path):
    import json

    home = tmp_path / "home"
    config = home / ".config" / "ai-quota-hud"
    config.mkdir(parents=True)
    source = tmp_path / "source.json"
    source.write_text(json.dumps({"schema_version": 2, "channels": [channel([gauge()])]}))
    (config / "quota-snapshot.json").symlink_to(source)
    result = run_once(home)

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["channels"] == {}


@pytest.mark.parametrize(("size", "expected_channels"), [(262144, 1), (262145, 0)])
def test_cli_once_enforces_256kib_snapshot_read_limit(tmp_path, size, expected_channels):
    import json

    home = tmp_path / "home"
    config = home / ".config" / "ai-quota-hud"
    config.mkdir(parents=True)
    raw = json.dumps({"schema_version": 2, "channels": [channel([gauge()])]}).encode()
    (config / "quota-snapshot.json").write_bytes(raw + b" " * (size - len(raw)))
    result = run_once(home)

    assert result.returncode == 0, result.stderr
    assert len(json.loads(result.stdout)["channels"]) == expected_channels


def test_cli_once_refuses_symlinked_state_without_touching_target(tmp_path):
    home = tmp_path / "home"
    config = home / ".config" / "ai-quota-hud"
    config.mkdir(parents=True)
    target = tmp_path / "state-target"
    target.write_text('{"keep":true}')
    (config / "reset-radar-state.json").symlink_to(target)
    result = run_once(home)

    assert result.returncode == 1
    assert target.read_text() == '{"keep":true}'


def fake_launchctl(home: Path) -> Path:
    fake_bin = home / "bin"
    fake_bin.mkdir(parents=True)
    script = fake_bin / "launchctl"
    script.write_text(
        r"""#!/bin/sh
printf '%s\n' "$*" >> "$HOME/launchctl.log"
remaining="$HOME/prints-left"
if [ "$1" = bootout ]; then
    echo "${FAKE_PRINT_OK_CALLS:-0}" > "$remaining"
    exit "${FAKE_BOOTOUT_STATUS:-0}"
fi
if [ "$1" = print ]; then
    if read -r count < "$remaining" && [ "$count" -gt 0 ]; then
        echo "$((count - 1))" > "$remaining"
        exit 0
    fi
    exit "${FAKE_PRINT_STATUS:-1}"
fi
exit 0
"""
    )
    script.chmod(0o755)
    return fake_bin


def test_plugin_dry_run_has_zero_writes_and_never_calls_launchctl(tmp_path):
    import subprocess

    home = tmp_path / "home"
    home.mkdir()
    fake_bin = fake_launchctl(home)
    for extra in ([], ["--uninstall"]):
        result = subprocess.run(
            ["bash", str(PLUGIN_INSTALL), "--dry-run", *extra],
            env=isolated_env(home, fake_bin),
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert result.returncode == 0, result.stderr
        assert "[dry-run]" in result.stdout
    assert not (home / ".local").exists()
    assert not (home / "Library").exists()
    assert not (home / "launchctl.log").exists()


def test_plugin_install_no_launchd_permissions_and_log_cap(tmp_path):
    import os
    import plistlib
    import stat
    import subprocess

    home = tmp_path / "home"
    home.mkdir()
    fake_bin = fake_launchctl(home)
    dest = home / ".local" / "share" / "ai-quota-reset-radar"
    dest.mkdir(parents=True)
    log = dest / "radar.err.log"
    log.write_bytes(b"x" * (512 * 1024) + b"tail")
    result = subprocess.run(
        ["bash", str(PLUGIN_INSTALL), "--no-launchd"],
        env=isolated_env(home, fake_bin),
        capture_output=True,
        text=True,
        timeout=10,
    )

    assert result.returncode == 0, result.stderr
    script = dest / "reset_radar.py"
    assert stat.S_IMODE(script.stat().st_mode) == 0o755
    assert script.read_bytes().startswith(f"#!{sys.executable}\n".encode())
    assert stat.S_IMODE(log.stat().st_mode) == 0o600
    assert log.stat().st_size <= 512 * 1024
    assert log.read_bytes().endswith(b"tail")
    assert os.readlink(home / ".local" / "bin" / "ai-quota-reset-radar") == str(script)
    plist_path = home / "Library" / "LaunchAgents" / "tech.luban.ai-quota-reset-radar.plist"
    with plist_path.open("rb") as handle:
        plist = plistlib.load(handle)
    assert plist["Label"] == "tech.luban.ai-quota-reset-radar"
    assert plist["ProgramArguments"][-1] == "run"
    assert plist["StandardErrorPath"] == str(log)
    assert not (home / "launchctl.log").exists()


def test_plugin_refuses_foreign_link_and_plist(tmp_path):
    import subprocess

    home = tmp_path / "home"
    link = home / ".local" / "bin" / "ai-quota-reset-radar"
    link.parent.mkdir(parents=True)
    foreign = home / "foreign"
    foreign.write_text("keep")
    link.symlink_to(foreign)
    result = subprocess.run(
        ["bash", str(PLUGIN_INSTALL), "--no-launchd"],
        env=isolated_env(home),
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 1
    assert foreign.read_text() == "keep"

    link.unlink()
    plist = home / "Library" / "LaunchAgents" / "tech.luban.ai-quota-reset-radar.plist"
    plist.parent.mkdir(parents=True)
    plist.write_text("foreign")
    result = subprocess.run(
        ["bash", str(PLUGIN_INSTALL), "--no-launchd"],
        env=isolated_env(home),
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 1
    assert plist.read_text() == "foreign"


def test_uninstall_boots_out_stops_writer_then_removes_all_managed_files(tmp_path):
    import os
    import subprocess
    import time

    home = tmp_path / "home"
    home.mkdir()
    fake_bin = fake_launchctl(home)
    install = subprocess.run(
        ["bash", str(PLUGIN_INSTALL)],
        env=isolated_env(home, fake_bin),
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert install.returncode == 0, install.stderr
    config = home / ".config" / "ai-quota-hud"
    config.mkdir(parents=True, exist_ok=True)
    for name in ("reset-radar.json", "reset-radar-state.json"):
        (config / name).write_text("{}")
    script = home / ".local" / "share" / "ai-quota-reset-radar" / "reset_radar.py"
    lock = config / "reset-radar.lock"
    lock.touch()
    child = subprocess.Popen(
        [sys.executable, str(script), "once"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=blocking_script_env(home, tmp_path, fake_bin),
    )
    assert child.stdout.readline().strip() == "ready"
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and lock.read_text().strip() != str(child.pid):
        if child.poll() is not None:
            break
        time.sleep(0.05)
    before = (home / "launchctl.log").read_text().count("bootout")
    result = subprocess.run(
        ["bash", str(PLUGIN_INSTALL), "--uninstall"],
        env=isolated_env(home, fake_bin),
        capture_output=True,
        text=True,
        timeout=12,
    )

    assert result.returncode == 0, result.stderr
    assert child.wait(timeout=2) != 0
    assert (home / "launchctl.log").read_text().count("bootout") == before + 1
    assert not (home / ".local" / "share" / "ai-quota-reset-radar").exists()
    assert not (home / ".local" / "bin" / "ai-quota-reset-radar").exists()
    assert not (home / "Library" / "LaunchAgents" / "tech.luban.ai-quota-reset-radar.plist").exists()
    assert all(not (config / name).exists() for name in ("reset-radar.json", "reset-radar-state.json", "reset-radar.lock"))


def test_top_level_reset_radar_option_is_explicit_and_not_in_all(tmp_path):
    import subprocess

    home = tmp_path / "home"
    home.mkdir()
    optional = subprocess.run(
        ["bash", str(TOP_INSTALL), "--dry-run", "--with-reset-radar"],
        env=isolated_env(home),
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert optional.returncode == 0, optional.stderr
    assert "reset-radar" in optional.stdout

    all_result = subprocess.run(
        ["bash", str(TOP_INSTALL), "--dry-run", "--all"],
        env=isolated_env(home),
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert all_result.returncode == 0, all_result.stderr
    assert "reset-radar" not in all_result.stdout


def test_idle_five_hour_rejects_invalid_reset_value():
    window = gauge(period_id="5h", period="5h", minutes=300, remaining=100, reset=None)
    window["resets_at"] = "not-a-time"
    radar, _ = evaluate({"channels": [channel([window])]})
    assert radar["channels"]["codex"]["accounts"]["default"]["idle_5h_ready"] is False


@pytest.mark.parametrize("at_utc", ["2026-12-29T12Z", 1798527600])
def test_external_time_rejects_hour_only_and_numeric_epoch(at_utc):
    import json

    raw = json.dumps([{"id": "low-precision", "lab": "openai", "type": "global", "atUtc": at_utc}]).encode()
    events = reset_radar.parse_resets_json(raw, now=NOW)
    radar, _ = evaluate(None, events)
    assert events[0]["scheduled_reset_at"] is None
    assert events[0]["occurred_at"] is None
    assert radar["ao_surge"]["providers"] == {}


def test_external_time_accepts_minute_precision_with_explicit_offset():
    import json

    raw = json.dumps(
        [{"id": "minute-precision", "lab": "openai", "type": "global", "atUtc": "2026-12-29T20:00+08:00"}]
    ).encode()
    events = reset_radar.parse_resets_json(raw, now=NOW)
    assert events[0]["scheduled_reset_at"] == "2026-12-29T12:00:00Z"


@pytest.mark.parametrize("continuity_change", ["same", "changed", "missing", "new-key"])
def test_existing_just_reset_marker_requires_current_account_continuity(continuity_change):
    digest_a = hashlib.sha256(b"marker-a").hexdigest()
    digest_b = hashlib.sha256(b"marker-b").hexdigest()
    key = "acc_0123456789ab"

    def frame(digest, remaining):
        account = {"account_key": key, "gauges": [gauge(remaining=remaining)]}
        if digest is not None:
            account["claim_digest"] = digest
        return {"channels": [channel([], accounts=[account])]}

    _, state = reset_radar.evaluate_radar_snapshot(frame(digest_a, 50), [], None, now=NOW)
    _, state = reset_radar.evaluate_radar_snapshot(frame(digest_a, 70), [], state, now=NOW + 30)
    assert state["reset_markers"][f"codex|{key}"] == utc(NOW + 1830)

    third_digest = {"same": digest_a, "changed": digest_b, "missing": None, "new-key": digest_a}[continuity_change]
    third = frame(third_digest, 70)
    if continuity_change == "new-key":
        third["channels"][0]["accounts"][0]["account_key"] = "acc_fedcba987654"
    radar, _ = reset_radar.evaluate_radar_snapshot(third, [], state, now=NOW + 60)
    account = radar["channels"]["codex"]["accounts"][third["channels"][0]["accounts"][0]["account_key"]]
    if continuity_change == "same":
        assert account["just_reset_until"] == utc(NOW + 1830)
    else:
        assert account["just_reset_until"] is None


def test_cached_future_global_matches_fresh_recent_reset_after_deadline():
    import json

    target = utc(NOW + 60)
    raw = json.dumps([{"id": "global-once", "lab": "openai", "type": "global", "atUtc": target}]).encode()
    cached_events = reset_radar.parse_resets_json(raw, now=NOW)
    _, cached_state = reset_radar.evaluate_radar_snapshot(None, cached_events, None, now=NOW)
    cached_radar, _ = reset_radar.evaluate_radar_snapshot(
        None, cached_state["external_events"], cached_state, now=NOW + 61
    )
    fresh_radar, _ = reset_radar.evaluate_radar_snapshot(
        None, reset_radar.parse_resets_json(raw, now=NOW + 61), None, now=NOW + 61
    )

    assert cached_radar == fresh_radar
    official = cached_radar["channels"]["codex"]["official_event"]
    assert official["kind"] == "recent_reset"
    assert official["occurred_at"] == target


def test_expired_advance_notice_does_not_become_recent_reset():
    event = {
        "event_id": "advance-only",
        "kind": "advance_notice",
        "providers": ["codex"],
        "scheduled_reset_at": utc(NOW - 1),
        "redeem_deadline_at": None,
        "occurred_at": None,
        "published_at": None,
        "source": "json",
    }
    radar, _ = evaluate(None, [event])
    assert radar["channels"] == {}
    assert radar["ao_surge"]["providers"] == {}


def test_offline_once_preserves_external_events_and_validators_for_304(tmp_path, monkeypatch):
    import json
    import urllib.error

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("AI_QUOTA_HOME", str(tmp_path / ".config" / "ai-quota-hud"))
    target = utc(__import__("time").time() + 3600)
    raw = rss_document(rss_item("openai:advance_notice:2026-12-29:https://reset-tracker.com/p", target))
    responses = {
        "https://reset-tracker.com/feed.xml": FakeResponse(raw, headers={"ETag": "offline-cache"}),
        RESETS_URL: FakeResponse(b"[]", headers={"ETag": "resets-offline"}),
    }
    install_fake_opener(monkeypatch, responses)
    assert reset_radar.main(["once"]) == 0
    state_path = tmp_path / ".config" / "ai-quota-hud" / "reset-radar-state.json"
    before = json.loads(state_path.read_text())
    assert len(before["external_events"]) == 1

    assert reset_radar.main(["once", "--offline"]) == 0
    offline = json.loads(state_path.read_text())
    assert offline["external_events"] == before["external_events"]
    assert offline["http_cache"] == before["http_cache"]

    not_modified = {url: urllib.error.HTTPError(url, 304, "Not Modified", None, None) for url in responses}
    opener, _ = install_fake_opener(monkeypatch, not_modified)
    events, status, _ = reset_radar.fetch_external_events(now=__import__("time").time(), prev_state=offline)
    assert status == "ok"
    assert opener.calls[-1][0].get_header("If-None-Match") == "resets-offline"
    assert len(events) == 1
    assert events[0]["scheduled_reset_at"] == target


def test_external_cache_prunes_history_and_caps_entries():
    import json

    rows = [
        {"id": f"old-{index}", "lab": "openai", "type": "global", "atUtc": utc(NOW - index * 60)}
        for index in range(1500)
    ]
    events = reset_radar.parse_resets_json(json.dumps(rows).encode(), now=NOW)
    radar, state = evaluate({"channels": [channel([gauge()])]}, events)
    assert len(state["external_events"]) <= 256
    assert all(event["occurred_at"] >= utc(NOW - 21600) for event in state["external_events"])
    assert len(json.dumps(state).encode()) <= 262144
    assert radar["ao_surge"]["quota_buckets"]["codex::default"]["weekly"] == utc(NOW + 7200)


def test_large_historical_response_does_not_block_local_once(tmp_path, monkeypatch):
    import json

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("AI_QUOTA_HOME", str(tmp_path / ".config" / "ai-quota-hud"))
    config = tmp_path / ".config" / "ai-quota-hud"
    config.mkdir(parents=True)
    reset_at = __import__("time").time() + 7200
    (config / "quota-snapshot.json").write_text(
        json.dumps({"schema_version": 2, "channels": [channel([gauge(reset=reset_at)])]})
    )
    now = __import__("time").time()
    rows = [
        {"id": f"item-{index}", "lab": "openai", "type": "global", "atUtc": utc(now - index * 86400)}
        for index in range(1500)
    ]
    responses = {
        "https://reset-tracker.com/feed.xml": FakeResponse(rss_document()),
        "https://theresetwars.com/api/resets.json": FakeResponse(json.dumps(rows).encode()),
    }
    install_fake_opener(monkeypatch, responses)
    assert reset_radar.main(["once"]) == 0
    radar = json.loads((config / "reset-radar.json").read_text())
    assert radar["ao_surge"]["quota_buckets"]["codex::default"]["weekly"] == utc(reset_at)


def test_event_id_and_account_key_runtime_hygiene():
    import json
    import re

    unsafe_id = "/" + "Users" + "/demo/reset.json"
    raw = json.dumps(
        [{"id": unsafe_id, "lab": "openai", "type": "global", "atUtc": utc(NOW + 3600)}]
    ).encode()
    events = reset_radar.parse_resets_json(raw, now=NOW)
    radar, state = evaluate(None, events)
    event_id = radar["channels"]["codex"]["official_event"]["event_id"]
    assert event_id.startswith("evt-")
    assert re.fullmatch(r"[A-Za-z0-9_.:-]+", event_id)
    assert unsafe_id not in repr(radar)
    assert unsafe_id not in repr(state)

    bad_key = "acc_" + "ab" * 8
    accounts = [{"account_key": bad_key, "gauges": [gauge()]}]
    radar, _ = evaluate({"channels": [channel([], accounts=accounts)]})
    assert radar["channels"]["codex"]["accounts"] == {}
    assert bad_key not in repr(radar)


def test_banked_event_discards_injected_schedule_during_normalization():
    event = {
        "event_id": "banked-conflict",
        "kind": "banked",
        "providers": ["codex"],
        "published_at": None,
        "scheduled_reset_at": utc(NOW + 3600),
        "redeem_deadline_at": utc(NOW + 7200),
        "occurred_at": utc(NOW - 1),
        "source": "json",
    }
    radar, state = evaluate(None, [event])
    assert radar["ao_surge"]["providers"] == {}
    assert radar["channels"]["codex"]["official_event"]["kind"] == "banked_deadline"
    assert state["external_events"][0]["scheduled_reset_at"] is None
    assert state["external_events"][0]["occurred_at"] is None


class SocketStub:
    def __init__(self):
        self.timeouts = []

    def settimeout(self, value):
        self.timeouts.append(value)


def test_fetch_checks_deadline_after_empty_read(monkeypatch):
    clock = [0.0]
    import time

    class EmptyAfterDeadline(FakeResponse):
        def read(self, size):
            chunk = super().read(size)
            if not chunk:
                clock[0] = 9.0
            return chunk

    rss = rss_document(rss_item("openai:advance_notice:2026-12-29:https://reset-tracker.com/p", utc(NOW + 60)))
    responses = {
        "https://reset-tracker.com/feed.xml": EmptyAfterDeadline(rss, chunks=[rss, b""]),
        "https://theresetwars.com/api/resets.json": FakeResponse(b"[]"),
    }
    install_fake_opener(monkeypatch, responses)
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    events, status, _ = reset_radar.fetch_external_events(now=NOW)

    assert status == "degraded"
    assert events == []


def test_each_external_read_arms_socket_with_remaining_budget(monkeypatch):
    import time

    clock = [0.0]
    first = FakeResponse(rss_document(), chunks=[rss_document(), b""])
    first.sock = SocketStub()
    second = FakeResponse(b"[]", chunks=[b"[]", b""])
    second.sock = SocketStub()

    for response in (first, second):
        original_read = response.read

        def read(size, original_read=original_read):
            result = original_read(size)
            clock[0] += 0.25
            return result

        response.read = read
    install_fake_opener(
        monkeypatch,
        {
            "https://reset-tracker.com/feed.xml": first,
            "https://theresetwars.com/api/resets.json": second,
        },
    )
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    _, status, _ = reset_radar.fetch_external_events(now=NOW)

    assert status == "ok"
    assert first.sock.timeouts and second.sock.timeouts
    assert first.sock.timeouts[0] <= 8.0
    assert first.sock.timeouts[-1] < first.sock.timeouts[0]
    assert all(0.05 <= value <= 8.0 for value in first.sock.timeouts + second.sock.timeouts)


def test_same_host_redirect_skips_intermediate_body_and_shares_deadline(monkeypatch):
    final_url = "https://reset-tracker.com/next.xml"
    intermediate = FakeResponse(b"must-not-be-read", status=302, headers={"Location": final_url})
    responses = {
        "https://reset-tracker.com/feed.xml": intermediate,
        final_url: FakeResponse(rss_document()),
        "https://theresetwars.com/api/resets.json": FakeResponse(b"[]"),
    }
    opener, _ = install_fake_opener(monkeypatch, responses)
    _, status, _ = reset_radar.fetch_external_events(now=NOW)

    assert status == "ok"
    assert intermediate.read_sizes == []
    assert intermediate.closed is True
    assert [call[0].full_url for call in opener.calls] == [
        "https://reset-tracker.com/feed.xml", final_url, STATUS_URL, "https://theresetwars.com/api/resets.json"
    ]
    assert 0 < opener.calls[1][1] <= opener.calls[0][1] <= 8.0


def test_run_writes_pid_to_lock(tmp_path, monkeypatch):
    import os

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("AI_QUOTA_HOME", str(tmp_path / ".config" / "ai-quota-hud"))
    monkeypatch.setattr(reset_radar, "trim_error_log", lambda: None)
    monkeypatch.setattr(reset_radar, "fetch_external_events", lambda **kwargs: ([], "ok", {}))

    def stop_after_lock_check(**kwargs):
        lock = tmp_path / ".config" / "ai-quota-hud" / "reset-radar.lock"
        assert lock.read_text().strip() == str(os.getpid())
        raise OSError("stop-test")

    monkeypatch.setattr(reset_radar, "_execute_once", stop_after_lock_check)
    assert reset_radar.main(["run"]) == 1


def installed_radar(home: Path):
    import subprocess

    env = isolated_env(home, fake_launchctl(home))
    subprocess.run(
        ["bash", str(PLUGIN_INSTALL)], env=env, capture_output=True, text=True, timeout=10, check=True,
    )
    (home / "launchctl.log").write_text("")
    config = Path(env["AI_QUOTA_HOME"])
    files = [config / name for name in (
        "reset-radar.json", "reset-radar-state.json", "reset-radar.lock", "reset-radar-run.lock",
    )]
    for path in files:
        path.touch()
    managed = [
        home / ".local/share/ai-quota-reset-radar",
        home / ".local/bin/ai-quota-reset-radar",
        home / "Library/LaunchAgents/tech.luban.ai-quota-reset-radar.plist",
        *files,
    ]
    assert all(path.exists() for path in managed)
    return env, managed


@pytest.mark.parametrize("uninstall", [True, False], ids=["uninstall", "reinstall"])
def test_waits_for_async_bootout(tmp_path, uninstall):
    import os
    import subprocess

    home = tmp_path / "home"
    env, managed = installed_radar(home)
    env["FAKE_PRINT_OK_CALLS"] = "3"
    args = ["--uninstall"] if uninstall else []
    result = subprocess.run(
        ["bash", str(PLUGIN_INSTALL), *args], env=env, capture_output=True, text=True, timeout=10,
    )

    assert result.returncode == 0, result.stderr
    domain = f"gui/{os.getuid()}"
    target = f"{domain}/tech.luban.ai-quota-reset-radar"
    expected = [f"bootout {target}"] + [f"print {target}"] * 4
    if uninstall:
        assert not any(os.path.lexists(path) for path in managed)
    else:
        expected.append(f"bootstrap {domain} {home}/Library/LaunchAgents/tech.luban.ai-quota-reset-radar.plist")
    assert (home / "launchctl.log").read_text().splitlines() == expected


def test_reinstall_refuses_bootstrap_when_launchagent_remains_loaded(tmp_path):
    import subprocess

    home = tmp_path / "home"
    env, managed = installed_radar(home)
    env["FAKE_PRINT_STATUS"] = "0"
    result = subprocess.run(
        ["bash", str(PLUGIN_INSTALL)], env=env, capture_output=True, text=True, timeout=10,
    )

    assert result.returncode == 1
    assert "reset-radar LaunchAgent could not be unloaded before reinstall." in result.stderr
    assert all(path.exists() for path in managed)
    commands = [line.split()[0] for line in (home / "launchctl.log").read_text().splitlines()]
    assert commands == ["bootout"] + ["print"] * 61


def test_uninstall_keeps_files_when_launchagent_remains_loaded(tmp_path):
    import subprocess

    home = tmp_path / "home"
    home.mkdir()
    fake_bin = fake_launchctl(home)
    install = subprocess.run(
        ["bash", str(PLUGIN_INSTALL), "--no-launchd"],
        env=isolated_env(home, fake_bin),
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert install.returncode == 0, install.stderr
    config = home / ".config" / "ai-quota-hud"
    (config / "reset-radar.json").write_text("{}")
    other_files = [config / name for name in ("reset-radar-state.json", "reset-radar.lock", "reset-radar-run.lock")]
    for path in other_files:
        path.touch()
    env = isolated_env(home, fake_bin)
    env["FAKE_BOOTOUT_STATUS"] = "5"
    env["FAKE_PRINT_STATUS"] = "0"
    result = subprocess.run(
        ["bash", str(PLUGIN_INSTALL), "--uninstall"],
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )

    assert result.returncode == 1
    assert (home / ".local" / "share" / "ai-quota-reset-radar").is_dir()
    assert (home / "Library" / "LaunchAgents" / "tech.luban.ai-quota-reset-radar.plist").is_file()
    assert (config / "reset-radar.json").is_file()
    assert "print" in (home / "launchctl.log").read_text()
    assert (home / ".local/bin/ai-quota-reset-radar").is_symlink()
    assert all(path.is_file() for path in other_files)


def test_uninstall_does_not_kill_unrelated_process_with_script_argument(tmp_path):
    import subprocess

    home = tmp_path / "home"
    home.mkdir()
    fake_bin = fake_launchctl(home)
    install = subprocess.run(
        ["bash", str(PLUGIN_INSTALL), "--no-launchd"],
        env=isolated_env(home, fake_bin),
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert install.returncode == 0, install.stderr
    script = home / ".local" / "share" / "ai-quota-reset-radar" / "reset_radar.py"
    lock = home / ".config" / "ai-quota-hud" / "reset-radar.lock"
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", str(script)])
    try:
        lock.write_text(str(child.pid) + "\n")
        result = subprocess.run(
            ["bash", str(PLUGIN_INSTALL), "--uninstall", "--no-launchd"],
            env=isolated_env(home, fake_bin),
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert result.returncode == 0, result.stderr
        assert child.poll() is None
    finally:
        child.kill()
        child.wait(timeout=2)


def test_plist_with_script_path_but_wrong_label_is_preserved(tmp_path):
    import plistlib
    import subprocess

    for uninstall in (False, True):
        home = tmp_path / ("uninstall" if uninstall else "install")
        home.mkdir()
        plist = home / "Library" / "LaunchAgents" / "tech.luban.ai-quota-reset-radar.plist"
        plist.parent.mkdir(parents=True)
        script = home / ".local" / "share" / "ai-quota-reset-radar" / "reset_radar.py"
        original = {
            "Label": "test.local.unrelated",
            "ProgramArguments": ["/bin/echo", str(script), "run"],
        }
        with plist.open("wb") as handle:
            plistlib.dump(original, handle)
        before = plist.read_bytes()
        args = ["bash", str(PLUGIN_INSTALL), "--no-launchd"] + (["--uninstall"] if uninstall else [])
        result = subprocess.run(args, env=isolated_env(home), capture_output=True, text=True, timeout=10)
        assert result.returncode == 1
        assert plist.read_bytes() == before


def test_symlinked_plist_is_rejected_for_install_and_uninstall(tmp_path):
    import plistlib
    import subprocess

    for uninstall in (False, True):
        home = tmp_path / ("unlink" if uninstall else "link")
        home.mkdir()
        plist = home / "Library" / "LaunchAgents" / "tech.luban.ai-quota-reset-radar.plist"
        plist.parent.mkdir(parents=True)
        target = home / "managed-target.plist"
        script = home / ".local" / "share" / "ai-quota-reset-radar" / "reset_radar.py"
        with target.open("wb") as handle:
            plistlib.dump(
                {
                    "Label": "tech.luban.ai-quota-reset-radar",
                    "ProgramArguments": [sys.executable, str(script), "run"],
                },
                handle,
            )
        plist.symlink_to(target)
        before = target.read_bytes()
        args = ["bash", str(PLUGIN_INSTALL), "--no-launchd"] + (["--uninstall"] if uninstall else [])
        result = subprocess.run(args, env=isolated_env(home), capture_output=True, text=True, timeout=10)
        assert result.returncode == 1
        assert plist.is_symlink()
        assert target.read_bytes() == before


def test_once_holds_lock_and_writes_pid_before_sidecar_work(tmp_path, monkeypatch):
    import os

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("AI_QUOTA_HOME", str(tmp_path / ".config" / "ai-quota-hud"))

    def check_lock(**kwargs):
        lock = tmp_path / ".config" / "ai-quota-hud" / "reset-radar.lock"
        assert lock.read_text().strip() == str(os.getpid())
        return {"channels": {}}

    monkeypatch.setattr(reset_radar, "_execute_once", check_lock)
    assert reset_radar.main(["once", "--offline"]) == 0


def test_uninstall_unknown_lock_holder_times_out_and_preserves_files(tmp_path):
    import subprocess

    home = tmp_path / "home"
    home.mkdir()
    fake_bin = fake_launchctl(home)
    install = subprocess.run(
        ["bash", str(PLUGIN_INSTALL), "--no-launchd"],
        env=isolated_env(home, fake_bin), capture_output=True, text=True, timeout=10,
    )
    assert install.returncode == 0, install.stderr
    config = home / ".config" / "ai-quota-hud"
    lock = config / "reset-radar.lock"
    lock.touch()
    (config / "reset-radar.json").write_text("{}")
    child_code = "import fcntl,os,sys,time; f=os.open(sys.argv[1],os.O_RDWR); fcntl.flock(f,fcntl.LOCK_EX); print('ready',flush=True); time.sleep(30)"
    child = subprocess.Popen(
        [sys.executable, "-c", child_code, str(lock)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        assert child.stdout.readline().strip() == "ready"
        started = __import__("time").monotonic()
        result = subprocess.run(
            ["bash", str(PLUGIN_INSTALL), "--uninstall", "--no-launchd"],
            env=isolated_env(home, fake_bin), capture_output=True, text=True, timeout=10,
        )
        elapsed = __import__("time").monotonic() - started
        assert result.returncode == 1
        assert 4.5 <= elapsed <= 7.0
        assert child.poll() is None
        assert (config / "reset-radar.json").is_file()
        assert (home / ".local" / "share" / "ai-quota-reset-radar").is_dir()
    finally:
        child.kill()
        child.wait(timeout=2)


def test_cli_once_refuses_symlinked_radar_without_touching_target(tmp_path):
    home = tmp_path / "home"
    config = home / ".config" / "ai-quota-hud"
    config.mkdir(parents=True)
    target = tmp_path / "radar-target"
    target.write_text('{"keep":true}')
    (config / "reset-radar.json").symlink_to(target)
    result = run_once(home)

    assert result.returncode == 1
    assert target.read_text() == '{"keep":true}'


def test_external_capacity_preserves_latest_target_for_each_provider():
    import json

    rows = [
        {"id": f"codex-{index}", "lab": "openai", "type": "global", "atUtc": utc(NOW + 3600 + index)}
        for index in range(300)
    ]
    rows.append(
        {"id": "agy-latest", "lab": "google/antigravity", "type": "global", "atUtc": utc(NOW + 100000)}
    )
    events = reset_radar.parse_resets_json(json.dumps(rows).encode(), now=NOW)
    radar, state = evaluate(None, events)

    assert set(radar["ao_surge"]["providers"]) == {"codex", "agy-gemini", "agy-claude"}
    cached_providers = {provider for event in state["external_events"] for provider in event["providers"]}
    assert cached_providers == {"codex", "agy-gemini", "agy-claude"}
    assert len(state["external_events"]) <= 256
    assert len(json.dumps(state).encode()) <= 262144


def test_real_slow_http_header_and_body_share_eight_second_budget(tmp_path, monkeypatch):
    import json
    import time
    import urllib.request

    monkeypatch.setattr(
        urllib.request, "build_opener", lambda *args: (_ for _ in ()).throw(AssertionError("legacy urllib path"))
    )

    def slow_response(conn):
        time.sleep(7)
        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\nConnection: close\r\n\r\n")
        time.sleep(2)
        conn.sendall(b"<rss>")

    listener, server = loopback_server(slow_response)
    use_loopback_source(monkeypatch, "rss", listener.getsockname()[1])
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("AI_QUOTA_HOME", str(tmp_path / ".config" / "ai-quota-hud"))
    config = tmp_path / ".config" / "ai-quota-hud"
    config.mkdir(parents=True)
    reset_at = time.time() + 7200
    (config / "quota-snapshot.json").write_text(
        json.dumps({"schema_version": 2, "channels": [channel([gauge(reset=reset_at)])]})
    )
    started = time.monotonic()
    try:
        result = reset_radar.main(["once"])
        elapsed = time.monotonic() - started
    finally:
        listener.close()
        server.join(timeout=3)

    assert result == 0
    assert 7.0 <= elapsed <= 8.2
    radar = json.loads((config / "reset-radar.json").read_text())
    assert radar["external_status"] == "degraded"
    assert radar["ao_surge"]["quota_buckets"]["codex::default"]["weekly"] == utc(reset_at)



def loopback_server(handler):
    import socket
    import threading

    listener = socket.socket()
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)

    def serve():
        try:
            conn, _ = listener.accept()
            with conn:
                conn.settimeout(12)
                request = b""
                while b"\r\n\r\n" not in request:
                    if not (chunk := conn.recv(4096)):
                        return
                    request += chunk
                handler(conn)
        except OSError:
            pass

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    return listener, thread


def use_loopback_source(monkeypatch, source, port):
    import http.client

    tracker_sources = iter(("rss", "status"))
    fallback = FakeOpener({
        RSS_URL: FakeResponse(rss_document()),
        "https://theresetwars.com/api/resets.json": FakeResponse(b"[]"),
    })

    def connection_factory(host, timeout, context):
        current = next(tracker_sources) if host == "reset-tracker.com" else "json"
        if current == source:
            return http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        return fallback(host, timeout, context)

    monkeypatch.setattr(http.client, "HTTPSConnection", connection_factory)
    monkeypatch.setattr(reset_radar, "_DeadlineHTTPSConnection", connection_factory, raising=False)


def prepare_local_once(tmp_path, monkeypatch):
    import json
    import time

    monkeypatch.setenv("HOME", str(tmp_path))
    config = tmp_path / ".config" / "ai-quota-hud"
    config.mkdir(parents=True)
    monkeypatch.setenv("AI_QUOTA_HOME", str(config))
    reset_at = time.time() + 7200
    (config / "quota-snapshot.json").write_text(
        json.dumps({"schema_version": 2, "channels": [channel([gauge(reset=reset_at)])]})
    )
    return config


@pytest.mark.parametrize("source", ["rss", "status", "json"])
def test_connection_close_response_is_read_successfully(tmp_path, monkeypatch, source):
    import json
    import time

    now = time.time()
    if source == "rss":
        body = rss_document(rss_item("openai:advance_notice:2026-12-29:x", utc(now + 3600)))
    elif source == "status":
        body = status_document(codex=scheduled_product(estimate=utc(now + 3600)))
    else:
        body = json.dumps([{"id": "codex-close", "lab": "openai", "type": "global", "atUtc": utc(now + 3600)}]).encode()

    def respond(conn):
        conn.sendall(
            b"HTTP/1.1 200 OK\r\nContent-Length: " + str(len(body)).encode()
            + b"\r\nConnection: close\r\n\r\n" + body
        )

    listener, server = loopback_server(respond)
    use_loopback_source(monkeypatch, source, listener.getsockname()[1])
    try:
        events, status, _ = reset_radar.fetch_external_events(now=now)
    finally:
        listener.close()
        server.join(timeout=2)

    assert status == "ok"
    assert len(events) == 1
    radar, _ = reset_radar.evaluate_radar_snapshot(None, events, None, now=now, external_status=status)
    assert radar["external_status"] == "ok"
    assert radar["ao_surge"]["providers"]["codex"]["kind"] == "advance_notice"


def test_chunked_body_is_hard_interrupted_at_absolute_deadline(tmp_path, monkeypatch):
    import threading
    import time

    body_started = threading.Event()

    def respond(conn):
        conn.sendall(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nConnection: keep-alive\r\n\r\n")
        if not body_started.wait(2):
            return
        for _ in range(3):
            time.sleep(3)
            conn.sendall(b"1\r\nx\r\n")
        conn.sendall(b"0\r\n\r\n")

    listener, server = loopback_server(respond)
    use_loopback_source(monkeypatch, "rss", listener.getsockname()[1])
    original_read = reset_radar._read_external_body

    def mark_body_started(*args):
        body_started.set()
        return original_read(*args)

    monkeypatch.setattr(reset_radar, "_read_external_body", mark_body_started)
    config = prepare_local_once(tmp_path, monkeypatch)
    started = time.monotonic()
    try:
        result = reset_radar.main(["once"])
        elapsed = time.monotonic() - started
    finally:
        listener.close()
        server.join(timeout=4)

    import json
    radar = json.loads((config / "reset-radar.json").read_text())
    assert result == 0
    assert 7.5 <= elapsed <= 8.3
    assert radar["external_status"] == "degraded"
    assert radar["ao_surge"]["quota_buckets"]


def test_segmented_headers_are_hard_interrupted_at_absolute_deadline(tmp_path, monkeypatch):
    import json
    import time

    def respond(conn):
        for segment in (
            b"HTTP/1.1 200 OK\r\n",
            b"Content-Length: 0\r\n",
            b"Connection: keep-alive\r\n\r\n",
        ):
            time.sleep(3)
            conn.sendall(segment)

    listener, server = loopback_server(respond)
    use_loopback_source(monkeypatch, "rss", listener.getsockname()[1])
    config = prepare_local_once(tmp_path, monkeypatch)
    started = time.monotonic()
    try:
        result = reset_radar.main(["once"])
        elapsed = time.monotonic() - started
    finally:
        listener.close()
        server.join(timeout=4)

    radar = json.loads((config / "reset-radar.json").read_text())
    assert result == 0
    assert 7.5 <= elapsed <= 8.3
    assert radar["external_status"] == "degraded"
    assert radar["ao_surge"]["quota_buckets"]



def start_real_run(home: Path):
    import subprocess

    script = home / ".local" / "share" / "ai-quota-reset-radar" / "reset_radar.py"
    child_code = (
        "import importlib.util,sys; "
        "s=importlib.util.spec_from_file_location('radar_test',sys.argv[1]); "
        "m=importlib.util.module_from_spec(s); s.loader.exec_module(m); "
        "m.fetch_external_events=lambda **kwargs:([], 'offline', {}); "
        "raise SystemExit(m.main(['run']))"
    )
    return subprocess.Popen(
        [sys.executable, "-c", child_code, str(script), "run"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=isolated_env(home),
    )


def test_run_idle_interval_allows_once_offline_json(tmp_path):
    import json
    import subprocess
    import time

    home = tmp_path / "home"
    home.mkdir()
    install = subprocess.run(
        ["bash", str(PLUGIN_INSTALL), "--no-launchd"],
        env=isolated_env(home), capture_output=True, text=True, timeout=10,
    )
    assert install.returncode == 0, install.stderr
    child = start_real_run(home)
    config = home / ".config" / "ai-quota-hud"
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not (config / "reset-radar.json").exists():
            assert child.poll() is None, child.stderr.read()
            time.sleep(0.05)
        assert (config / "reset-radar.json").is_file()
        time.sleep(0.1)
        result = run_once(home)
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout)["schema_version"] == 1
    finally:
        child.terminate()
        child.wait(timeout=3)


def test_repeated_uninstall_is_idempotent_and_leaves_no_locks(tmp_path):
    import subprocess

    home = tmp_path / "home"
    home.mkdir()
    env = isolated_env(home)
    install = subprocess.run(
        ["bash", str(PLUGIN_INSTALL), "--no-launchd"],
        env=env, capture_output=True, text=True, timeout=10,
    )
    assert install.returncode == 0, install.stderr
    for _ in range(2):
        result = subprocess.run(
            ["bash", str(PLUGIN_INSTALL), "--uninstall", "--no-launchd"],
            env=env, capture_output=True, text=True, timeout=10,
        )
        assert result.returncode == 0, result.stderr
    config = home / ".config" / "ai-quota-hud"
    assert list(config.glob("reset-radar*.lock")) == []


def test_external_capacity_prefers_advance_notice_over_earlier_banked_event():
    import json

    rows = [
        {"id": f"codex-{index}", "lab": "openai", "type": "global", "atUtc": utc(NOW + 3600 + index)}
        for index in range(300)
    ]
    rows.extend([
        {
            "id": "agy-banked", "lab": "google/antigravity", "type": "banked",
            "redeem_deadline_at": utc(NOW + 60),
        },
        {"id": "agy-latest", "lab": "google/antigravity", "type": "global", "atUtc": utc(NOW + 100000)},
    ])
    events = reset_radar.parse_resets_json(json.dumps(rows).encode(), now=NOW)
    radar, state = evaluate(None, events)

    assert set(radar["ao_surge"]["providers"]) == {"codex", "agy-gemini", "agy-claude"}
    assert any(event["event_id"] == "agy-latest" for event in state["external_events"])
    assert len(state["external_events"]) <= 256



def blocking_script_env(home: Path, tmp_path: Path, fake_bin: Path | None = None):
    probe = tmp_path / "blocking-probe"
    probe.mkdir(exist_ok=True)
    (probe / "sitecustomize.py").write_text(
        "import http.client,time\n"
        "class BlockedConnection:\n"
        "    def __init__(self,*args,**kwargs): pass\n"
        "    def connect(self): time.sleep(30)\n"
        "http.client.HTTPSConnection=BlockedConnection\n"
        "print('ready',flush=True)\n"
    )
    env = isolated_env(home, fake_bin)
    env["PYTHONPATH"] = str(probe)
    return env


def test_uninstall_ignores_python_c_with_script_and_run_arguments(tmp_path):
    import subprocess

    home = tmp_path / "home"
    home.mkdir()
    install = subprocess.run(
        ["bash", str(PLUGIN_INSTALL), "--no-launchd"],
        env=isolated_env(home), capture_output=True, text=True, timeout=10,
    )
    assert install.returncode == 0, install.stderr
    script = home / ".local" / "share" / "ai-quota-reset-radar" / "reset_radar.py"
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", str(script), "run"])
    try:
        result = subprocess.run(
            ["bash", str(PLUGIN_INSTALL), "--uninstall", "--no-launchd"],
            env=isolated_env(home), capture_output=True, text=True, timeout=10,
        )
        assert result.returncode == 0, result.stderr
        assert child.poll() is None
    finally:
        child.kill()
        child.wait(timeout=2)


def test_waiter_retrying_across_uninstall_cannot_recreate_sidecars(tmp_path):
    import subprocess
    import time

    home = tmp_path / "home"
    home.mkdir()
    install = subprocess.run(
        ["bash", str(PLUGIN_INSTALL), "--no-launchd"],
        env=isolated_env(home), capture_output=True, text=True, timeout=10,
    )
    assert install.returncode == 0, install.stderr
    script = home / ".local" / "share" / "ai-quota-reset-radar" / "reset_radar.py"
    config = home / ".config" / "ai-quota-hud"
    lock = config / "reset-radar.lock"
    initial = subprocess.Popen(
        [sys.executable, str(script), "once"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        env=blocking_script_env(home, tmp_path),
    )
    marker = tmp_path / "waiter-blocked"
    release = tmp_path / "waiter-release"
    waiter_code = (
        "import importlib.util,os,pathlib,time; "
        "s=importlib.util.spec_from_file_location('radar_waiter',os.environ['WAITER_SCRIPT']); "
        "m=importlib.util.module_from_spec(s); s.loader.exec_module(m); "
        "real_sleep=time.sleep\n"
        "def pause(_):\n"
        " pathlib.Path(os.environ['WAITER_MARKER']).touch()\n"
        " while not pathlib.Path(os.environ['WAITER_RELEASE']).exists(): real_sleep(0.01)\n"
        "m.time.sleep=pause; raise SystemExit(m.main(['once','--offline','--json']))"
    )
    waiter_env = isolated_env(home)
    waiter_env.update({"WAITER_SCRIPT": str(script), "WAITER_MARKER": str(marker), "WAITER_RELEASE": str(release)})
    waiter = None
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and (not lock.exists() or lock.read_text().strip() != str(initial.pid)):
            if initial.poll() is not None:
                break
            time.sleep(0.05)
        waiter = subprocess.Popen(
            [sys.executable, "-c", waiter_code], env=waiter_env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not marker.exists():
            if waiter.poll() is not None:
                break
            time.sleep(0.05)
        assert marker.is_file()
        result = subprocess.run(
            ["bash", str(PLUGIN_INSTALL), "--uninstall", "--no-launchd"],
            env=isolated_env(home), capture_output=True, text=True, timeout=10,
        )
        assert result.returncode == 0, result.stderr
        release.touch()
        assert waiter.wait(timeout=5) != 0
        assert not (config / "reset-radar.json").exists()
        assert not (config / "reset-radar-state.json").exists()
    finally:
        release.touch()
        for child in (initial, waiter):
            if child is not None:
                if child.poll() is None:
                    child.kill()
                child.wait(timeout=2)
