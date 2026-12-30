#!/usr/bin/env python3
from __future__ import annotations

import argparse
import base64
from datetime import datetime, timezone
import fcntl
from email.utils import parsedate_to_datetime
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import re
import signal
import socket
import ssl
import stat
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

def _decode_utf8(raw: bytes) -> str:
    if not isinstance(raw, bytes):
        raise TypeError("input must be bytes")
    if b"\x00" in raw or raw.startswith((b"\xff\xfe", b"\xfe\xff", b"\x00\x00\xfe\xff")):
        raise ValueError("ambiguous byte encoding")
    return raw.removeprefix(b"\xef\xbb\xbf").decode("utf-8", errors="strict")
def decode_and_guard_rss_xml(raw: bytes) -> str:
    xml_text = _decode_utf8(raw)
    declaration = re.match(r"\s*<\?xml\b[^>]*\?>", xml_text, re.IGNORECASE)
    if declaration:
        encoding = re.search(r"\bencoding\s*=\s*(['\"])(.*?)\1", declaration.group(0), re.IGNORECASE)
        if encoding and encoding.group(2).lower() not in {"utf-8", "us-ascii"}:
            raise ValueError("RSS declaration is not UTF-8")
    folded = xml_text.lower()
    if "<!doctype" in folded or "<!entity" in folded:
        raise ValueError("RSS dangerous declaration")
    return xml_text

_LAB_PROVIDERS = {
    **dict.fromkeys(("openai/codex", "openai", "codex"), ("codex",)),
    **dict.fromkeys(("google/antigravity", "google", "antigravity"), ("agy-gemini", "agy-claude")),
    **dict.fromkeys(("anthropic/claude", "anthropic", "claude", "claude-code"), ("claude-code",)),
}
_LABS = "(?:" + "|".join(map(re.escape, _LAB_PROVIDERS)) + ")"
_ALLOWED_PROVIDERS = frozenset().union(*_LAB_PROVIDERS.values())
def _providers_for_lab(lab) -> list[str]:
    return list(_LAB_PROVIDERS.get(lab.strip().lower(), ())) if isinstance(lab, str) else []

_ISO_TIME = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d{1,9})?)?\s*(?:UTC|Z|[+-]\d{2}:\d{2})(?!\d)", re.I)
_MONTHS = "January February March April May June July August September October November December".split()
_MONTH_NUMBER = {name: i for i, full in enumerate(_MONTHS, 1) for name in (full, full[:3])}
_ENGLISH_TIME = re.compile(
    rf"\b({'|'.join(_MONTH_NUMBER)})" r"\s+(\d{1,2}),?\s+(?:(\d{4}),?\s+)?"
    r"(\d{1,2}):(\d{2}(?::\d{2})?)(?:\s*(AM|PM))?\s*"
    r"(?:UTC(?:([+-]\d{1,2})(?::?([0-5]\d))?)?|Z|([+-]\d{2}:[0-5]\d))(?![\w:+-])", re.I | re.ASCII,
)
def _explicit_time(text: str, guid_date: str = "") -> str | None:
    if match := _ISO_TIME.search(text):
        value = match[0]
    elif match := _ENGLISH_TIME.search(text):
        name, day, year, hour, rest, period, offset_hour, offset_min, zone = match.groups()
        month = _MONTH_NUMBER[name.title()]
        if (not year and not guid_date) or (period and not 1 <= int(hour) <= 12):
            return None
        if not year:
            year = int(guid_date[:4]) + (guid_date[5:7] == "12" and month == 1)
        if period:
            hour = str(int(hour) % 12 + (12 if period.upper() == "PM" else 0))
        zone = zone or (f"{offset_hour.zfill(3)}:{offset_min or '00'}" if offset_hour else "Z")
        value = f"{year}-{month:02d}-{day.zfill(2)}T{hour.zfill(2)}:{rest}{zone}"
    else:
        return None
    ts = _parse_timestamp(value, explicit_zone=True)
    return _utc_iso(ts) if ts is not None else None
def _published_time(text: str) -> str | None:
    try:
        dt = parsedate_to_datetime(re.sub(r" UTC$", " +0000", text, flags=re.I))
        return _utc_iso(dt.timestamp()) if dt and dt.tzinfo else None
    except (TypeError, ValueError, OverflowError):
        return None
def _xml_child_text(item: ET.Element, name: str) -> str:
    return next(("".join(child.itertext()) for child in item if child.tag.rsplit("}", 1)[-1].lower() == name.lower()), "")
