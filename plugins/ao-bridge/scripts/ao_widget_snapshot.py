"""Read local widget snapshots without waiting indefinitely for macOS TCC."""

from __future__ import annotations

import datetime
import json
import math
import os
import pathlib
import stat
import threading
import time
from typing import Any

import account_routing as routing
import ao_account_links as accounts
from account_dispatch import identity_version

NATIVE_SNAPSHOT_TIMEOUT_SEC = 2.0


def read_widget_snapshot(
    path: pathlib.Path, *, timeout: float | None = None
) -> dict[str, Any] | None:
    if "Group Containers" in path.parts and daemon_managed():
        return None

    def read() -> dict[str, Any] | None:
        try:
            root = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return root if isinstance(root, dict) else None

    if timeout is None:
        return read()

    result = None
    finished = threading.Event()

    def read_native() -> None:
        nonlocal result
        try:
            result = read()
        finally:
            finished.set()

    threading.Thread(target=read_native, name="widget-snapshot-read", daemon=True).start()
    return result if finished.wait(timeout) else None


PROVIDERS = {
    "codex": "codex", "agy-gemini": "agy-gemini", "agy-claude": "agy-claude",
    "kimi": "kimi-code", "alibabatokenplan": "bailian", "minimax": "minimax",
    "workbuddy": "codebuddy",
}


def daemon_installed(home: pathlib.Path) -> bool:
    return ((home / ".local/bin/ai-quota-daemon").is_file()
            and (home / "Library/LaunchAgents/tech.luban.ai-quota-daemon.plist").is_file())


def daemon_managed(home: pathlib.Path | None = None) -> bool:
    # Permissions do not change just because an observation becomes stale.
    return os.environ.get("AO_QUOTA_BRIDGE_FORCE_POLL") != "1" and daemon_installed(home or pathlib.Path.home())


def daemon_snapshot_path(home: pathlib.Path | None = None) -> pathlib.Path:
    override = os.environ.get("AI_QUOTA_SNAPSHOT_FILE", "").strip()
    if override:
        return pathlib.Path(override).expanduser()
    root = os.environ.get("AI_QUOTA_HOME", "").strip()
    base = pathlib.Path(root).expanduser() if root else (home or pathlib.Path.home()) / ".config/ai-quota-hud"
    return base / "quota-snapshot.json"


MAX_RESET_RADAR_BYTES = 256 * 1024


def reset_radar_path(home: pathlib.Path | None = None) -> pathlib.Path:
    override = os.environ.get("AI_QUOTA_RESET_RADAR_FILE", "").strip()
    if override:
        return pathlib.Path(override).expanduser()
    root = os.environ.get("AI_QUOTA_HOME", "").strip()
    base = pathlib.Path(root).expanduser() if root else (home or pathlib.Path.home()) / ".config/ai-quota-hud"
    return base / "reset-radar.json"


def parse_radar_iso(value: Any) -> float | None:
    """Strictly parse a timezone-aware ISO-8601 timestamp with time component."""
    if not isinstance(value, str):
        return None
    s = value.strip()
    if not s or "T" not in s or s.startswith("1970-01-01"):
        return None
    try:
        dt = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            return None
        ts = dt.timestamp()
        return round(ts, 3) if math.isfinite(ts) and ts > 0 else None
    except (ValueError, OverflowError, OSError):
        return None