def _event(event_id, kind, providers, source, *, published=None, scheduled=None, deadline=None, occurred=None):
    return {"event_id": event_id, "kind": kind, "providers": providers, "source": source, "published_at": published,
            "scheduled_reset_at": scheduled, "redeem_deadline_at": deadline, "occurred_at": occurred}

def parse_rss_feed(raw: bytes, *, now: float) -> list[dict]:
    root = ET.fromstring(decode_and_guard_rss_xml(raw))
    events, seen = [], set()
    for item in root.iter():
        if item.tag.rsplit("}", 1)[-1].lower() != "item":
            continue
        guid = _xml_child_text(item, "guid").strip()
        match = re.match(r"^([^:]+):(advance_notice|banked|global|reset):(\d{4}-\d{2}-\d{2})(?::.*)?$", guid)
        if not match or not (providers := _providers_for_lab(match[1])):
            continue
        lab, raw_kind, date = match.groups()
        kind = "global" if raw_kind == "reset" else raw_kind
        event_id = _safe_event_id(f"{lab}:{raw_kind}:{date}")
        if event_id is None or event_id in seen:
            continue
        seen.add(event_id)
        text = _xml_child_text(item, "title") + "\n" + _xml_child_text(item, "description")
        target = _explicit_time(text, date)
        target_ts = _parse_timestamp(target)
        event = _event(event_id, kind, providers, "rss", published=_published_time(_xml_child_text(item, "pubDate").strip()))
        if kind == "banked":
            event["redeem_deadline_at"] = target
        elif kind == "advance_notice" or (target_ts is not None and target_ts > now):
            event["scheduled_reset_at"] = target
        elif target is not None:
            event["occurred_at"] = target
        elif (published_ts := _parse_timestamp(event["published_at"])) is not None and published_ts <= now:
            event["occurred_at"] = event["published_at"]
        events.append(event)
    return events
def _safe_event_id(value) -> str | None:
    if not isinstance(value, str) or not (text := value.strip()):
        return None
    if re.fullmatch(_LABS + r":(?:advance_notice|banked|global|reset):\d{4}-\d{2}-\d{2}", text):
        return text
    if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,80}", text) or re.search(r"[0-9a-fA-F]{16}", text):
        return "evt-" + _continuity_token(text).rstrip("=")
    return text

def parse_status_json(raw: bytes, *, now: float) -> list[dict]:
    document = json.loads(_decode_utf8(raw))
    if not isinstance(document, dict) or not isinstance(document.get("products"), dict):
        raise ValueError("status JSON products must be an object")
    events, notices = [], {}
    for product_key, product in document["products"].items():
        if not isinstance(product, dict):
            continue
        providers = _providers_for_lab(product_key) or _providers_for_lab(product.get("name"))
        if not providers:
            continue
        canonical = "antigravity" if "agy-gemini" in providers else providers[0]
        latest = product.get("latestEvent") if isinstance(product.get("latestEvent"), dict) else {}
        announced = _parse_timestamp(latest.get("announcedAt"), explicit_zone=True)
        published = _utc_iso(announced) if announced is not None else None
        if latest.get("type") == "banked":
            # Card issuance also updates latestResetAt but does not fulfill a reset notice.
            date = latest.get("at")
            if not isinstance(date, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
                date = ""
            deadline = (_parse_timestamp(latest.get("redeemDeadlineAt"), explicit_zone=True)
                        or _parse_timestamp(latest.get("deadlineAt"), explicit_zone=True))
            if deadline is None and isinstance(latest.get("summary"), str):
                deadline = _parse_timestamp(_explicit_time(latest["summary"], date), explicit_zone=True)
            if deadline is not None and deadline > now:
                deadline_iso = _utc_iso(deadline)
                event_id = _safe_event_id(f"{canonical}:banked:{date or (published or deadline_iso)[:10]}")
                events.append(_event(event_id, "banked", providers, "status", published=published, deadline=deadline_iso))
        elif latest.get("type") in (None, "reset", "global"):
            reset = product.get("latestResetAt") or latest.get("completedAt") or latest.get("announcedAt")
            reset_ts = _parse_timestamp(reset, explicit_zone=True)
            if reset_ts is not None and reset_ts <= now:
                occurred = _utc_iso(reset_ts)
                event_id = _safe_event_id(f"{canonical}:reset:{occurred[:10]}")
                events.append(_event(event_id, "global", providers, "status", published=published, occurred=occurred))

        scheduled = product.get("scheduledReset")
        if not isinstance(scheduled, dict) or scheduled.get("kind") not in (None, "reset", "global", "advance_notice"):
            continue
        target = (_parse_timestamp(scheduled.get("scheduledAt"), explicit_zone=True)
                  or _parse_timestamp(scheduled.get("estimatedWindowEnd"), explicit_zone=True))
        if target is None or target <= now:
            continue
        published_ts = _parse_timestamp(scheduled.get("publishedAt"), explicit_zone=True)
        published_iso = _utc_iso(published_ts) if published_ts is not None else None
        target_iso = _utc_iso(target)
        event_id = _safe_event_id(f"{canonical}:advance_notice:{(published_iso or target_iso)[:10]}")
        if event_id not in notices or target_iso < notices[event_id]["scheduled_reset_at"]:
            notices[event_id] = _event(event_id, "advance_notice", providers, "status",
                                       published=published_iso, scheduled=target_iso)
    return events + list(notices.values())

def parse_resets_json(raw: bytes, *, now: float) -> list[dict]:
    document = json.loads(raw.decode("utf-8", errors="strict"))
    rows = document.get("resets") if isinstance(document, dict) else document
    if not isinstance(rows, list):
        raise ValueError("reset JSON root must be a list")
    events, seen = [], set()
    for row in rows:
        if not isinstance(row, dict) or row.get("type") not in {"global", "banked"}:
            continue
        providers = _providers_for_lab(row.get("lab"))
        event_id = _safe_event_id(row.get("id"))
        if not providers or event_id is None or event_id in seen:
            continue
        seen.add(event_id)
        kind = row["type"]
        event = _event(event_id, kind, providers, "json")
        at_ts = _parse_timestamp(row.get("atUtc"), explicit_zone=True)
        if kind == "global" and at_ts is not None:
            event["scheduled_reset_at" if at_ts > now else "occurred_at"] = _utc_iso(at_ts)
        else:
            deadline = None
            for field in ("redeem_deadline_at", "redeemDeadlineAt", "deadline_at", "deadlineAt"):
                deadline = _parse_timestamp(row.get(field), explicit_zone=True)
                if deadline is not None:
                    break
            if deadline is None and isinstance(row.get("text"), str):
                deadline = _parse_timestamp(_explicit_time(row["text"]), explicit_zone=True)
            if deadline is not None and deadline > now:
                event["redeem_deadline_at"] = _utc_iso(deadline)
        events.append(event)
    return events

def _utc_iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
def _parse_timestamp(value, *, explicit_zone: bool = False) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if explicit_zone:
            return None
        try:
            ts = float(value)
        except (ValueError, OverflowError):
            return None
        return ts if math.isfinite(ts) and 0 < ts < 253402300800 else None
    if not isinstance(value, str) or not value or len(value) > 64:
        return None
    text = value.strip()
    if explicit_zone:
        if not _ISO_TIME.fullmatch(text):
            return None
        text = re.sub(r"\s*UTC$", "+00:00", text, flags=re.IGNORECASE)
        text = re.sub(r"\s+(?=[+-]\d{2}:\d{2}$)", "", text)
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return None
    try:
        dt = datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        if explicit_zone:
            return None
        dt = dt.replace(tzinfo=timezone.utc)
    ts = dt.timestamp()
    return ts if math.isfinite(ts) and 0 < ts < 253402300800 else None

def _remaining_pct(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None
def _continuity_token(claim_digest: str) -> str:
    encoded = base64.urlsafe_b64encode(hashlib.sha256(claim_digest.encode("utf-8")).digest()).decode("ascii")
    return "-".join(encoded[i : i + 8] for i in range(0, len(encoded), 8))
def _safe_key(value) -> str | None:
    if (isinstance(value, str) and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", value)
            and re.search(r"[0-9a-fA-F]{16}", value) is None):
        return value
    return None
def _gauge_period_id(gauge: dict) -> str | None:
    period_id = gauge.get("period_id")
    if period_id is not None:
        return _safe_key(period_id)
    period = gauge.get("period")
    return _safe_key({"周": "week", "月": "month", "日": "day"}.get(period, period))
def _is_display_only(gauge: dict, period_id: str) -> bool:
    minutes = gauge.get("window_minutes")
    return (
        period_id in {"5h", "day"}
        or gauge.get("period") in {"5h", "日"}
        or str(gauge.get("period")).endswith("h")
        or (type(minutes) is int and 1 <= minutes <= 1440)
    )
def _long_window_slot(gauge: dict, period_id: str) -> str | None:
    minutes = gauge.get("window_minutes")
    if type(minutes) is int:
        if minutes == 10080:
            return "weekly"
        if minutes >= 40320:
            return "monthly"
        return None
    if minutes is not None:
        return None
    if period_id == "week" or gauge.get("period") == "周":
        return "weekly"
    if period_id == "month" or gauge.get("period") == "月":
        return "monthly"
    return None

def _normalize_external_events(events: list[dict], now: float) -> list[dict]:
    candidates, latest_reset = [], {}
    for event in events if isinstance(events, list) else []:
        if not isinstance(event, dict) or event.get("kind") not in {"advance_notice", "banked", "global"}:
            continue
        event_id = _safe_event_id(event.get("event_id"))
        raw_providers = event.get("providers") if isinstance(event.get("providers"), list) else []
        providers = [p for p in raw_providers if p in _ALLOWED_PROVIDERS]
        if event_id is None or not providers:
            continue
        def norm_time(field: str) -> float | None:
            return _parse_timestamp(event.get(field), explicit_zone=True)
        kind = event["kind"]
        published = norm_time("published_at")
        scheduled = norm_time("scheduled_reset_at") if kind != "banked" else None
        deadline = norm_time("redeem_deadline_at") if kind == "banked" else None
        occurred = norm_time("occurred_at") if kind == "global" else None
        if kind == "global":
            # Count fulfilled notices even after the six-hour card expires.
            for reset in (scheduled, occurred):
                if reset is not None and reset <= now:
                    for provider in providers:
                        latest_reset[provider] = max(reset, latest_reset.get(provider, 0))
            if scheduled or (occurred and occurred > now):
                occurred = None
        active = scheduled or deadline or occurred
        if active is None or (active <= now and (kind != "global" or now - active > 21600)):
            continue
        source = event.get("source") if event.get("source") in _PARSERS else "json"
        candidates.append(_event(event_id, kind, providers, source,
            published=_utc_iso(published) if published else None, scheduled=_utc_iso(scheduled) if scheduled else None,
            deadline=_utc_iso(deadline) if deadline else None, occurred=_utc_iso(occurred) if occurred else None))
    normalized = []
    for event in candidates:
        if event["kind"] == "advance_notice":
            cutoff = _parse_timestamp(event["published_at"])
            if cutoff is None and event["source"] == "status":
                cutoff = now - 21600
            if cutoff is not None:
                event["providers"] = [p for p in event["providers"] if latest_reset.get(p, -math.inf) < cutoff]
        if event["providers"]:
            normalized.append(event)
    return _prioritize_external_events(normalized, now)[:256]
def _external_priority(event: dict, now: float) -> tuple:
    active = _parse_timestamp(event["scheduled_reset_at"] or event["redeem_deadline_at"] or event["occurred_at"])
    if active <= now:
        return 2, -active, event["event_id"]
    return (1 if event["kind"] == "banked" else 0), active, event["event_id"]
def _prioritize_external_events(events: list[dict], now: float) -> list[dict]:
    prioritized, remaining, covered = [], [], set()
    for event in sorted(events, key=lambda item: _external_priority(item, now)):
        if covered.isdisjoint(event["providers"]):
            prioritized.append(event)
            covered.update(event["providers"])
        else:
            remaining.append(event)
    return prioritized + remaining
def _fit_state_external_cache(state: dict, now: float) -> None:
    state["external_events"] = _prioritize_external_events(state["external_events"], now)
    while state["external_events"] and len(json.dumps(state, separators=(",", ":")).encode()) > 262144:
        state["external_events"].pop()
def _project_external_events(radar: dict, events: list[dict], now: float, display_providers=None) -> None:
    for event in sorted(events, key=lambda item: _external_priority(item, now)):
        target = event["scheduled_reset_at"] or event["redeem_deadline_at"]
        if target and _parse_timestamp(target) > now:
            kind = "banked_deadline" if event["kind"] == "banked" else "advance_notice"
        else:
            kind, target = "recent_reset", None
        for provider in event["providers"]:
            if provider == "claude-code" and (display_providers is None or provider not in display_providers):
                continue
            if display_providers is None or provider in display_providers:
                channel = radar["channels"].setdefault(provider, {"official_event": None, "accounts": {}})
                if channel["official_event"] is None:
                    channel["official_event"] = {
                        "event_id": event["event_id"], "kind": kind, "target_at": target,
                        "occurred_at": None if target else event["occurred_at"] or event["scheduled_reset_at"],
                    }
            if kind == "advance_notice":
                radar["ao_surge"]["providers"].setdefault(provider, {"target_at": target, "kind": kind})

_ALLOWED_HOSTS = {"reset-tracker.com", "theresetwars.com"}
_EXTERNAL_SOURCES = (("rss", "https://reset-tracker.com/feed.xml"), ("status", "https://reset-tracker.com/api/v1/status.json"),
                     ("json", "https://theresetwars.com/api/resets.json"))
_PARSER_REV = 3
_PARSERS = {"rss": parse_rss_feed, "status": parse_status_json, "json": parse_resets_json}
_VALIDATORS = (("etag", "ETag", "If-None-Match"), ("last_modified", "Last-Modified", "If-Modified-Since"))
_REDIRECT_STATUSES = {301, 302, 303, 307, 308}
class _DeadlineHTTPSConnection(http.client.HTTPSConnection):
    def connect(self):
        super().connect(); self.live_sock = self.sock
def _abort_socket(sock) -> None:
    try: sock.shutdown(socket.SHUT_RDWR)
    except OSError: pass
    try: sock.close()
    except OSError: pass
def _encode_validator(value: str) -> str:
    encoded = base64.standard_b64encode(value.encode("utf-8")).decode("ascii")
    return "-".join(encoded[i : i + 8] for i in range(0, len(encoded), 8))
def _decode_validator(value) -> str | None:
    if not isinstance(value, str) or len(value) > 2048:
        return None
    try:
        return base64.standard_b64decode(value.replace("-", "")).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return None
def _remaining_timeout(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("external source exceeded total deadline")
    return min(8.0, remaining)
def _read_external_body(response, live_sock, deadline: float) -> bytes:
    chunks, total = [], 0
    while True:
        if getattr(response, "isclosed", lambda: False)():
            break
        live_sock.settimeout(_remaining_timeout(deadline))
        chunk = response.read(min(65536, 524289 - total))
        if time.monotonic() > deadline:
            raise TimeoutError("external source exceeded total deadline")
        if not chunk:
            break
        total += len(chunk)
        if total > 524288:
            raise ValueError("external source exceeds 512 KiB")
        chunks.append(chunk)
    return b"".join(chunks)
def _open_external(url: str, deadline: float, headers: dict, context) -> tuple[bytes, object]:
    current = url
    for redirect_count in range(4):
        parts = urllib.parse.urlsplit(current)
        if parts.scheme != "https" or parts.hostname not in _ALLOWED_HOSTS or parts.port not in {None, 443}:
            raise ValueError("unsafe external URL")
        connection = _DeadlineHTTPSConnection(parts.hostname, timeout=_remaining_timeout(deadline), context=context)
        watchdog = None
        try:
            connection.connect()
            live_sock = getattr(connection, "live_sock", None) or connection.sock
            live_sock.settimeout(_remaining_timeout(deadline))
            watchdog = threading.Timer(max(0.001, deadline - time.monotonic()), _abort_socket, args=(live_sock,))
            watchdog.daemon = True
            watchdog.start()
            path = urllib.parse.urlunsplit(("", "", parts.path or "/", parts.query, ""))
            connection.request("GET", path, headers=headers)
            live_sock = getattr(connection, "live_sock", None) or connection.sock
            live_sock.settimeout(_remaining_timeout(deadline))
            response = connection.getresponse()
            if response.status in _REDIRECT_STATUSES:
                location = response.getheader("Location")
                target = urllib.parse.urlsplit(urllib.parse.urljoin(current, location or ""))
                if redirect_count >= 3 or target.scheme != "https" or target.hostname != parts.hostname or target.port not in {None, 443}:
                    raise ValueError("unsafe redirect")
                current = urllib.parse.urlunsplit(target)
                continue
            if response.status != 200:
                raise urllib.error.HTTPError(current, response.status, response.reason, response.headers, None)
            return _read_external_body(response, live_sock, deadline), response.headers
        finally:
            if watchdog is not None: watchdog.cancel()
            connection.close()
    raise ValueError("redirect limit exceeded")
def fetch_external_events(*, now: float, prev_state: dict | None = None) -> tuple[list[dict], str, dict]:
    previous = prev_state if isinstance(prev_state, dict) else {}
    previous_cache = previous.get("http_cache") if isinstance(previous.get("http_cache"), dict) else {}
    previous_events = previous.get("external_events") if isinstance(previous.get("external_events"), list) else []
    urllib.request.ProxyHandler({})
    context = ssl.create_default_context()
    all_events, new_cache, degraded = [], {}, False
    for source, url in _EXTERNAL_SOURCES:
        deadline = time.monotonic() + 8.0
        cached = previous_cache.get(source) if isinstance(previous_cache.get(source), dict) else {}
        if cached.get("rev") != _PARSER_REV:
            cached = {}
        headers = {"Accept": "application/rss+xml, application/json", "User-Agent": "ai-quota-reset-radar/1"}
        for field, _, header in _VALIDATORS:
            if validator := _decode_validator(cached.get(field)):
                headers[header] = validator
        try:
            raw, response_headers = _open_external(url, deadline, headers, context)
            events = _PARSERS[source](raw, now=now)
            cache_entry = {"rev": _PARSER_REV}
            for field, header, _ in _VALIDATORS:
                value = response_headers.get(header)
                if isinstance(value, str) and value:
                    cache_entry[field] = _encode_validator(value)
            new_cache[source] = cache_entry
        except urllib.error.HTTPError as exc:
            if exc.code != 304 or not cached:
                degraded = True
                continue
            events = [event for event in previous_events if isinstance(event, dict) and event.get("source") == source]
            for reset in cached.get("last_resets", []):
                if isinstance(reset, dict) and reset not in events:
                    events.append(reset)
            new_cache[source] = dict(cached)
        except Exception:
            degraded = True
            continue
        # A 304 can outlive the six-hour card while another source refreshes a stale notice.
        latest = {}
        for event in events:
            stamp = _parse_timestamp(event.get("occurred_at") or event.get("scheduled_reset_at"), explicit_zone=True)
            if event.get("kind") == "global" and stamp and stamp <= now:
                group = tuple(event.get("providers") or ())
                if group not in latest or stamp > latest[group][0]:
                    latest[group] = stamp, event
        if latest and ("etag" in new_cache[source] or "last_modified" in new_cache[source]):
            new_cache[source]["last_resets"] = [event for _, event in latest.values()]
        all_events.extend(events)
    return all_events, "degraded" if degraded else "ok", new_cache

def evaluate_radar_snapshot(quota_doc: dict | None, external_events: list[dict], prev_state: dict | None,
                            *, now: float, external_status: str = "ok", ttl_sec: int = 900) -> tuple[dict, dict]:
    if not math.isfinite(now) or type(ttl_sec) is not int or ttl_sec < 1:
        raise ValueError("invalid radar clock or TTL")
    previous = prev_state if isinstance(prev_state, dict) else {}
    previous_windows = previous.get("windows") if isinstance(previous.get("windows"), dict) else {}
    previous_markers = previous.get("reset_markers") if isinstance(previous.get("reset_markers"), dict) else {}
    radar = {
        "schema_version": 1, "generated_at": _utc_iso(now), "expires_at": _utc_iso(now + ttl_sec),
        "external_status": external_status, "channels": {},
        "ao_surge": {"providers": {}, "quota_buckets": {}},
    }
    state = {
        "schema_version": 1, "windows": {}, "reset_markers": {}, "external_events": [],
        "http_cache": previous.get("http_cache") if isinstance(previous.get("http_cache"), dict) else {},
    }
    ao_provider_map = {"kimi": "kimi-code", "alibabatokenplan": "bailian", "workbuddy": "codebuddy"}
    channels = quota_doc.get("channels") if isinstance(quota_doc, dict) else None
    for channel in channels if isinstance(channels, list) else []:
        if not isinstance(channel, dict) or channel.get("detected") is False or not (cid := _safe_key(channel.get("id"))):
            continue
        channel_out = radar["channels"].setdefault(cid, {"official_event": None, "accounts": {}})
        raw_accounts = channel.get("accounts")
        if isinstance(raw_accounts, list):
            account_rows = raw_accounts
            single_default = False
        else:
            account_rows = [{"account_key": "default", "gauges": channel.get("gauges")}]
            single_default = True
        ao_provider = ao_provider_map.get(cid, cid)
        for account in account_rows:
            if not isinstance(account, dict) or not (qkey := _safe_key(account.get("account_key"))):
                continue
            account_out = {"gauges": {}, "just_reset_until": None, "idle_5h_ready": False}
            channel_out["accounts"][qkey] = account_out
            marker_key = f"{cid}|{qkey}"
            marker = _parse_timestamp(previous_markers.get(marker_key))
            claim_digest = account.get("claim_digest")
            if single_default and qkey == "default":
                continuity = "default"
            elif isinstance(claim_digest, str) and claim_digest:
                continuity = _continuity_token(claim_digest)
            else:
                continuity = None
            if marker is not None:
                identity_prefix = f"{cid}|{qkey}|"
                identity_matches = continuity is not None and any(
                    key.startswith(identity_prefix) and isinstance(row, dict) and row.get("continuity") == continuity
                    for key, row in previous_windows.items()
                )
                if not identity_matches:
                    marker = None
            gauges = account.get("gauges")
            for gauge in gauges if isinstance(gauges, list) else []:
                if not isinstance(gauge, dict) or not (period_id := _gauge_period_id(gauge)):
                    continue
                reset_ts = _parse_timestamp(gauge.get("resets_at"))
                remaining = _remaining_pct(gauge.get("remaining_pct"))
                display_only = _is_display_only(gauge, period_id)
                if reset_ts is not None and reset_ts > now:
                    account_out["gauges"][period_id] = _utc_iso(reset_ts)
                if period_id == "5h" and remaining is not None and remaining >= 99.95 and gauge.get("resets_at") is None:
                    account_out["idle_5h_ready"] = True
                if display_only or not (slot := _long_window_slot(gauge, period_id)):
                    continue
                window_key = f"{cid}|{qkey}|{period_id}"
                previous_window = previous_windows.get(window_key)
                previous_window = previous_window if isinstance(previous_window, dict) else {}
                old_remaining = _remaining_pct(previous_window.get("remaining_pct"))
                old_reset = _parse_timestamp(previous_window.get("resets_at"))
                same_identity = continuity is not None and previous_window.get("continuity") == continuity
                if same_identity and remaining is not None and old_remaining is not None:
                    jumped = remaining - old_remaining >= 20.0
                    advanced = (
                        reset_ts is not None and old_reset is not None
                        and reset_ts - old_reset > 3600 and remaining > old_remaining
                    )
                    if jumped or advanced:
                        marker = max(marker or 0.0, now + 1800)
                state["windows"][window_key] = {
                    "continuity": continuity, "remaining_pct": remaining,
                    "resets_at": _utc_iso(reset_ts) if reset_ts is not None else None,
                }
                if reset_ts is not None and reset_ts > now and remaining is not None and remaining > 5.0:
                    bucket = radar["ao_surge"]["quota_buckets"].setdefault(
                        f"{ao_provider}::{qkey}", {"weekly": None, "monthly": None}
                    )
                    bucket[slot] = _utc_iso(reset_ts)
            if marker is not None and marker > now:
                account_out["just_reset_until"] = _utc_iso(marker)
                state["reset_markers"][marker_key] = _utc_iso(marker)
    state["external_events"] = _normalize_external_events(external_events, now)
    display_providers = set(radar["channels"]) if isinstance(quota_doc, dict) else None
    _project_external_events(radar, state["external_events"], now, display_providers)
    return radar, state

def write_radar_atomic(path: Path, payload: dict) -> None:
    path = Path(path)
    encoded = json.dumps(payload, ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    if len(encoded) > 262144:
        raise ValueError("radar document exceeds 256 KiB")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        current = path.lstat()
    except FileNotFoundError:
        current = None
    if current is not None and (stat.S_ISLNK(current.st_mode) or not stat.S_ISREG(current.st_mode)):
        raise OSError("radar destination must be a regular non-symlink file")
    temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
            os.fchmod(handle.fileno(), 0o600)
        if path.is_symlink():
            raise OSError("radar destination became a symlink")
        os.replace(temp, path)
        os.chmod(path, 0o600, follow_symlinks=False)
    finally:
        try:
            temp.unlink()
        except FileNotFoundError:
            pass

def _radar_paths() -> tuple[Path, Path, Path, Path, Path]:
    home = Path(os.environ.get("AI_QUOTA_HOME", str(Path.home() / ".config" / "ai-quota-hud")))
    snapshot = Path(os.environ["AI_QUOTA_SNAPSHOT_FILE"]) if os.environ.get("AI_QUOTA_SNAPSHOT_FILE") else home / "quota-snapshot.json"
    return snapshot, home / "reset-radar.json", home / "reset-radar-state.json", home / "reset-radar.lock", home / "reset-radar-run.lock"

def _read_json_nofollow(path: Path) -> dict | None:
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise OSError("JSON input is not a regular file")
        raw = handle.read(262145)
        if len(raw) > 262144 or handle.read(1):
            raise ValueError("JSON input exceeds 256 KiB")
    document = json.loads(raw.decode("utf-8", errors="strict"))
    return document if isinstance(document, dict) else None

def _load_previous_state(path: Path) -> dict:
    try:
        document = _read_json_nofollow(path)
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
        return {}
    return document if isinstance(document, dict) else {}
def _execute_once(*, offline: bool, external_data=None, now: float | None = None) -> dict:
    snapshot_path, radar_path, state_path, _, _ = _radar_paths()
    timestamp = now if now is not None else time.time()
    try:
        quota_doc = _read_json_nofollow(snapshot_path)
    except (OSError, ValueError, UnicodeDecodeError, json.JSONDecodeError):
        quota_doc = None
    previous = _load_previous_state(state_path)
    if offline:
        events, status, cache = [], "offline", previous.get("http_cache", {})
    elif external_data is not None:
        events, status, cache = external_data
    else:
        events, status, cache = fetch_external_events(now=timestamp, prev_state=previous)
    def preserve_offline_cache(target_state: dict) -> None:
        cached_events = _normalize_external_events(previous.get("external_events", []), timestamp)
        previous_sources = {event.get("source") for event in previous.get("external_events", []) if isinstance(event, dict)}
        active_sources = {event["source"] for event in cached_events}
        previous_cache = previous.get("http_cache") if isinstance(previous.get("http_cache"), dict) else {}
        target_state["external_events"] = cached_events
        target_state["http_cache"] = {
            source: value for source, value in previous_cache.items()
            if source not in previous_sources or source in active_sources
        }
        target_state["external_status"] = previous.get("external_status", "ok")
    radar, state = evaluate_radar_snapshot(quota_doc, events, previous, now=timestamp, external_status=status)
    if offline:
        preserve_offline_cache(state)
    else:
        state["http_cache"] = cache
        state["external_status"] = status
    _fit_state_external_cache(state, timestamp)
    try:
        write_radar_atomic(state_path, state)
    except ValueError:
        radar, state = evaluate_radar_snapshot(quota_doc, [], previous, now=timestamp, external_status="degraded")
        if offline:
            preserve_offline_cache(state)
        else:
            state["http_cache"] = {}
            state["external_status"] = "degraded"
        try:
            write_radar_atomic(state_path, state)
        except ValueError:
            pass
    write_radar_atomic(radar_path, radar)
    return radar

def trim_error_log() -> None:
    path = Path.home() / ".local" / "share" / "ai-quota-reset-radar" / "radar.err.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "r+b") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise OSError("radar log is not a regular file")
        os.fchmod(handle.fileno(), 0o600)
        if handle.seek(0, os.SEEK_END) > 524288:
            handle.seek(-524288, os.SEEK_END)
            tail = handle.read(524288)
            handle.seek(0)
            handle.write(tail)
            handle.truncate(524288)
            handle.flush()
            os.fsync(handle.fileno())

def _acquire_writer_lock(lock_path: Path, wait: float = 0.0) -> int:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    os.fchmod(fd, 0o600)
    deadline = time.monotonic() + wait
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise
                time.sleep(min(0.05, remaining))
        held_stat = os.fstat(fd); path_stat = os.lstat(lock_path)
        if (held_stat.st_dev, held_stat.st_ino) != (path_stat.st_dev, path_stat.st_ino): raise OSError("writer lock path changed")
        os.ftruncate(fd, 0); os.write(fd, f"{os.getpid()}\n".encode("ascii")); os.fsync(fd)
    except Exception:
        os.close(fd)
        raise
    return fd
def _run_forever() -> None:
    paths = _radar_paths()
    try: run_fd = _acquire_writer_lock(paths[4])
    except BlockingIOError: return
    stop = threading.Event()
    def request_stop(signum, frame): stop.set()
    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    last_external = 0.0
    external_data = None
    try:
        while not stop.is_set():
            try:
                writer_fd = _acquire_writer_lock(paths[3], wait=3.0)
            except BlockingIOError:
                stop.wait(30)
                continue
            try:
                trim_error_log()
                monotonic_now = time.monotonic()
                previous = _load_previous_state(paths[2])
                if external_data is None or monotonic_now - last_external >= 900:
                    external_data = fetch_external_events(now=time.time(), prev_state=previous)
                    last_external = monotonic_now
                else:
                    external_data = (previous.get("external_events", []), previous.get("external_status", "ok"), previous.get("http_cache", {}))
                _execute_once(offline=False, external_data=external_data)
            finally: os.close(writer_fd)
            stop.wait(30)
    finally: os.close(run_fd)
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ai-quota-reset-radar")
    commands = parser.add_subparsers(dest="command", required=True)
    once = commands.add_parser("once")
    once.add_argument("--offline", action="store_true")
    once.add_argument("--json", action="store_true")
    commands.add_parser("run")
    args = parser.parse_args(argv)
    try:
        if args.command == "run":
            _run_forever()
            return 0
        lock_fd = _acquire_writer_lock(_radar_paths()[3], wait=3.0)
        try:
            radar = _execute_once(offline=args.offline)
            if args.json:
                print(json.dumps(radar, ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(",", ":")))
            return 0
        finally:
            os.close(lock_fd)
    except (OSError, ValueError):
        print("reset-radar: operation failed", file=sys.stderr)
        return 1

if __name__ == "__main__":
    raise SystemExit(main())