def read_reset_radar(
    path: pathlib.Path | None = None,
    *,
    now: float | None = None,
    home: pathlib.Path | None = None,
) -> dict[str, Any] | None:
    """Safely read reset-radar.json via O_NOFOLLOW single handle, capped at 256 KiB."""
    target = path if path is not None else reset_radar_path(home)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(str(target), flags)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_RESET_RADAR_BYTES:
            return None
        chunks: list[bytes] = []
        total = 0
        while total <= MAX_RESET_RADAR_BYTES:
            chunk = os.read(fd, min(65536, MAX_RESET_RADAR_BYTES + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        if total > MAX_RESET_RADAR_BYTES:
            return None
        raw = b"".join(chunks)
    except OSError:
        return None
    finally:
        os.close(fd)
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if type(data.get("schema_version")) is not int or data["schema_version"] != 1:
        return None
    ts_now = time.time() if now is None else now
    generated = parse_radar_iso(data.get("generated_at"))
    expires = parse_radar_iso(data.get("expires_at"))
    if generated is None or expires is None:
        return None
    if not (generated <= ts_now < expires <= generated + 7200.0):
        return None
    if "ao_surge" in data and not isinstance(data["ao_surge"], dict):
        return None
    return data


def radar_next_boundary_ts(radar: dict[str, Any] | None, build_now: float) -> float | None:
    """Earliest timestamp requiring snapshot rebuild (expiry, target end, or T-24h entry)."""
    if not isinstance(radar, dict):
        return None
    expires_at = parse_radar_iso(radar.get("expires_at"))
    if expires_at is None:
        return None
    boundaries: list[float] = [expires_at]
    all_targets: list[float] = []
    surge_targets: list[float] = []
    channels = radar.get("channels")
    if isinstance(channels, dict):
        for ch in channels.values():
            if not isinstance(ch, dict):
                continue
            ev = ch.get("official_event")
            if isinstance(ev, dict):
                t = parse_radar_iso(ev.get("target_at"))
                if t is not None:
                    all_targets.append(t)
            accts = ch.get("accounts")
            if isinstance(accts, dict):
                for acc in accts.values():
                    if not isinstance(acc, dict):
                        continue
                    gauges = acc.get("gauges")
                    if isinstance(gauges, dict):
                        for raw_t in gauges.values():
                            t = parse_radar_iso(raw_t)
                            if t is not None:
                                all_targets.append(t)
    ao_surge = radar.get("ao_surge")
    if isinstance(ao_surge, dict):
        provs = ao_surge.get("providers")
        if isinstance(provs, dict):
            for info in provs.values():
                if isinstance(info, dict):
                    t = parse_radar_iso(info.get("target_at"))
                    if t is not None:
                        all_targets.append(t)
                        surge_targets.append(t)
        buckets = ao_surge.get("quota_buckets")
        if isinstance(buckets, dict):
            for info in buckets.values():
                if isinstance(info, dict):
                    for period in ("weekly", "monthly"):
                        t = parse_radar_iso(info.get(period))
                        if t is not None:
                            all_targets.append(t)
                            surge_targets.append(t)
    boundaries.extend(t for t in all_targets if t > build_now)
    boundaries.extend(t - 86400.0 for t in surge_targets if t > build_now + 86400.0)
    return min(boundaries)


def snapshot_inputs(home: pathlib.Path) -> tuple[int | None, ...]:
    """Cheap invalidation for both bridges. Missing and newly created files differ."""
    return file_stamps((daemon_snapshot_path(home), accounts.accounts_path(home), accounts.links_path(home)))


def file_stamps(paths):
    stamps = []
    for path in paths:
        try:
            stamps.append(path.stat().st_mtime_ns)
        except OSError:
            stamps.append(None)
    return tuple(stamps)


def to_epoch_sec(ts_or_iso: Any) -> float | None:
    """将 Unix 秒/毫秒或 ISO-8601 字符串转为 Unix epoch 秒；无效或 epoch-0 返回 None。"""
    if isinstance(ts_or_iso, bool):
        return None
    if isinstance(ts_or_iso, (int, float)):
        if not 0 < ts_or_iso < 253402300800000:
            return None
        sec = ts_or_iso / 1000.0 if ts_or_iso > 1e11 else float(ts_or_iso)
        return round(sec, 3)
    if isinstance(ts_or_iso, str) and ts_or_iso.strip():
        s = ts_or_iso.strip()
        if s.startswith("1970-01-01"):
            return None
        try:
            dt = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=datetime.timezone.utc)
            ts = dt.timestamp()
            return round(ts, 3) if math.isfinite(ts) and ts > 0 else None
        except (ValueError, OverflowError, OSError):
            return None
    return None


def read_daemon_snapshot(path: pathlib.Path, now: float, max_age: float) -> dict | None:
    root = read_widget_snapshot(path)
    if not root or root.get("schema_version") != 2 or not isinstance(root.get("channels"), list):
        return None
    generated = to_epoch_sec(root.get("generated_at"))
    if generated is None or not 0 <= now - generated <= max_age:
        return None
    return root


def _number(value: Any) -> bool:
    return type(value) in (int, float) and 0 <= value < math.inf


def _credits(raw: Any) -> dict[str, float]:
    if not isinstance(raw, dict):
        return {}
    total, left, used = raw.get("total"), raw.get("remaining"), raw.get("used")
    if not (_number(total) and _number(left) and total > 0 and left <= total):
        return {}
    if not _number(used) or used > total:
        used = total - left
    return {"credits_total": total, "credits_remaining": left, "credits_used": used}


def daemon_quotas(path: pathlib.Path, now: float) -> dict[str, dict[str, Any]]:
    """Project only validated numeric fields. A new file can contain an old channel."""
    max_age = 30 * 60
    root = read_daemon_snapshot(path, now, max_age)
    if not root:
        return {}
    result = {}
    for row in root["channels"]:
        if not isinstance(row, dict) or row.get("status") != "ok" or row.get("detected") is False:
            continue
        key = row.get("id")
        if not isinstance(key, str) or key not in PROVIDERS or row.get("accounts") is not None:
            continue
        updated = to_epoch_sec(row.get("updated_at", root["generated_at"]))
        if updated is None or not 0 <= now - updated <= max_age:
            continue
        gauges = row.get("gauges")
        if not isinstance(gauges, list) or not gauges:
            continue
        if any(not isinstance(g, dict) or not _number(g.get("remaining_pct"))
               or g["remaining_pct"] > 100 for g in gauges):
            continue
        provider = PROVIDERS[key]
        if provider not in result or result[provider]["fetched_at"] < updated:
            result[provider] = _gauge_view(row, key, gauges, updated)
    return result


def _gauge_view(row, key, gauges, updated):
    limiting = min(gauges, key=lambda g: g["remaining_pct"])
    def short(g):
        minutes = g.get("window_minutes")
        if minutes is None:
            return g.get("period_id") == "5h" or str(g.get("period")).endswith("h")
        return type(minutes) is int and 1 <= minutes <= 360

    burst = min((g["remaining_pct"] for g in gauges if short(g)), default=None)
    week = next((g for g in gauges if g.get("period") == "周" or g.get("period_id") == "week"
                 or g.get("window_minutes") == 10080), None)
    month = next((g for g in gauges if g.get("period") == "月" or g.get("period_id") == "month"
                  or (type(g.get("window_minutes")) is int and g["window_minutes"] >= 40320)), None)
    def short_surge(g):
        minutes = g.get("window_minutes")
        if g.get("period_id") == "5h" or g.get("period") == "5h" or str(g.get("period") or "").endswith("h"):
            return True
        return type(minutes) is int and 1 <= minutes <= 360

    def excluded_for_surge(g):
        if short_surge(g):
            return True
        minutes = g.get("window_minutes")
        if g.get("period_id") == "day" or g.get("period") == "日":
            return True
        return type(minutes) is int and 1 <= minutes <= 1440

    def is_surge_week(g):
        if excluded_for_surge(g):
            return False
        minutes = g.get("window_minutes")
        if type(minutes) is int:
            return minutes == 10080
        if minutes is None:
            return g.get("period_id") == "week" or g.get("period") == "周"
        return False

    def is_surge_month(g):
        if excluded_for_surge(g):
            return False
        minutes = g.get("window_minutes")
        if type(minutes) is int:
            return minutes >= 40320
        if minutes is None:
            return g.get("period_id") == "month" or g.get("period") == "月"
        return False

    surge_burst = min((g["remaining_pct"] for g in gauges if short_surge(g)), default=None)
    surge_week = next((g for g in gauges if is_surge_week(g)), None)
    surge_month = next((g for g in gauges if is_surge_month(g)), None)
    surge_windows = {
        "burst_remaining_pct": surge_burst,
        "weekly_remaining_pct": surge_week["remaining_pct"] if surge_week else None,
        "weekly_reset_at": to_epoch_sec(surge_week.get("resets_at")) if surge_week else None,
        "monthly_remaining_pct": surge_month["remaining_pct"] if surge_month else None,
        "monthly_reset_at": to_epoch_sec(surge_month.get("resets_at")) if surge_month else None,
    }
    cycle = week or month or {}
    return {
        "remaining_pct": limiting["remaining_pct"],
        "reset_at": to_epoch_sec(limiting.get("resets_at")),
        "cycle_period": "weekly" if week else "monthly" if month else None,
        "cycle_remaining_pct": cycle.get("remaining_pct"),
        "cycle_reset_at": to_epoch_sec(cycle.get("resets_at")),
        "burst_remaining_pct": burst,
        "weekly_remaining_pct": week["remaining_pct"] if week else None,
        "weekly_reset_at": to_epoch_sec(week.get("resets_at")) if week else None,
        "monthly_remaining_pct": month["remaining_pct"] if month else None,
        "monthly_reset_at": to_epoch_sec(month.get("resets_at")) if month else None,
        "surge_windows": surge_windows,
        "fetched_at": updated,
        **_credits(row.get("credits")),
    }


def registry_members(channel):
    data = read_widget_snapshot(accounts.accounts_path())
    return {m["ao_account_key"]: m for m in accounts.directory(data) if m["channel"] == channel}


class BucketViews(dict):
    """Keep managed providers even when there is no corresponding execution account."""
    def __init__(self):
        super().__init__()
        self.managed = set()


def _quota_rows(root, now):
    rows = {}
    generated = to_epoch_sec(root.get("generated_at"))
    for channel in root.get("channels", []):
        if not isinstance(channel, dict) or not isinstance(channel.get("id"), str):
            continue
        provider = channel["id"]
        if provider not in routing.NATIVE or channel.get("accounts") is None:
            continue
        items = rows.setdefault(provider, {})
        if not isinstance(channel["accounts"], list):
            continue
        age = 900 if provider == "codex" else 1800
        for row in channel["accounts"]:
            if not isinstance(row, dict):
                continue
            try:
                key = routing.account_key(row.get("account_key"))
            except ValueError:
                continue
            if key == "default":
                continue
            updated = to_epoch_sec(row.get("updated_at"))
            error = routing.bucket_error(row)
            proof = accounts.quota_version(row, provider)
            if key in items or not generated or not updated or max(generated, updated) > now:
                proof = None
            elif now - min(generated, updated) > age:
                error, proof = "stale", None
            if channel.get("account_key") == key and (channel.get("identity_verified") is False
                    or any(k in channel and channel[k] != row.get(k) for k in ("org_id", "account_fp8"))):
                proof = None
            gauges = row.get("gauges")
            valid = [g for g in gauges if isinstance(g, dict) and _number(g.get("remaining_pct"))
                     and g["remaining_pct"] <= 100] if isinstance(gauges, list) else []
            if not valid and not error:
                error = "limits_missing"
            items[key] = (proof, error, _gauge_view(row, provider, valid, updated) if not error else {})
    return rows


def _anonymous_defaults(root, now):
    """A single-account channel lends its real reading to the unpaired default; a multi-account one never does."""
    result = {}
    generated = to_epoch_sec(root.get("generated_at"))
    for channel in root.get("channels", []):
        if not isinstance(channel, dict):
            continue
        provider = channel.get("id")
        if provider not in routing.NATIVE or channel.get("accounts") is not None:
            continue
        error, code = routing.bucket_error(channel), channel.get("error_code")
        updated = to_epoch_sec(channel.get("updated_at", root.get("generated_at")))
        seen = min(generated, updated) if generated and updated else None
        age = 900 if provider == "codex" else 1800
        if (channel.get("detected") is False or error == "auth_blocked"
                or channel.get("status") == "auth_required" or code == "auth_required"):
            result[provider] = "auth_blocked", {}
        elif error == "unsupported":
            result[provider] = "unsupported", {}
        # Gauges kept from an earlier refresh are never a fresh healthy reading.
        elif (channel.get("status") == "stale" or code in ("stale", "network", "timeout")
              or (seen is not None and now - seen > age)):
            result[provider] = "stale", {}
        else:
            gauges = channel.get("gauges")
            valid = [g for g in gauges if isinstance(g, dict) and _number(g.get("remaining_pct"))
                     and g["remaining_pct"] <= 100] if isinstance(gauges, list) else []
            if (channel.get("status") == "ok" and not code and seen is not None
                    and max(generated, updated) <= now and valid):
                result[provider] = None, _gauge_view(channel, provider, valid, updated)
    return result


def daemon_bucket_quotas(path, now, *, links, unlinked=None, command=None):
    """Called under the v2 cache lock. Never infer an execution account from a quota key."""
    root = read_widget_snapshot(path) or {}
    if root.get("schema_version") != 2 or not isinstance(root.get("channels"), list):
        root = {}
    rounded_now = round(now, 3)
    rows = _quota_rows(root, rounded_now)
    anonymous = _anonymous_defaults(root, rounded_now)
    result = BucketViews()
    if unlinked is None:
        unlinked = set()
    result.managed.update(rows)
    for channel in routing.REGISTRY:
        members = registry_members(channel)
        providers = [p for p, c in routing.NATIVE.items() if c == channel]
        saved = {x["ao_account_key"]: x["quota_account_key"] for x in links or () if x.get("channel") == channel}
        if members or saved:
            result.managed.update(providers)
        versions = {}
        for provider in providers:
            for key, (proof, _, _) in rows.get(provider, {}).items():
                if proof:
                    versions[key] = proof if versions.get(key, proof) == proof else None
        paired = {} if links is None else accounts.pair(channel, members, versions, links, unlinked, command)
        for provider in providers:
            for e, member in members.items():
                q = paired.get(e)
                proof, error, values = rows.get(provider, {}).get(q or saved.get(e), (None, None, {}))
                verified = bool(q and proof and proof == versions.get(q))
                state = member.get("state")
                # Only the active default borrows an anonymous reading, and only before any link exists.
                anonymous_default = (links is not None and not saved and not paired and state == "active"
                                     and member.get("is_default") is True and provider in anonymous)
                if state in ("account_missing", "auth_blocked"):
                    error = state
                elif anonymous_default:
                    error, values = anonymous[provider]
                elif not verified and error not in ("auth_blocked", "account_missing", "unsupported", "stale"):
                    error = "unknown"
                blocked = error in ("account_missing", "auth_blocked", "unsupported")
                legacy = [item.get("account_key") for item in member.get("legacy_key_bindings", [])
                          if isinstance(item, dict) and routing.current_member(member)
                          and item.get("ao_identity_version") == member["ao_identity_version"]]
                view = dict(account_key=e, alias=member.get("alias"), org_name=member.get("org_name"),
                            identity_version=identity_version(member) if verified else None,
                            legacy_keys=legacy, is_default=member.get("is_default") is True,
                            paired=verified, link_state="paired" if verified else "link_stale" if e in saved else "unpaired",
                            quota_account_key=routing._quota_account_key(q) if verified else None,
                            remaining_pct=None, status="unknown" if error else "ok", error_code=error,
                            routing_effect="blocked" if blocked else "unknown" if error else "normal",
                            quota_state="blocked" if blocked else "stale" if error == "stale" else "unknown" if error else "measured",
                            unpaired_default=anonymous_default and not error and values["remaining_pct"] > 0)
                if not error and (verified or anonymous_default):
                    view.update(values)
                view["recommendation_eligible"] = (view["remaining_pct"] or 0) > 0
                result[f"{provider}::{e}"] = view
    return result
