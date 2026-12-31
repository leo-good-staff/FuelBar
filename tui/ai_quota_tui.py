#!/usr/bin/env python3
"""AI Quota TUI — terminal dashboard for daemon snapshots and optional AO routing."""

from __future__ import annotations

import argparse
import base64
import contextlib
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
from itertools import groupby
import json
import math
import os
import plistlib
import stat
from pathlib import Path
import re
import select
import shutil
from copy import deepcopy
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from xml.parsers.expat import ExpatError
from typing import Any, Iterator

# Ensure `rich` is available even when invoked via system /usr/bin/python3.
try:
    import rich  # noqa: F401
except ImportError:
    if os.environ.get("AI_QUOTA_TUI_REEXEC") != "1":
        for candidate in (
            Path.home() / ".codex" / "runtimes" / "python-3.12.15" / "bin" / "python3",
            Path.home() / ".local" / "bin" / "python3",
        ):
            if candidate.exists() and os.access(candidate, os.X_OK):
                env = os.environ.copy()
                env["AI_QUOTA_TUI_REEXEC"] = "1"
                os.execve(str(candidate), [str(candidate), *sys.argv], env)
    raise

from rich import box
from rich.cells import cell_len
from rich.console import Console, Group
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

DEFAULT_SNAPSHOT_PATH = Path.home() / ".config/ai-quota-hud/quota-snapshot.json"
DEFAULT_MANUAL_SNAPSHOT_PATH = (
    Path.home() / ".ao" / "state" / "quota-bridge" / "manual-widget-snapshot.json"
)
DEFAULT_AO_URL = "http://127.0.0.1:17786"
GITHUB_URL = "https://github.com/leo-good-staff/FuelBar"
EPOCH_CUTOFF = 946_684_800  # 2000-01-01T00:00:00Z
STALE_AFTER_SECONDS = 15 * 60


# i18n — the HUD and TUI share language packs and ui-preferences.json.
_LOCALE_CODE = re.compile(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*")
_SLOT = re.compile(r"{{|}}|{(0|[1-9][0-9]*)}|[{}]")
_PREFS = "ui-preferences.json"
_PREF_LIMIT = 64 * 1024


def _valid_code(value):
    return isinstance(value, str) and _LOCALE_CODE.fullmatch(value) is not None


def _slots(text):
    slots = set()
    for match in _SLOT.finditer(text):
        if len(match[0]) == 1:
            return None
        if match[1] is not None:
            slots.add(match[1])
    return slots


@dataclass
class LocalePack:
    code: str
    display_name: str
    prefixes: list[str]
    fallback: str | None
    user: bool
    messages: dict[str, str] = field(default_factory=dict)
    periods_compact: dict[str, str] = field(default_factory=dict)
    periods_full: dict[str, str] = field(default_factory=dict)

    @classmethod
    def parse(cls, doc, user):
        code, name = doc["code"], doc.get("display_name")
        prefixes, fallback = doc.get("match_prefixes", [code]), doc.get("fallback", "en")
        if not isinstance(name, str) or not 1 <= len(name) <= 40:
            return None
        if not isinstance(prefixes, list) or not all(isinstance(p, str) for p in prefixes):
            return None
        if fallback is not None and (not _valid_code(fallback) or fallback.lower() == code.lower()):
            return None
        return cls(code, name, prefixes, fallback, user)

    def overlay(self, doc):
        for field_name in ("messages", "periods_compact", "periods_full"):
            entries = doc.get(field_name)
            if not isinstance(entries, dict):
                continue
            for key, value in entries.items():
                if isinstance(value, str) and value and (slots := _slots(key)) is not None and slots == _slots(value):
                    getattr(self, field_name)[key] = value


@contextlib.contextmanager
def _locale_dir(path, parent=None):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


def _locale_json(directory, name, limit):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError
        raw = bytearray()
        while len(raw) <= limit:
            chunk = os.read(fd, min(16384, limit + 1 - len(raw)))
            if not chunk:
                break
            raw.extend(chunk)
    finally:
        os.close(fd)
    if len(raw) > limit:
        raise ValueError
    doc = json.loads(raw)
    # Python also accepts non-finite numbers and unpaired UTF-16 escapes.
    json.dumps(doc, ensure_ascii=False, allow_nan=False).encode("utf-8")
    if not isinstance(doc, dict) or type(doc.get("version")) is not int or doc["version"] != 1:
        raise ValueError
    return doc


def _builtin_locales():
    root = Path(__file__).resolve().parent
    for path in (os.getenv("AI_QUOTA_BUILTIN_LOCALES"), root / "locales"):
        if path:
            with contextlib.suppress(OSError), _locale_dir(path):
                return Path(path)
    return root.parent / "locales"


def _system_languages():
    languages = []
    with contextlib.suppress(OSError, ValueError, ExpatError, plistlib.InvalidFileException, RecursionError):
        path = Path.home() / "Library/Preferences/.GlobalPreferences.plist"
        with path.open("rb") as handle:
            doc = plistlib.load(handle)
        if isinstance(doc, dict) and isinstance(doc.get("AppleLanguages"), list):
            languages.extend(tag for tag in doc["AppleLanguages"] if isinstance(tag, str))
    return languages + [os.getenv(key, "").split(".")[0] for key in ("LC_ALL", "LC_MESSAGES", "LANG")]


def _file_stamp(fd, name, path, signature):
    with contextlib.suppress(OSError):
        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
        signature[path] = (info.st_ino, info.st_size, info.st_mtime_ns)


def _scan_locales(root, user, signature, load):
    mains, shards = {}, {}
    with contextlib.suppress(OSError), _locale_dir(root.parent if user else root) as base:
        if user:
            signature[root.parent] = os.fstat(base).st_ino
            _file_stamp(base, _PREFS, root.parent / _PREFS, signature)
        with _locale_dir(root.name if user else ".", base) as fd:
            signature[root] = os.fstat(fd).st_ino
            paths = []
            for name in os.listdir(fd):
                if name.endswith(".json") and _valid_code(name[:-5]):
                    paths.append(name)
                elif name.endswith(".d") and _valid_code(name[:-2]):
                    with contextlib.suppress(OSError), _locale_dir(name, fd) as sub:
                        signature[root / name] = os.fstat(sub).st_ino
                        paths.extend(name + "/" + part for part in os.listdir(sub) if part.endswith(".json"))
            seen = set()
            for path in sorted(paths, key=lambda p: (p.lower(), p))[:64]:
                directory, _, name = path.rpartition("/")
                key = (directory[:-2] if directory else name[:-5]).lower()
                with contextlib.suppress(OSError, ValueError, RecursionError), _locale_dir(directory or ".", fd) as sub:
                    _file_stamp(sub, name, root / path, signature)
                    if not load or (not directory and key in seen):
                        continue
                    if not directory:
                        seen.add(key)
                    doc = _locale_json(sub, name, 512 * 1024)
                    if not _valid_code(doc.get("code")) or doc["code"].lower() != key:
                        continue
                    if directory:
                        shards.setdefault(key, []).append(doc)
                    elif pack := LocalePack.parse(doc, user):
                        mains[key] = (pack, doc)
    return mains, shards


class LocaleCatalog:
    def __init__(self, builtin_root=None, user_root=None):
        self.builtin = builtin_root or _builtin_locales()
        self.user = user_root or daemon_config_dir() / "locales"
        self.rescan()

    @property
    def available_languages(self):
        return [(p.code, p.display_name) for _, p in sorted(self.packs.items())]

    def rescan(self):
        signature = {}
        base, base_parts = _scan_locales(self.builtin, False, signature, True)
        custom, custom_parts = _scan_locales(self.user, True, signature, True)
        packs = {}
        for key, (pack, _) in (base | custom).items():
            if key in base:
                pack.overlay(base[key][1])
                for part in base_parts.get(key, []):
                    pack.overlay(part)
            for part in custom_parts.get(key, []):
                pack.overlay(part)
            if key in custom:
                pack.overlay(custom[key][1])
            packs[key] = pack
        self.packs = packs
        self.signature = signature
        try:
            self.selection = self.preferences().get("language", "system")
        except (ValueError, OSError, RecursionError):
            self.selection = "system"
        self.code = self.resolve(os.getenv("AI_QUOTA_LANG"), self.selection)

    def check_for_changes(self):
        signature = {}
        _scan_locales(self.builtin, False, signature, False)
        _scan_locales(self.user, True, signature, False)
        if self.signature != signature:
            self.rescan()

    def resolve(self, env, preference, preferred=None):
        if env != "system":
            for choice in (env, preference):
                if choice and (pack := self.packs.get(choice.lower())):
                    return pack.code
        tags = list(filter(None, _system_languages() if preferred is None else preferred))
        for tag in tags:
            tag = tag.lower().replace("_", "-")
            matches = []
            for key, pack in self.packs.items():
                for prefix in [pack.code, *pack.prefixes]:
                    p = prefix.lower().replace("_", "-")
                    if p and (tag == p or tag.startswith(p + "-")):
                        matches.append((-len(p), not pack.user, key))
            if matches:
                return self.packs[min(matches)[2]].code
        return self.packs["en"].code if tags and "en" in self.packs else None

    def lookup(self, table, key, default):
        pack = self.packs.get((self.code or "").lower())
        if pack:
            value = getattr(pack, table).get(key)
            fallback = self.packs.get((pack.fallback or "").lower())
            return value or (getattr(fallback, table).get(key, default) if fallback else default)
        return default

    def preferences(self):
        try:
            with _locale_dir(self.user.parent) as fd:
                doc = _locale_json(fd, _PREFS, _PREF_LIMIT)
            if doc.get("language") != "system" and not _valid_code(doc.get("language")):
                raise ValueError
            return doc
        except FileNotFoundError:
            return {}

    def select(self, language):
        if language != "system" and not _valid_code(language):
            raise ValueError(_t("无效的语言代码"))
        try:
            doc = self.preferences()
        except (ValueError, OSError, RecursionError) as exc:
            raise ValueError(_t("ui-preferences.json 无法解析，请修复或删除后重试")) from exc
        doc.update(version=1, language=language, updated_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
        _atomic_write_json(self.user.parent / _PREFS, doc, limit=_PREF_LIMIT)
        self.rescan()


def _tf(zh_tpl: str, *args) -> str:
    text = i18n.lookup("messages", zh_tpl, zh_tpl)
    if "{" not in text and "}" not in text:
        return text
    values = {str(i): str(arg) for i, arg in enumerate(args)}
    if _slots(text) is None:
        return zh_tpl
    return _SLOT.sub(lambda m: values.get(m[1], "") if m[1] else m[0][0], text)


def _t(zh: str) -> str:
    return _tf(zh)


def _period(label, period_id=None, compact=False):
    if period_id is None and label in ("余", "剩"):
        return i18n.lookup("periods_full", "left", label)
    key = period_id or {"月": "month", "周": "week", "日": "day"}.get(label, label)
    return i18n.lookup("periods_compact" if compact else "periods_full", key, label)


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class GaugeDatum:
    period: str
    remaining: float | None
    reset_text: str
    reset_style: str  # "normal" | "hourly" | "muted"
    period_id: str | None = None
    reset_at: datetime | None = None  # raw epoch behind reset_text
    # Reset-radar overlay; the baseline text stays authoritative once the sidecar is gone.
    radar_target_at: datetime | None = None
    radar_expires_at: datetime | None = None
    radar_generated_at: datetime | None = None
    idle_5h_ready: bool = False


@dataclass(frozen=True)
class AccountReading:
    key: str
    label: str
    gauges: list[GaugeDatum]
    credits: str | None
    badge: str | None
    stale: bool
    default: bool
    identity_verified: bool = False
    claim_digest: str | None = None
    error_code: str = ""

    def iso_blocked(self, channel_iso_unverified: bool) -> bool:
        return channel_iso_unverified or self.error_code == "isolation_unverified" or self.badge == "隔离未证"


@dataclass(frozen=True)
class ChannelQuota:
    id: str
    name: str
    gauges: list[GaugeDatum]
    credits_text: str | None = None
    is_stale: bool = False
    badge: str | None = None
    symbol: str = ""
    accounts: tuple[AccountReading, ...] = ()
    selected_key: str = ""
    account_label: str = ""
    account_mode: str = ""  # "anonymous_single" | "verified_multi" | "unverified_multi" | ""
    identity_verified: bool = False
    claim_digest: str | None = None
    quota_scope: str = "single_only"
    manage_mode: str = "local_registry"
    isolation_verified: bool = False
    supports_add_remove: bool = False
    channel_isolation_unverified: bool = False
    default_key: str = ""
    radar_event: "RadarEvent | None" = None
    just_reset_until: datetime | None = None
    radar_generated_at: datetime | None = None
    radar_expires_at: datetime | None = None


@dataclass(frozen=True)
class WidgetSnapshot:
    generated_at: datetime | None
    channels: list[ChannelQuota]
    auto_refresh_enabled: bool | None = None


@dataclass(frozen=True)
class PreviewEntry:
    step: int
    model: str
    provider: str
    score: float | None
    quota_pct: float | None
    quota_state: str
    candidate_key: str = ""
    account: str = ""
    channel: str | None = None
    binding_mode: str = ""
    quota_account_key: str = ""
    account_alias: str = ""
    org_name: str = ""
    raw_account: str = ""
    resolved_account: str = ""
    surge_24h: bool = False  # target of a 24h surge candidate (keep the full model name)
    masked: bool = False  # surge expired: show 刷新中… until the bridge re-pulls


@dataclass(frozen=True)
class LocalAccountHint:
    account_key: str
    alias: str = ""
    email_prefix: str = ""
    org_name: str = ""
    is_default: bool = False
    domain_tag: str = ""


@dataclass(frozen=True)
class PacingInfo:
    state: str
    surplus_pct: float | None = None
    days_left: float | None = None
    score_delta: float = 0.0
    boost_preview: str | None = None
    deficit_guard_disabled: bool = False
    rho: float | None = None
    mult: float | None = None
    burst_mult: float | None = None
    # 24h reset surge; only present while the bridge saw a valid radar sidecar.
    surge_24h: bool = False
    surge_eta_sec: int | None = None


@dataclass(frozen=True)
class CandidateEntry:
    model: str
    provider: str
    weight: float | None
    used: int
    active: int
    score: float | None
    quota_pct: float | None
    quota_state: str
    eligible: bool
    routing_effect: str
    skip_reason: str | None
    pacing: PacingInfo | None = None
    effort: str | None = None
    channel: str | None = None
    fast: bool = False
    candidate_key: str = ""
    account: str = ""
    binding_mode: str = ""
    quota_account_key: str = ""
    account_alias: str = ""
    org_name: str = ""
    raw_account: str = ""
    resolved_account: str = ""


@dataclass(frozen=True)
class RoleRotationPool:
    role: str
    state: str = "ok"
    preview: list[PreviewEntry] = field(default_factory=list)
    candidates: list[CandidateEntry] = field(default_factory=list)
    omitted_count: int = 0


@dataclass(frozen=True)
class BridgeChannel:
    identity_id: str
    kind: str
    fp8: str | None
    fp_status: str
    last_change_age_s: float | None
    last_action: str | None
    last_action_state: str | None
    needs_app_refresh: bool


@dataclass(frozen=True)
class HealthStatus:
    ok: bool
    online_units: int
    total_units: int
    snapshot_age_s: float | None
    pid: int | None


@dataclass(frozen=True)
class AOSnapshot:
    online: bool
    generated_at: datetime | None = None
    next_model: str | None = None
    next_model_remaining: float | None = None
    watchdog_state: str | None = None
    codex_alignment: str | None = None
    codex_active_fp8: str | None = None
    codex_device_fp8: str | None = None
    codex_plan: str | None = None
    codex_account_count: int | None = None
    alerts: list[str] = field(default_factory=list)
    auto_refresh_enabled: bool = True
    bailian_credits: str | None = None
    preview: list[PreviewEntry] = field(default_factory=list)
    candidates: list[CandidateEntry] = field(default_factory=list)
    rotation_roles: dict[str, RoleRotationPool] = field(default_factory=dict)
    channels: list[BridgeChannel] = field(default_factory=list)
    omitted_count: int = 0
    health: HealthStatus | None = None
    kimi_monthly_reset_at: datetime | None = None
    pools_path: str = ""
    pools_revision: str = ""
    pools_source_mismatch: bool = False
    rotation_error: str = ""
    snapshot_error: str = ""
    ao_fetched_at: datetime | None = None
    radar_next_boundary_ts: datetime | None = None


# ---------------------------------------------------------------------------
# Parsing helpers (aligned with AIQuotaHUD Plan C)
# ---------------------------------------------------------------------------


def as_float(val: Any) -> float | None:
    if isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        f = float(val)
        return f if f == f and abs(f) != float("inf") else None
    if isinstance(val, str):
        try:
            f = float(val.strip())
            return f if f == f and abs(f) != float("inf") else None
        except ValueError:
            return None
    return None


def parse_iso(val: Any) -> datetime | None:
    if not isinstance(val, str) or not val.strip():
        return None
    s = val.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def valid_reset_date(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.timestamp() < EPOCH_CUTOFF:
        return None
    return dt


def clamp_remaining(used_percent: float | None) -> float | None:
    if used_percent is None:
        return None
    return max(0.0, min(100.0, 100.0 - used_percent))


def local_dt(dt: datetime) -> datetime:
    return dt.astimezone()


def header_timestamp(dt: datetime | None) -> str:
    if dt is None:
        return "--"
    return local_dt(dt).strftime("%m-%d %H:%M:%S")


def format_age(seconds: float | None) -> str:
    if seconds is None:
        return "—"
    s = max(0, int(seconds))
    if s < 60:
        return _tf("{0}s前", s)
    if s < 3600:
        return _tf("{0}m前", s // 60)
    if s < 86400:
        return _tf("{0}h前", s // 3600)
    return _tf("{0}d前", s // 86400)


def reset_label(
    period: str,
    dt: datetime | None,
    remaining: float | None,
    now: datetime | None = None,
    period_id: str | None = None,
) -> tuple[str, str]:
    now_dt = now or datetime.now(timezone.utc)
    hourly = period_id == "5h" if period_id else period.endswith("h")
    valid = valid_reset_date(dt)
    if valid is None:
        if hourly and remaining is not None and remaining >= 99.95:
            return (_t("满额"), "muted")
        return ("—", "muted")
    if hourly and (valid - now_dt).total_seconds() < 24 * 3600:
        return (local_dt(valid).strftime("%H:%M"), "hourly")
    return (local_dt(valid).strftime("%m-%d"), "normal")


# ---------------------------------------------------------------------------
# Reset radar: sidecar reader, live countdown and surge masking
# ---------------------------------------------------------------------------

RADAR_BYTE_LIMIT = 256 * 1024
RADAR_MAX_LIFETIME = 7200
_TBD_NOTICE_TTL_SEC = 129600
_RADAR_MAX_ACCOUNTS = 64


def format_countdown(seconds: float) -> str | None:
    """Live reset countdown, at most six ASCII characters; mirrors ParserUtil.formatCountdown."""
    if seconds is None or not math.isfinite(seconds) or seconds <= 0:
        return None
    total = math.floor(seconds)
    if total < 60:
        return "<1m"
    if total < 3600:
        return f"{total // 60}m"
    if total < 86400:
        return f"{total // 3600}h{total % 3600 // 60:02d}m"
    days = total // 86400
    return None if days >= 100 else f"{days}d{total % 86400 // 3600:02d}h"


@dataclass(frozen=True)
class RadarEvent:
    event_id: str
    kind: str
    target_at: datetime | None
    occurred_at: datetime | None
    until_at: datetime | None = None

    @property
    def is_redeem_deadline(self) -> bool:
        return self.kind == "banked_deadline"


@dataclass(frozen=True)
class RadarAccount:
    gauges: dict[str, datetime]
    just_reset_until: datetime | None
    idle_5h_ready: bool


@dataclass(frozen=True)
class RadarChannel:
    official_event: RadarEvent | None
    accounts: dict[str, RadarAccount]


@dataclass(frozen=True)
class ResetRadar:
    generated_at: datetime
    expires_at: datetime
    channels: dict[str, RadarChannel]
    surge_targets: dict[str, list[datetime]]  # "provider::account" buckets and "provider::*" notices
    surge_untils: dict[str, datetime] = field(default_factory=dict)

    @classmethod
    def parse(cls, root: Any, now: datetime) -> "ResetRadar | None":
        if not isinstance(root, dict) or type(root.get("schema_version")) is not int:
            return None
        if root["schema_version"] != 1:
            return None
        generated_at = parse_iso(root.get("generated_at"))
        expires_at = parse_iso(root.get("expires_at"))
        if generated_at is None or expires_at is None:
            return None
        if not (generated_at <= now < expires_at):
            return None
        if (expires_at - generated_at).total_seconds() > RADAR_MAX_LIFETIME:
            return None
        channels: dict[str, RadarChannel] = {}
        raw_channels = root.get("channels")
        for cid, raw in list(raw_channels.items())[:_RADAR_MAX_ACCOUNTS] if isinstance(raw_channels, dict) else []:
            if not _VALID_PROVIDER_ID_RE.fullmatch(str(cid)) or not isinstance(raw, dict):
                continue
            event = None
            raw_event = raw.get("official_event")
            if isinstance(raw_event, dict) and isinstance(raw_event.get("kind"), str) and raw_event["kind"]:
                event = RadarEvent(_text(raw_event.get("event_id"), 128) or "", raw_event["kind"],
                                   valid_reset_date(parse_iso(raw_event.get("target_at"))),
                                   valid_reset_date(parse_iso(raw_event.get("occurred_at"))),
                                   valid_reset_date(parse_iso(raw_event.get("until_at"))))
            accounts: dict[str, RadarAccount] = {}
            raw_accounts = raw.get("accounts")
            for key, entry in list(raw_accounts.items())[:_RADAR_MAX_ACCOUNTS] if isinstance(raw_accounts, dict) else []:
                if not isinstance(key, str) or not isinstance(entry, dict):
                    continue
                if key != "default" and not _clean_quota_account_key(key):
                    continue
                gauges: dict[str, datetime] = {}
                raw_gauges = entry.get("gauges")
                for pid, value in list(raw_gauges.items())[:16] if isinstance(raw_gauges, dict) else []:
                    target = valid_reset_date(parse_iso(value))
                    if isinstance(pid, str) and target is not None:
                        gauges[pid] = target
                accounts[key] = RadarAccount(gauges, valid_reset_date(parse_iso(entry.get("just_reset_until"))),
                                             entry.get("idle_5h_ready") is True)
            channels[cid] = RadarChannel(event, accounts)
        surge_targets: dict[str, list[datetime]] = {}
        surge_untils: dict[str, datetime] = {}
        surge = root.get("ao_surge")
        if isinstance(surge, dict):
            providers = surge.get("providers")
            for provider, row in list(providers.items())[:_RADAR_MAX_ACCOUNTS] if isinstance(providers, dict) else []:
                if not isinstance(provider, str) or not isinstance(row, dict):
                    continue
                if row.get("kind") == "advance_notice_tbd":
                    if until := valid_reset_date(parse_iso(row.get("until_at"))):
                        surge_untils[provider] = until
                elif target := valid_reset_date(parse_iso(row.get("target_at"))):
                    surge_targets.setdefault(f"{provider}::*", []).append(target)
            buckets = surge.get("quota_buckets")
            for bucket, row in list(buckets.items())[:_RADAR_MAX_ACCOUNTS * 8] if isinstance(buckets, dict) else []:
                provider, _, account = str(bucket).partition("::")
                if not provider or not account or not isinstance(row, dict):
                    continue
                for period in ("weekly", "monthly"):
                    target = valid_reset_date(parse_iso(row.get(period)))
                    if target is not None:
                        surge_targets.setdefault(bucket, []).append(target)
        return cls(generated_at, expires_at, channels, surge_targets, surge_untils)

    def valid_at(self, now: datetime) -> bool:
        return self.generated_at <= now < self.expires_at

    def surge_targets_all(self) -> list[datetime]:
        return [t for targets in self.surge_targets.values() for t in targets]

    def next_boundary(self, mark: datetime) -> datetime | None:
        """Next instant that changes routing: sidecar expiry, a target passing, or a target
        entering its 24h window (target - 86400). Computed locally; bridge replies carry no such field."""
        candidates = [self.expires_at]
        candidates.extend(until for until in self.surge_untils.values() if until > mark)
        for target in self.surge_targets_all():
            if target > mark:
                candidates.append(target)
            if target > mark + timedelta(seconds=86400):
                candidates.append(target - timedelta(seconds=86400))
        return min(candidates)

    def account(self, key: str | None, channel: str) -> RadarAccount | None:
        return self.channels.get(channel).accounts.get(key or "default") if channel in self.channels else None

    def target(self, channel: str, period_id: str, account_key: str | None) -> datetime | None:
        entry = self.account(account_key, channel)
        return entry.gauges.get(period_id) if entry else None

    def targets(self, provider: str, account_key: str | None) -> list[datetime]:
        return sorted(self.surge_targets.get(f"{provider}::{account_key or 'default'}", [])
                      + self.surge_targets.get(f"{provider}::*", []))


def parse_reset_radar(root: Any, now: datetime | None = None) -> ResetRadar | None:
    return ResetRadar.parse(root, now or datetime.now(timezone.utc))


def reset_radar_path() -> Path:
    override = os.getenv("AI_QUOTA_RESET_RADAR_FILE")
    if override:
        return Path(override)
    home = os.getenv("AI_QUOTA_HOME")
    root = Path(home) if home else Path.home() / ".config/ai-quota-hud"
    return root / "reset-radar.json"


def _radar_read_limited(path: Path) -> bytes | None:
    """Single O_NOFOLLOW handle on a regular file, at most RADAR_BYTE_LIMIT bytes."""
    try:
        # O_NONBLOCK: a FIFO without a writer must be rejected by fstat, never block the UI thread.
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > RADAR_BYTE_LIMIT:
            return None
        chunks: list[bytes] = []
        size = 0
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            size += len(chunk)
            if size > RADAR_BYTE_LIMIT:
                return None
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


def read_reset_radar(path: Path | None = None, now: datetime | None = None) -> ResetRadar | None:
    path = path or reset_radar_path()
    now = now or datetime.now(timezone.utc)
    raw = _radar_read_limited(path)
    if raw is None:
        return None
    try:
        root = json.loads(raw)
    except (json.JSONDecodeError, ValueError, UnicodeDecodeError):
        return None
    return ResetRadar.parse(root, now)


def reset_radar_signature(path: Path | None = None) -> tuple | None:
    """Cheap change detector for the 1s loop (inode, size, mtime); never follows symlinks."""
    try:
        info = os.lstat(path or reset_radar_path())
    except OSError:
        return None
    return (info.st_ino, info.st_size, info.st_mtime_ns)


def effective_reset(gauge: GaugeDatum, now: datetime) -> tuple[str, str]:
    """Live reset line: radar countdown while the sidecar window covers `now`, else the baseline."""
    if gauge.radar_generated_at and gauge.radar_expires_at and gauge.radar_generated_at <= now < gauge.radar_expires_at:
        if gauge.idle_5h_ready and gauge.period_id == "5h":
            return (_t("待激活"), "muted")
        if gauge.radar_target_at and gauge.radar_target_at > now:
            seconds = (gauge.radar_target_at - now).total_seconds()
            text = format_countdown(seconds)
            if text:
                hourly = gauge.period_id == "5h" or (not gauge.period_id and gauge.period.endswith("h"))
                long_window = gauge.period_id in ("week", "month")
                return (text, "hourly" if hourly or (long_window and seconds <= 86400) else "normal")
    return (gauge.reset_text, gauge.reset_style)


def channel_radar_sign(channel: ChannelQuota, now: datetime, narrow: bool = False) -> tuple[str, str] | None:
    """Header hint: a recent silent refill, else the nearest official reset notice."""
    if not (channel.radar_generated_at and channel.radar_expires_at
            and channel.radar_generated_at <= now < channel.radar_expires_at):
        return None
    reset_label = _t("已重置")
    if channel.just_reset_until and channel.just_reset_until > now:
        return ("⚡" if narrow else reset_label, reset_label)
    event = channel.radar_event
    if not event:
        return None
    if event.kind == "recent_reset" and event.occurred_at is not None and 0 <= (now - event.occurred_at).total_seconds() <= 21600:
        return ("⚡" if narrow else reset_label, reset_label)
    if event.kind == "advance_notice_tbd":
        if event.until_at and 0 < (event.until_at - now).total_seconds() <= _TBD_NOTICE_TTL_SEC:
            return ("⚡" if narrow else _t("⚡ 即将重置"), _t("官方已预告重置（时间待定）"))
        return None
    if not event.target_at or event.target_at <= now:
        return None
    countdown = format_countdown((event.target_at - now).total_seconds())
    if not countdown:
        return None
    detail = _tf("重置卡截止：{0}" if event.is_redeem_deadline else "官方重置预告：{0}", countdown)
    return ("⚡" if narrow else f"⚡ {countdown}", detail)


def apply_reset_radar(widget: WidgetSnapshot, radar: ResetRadar | None, now: datetime) -> WidgetSnapshot:
    """Overlay (or clear) the reset radar on the projected widget; baseline text is never rewritten."""
    def overlay(channel: ChannelQuota, account_key: str | None = None) -> ChannelQuota:
        key = account_key or channel.selected_key or ("default" if not channel.accounts else None)
        valid = radar is not None and radar.valid_at(now)
        entry = radar.account(key, channel.id) if valid else None
        gauges = [
            replace(g, radar_target_at=entry.gauges.get(g.period_id) if entry and g.period_id else None,
                    radar_generated_at=radar.generated_at if valid else None,
                    radar_expires_at=radar.expires_at if valid else None,
                    idle_5h_ready=bool(entry and entry.idle_5h_ready and g.period_id == "5h"))
            for g in channel.gauges
        ]
        accounts = tuple(
            replace(a, gauges=[
                replace(g, radar_target_at=(radar.account(a.key, channel.id).gauges.get(g.period_id)
                                            if valid and radar.account(a.key, channel.id) and g.period_id else None),
                        radar_generated_at=radar.generated_at if valid else None,
                        radar_expires_at=radar.expires_at if valid else None,
                        idle_5h_ready=bool(valid and g.period_id == "5h" and radar.account(a.key, channel.id)
                                           and radar.account(a.key, channel.id).idle_5h_ready))
                for g in a.gauges])
            for a in channel.accounts
        )
        return replace(channel, gauges=gauges, accounts=accounts,
                       radar_event=radar.channels[channel.id].official_event
                       if valid and channel.id in radar.channels else None,
                       just_reset_until=entry.just_reset_until if entry else None,
                       radar_generated_at=radar.generated_at if valid else None,
                       radar_expires_at=radar.expires_at if valid else None)

    return replace(widget, channels=[overlay(c) for c in widget.channels])


def _preview_matches(candidate: CandidateEntry, entry: PreviewEntry) -> bool:
    """Shared preview -> candidate association (first card, role pools, full names and masking).
    Keyed: exact candidate_key. Keyless: only inside the preview's own provider, by the candidate's
    own model or by the surge upgrade target (boost_preview) named by the preview; never another provider."""
    if entry.candidate_key:
        return bool(candidate.candidate_key) and candidate.candidate_key == entry.candidate_key
    if candidate.candidate_key:
        return False
    if entry.provider and candidate.provider != entry.provider:
        return False
    if candidate.model == entry.model:
        return True
    pacing = candidate.pacing
    return bool(pacing and pacing.surge_24h and pacing.boost_preview and pacing.boost_preview == entry.model)


def _unique_preview_candidate(candidates: list[CandidateEntry], entry: PreviewEntry) -> CandidateEntry | None:
    """Keyless previews borrow a candidate only when exactly one matches; ambiguity never borrows."""
    matches = [c for c in candidates if _preview_matches(c, entry)]
    return matches[0] if len(matches) == 1 else None


def _preview_surge(candidates: list[CandidateEntry], entry: PreviewEntry) -> bool:
    matched = _unique_preview_candidate(candidates, entry)
    return bool(matched and matched.pacing and matched.pacing.surge_24h)


def mask_expired_ao_surge(ao: AOSnapshot, now: datetime, *, radar: ResetRadar | None = None) -> AOSnapshot:
    """Hide expired 24h surge state in memory: flag, countdown, upgrade preview and the affected
    顺序预览 slots (top-level and per role), so a stale bridge reply never repaints 🔥24h.

    Untimed notices depend only on the provider deadline. Timed replies also expire when
    a matching target passes after the fetch, even if another window remains open."""
    radar_valid = radar is not None and radar.valid_at(now)

    def surge_expired(candidate: CandidateEntry) -> bool:
        pacing = candidate.pacing
        if not radar_valid:
            return True
        if pacing.surge_eta_sec is None:
            until = radar.surge_untils.get(candidate.provider)
            return until is None or not 0 < (until - now).total_seconds() <= _TBD_NOTICE_TTL_SEC
        targets = radar.targets(candidate.provider, candidate.quota_account_key or None)
        if ao.ao_fetched_at:
            fetched = ao.ao_fetched_at
            if now >= fetched + timedelta(seconds=pacing.surge_eta_sec):
                return True
            if any(fetched < target <= now for target in targets):
                return True
        return not any(0 < (target - now).total_seconds() <= 86400 for target in targets)

    def mask_candidate(candidate: CandidateEntry) -> CandidateEntry:
        pacing = candidate.pacing
        if not pacing or not pacing.surge_24h or not surge_expired(candidate):
            return candidate
        return replace(candidate, pacing=replace(pacing, surge_24h=False, surge_eta_sec=None, boost_preview=None))

    def masked_ids(original: list[CandidateEntry], masked: list[CandidateEntry]) -> set[int]:
        return {id(before) for before, after in zip(original, masked) if after is not before}

    def mask_pool(pool: RoleRotationPool) -> RoleRotationPool:
        masked = [mask_candidate(c) for c in pool.candidates]
        ids = masked_ids(pool.candidates, masked)
        def entry_masked(entry: PreviewEntry, candidates: list[CandidateEntry], masked_ids: set[int]) -> bool:
            matched = _unique_preview_candidate(candidates, entry)
            return entry.masked or (matched is not None and id(matched) in masked_ids)

        preview = [replace(e, masked=entry_masked(e, pool.candidates, ids)) for e in pool.preview]
        return replace(pool, candidates=masked, preview=preview)

    top_masked = [mask_candidate(c) for c in ao.candidates]
    top_ids = masked_ids(ao.candidates, top_masked)
    preview = [replace(e, masked=e.masked or (
        (matched := _unique_preview_candidate(ao.candidates, e)) is not None and id(matched) in top_ids))
        for e in ao.preview]
    roles = {key: mask_pool(pool) for key, pool in ao.rotation_roles.items()}
    return replace(ao, candidates=top_masked, preview=preview, rotation_roles=roles,
                   next_model=_t("刷新中…") if preview[:1] and preview[0].masked else ao.next_model)


def period_label(window_minutes: float | None) -> str:
    if window_minutes is None:
        return "剩"
    if window_minutes <= 60:
        return "1h"
    if window_minutes <= 1440:
        return f"{int(window_minutes // 60)}h"
    if window_minutes <= 14400:
        return "周"
    return "月"


def format_full_credits(remaining: float, total: float) -> str:
    left_int = int(round(remaining))
    total_int = int(round(total))
    return f"余 {left_int:,} / {total_int:,} 积分"


def _credit_integer_str(raw: str) -> int | None:
    head = raw.split(".", 1)[0]
    digits = re.sub(r"\D", "", head)
    if not digits:
        return None
    return int(digits)


def parse_workbuddy_credits(desc: str | None) -> str | None:
    if not isinstance(desc, str) or "/" not in desc:
        return None
    parts = desc.split("/", 1)
    left = _credit_integer_str(parts[0])
    total = _credit_integer_str(parts[1])
    if left is None or total is None or total <= 0:
        return None
    return f"余 {left:,} / {total:,} 积分"


def _entry_dicts(root: dict[str, Any]) -> list[dict[str, Any]]:
    raw = root.get("entries")
    if isinstance(raw, list):
        return [e for e in raw if isinstance(e, dict)]
    if isinstance(raw, dict):
        out: list[dict[str, Any]] = []
        for key, val in raw.items():
            if isinstance(val, dict):
                item = dict(val)
                item.setdefault("provider", key)
                out.append(item)
        return out
    return []


def _text(raw: Any, limit: int = 48) -> str:
    return raw if (isinstance(raw, str) and len(raw) <= limit and raw.isprintable() and raw.strip() == raw) else ""


def _array(raw: Any) -> list:
    return raw if isinstance(raw, list) else []


def _gauges(raw: Any, spec: ChannelMeta | None, now: datetime) -> list[GaugeDatum]:
    # Labels on pre-declaration v2 snapshots were themselves the wire keys.
    periods = spec.periods if spec else {"月": "month", "周": "week", "日": "day", "5h": "5h"}
    gauges = {}
    for row in _array(raw):
        if not isinstance(row, dict):
            continue
        label = _text(row.get("period"), 6)
        key = periods.get(label)
        if not key or label in gauges or row.get("period_id", key) != key:
            continue
        pct, minutes = row.get("remaining_pct"), row.get("window_minutes")
        if type(pct) not in (int, float) or not 0 <= pct <= 100:
            continue
        if minutes is not None and (type(minutes) is not int or not 1 <= minutes <= 5256000):
            continue
        reset = parse_iso(_text(row.get("resets_at"), 64))
        text, style = reset_label(label, reset, pct, now, period_id=key)
        gauges[label] = GaugeDatum(label, pct, text, style, key, reset)
    return [gauges[k] for k in periods if k in gauges] if spec else list(gauges.values())


def account_key(raw: Any) -> str:
    key = _text(raw)
    return key if _VALID_PROVIDER_ID_RE.fullmatch(key) and not re.search("[0-9a-f]{16}", key) else ""


def public_text(raw: Any) -> str:
    text = _text(raw, 96)
    return "" if re.search(r"@|[0-9a-f]{16}|external_ref|sk-|bearer |(?:token|cookie|key)[=:]", text, re.I) else text


def account_text(raw: Any) -> str:
    text = public_text(raw)
    return text if re.fullmatch(r"[\w .()·-]+", text) else ""


_INTERNAL_KEY_RE = re.compile(r"^(?:acc|aoa)_[a-z0-9_-]+$", re.I)
_QUOTA_ACCOUNT_KEY_RE = re.compile(r"^acc_[0-9a-f]{12}$")
_POSITION_SUFFIX_RE = re.compile(r"\(\d+/\d+\)$")
_LOCAL_ACCOUNT_PROVIDERS = ("codex", "antigravity")
_ANTIGRAVITY_TOKEN_FILES = tuple(
    (folder, filename)
    for folder in ("antigravity-cli", "antigravity-acp", "antigravity")
    for filename in ("antigravity-oauth-token-unified", "antigravity-oauth-token")
)
_SENSITIVE_IDENTITY_RE = re.compile(
    r"(?:^|[^a-z0-9])(?:sk-[a-z0-9_-]{8,}|sess_[a-z0-9_-]{6,}|gh[pousr]_[a-z0-9]{12,}|bearer\b)",
    re.I,
)
_JWT_HEADER_RE = re.compile(r"(?:^|[^a-z0-9])eyj[a-z0-9_-]{8,}|eyj[a-z0-9_-]*\.", re.I)
_HEX_RUN_RE = re.compile(r"[a-f0-9]{16}", re.I)
_TOKEN_SEGMENT_RE = re.compile(r"[A-Za-z0-9_-]{8,}")
_EMAIL_LOCAL_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
    ".!#$%&'*+/=?^_`{|}~-"
)
_EMAIL_DOMAIN_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-"
)
_NON_ALERT_ACTION_STATES = frozenset({
    "done",
    "running",
    "queued",
    "ok",
    "idle",
    "superseded",
    "app_user_confirmed",
})
_CLAIM_DIGEST_RE = re.compile(r"^v1:[0-9a-f]{8}-[0-9a-f]{8}-[0-9a-f]{8}-[0-9a-f]{8}$")


def is_internal_key(text: Any) -> bool:
    if not isinstance(text, str):
        return False
    return _INTERNAL_KEY_RE.fullmatch(text.strip()) is not None


def _domain_tag(domain: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(domain.casefold().encode("utf-8")).digest()[:12]).decode("ascii").rstrip("=") if domain else ""


_DOMAIN_CAND_RE = re.compile(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", re.I)


def _matches_domain_tag(text: str, domain_tag: str) -> bool:
    if not domain_tag or not text:
        return False
    if _domain_tag(text) == domain_tag:
        return True
    for raw in re.split(r"[\s()·_:/]+", text):
        for match in _DOMAIN_CAND_RE.findall(raw.strip(".")):
            parts = match.split(".")
            hp, tp, mid = parts[0].split("-"), parts[-1].split("-"), ".".join(parts[1:-1])
            heads = ["-".join(hp[i:]) for i in range(len(hp))]
            tails = ["-".join(tp[:j]) for j in range(len(tp), 0, -1)]
            if any(_domain_tag(f"{h}.{mid}.{t}" if mid else f"{h}.{t}") == domain_tag for h in heads for t in tails):
                return True
    return False


def _clean_readable_label(raw: Any, *, max_len: int | None = None, domain_tag: str = "") -> str:
    text = account_text(raw)
    if not text or is_internal_key(text) or _looks_sensitive_identity(text) or _matches_domain_tag(text, domain_tag):
        return ""
    return text[:max_len] + "..." if (max_len is not None and len(text) > max_len) else text


def _clean_quota_account_key(raw: Any) -> str:
    return raw if isinstance(raw, str) and _QUOTA_ACCOUNT_KEY_RE.fullmatch(raw) else ""


def _non_default_account_key(raw: Any) -> str:
    key = account_key(raw)
    return "" if key == "default" else key


def _make_claim_digest(provider: str, canonical_account_id: str, canonical_org_id: str | None = None) -> str:
    d = hashlib.sha256("\0".join(("quota-claim:v1", provider, canonical_account_id, canonical_org_id or "")).encode("utf-8")).hexdigest()[:32]
    return f"v1:{d[0:8]}-{d[8:16]}-{d[16:24]}-{d[24:32]}"


def _decode_jwt_payload(token: Any) -> dict[str, Any] | None:
    if not isinstance(token, str):
        return None
    parts = token.split(".")
    if len(parts) != 3 or not parts[1]:
        return None
    try:
        payload = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
    except (ValueError, TypeError):
        return None
    return payload if isinstance(payload, dict) else None


def _looks_sensitive_identity(text: str) -> bool:
    return bool(text and (_SENSITIVE_IDENTITY_RE.search(text) or _HEX_RUN_RE.search(text) or _JWT_HEADER_RE.search(text)))


def _extract_email_prefix_and_domain(value: Any, *, max_prefix: int = 8) -> tuple[str, str]:
    if not isinstance(value, str):
        return "", ""
    text = value.strip()
    if not text or len(text) > 120 or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in text):
        return "", ""
    local, sep, domain = text.partition("@")
    if not sep or not local or not domain or "@" in domain:
        return "", ""
    if not 1 <= len(local) <= 64 or any(ch not in _EMAIL_LOCAL_CHARS for ch in local) or local[0] == "." or local[-1] == "." or ".." in local:
        return "", ""
    labels = domain.split(".")
    if (len(labels) < 2 or len(labels[-1]) < 2 or not labels[-1].isalpha()
            or any(not 1 <= len(lb) <= 63 or lb[0] == "-" or lb[-1] == "-" or any(c not in _EMAIL_DOMAIN_CHARS for c in lb) for lb in labels)):
        return "", ""
    domain_cf = domain.casefold()
    if _looks_sensitive_identity(text) or local[:3].casefold() == "eyj" or is_internal_key(local):
        return "", domain_cf
    segments = local.split(".")
    if len(segments) >= 3 and all(_TOKEN_SEGMENT_RE.fullmatch(seg) for seg in segments):
        return "", domain_cf
    local_part = local.strip()
    prefix = f"{local_part[:max_prefix]}..." if len(local_part) > max_prefix else local_part
    if not prefix or "@" in prefix or is_internal_key(prefix) or _looks_sensitive_identity(prefix):
        return "", domain_cf
    return prefix, domain_cf


def _email_to_local_prefix(value: Any, *, max_prefix: int = 8) -> str:
    return _extract_email_prefix_and_domain(value, max_prefix=max_prefix)[0]


def _non_empty_str(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _is_forbidden_ao_path(path: Path, home: Path) -> bool:
    try:
        raw, target = Path(path), Path(path).resolve(strict=False)
        ao_dir = (home.resolve(strict=False) / ".ao").resolve(strict=False)
        if any(part.casefold() == ".ao" for p in (raw, target) for part in p.parts):
            return True
        if target == ao_dir or ao_dir in target.parents:
            return True
        if ao_dir.exists() and any(c.exists() and os.path.samefile(c, ao_dir) for c in (target, *target.parents)):
            return True
        return False
    except (OSError, RuntimeError, ValueError):
        return True


def _same_dir_node(a: Path, b: Path) -> bool:
    try:
        return a.exists() and os.path.samefile(a, b)
    except OSError:
        return False


def _has_symlink_in_scope(path: Path, roots: tuple[Path, ...]) -> bool:
    try:
        if path.is_symlink():
            return True
        res_roots = tuple(r.resolve(strict=False) for r in roots)
        ex_roots = tuple(r for r in (*roots, *res_roots) if r.exists())
        in_scope = False
        for node in (*reversed(path.parents), path):
            if not in_scope and (node in roots or node in res_roots or any(_same_dir_node(node, r) for r in ex_roots)):
                in_scope = True
            elif node.is_symlink() and (in_scope or any((p := node.parent.resolve(strict=False)) == r or r in p.parents for r in res_roots)):
                return True
        return False
    except (OSError, RuntimeError, ValueError):
        return True


def _safe_locator_dir(locator: Any, home: Path, accounts_root: Path | None = None) -> Path | None:
    if not isinstance(locator, dict):
        return None
    kind = locator.get("kind")
    try:
        if kind == "codex_default":
            raw = home / ".codex"
        elif kind == "gemini_default":
            raw = home / ".gemini"
        elif kind in ("codex_home", "gemini_dir"):
            raw_str = locator.get("path")
            if not isinstance(raw_str, str) or not raw_str or raw_str.strip() != raw_str or "\0" in raw_str or not raw_str.startswith("/"):
                return None
            raw = Path(raw_str)
            if not raw.is_absolute():
                return None
        else:
            return None
        roots = (home, accounts_root) if accounts_root is not None else (home,)
        if _is_forbidden_ao_path(raw, home) or _has_symlink_in_scope(raw, roots):
            return None
        resolved = raw.resolve(strict=False)
        return resolved if (not _is_forbidden_ao_path(resolved, home) and resolved.is_dir()) else None
    except (OSError, RuntimeError, ValueError):
        return None


def _read_safe_file_text(path: Path, base_dir: Path, home: Path) -> str | None:
    try:
        if _is_forbidden_ao_path(path, home) or _has_symlink_in_scope(path, (base_dir,)):
            return None
        resolved, base_resolved = path.resolve(strict=False), base_dir.resolve(strict=False)
        if not resolved.is_relative_to(base_resolved) or _is_forbidden_ao_path(resolved, home):
            return None
        if not resolved.is_file() or resolved.stat().st_size <= 0:
            return None
        return resolved.read_text(encoding="utf-8")
    except (OSError, UnicodeError, RuntimeError, ValueError):
        return None


def _read_safe_json_dict(path: Path, base_dir: Path, home: Path) -> dict[str, Any] | None:
    raw = _read_safe_file_text(path, base_dir, home)
    if raw is None:
        return None
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def _read_codex_email_info(directory: Path, home: Path, member_claim: str, extra_org_id: str | None) -> tuple[str, str]:
    data = _read_safe_json_dict(directory / "auth.json", directory, home)
    if data is None:
        return "", ""
    tokens = data.get("tokens") if isinstance(data.get("tokens"), dict) else data
    declared_ids: set[str] = set()
    user_ids: set[str] = set()
    subjects: set[str] = set()
    emails: set[str] = set()
    org_ids: set[str | None] = {extra_org_id} if extra_org_id else {None}
    org_ids.add(None)
    payloads: list[dict[str, Any]] = []
    for field_name in ("id_token", "access_token"):
        payload = _decode_jwt_payload(tokens.get(field_name))
        if payload is None:
            continue
        payloads.append(payload)
        auth, profile = payload.get("https://api.openai.com/auth"), payload.get("https://api.openai.com/profile")
        if isinstance(auth, dict):
            for cn, bucket in (("chatgpt_account_id", declared_ids), ("chatgpt_user_id", user_ids)):
                if val := _non_empty_str(auth.get(cn)):
                    bucket.add(val)
            for org in (auth.get("organizations") if isinstance(auth.get("organizations"), list) else ()):
                if isinstance(org, dict) and (oid := _non_empty_str(org.get("id"))):
                    org_ids.add(oid)
        if subj := _non_empty_str(payload.get("sub")):
            subjects.add(subj)
        for cand in (payload.get("email"), profile.get("email") if isinstance(profile, dict) else None):
            if val := _non_empty_str(cand):
                emails.add(val.casefold())
    declared, owner = _non_empty_str(tokens.get("account_id")), _non_empty_str(tokens.get("login_owner_id"))
    if declared:
        declared_ids.add(declared)
    candidate_ids = declared_ids | user_ids | subjects | ({owner} if owner else set())
    if not candidate_ids or member_claim not in {_make_claim_digest("codex", aid, oid) for aid in candidate_ids for oid in org_ids}:
        return "", ""
    if any(len(s) > 1 for s in (declared_ids, user_ids, subjects, emails)):
        return "", ""
    domain = ""
    for payload in payloads:
        profile = payload.get("https://api.openai.com/profile")
        for cand in (payload.get("email"), profile.get("email") if isinstance(profile, dict) else None):
            prefix, dom = _extract_email_prefix_and_domain(cand)
            domain = domain or dom
            if prefix:
                return prefix, domain
    return "", domain


def _read_antigravity_email_info(directory: Path, home: Path, member_claim: str) -> tuple[str, str]:
    declarations: list[tuple[str | None, str | None]] = []
    for folder, filename in _ANTIGRAVITY_TOKEN_FILES:
        raw_text = _read_safe_file_text(directory / folder / filename, directory, home)
        stripped = raw_text.strip() if raw_text else ""
        if not stripped:
            continue
        parsed: dict[str, Any] | None = None
        try:
            obj = json.loads(stripped)
            parsed = obj if isinstance(obj, dict) else None
        except (ValueError, TypeError):
            pass
        if parsed is not None:
            payload = _decode_jwt_payload(parsed.get("id_token"))
            direct = _non_empty_str(parsed.get("id_token_email"))
            jwt_email = _non_empty_str(payload.get("email")) if isinstance(payload, dict) else None
            if direct and jwt_email and direct.casefold() != jwt_email.casefold():
                return "", ""
            subj = _non_empty_str(payload.get("sub")) if isinstance(payload, dict) else None
            declarations.append((subj, direct or jwt_email or _non_empty_str(parsed.get("email"))))
        elif (payload := _decode_jwt_payload(stripped)) is not None:
            declarations.append((_non_empty_str(payload.get("sub")), _non_empty_str(payload.get("email"))))
    if not declarations or len({s for s, _ in declarations if s}) > 1 or len({e.casefold() for _, e in declarations if e}) > 1:
        return "", ""
    selected_subject, email = declarations[0]
    if email is None and selected_subject:
        email = next((oe for osj, oe in declarations if osj == selected_subject and oe), None)
    candidates: set[str] = set()
    if selected_subject:
        candidates.update((_make_claim_digest("antigravity", selected_subject, email.casefold() if email else None), _make_claim_digest("antigravity", selected_subject, None)))
    if email:
        candidates.add(_make_claim_digest("antigravity", email.casefold(), None))
    return _extract_email_prefix_and_domain(email) if member_claim in candidates else ("", "")


def _accounts_root_for(snapshot_path: Path | None, home: Path) -> Path | None:
    cands = [snapshot_path.parent / "accounts"] if snapshot_path is not None else []
    cands.append(daemon_config_dir() / "accounts")
    for cand in cands:
        try:
            if not _is_forbidden_ao_path(cand, home) and not _has_symlink_in_scope(cand, (home,)) and cand.is_dir():
                return cand
        except (OSError, RuntimeError, ValueError):
            continue
    return None


def _scrub_hint_label(raw: Any, email_domain: str) -> str:
    if isinstance(raw, str) and email_domain and email_domain in raw.casefold():
        return ""
    return _clean_readable_label(raw, max_len=12)


def load_local_account_hints(snapshot_path: Path | None = None) -> dict[str, dict[str, LocalAccountHint]]:
    """Read-only, zero-subprocess local member hints storing only compact email prefixes."""
    home = Path.home()
    accounts_root = _accounts_root_for(snapshot_path, home)
    if accounts_root is None:
        return {}
    hints: dict[str, dict[str, LocalAccountHint]] = {}
    for provider in _LOCAL_ACCOUNT_PROVIDERS:
        provider_dir = accounts_root / provider
        try:
            if _is_forbidden_ao_path(provider_dir, home) or _has_symlink_in_scope(provider_dir, (accounts_root, home)) or not provider_dir.is_dir():
                continue
        except (OSError, RuntimeError, ValueError):
            continue
        doc = _read_safe_json_dict(provider_dir / "local-registry.json", provider_dir, home)
        if not isinstance(doc, dict) or doc.get("version") != 1 or not isinstance(doc.get("members"), list):
            continue
        bucket: dict[str, LocalAccountHint] = {}
        seen_keys: set[str] = set()
        valid = True
        for member in doc["members"]:
            if not isinstance(member, dict):
                valid = False
                break
            key = _clean_quota_account_key(member.get("account_key"))
            if not key or key in seen_keys:
                valid = False
                break
            seen_keys.add(key)
            if member.get("state") == "account_missing":
                continue
            email_prefix, email_domain = "", ""
            raw_claim = member.get("claim_digest")
            if isinstance(raw_claim, str) and _CLAIM_DIGEST_RE.fullmatch(raw_claim):
                locator_dir = _safe_locator_dir(member.get("locator"), home, accounts_root)
                if locator_dir is not None:
                    if provider == "codex":
                        email_prefix, email_domain = _read_codex_email_info(locator_dir, home, raw_claim, _non_empty_str(member.get("org_id")))
                    else:
                        email_prefix, email_domain = _read_antigravity_email_info(locator_dir, home, raw_claim)
            bucket[key] = LocalAccountHint(
                account_key=key,
                alias=_scrub_hint_label(member.get("alias"), email_domain),
                email_prefix=email_prefix,
                org_name=_scrub_hint_label(member.get("org_name"), email_domain),
                is_default=member.get("is_default") is True,
                domain_tag=_domain_tag(email_domain),
            )
        if valid and bucket:
            hints[provider] = bucket
    return hints


def channel_to_directory_provider(channel: str | None, provider: str | None = None) -> str:
    for raw in (channel, provider):
        key = raw.strip().casefold() if isinstance(raw, str) else ""
        if key in ("ao-codex", "codex"):
            return "codex"
        if key in ("ao-agy", "agy-gemini", "agy-claude", "antigravity"):
            return "antigravity"
    return ""


def _match_local_hint(
    hints: dict[str, dict[str, LocalAccountHint]] | None, *, channel: str | None = None,
    provider: str | None = None, quota_account_key: str = "",
) -> LocalAccountHint | None:
    qkey, pid = _clean_quota_account_key(quota_account_key), channel_to_directory_provider(channel, provider)
    return hints.get(pid, {}).get(qkey) if (hints and qkey and pid) else None


class _NumberedAccount(str):
    """Only generated labels localize. An identical user alias must stay literal."""


def _positioned_label(base, slot, total):
    label = f"{base} ({slot}/{total})"
    return _NumberedAccount(label) if isinstance(base, _NumberedAccount) else label


def _resolve_account_display_meta(entries: list[dict[str, Any]]) -> dict[str, tuple[str, int, int]]:
    """Return {key: (readable_label, slot_1_based, total)} without ever emitting acc_/aoa_."""
    seen: set[str] = set()
    ordered = [e for flag in (True, False) for e in entries
               if (k := str(e.get("key") or "")) and k not in seen and ((e.get("is_default") is True) == flag) and not seen.add(k)]
    total = len(ordered)
    if total == 0:
        return {}
    prepared: list[dict[str, Any]] = []
    keys_by_base: dict[str, set[str]] = {}
    emails_by_base: dict[str, dict[str, str]] = {}
    orgs_by_base: dict[str, dict[str, str]] = {}
    for slot, entry in enumerate(ordered, start=1):
        key, dtag = str(entry["key"]), str(entry.get("domain_tag") or "")
        alias = _clean_readable_label(entry.get("alias"), max_len=12, domain_tag=dtag)
        ep = str(entry.get("email_prefix") or "").strip()
        if "@" in ep or is_internal_key(ep) or _looks_sensitive_identity(ep):
            ep = ""
        org_name = _clean_readable_label(entry.get("org_name"), max_len=12, domain_tag=dtag)
        base = alias or ep or org_name or _NumberedAccount(f"账号{slot}")
        if is_internal_key(base):
            base = _NumberedAccount(f"账号{slot}")
        prepared.append({"key": key, "base": base, "email_prefix": ep, "org_name": org_name, "slot": slot})
        keys_by_base.setdefault(base, set()).add(key)
        if ep and ep != base:
            emails_by_base.setdefault(base, {})[key] = ep
        if org_name and org_name != base:
            orgs_by_base.setdefault(base, {})[key] = org_name

    def _unique(val: str, mapping: dict[str, str] | None) -> str:
        return val if (val and mapping and sum(1 for v in mapping.values() if v == val) == 1) else ""

    resolved: dict[str, tuple[str, int, int]] = {}
    for item in prepared:
        key, base, slot = item["key"], item["base"], item["slot"]
        if len(keys_by_base.get(base, ())) <= 1:
            label = base
        else:
            ue, uo = _unique(item["email_prefix"], emails_by_base.get(base)), _unique(item["org_name"], orgs_by_base.get(base))
            label = f"{base} · {ue}" if ue else (f"{base} · {uo}" if uo else _positioned_label(base, slot, total))
        resolved[key] = (_NumberedAccount(f"账号{slot}") if is_internal_key(label) else label, slot, total)
    return resolved


def _resolve_account_display_labels(entries: list[dict[str, Any]]) -> dict[str, str]:
    return {key: meta[0] for key, meta in _resolve_account_display_meta(entries).items()}


def account_label(row: dict, key: str) -> str:
    alias = _clean_readable_label(row.get("alias") or row.get("account_alias"), max_len=12)
    org = _clean_readable_label(row.get("org_name"), max_len=12)
    if alias:
        return alias
    if org:
        return org
    return "" if (not key or is_internal_key(key)) else key


def claim_digest(raw: Any, *, identity_verified: bool) -> str | None:
    if not identity_verified or not isinstance(raw, str):
        return None
    return raw if _CLAIM_DIGEST_RE.fullmatch(raw) else None


def view_selection_path(cid: str) -> Path:
    return daemon_config_dir() / "view-selection" / "local" / f"{cid}.json"


def _ensure_local_view_dir(path: Path) -> None:
    legacy_dir = path.parent.parent
    created_legacy = not legacy_dir.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    if created_legacy:
        try:
            os.chmod(legacy_dir, 0o700)
        except OSError:
            pass
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass


def _display_account(label: str) -> str:
    if not isinstance(label, _NumberedAccount):
        return label
    number, sep, suffix = label.removeprefix("账号").partition(" ")
    return _tf("账号{0}", number) + sep + suffix


def _display_credits(value: str) -> str:
    match = re.fullmatch(r"余 ([0-9,]+) / ([0-9,]+) 积分", value)
    return _tf("余 {0} / {1} 积分", match[1], match[2]) if match else value


def _account_mode_label(channel: ChannelQuota) -> str:
    return _t("账号待校验") if channel.account_mode == "unverified_multi" else ""


def read_view(cid: str) -> str | None:
    path = view_selection_path(cid)
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError):
        return ""
    if (isinstance(doc, dict) and type(doc.get("version")) is int and doc["version"] == 1
            and parse_iso(doc.get("updated_at"))):
        return account_key(doc.get("account_key"))
    return ""


def _reading(row: dict, spec: ChannelMeta | None, now: datetime, key: str = "") -> AccountReading:
    badges = {"timeout": "刷新超时", "auth_required": "需重登", "error": "同步异常",
              "network": "同步异常", "parse": "同步异常", "limits_missing": "余量未知",
              "auth_blocked": "认证异常", "signed_out": "需重登", "unauthorized": "认证异常",
              "broken": "认证异常", "account_missing": "账号缺失", "unsupported": "不支持",
              "unknown": "余量未知", "isolation_unverified": "隔离未证"}
    gauges = _gauges(row.get("gauges"), spec, now)
    credits = row.get("credits")
    text = None
    if isinstance(credits, dict):
        left, total = credits.get("remaining"), credits.get("total")
        if (type(left) in (int, float) and type(total) in (int, float)
                and 0 <= left < 2**63 and 0 < total < 2**63):
            text = format_full_credits(left, total)
    error_code = _text(row.get("error_code"))
    status = _text(row.get("status"))
    iso_unverified = "isolation_unverified" in (error_code, status) or row.get("badge") == "隔离未证"
    verified = (row.get("identity_verified") is True) and not iso_unverified
    if iso_unverified or (key and not verified):
        gauges = []
        text = None
    badge = badges.get(error_code) or badges.get(status) or ("隔离未证" if iso_unverified else None)
    if key and not verified and not badge:
        badge = "未证"
    elif key and not gauges and not text and not badge:
        badge = "余量未知"
    digest = claim_digest(row.get("claim_digest"), identity_verified=verified)
    return AccountReading(key, account_label(row, key) if key else "", gauges, text, badge,
                          status == "stale", row.get("is_default") is True,
                          identity_verified=verified, claim_digest=digest, error_code=error_code)


def _channel_reading(
    ch: dict,
    cid: str,
    spec: ChannelMeta | None,
    now: datetime,
    owner: DaemonProviderMeta | None = None,
    account_hints: dict[str, dict[str, LocalAccountHint]] | None = None,
) -> ChannelQuota:
    name = spec.name if spec else _text(ch.get("name")) or cid
    symbol = spec.symbol if spec else ""
    cap_kwargs = (
        dict(
            quota_scope=owner.quota_scope,
            manage_mode=owner.manage_mode,
            isolation_verified=owner.isolation_verified,
            supports_add_remove=owner.supports_add_remove,
        )
        if owner is not None
        else {}
    )
    members = {}
    raw_rows: dict[str, dict] = {}
    accounts_error = _text(ch.get("accounts_error"))
    duplicate_invalid = False
    invalid = bool(ch.get("accounts_error"))
    seen = set()
    for row in _array(ch.get("accounts")):
        key = account_key(row.get("account_key")) if isinstance(row, dict) else ""
        if not key or key in seen:
            invalid = True
            duplicate_invalid = True
            members.pop(key, None)
            raw_rows.pop(key, None)
            continue
        seen.add(key)
        if row.get("error_code") == "account_missing" or row.get("status") == "account_missing":
            continue
        members[key] = _reading(row, spec, now, key)
        raw_rows[key] = row

    provider_id = channel_to_directory_provider(cid, ch.get("provider") or (owner.id if owner else ""))
    provider_hints = account_hints.get(provider_id, {}) if (account_hints and provider_id) else {}
    display_entries = []
    for key, item in members.items():
        row, hint = raw_rows[key], provider_hints.get(key)
        dtag = hint.domain_tag if hint else ""
        is_def = (row.get("is_default") is True) if "is_default" in row else bool(hint and hint.is_default)
        display_entries.append({
            "key": key, "domain_tag": dtag, "is_default": is_def,
            "alias": _clean_readable_label(row.get("alias") or row.get("account_alias"), domain_tag=dtag) or (hint.alias if hint else ""),
            "email_prefix": hint.email_prefix if hint else "",
            "org_name": _clean_readable_label(row.get("org_name"), domain_tag=dtag) or (hint.org_name if hint else ""),
        })
    display_meta = _resolve_account_display_meta(display_entries)
    members = {
        key: replace(item, label=display_meta.get(key, (_NumberedAccount(f"账号{idx}"), idx, len(members)))[0])
        for idx, (key, item) in enumerate(members.items(), start=1)
    }

    provider_iso_unverified = bool(
        owner and owner.capabilities_declared
        and owner.quota_scope == "multi_isolated" and not owner.isolation_verified
    )
    channel_iso_unverified = (accounts_error == "isolation_unverified") or provider_iso_unverified
    saved = read_view(cid)
    if invalid or saved == "":
        if accounts_error == "isolation_unverified":
            return ChannelQuota(
                cid, name, [], badge="隔离未证", symbol=symbol, accounts=tuple(members.values()),
                account_label="账号列表异常" if duplicate_invalid else "隔离未证",
                account_mode="unverified_multi",
                channel_isolation_unverified=True, **cap_kwargs,
            )
        return ChannelQuota(
            cid, name, [], badge="隔离未证" if channel_iso_unverified else None,
            symbol=symbol, accounts=tuple(members.values()),
            account_label="账号列表异常" if invalid else "选择文件损坏",
            account_mode="unverified_multi" if invalid or "accounts" in ch else "",
            channel_isolation_unverified=channel_iso_unverified, **cap_kwargs,
        )
    # An unregistered single account has neither a directory nor a top-level identity.
    identity_fields = ("account_key", "account_fp8", "org_id", "identity_verified")
    if ("accounts" not in ch and not any(k in ch for k in identity_fields)
            and "account_missing" not in (ch.get("status"), ch.get("error_code"))):
        current = _reading(ch, spec, now)
        return ChannelQuota(
            cid, name, current.gauges, current.credits, current.stale, current.badge,
            symbol, (), "", "", account_mode="anonymous_single",
            identity_verified=False, claim_digest=None,
            channel_isolation_unverified=False, **cap_kwargs,
        )
    default_key = ""
    if len(members) == 1:
        current = next(iter(members.values()))
        default_key = current.key
    else:
        default_key = account_key(ch.get("account_key"))
        if default_key not in members:
            default_key = next((k for k, item in members.items() if item.default), "")
        current = members.get(default_key if saved is None else saved)
        if current is None:
            return ChannelQuota(
                cid, name, [], badge="隔离未证" if channel_iso_unverified else None,
                symbol=symbol, accounts=tuple(members.values()),
                account_label="所选账号已移除", account_mode="unverified_multi",
                channel_isolation_unverified=channel_iso_unverified, default_key=default_key, **cap_kwargs,
            )
    if len(members) > 1:
        base_lbl, slot, total = display_meta.get(current.key, (current.label, 1, len(members)))
        label = base_lbl if _POSITION_SUFFIX_RE.search(base_lbl) else _positioned_label(base_lbl, slot, total)
    else:
        label = ""
    badge = current.badge or ("隔离未证" if channel_iso_unverified else None)
    iso_blocked = current.iso_blocked(channel_iso_unverified)
    verified = current.identity_verified and not iso_blocked
    gauges = [] if (channel_iso_unverified or not verified) else current.gauges
    credits = None if (channel_iso_unverified or not verified) else current.credits
    mode = "verified_multi" if verified else "unverified_multi"
    digest = current.claim_digest if verified else None
    return ChannelQuota(
        cid, name, gauges, credits, current.stale, badge,
        symbol, tuple(members.values()), current.key, label,
        account_mode=mode, identity_verified=verified, claim_digest=digest,
        channel_isolation_unverified=channel_iso_unverified, default_key=default_key, **cap_kwargs,
    )


def parse_v2(
    root: dict[str, Any],
    now: datetime,
    *,
    account_hints: dict[str, dict[str, LocalAccountHint]] | None = None,
) -> WidgetSnapshot:
    cards = []
    registry = parse_provider_registry(root)
    owners = {cid: p for p in (*DEFAULT_DAEMON_REGISTRY, *registry) for cid in p.channel_ids or (p.id,)}
    declared = {p.id for p in registry if p.channels}
    seen = set()
    for ch in root["channels"]:
        if not isinstance(ch, dict) or ch.get("detected") is not True:
            continue
        cid = _text(ch.get("id"))
        if not _VALID_PROVIDER_ID_RE.fullmatch(cid) or cid in seen:
            continue
        owner = owners.get(cid)
        pid = ch.get("provider", owner.id if owner else cid)
        if not isinstance(pid, str) or not _VALID_PROVIDER_ID_RE.fullmatch(pid):
            continue
        if (owner and pid not in (owner.id, *owner.aliases)) or (not owner and pid in declared):
            continue
        seen.add(cid)
        spec = owner.channels.get(cid) if owner and owner.id in declared else None
        cards.append(_channel_reading(ch, cid, spec, now, owner=owner, account_hints=account_hints))
    auto = root.get("auto_refresh")
    return WidgetSnapshot(parse_iso(root.get("generated_at")), cards,
                          not isinstance(auto, dict) or auto.get("enabled") is not False)


def parse_widget_snapshot(
    root: dict[str, Any],
    now: datetime | None = None,
    *,
    account_hints: dict[str, dict[str, LocalAccountHint]] | None = None,
) -> WidgetSnapshot:
    now_dt = now or datetime.now(timezone.utc)
    if root.get("schema_version") == 2 and isinstance(root.get("channels"), list):
        return parse_v2(root, now_dt, account_hints=account_hints)
    generated_at = parse_iso(root.get("generatedAt"))
    by_provider: dict[str, dict[str, Any]] = {}
    for entry in _entry_dicts(root):
        prov = entry.get("provider")
        if isinstance(prov, str):
            by_provider[prov] = entry

    def is_stale(entry: dict[str, Any] | None) -> bool:
        if not entry:
            return True
        updated_at = parse_iso(entry.get("updatedAt"))
        if updated_at is None:
            return True
        return (now_dt - updated_at).total_seconds() > STALE_AFTER_SECONDS

    def find_row(entry: dict[str, Any] | None, row_id: str) -> dict[str, Any] | None:
        if not entry:
            return None
        rows = entry.get("usageRows")
        if not isinstance(rows, list):
            return None
        for r in rows:
            if isinstance(r, dict) and r.get("id") == row_id:
                return r
        return None

    def get_win(entry: dict[str, Any] | None, key: str) -> dict[str, Any] | None:
        if not entry:
            return None
        w = entry.get(key)
        return w if isinstance(w, dict) else None

    def make_gauge(
        period: str,
        row: dict[str, Any] | None,
        fallback_win: dict[str, Any] | None,
    ) -> GaugeDatum:
        row_win = row.get("window") if isinstance(row, dict) else None
        row_reset = (
            valid_reset_date(parse_iso(row_win.get("resetsAt")))
            if isinstance(row_win, dict)
            else None
        )
        fb_reset = (
            valid_reset_date(parse_iso(fallback_win.get("resetsAt")))
            if isinstance(fallback_win, dict)
            else None
        )
        reset_dt = row_reset or fb_reset

        pct_left = as_float(row.get("percentLeft")) if isinstance(row, dict) else None
        if pct_left is not None:
            rem: float | None = max(0.0, min(100.0, pct_left))
            resolved_period = period
        else:
            rem = (
                clamp_remaining(as_float(fallback_win.get("usedPercent")))
                if isinstance(fallback_win, dict)
                else None
            )
            if isinstance(fallback_win, dict) and fallback_win.get("windowMinutes") is not None:
                resolved_period = period_label(as_float(fallback_win.get("windowMinutes")))
            else:
                resolved_period = period

        lbl, style = reset_label(resolved_period, reset_dt, rem, now=now_dt)
        return GaugeDatum(period=resolved_period, remaining=rem, reset_text=lbl, reset_style=style)

    def sort_gauges(gs: list[GaugeDatum]) -> list[GaugeDatum]:
        def rank(p: str) -> int:
            if p == "月":
                return 0
            if p == "周":
                return 1
            return 2

        return sorted(gs, key=lambda g: rank(g.period))

    channels: list[ChannelQuota] = []

    # 1. Codex — weekly
    codex = by_provider.get("codex")
    codex_win = get_win(codex, "secondary") or get_win(codex, "primary")
    channels.append(
        ChannelQuota(
            id="codex",
            name="Codex",
            gauges=[make_gauge("周", find_row(codex, "weekly"), codex_win)],
            is_stale=is_stale(codex),
        )
    )

    # 2. Gemini — weekly + 5h
    agy = by_provider.get("antigravity")
    agy_primary = get_win(agy, "primary")
    agy_secondary = get_win(agy, "secondary")
    channels.append(
        ChannelQuota(
            id="agy-gemini",
            name="Gemini",
            gauges=sort_gauges(
                [
                    make_gauge("周", find_row(agy, "antigravity-quota-summary-gemini-weekly"), None),
                    make_gauge("5h", find_row(agy, "antigravity-quota-summary-gemini-5h"), agy_primary),
                ]
            ),
            is_stale=is_stale(agy),
        )
    )

    # 3. Claude — weekly + 5h
    channels.append(
        ChannelQuota(
            id="agy-claude",
            name="Claude",
            gauges=sort_gauges(
                [
                    make_gauge("周", find_row(agy, "antigravity-quota-summary-3p-weekly"), agy_secondary),
                    make_gauge("5h", find_row(agy, "antigravity-quota-summary-3p-5h"), None),
                ]
            ),
            is_stale=is_stale(agy),
        )
    )

    # 4. Kimi — monthly + weekly + 5h
    kimi = by_provider.get("kimi")
    kimi_primary = get_win(kimi, "primary")
    kimi_secondary = get_win(kimi, "secondary")
    channels.append(
        ChannelQuota(
            id="kimi",
            name="Kimi",
            gauges=sort_gauges(
                [
                    make_gauge("月", find_row(kimi, "kimi-monthly"), None),
                    make_gauge("周", find_row(kimi, "primary"), kimi_primary),
                    make_gauge("5h", find_row(kimi, "secondary"), kimi_secondary),
                ]
            ),
            is_stale=is_stale(kimi),
        )
    )

    # 5. 百炼 — monthly (+ credits from bridge provider_credits.bailian)
    bailian = by_provider.get("alibabatokenplan")
    bailian_win = get_win(bailian, "primary")
    channels.append(
        ChannelQuota(
            id="alibabatokenplan",
            name="百炼",
            gauges=[make_gauge("月", find_row(bailian, "primary"), bailian_win)],
            is_stale=is_stale(bailian),
        )
    )

    # 6. MiniMax — weekly + 5h
    mm = by_provider.get("minimax")
    mm_primary = get_win(mm, "primary")
    mm_secondary = get_win(mm, "secondary")
    channels.append(
        ChannelQuota(
            id="minimax",
            name="MiniMax",
            gauges=sort_gauges(
                [
                    make_gauge("周", find_row(mm, "secondary"), mm_secondary),
                    make_gauge("5h", find_row(mm, "primary"), mm_primary),
                ]
            ),
            is_stale=is_stale(mm),
        )
    )

    # 7. WorkBuddy — credit pack
    wb = by_provider.get("workbuddy")
    wb_win = get_win(wb, "primary")
    wb_reset = valid_reset_date(parse_iso(wb_win.get("resetsAt"))) if wb_win else None
    wb_credits = parse_workbuddy_credits(wb_win.get("resetDescription") if wb_win else None)
    channels.append(
        ChannelQuota(
            id="workbuddy",
            name="WorkBuddy",
            gauges=[make_gauge("月" if wb_reset else "余", find_row(wb, "primary"), wb_win)],
            credits_text=wb_credits,
            is_stale=is_stale(wb),
        )
    )

    return WidgetSnapshot(generated_at=generated_at, channels=channels)


def short_model_name(model: str | None) -> str | None:
    if not model:
        return None
    if "/" in model:
        return model.rsplit("/", 1)[-1]
    return model


def _display_alert(alert: str) -> str:
    ident, sep, state = alert.partition(" ")
    return ident + sep + _t(state)


def _translate_ao_state(raw: str) -> str:
    return {
        "app_unobserved": "待确认",
        "app_user_confirmed": "已确认",
        "verify_unsupported": "不支持校验",
        "missing": "指纹缺失",
        "unreachable": "不可达",
    }.get(raw, raw)


def parse_health(root: dict[str, Any] | None) -> HealthStatus | None:
    if not isinstance(root, dict):
        return None
    units = root.get("units")
    online_units = 0
    total_units = 0
    if isinstance(units, dict):
        total_units = len(units)
        online_units = sum(1 for v in units.values() if v == "alive")
    return HealthStatus(
        ok=bool(root.get("ok", False)),
        online_units=online_units,
        total_units=total_units,
        snapshot_age_s=as_float(root.get("snapshot_age_s")),
        pid=root.get("pid") if isinstance(root.get("pid"), int) else None,
    )


def _rotation_identity_key(
    *,
    resolved_account: str,
    quota_account_key: str,
    raw_account: str,
    candidate_key: str,
) -> str:
    return (
        _non_default_account_key(resolved_account)
        or quota_account_key
        or _non_default_account_key(raw_account)
        or _non_default_account_key(candidate_key.rpartition("|")[2])
    )


def _resolve_rotation_labels(
    candidates: list[CandidateEntry], preview: list[PreviewEntry],
    account_hints: dict[str, dict[str, LocalAccountHint]] | None = None,
) -> tuple[list[CandidateEntry], list[PreviewEntry]]:
    cand_by_ckey = {c.candidate_key: c for c in candidates if c.candidate_key}

    def _meta_for(item: CandidateEntry | PreviewEntry, ref: CandidateEntry | None = None) -> dict[str, Any]:
        channel = item.channel or (ref.channel if ref else None)
        provider = item.provider or (ref.provider if ref else "")
        qkey = item.quota_account_key
        legacy_pair = (not qkey and ref is not None and not ref.quota_account_key)
        alias_raw = item.account_alias or (ref.account_alias if legacy_pair else "")
        org_raw = item.org_name or (ref.org_name if legacy_pair else "")
        ident = _rotation_identity_key(
            resolved_account=item.resolved_account or (ref.resolved_account if ref else ""),
            quota_account_key=qkey,
            raw_account=item.raw_account or (ref.raw_account if ref else ""),
            candidate_key=item.candidate_key,
        )
        hint = _match_local_hint(account_hints, channel=channel, provider=provider, quota_account_key=qkey)
        dtag = hint.domain_tag if hint else ""
        clean_alias = _clean_readable_label(item.account_alias, domain_tag=dtag)
        clean_org = _clean_readable_label(item.org_name, domain_tag=dtag)
        alias = _clean_readable_label(alias_raw, max_len=12, domain_tag=dtag) or (hint.alias if hint else "")
        ep = hint.email_prefix if hint else ""
        org = _clean_readable_label(org_raw, max_len=12, domain_tag=dtag) or (hint.org_name if hint else "")
        return {
            "channel_key": channel or provider or "", "identity_key": ident, "alias": alias,
            "clean_alias": clean_alias, "clean_org": clean_org,
            "email_prefix": ep, "org_name": org, "base": alias or ep or org,
            "explicit_alias_or_org": bool(alias_raw or org_raw), "is_default": bool(hint and hint.is_default),
        }

    meta_entries = [_meta_for(c) for c in candidates]
    preview_entries = [_meta_for(p, cand_by_ckey.get(p.candidate_key) if p.candidate_key else None) for p in preview]

    ch_default: dict[str, dict[str, bool]] = {}
    for m in (*meta_entries, *preview_entries):
        if m["identity_key"]:
            dm = ch_default.setdefault(m["channel_key"], {})
            dm[m["identity_key"]] = dm.get(m["identity_key"], False) or m["is_default"]
    slot_map = {
        ch: {k: (slot, len(dm)) for slot, k in enumerate([k for f in (True, False) for k, d in dm.items() if d == f], start=1)}
        for ch, dm in ch_default.items()
    }
    ids_by_ch_base: dict[str, dict[str, set[str]]] = {}
    emails_by_ch_base: dict[str, dict[str, dict[str, str]]] = {}
    orgs_by_ch_base: dict[str, dict[str, dict[str, str]]] = {}
    for m in (*meta_entries, *preview_entries):
        ident, ch = m["identity_key"], m["channel_key"]
        if not ident:
            continue
        slot, _ = slot_map[ch][ident]
        m["base"] = m["base"] or _NumberedAccount(f"账号{slot}")
        if is_internal_key(m["base"]):
            m["base"] = _NumberedAccount(f"账号{slot}")
        base = m["base"]
        ids_by_ch_base.setdefault(ch, {}).setdefault(base, set()).add(ident)
        if m["email_prefix"] and m["email_prefix"] != base:
            emails_by_ch_base.setdefault(ch, {}).setdefault(base, {})[ident] = m["email_prefix"]
        if m["org_name"] and m["org_name"] != base:
            orgs_by_ch_base.setdefault(ch, {}).setdefault(base, {})[ident] = m["org_name"]

    def _pick_label(m: dict[str, Any]) -> str:
        ident, ch = m["identity_key"], m["channel_key"]
        if not ident:
            return (_clean_readable_label(m["alias"], max_len=12) or _clean_readable_label(m["org_name"], max_len=12)) if m["explicit_alias_or_org"] else ""
        base, (slot, total) = m["base"], slot_map[ch][ident]
        if len(ids_by_ch_base[ch].get(base, ())) <= 1:
            return base
        em, om = emails_by_ch_base.get(ch, {}).get(base, {}), orgs_by_ch_base.get(ch, {}).get(base, {})
        ue = m["email_prefix"] if (m["email_prefix"] and sum(1 for v in em.values() if v == m["email_prefix"]) == 1) else ""
        uo = m["org_name"] if (m["org_name"] and sum(1 for v in om.values() if v == m["org_name"]) == 1) else ""
        return f"{base} · {ue}" if ue else (f"{base} · {uo}" if uo else _positioned_label(base, slot, total))

    return (
        [replace(c, account=_pick_label(m), account_alias=m["clean_alias"], org_name=m["clean_org"]) for c, m in zip(candidates, meta_entries)],
        [replace(p, account=_pick_label(m), account_alias=m["clean_alias"], org_name=m["clean_org"]) for p, m in zip(preview, preview_entries)],
    )


def _parse_rotation_pool(
    role_name: str,
    rot_dict: dict[str, Any],
    *,
    account_hints: dict[str, dict[str, LocalAccountHint]] | None = None,
) -> RoleRotationPool:
    raw_preview = rot_dict.get("preview") if isinstance(rot_dict.get("preview"), list) else []
    preview: list[PreviewEntry] = []
    for idx, item in enumerate(raw_preview, start=1):
        if not isinstance(item, dict):
            continue
        model = item.get("model")
        if not isinstance(model, str):
            continue
        raw_channel = item.get("channel")
        channel = raw_channel.strip() if isinstance(raw_channel, str) and raw_channel.strip() else None
        preview.append(
            PreviewEntry(
                candidate_key=_text(item.get("candidate_key"), 512),
                account="",
                step=int(item.get("step", idx)) if isinstance(item.get("step"), int) else idx,
                model=model,
                provider=str(item.get("provider") or ""),
                score=as_float(item.get("score")),
                quota_pct=as_float(item.get("quota_pct")),
                quota_state=str(item.get("quota_state") or "unknown"),
                channel=channel,
                binding_mode=_text(item.get("binding_mode"), 32),
                quota_account_key=_clean_quota_account_key(item.get("quota_account_key")),
                account_alias=_clean_readable_label(item.get("account_alias") or item.get("alias")),
                org_name=_clean_readable_label(item.get("org_name")),
                raw_account=_text(item.get("account"), 64),
                resolved_account=_text(item.get("resolved_account"), 64),
            )
        )

    raw_candidates = (
        rot_dict.get("candidates") if isinstance(rot_dict.get("candidates"), list) else []
    )
    candidates: list[CandidateEntry] = []
    for item in raw_candidates:
        if not isinstance(item, dict):
            continue
        model = item.get("model")
        if not isinstance(model, str):
            continue
        raw_pacing = item.get("pacing")
        pacing_info: PacingInfo | None = None
        if isinstance(raw_pacing, dict):
            raw_bp = raw_pacing.get("boost_preview")
            raw_eta = raw_pacing.get("surge_eta_sec")
            surge_eta = raw_eta if type(raw_eta) is int and 1 <= raw_eta <= 86400 else None
            pacing_info = PacingInfo(
                state=str(raw_pacing.get("state") or "neutral"),
                surplus_pct=as_float(raw_pacing.get("surplus_pct")),
                days_left=as_float(raw_pacing.get("days_left")),
                score_delta=as_float(raw_pacing.get("score_delta")) or 0.0,
                boost_preview=raw_bp.strip() if isinstance(raw_bp, str) and raw_bp.strip() else None,
                deficit_guard_disabled=bool(raw_pacing.get("deficit_guard_disabled", False)),
                rho=as_float(raw_pacing.get("rho")),
                mult=as_float(raw_pacing.get("mult")),
                burst_mult=as_float(raw_pacing.get("burst_mult")),
                surge_24h=raw_pacing.get("surge_24h") is True and (raw_eta is None or surge_eta is not None),
                surge_eta_sec=surge_eta,
            )
        raw_effort = item.get("effort")
        effort = raw_effort.strip() if isinstance(raw_effort, str) and raw_effort.strip() else None
        raw_channel = item.get("channel")
        channel = raw_channel.strip() if isinstance(raw_channel, str) and raw_channel.strip() else None
        candidates.append(
            CandidateEntry(
                model=model,
                candidate_key=_text(item.get("candidate_key"), 512),
                account="",
                provider=str(item.get("provider") or ""),
                weight=as_float(item.get("weight")),
                used=int(item.get("used", 0)) if isinstance(item.get("used"), int) else 0,
                active=int(item.get("active", 0)) if isinstance(item.get("active"), int) else 0,
                score=as_float(item.get("score")),
                quota_pct=as_float(item.get("quota_pct")),
                quota_state=str(item.get("quota_state") or "unknown"),
                eligible=bool(item.get("eligible", False)),
                routing_effect=str(item.get("routing_effect") or "normal"),
                skip_reason=item.get("skip_reason")
                if isinstance(item.get("skip_reason"), str)
                else None,
                pacing=pacing_info,
                effort=effort,
                channel=channel,
                fast=bool(item.get("fast", False)),
                binding_mode=_text(item.get("binding_mode"), 32),
                quota_account_key=_clean_quota_account_key(item.get("quota_account_key")),
                account_alias=_clean_readable_label(item.get("account_alias") or item.get("alias")),
                org_name=_clean_readable_label(item.get("org_name")),
                raw_account=_text(item.get("account"), 64),
                resolved_account=_text(item.get("resolved_account"), 64),
            )
        )

    candidates, preview = _resolve_rotation_labels(candidates, preview, account_hints=account_hints)
    preview = [replace(entry, surge_24h=_preview_surge(candidates, entry)) for entry in preview]
    omitted_count = (
        rot_dict.get("omitted_count")
        if isinstance(rot_dict.get("omitted_count"), int)
        else 0
    )
    state = str(rot_dict.get("state") or "ok")
    return RoleRotationPool(
        role=str(rot_dict.get("role") or role_name),
        state=state,
        preview=preview,
        candidates=candidates,
        omitted_count=omitted_count,
    )


def parse_ao_snapshot(
    root: dict[str, Any] | None,
    health_root: dict[str, Any] | None = None,
    *,
    account_hints: dict[str, dict[str, LocalAccountHint]] | None = None,
    fetched_at: datetime | None = None,
) -> AOSnapshot:
    health = parse_health(health_root)
    if not isinstance(root, dict):
        return AOSnapshot(online=False, health=health)

    generated_at = parse_iso(root.get("generated_at"))
    rotation = root.get("rotation") if isinstance(root.get("rotation"), dict) else {}
    worker_pool = _parse_rotation_pool(
        str(rotation.get("role") or "worker"),
        rotation,
        account_hints=account_hints,
    )
    preview = worker_pool.preview
    candidates = worker_pool.candidates

    rotation_roles: dict[str, RoleRotationPool] = {}
    raw_roles = root.get("rotation_roles")
    if isinstance(raw_roles, dict):
        for r_key, r_val in raw_roles.items():
            if isinstance(r_key, str) and isinstance(r_val, dict):
                rotation_roles[r_key] = _parse_rotation_pool(r_key, r_val, account_hints=account_hints)
    if "worker" not in rotation_roles and isinstance(root.get("rotation"), dict):
        rotation_roles["worker"] = worker_pool

    first_preview = preview[0] if preview else None
    next_model = short_model_name(first_preview.model) if first_preview else None
    next_remaining = first_preview.quota_pct if first_preview else None

    watchdog = root.get("watchdog") if isinstance(root.get("watchdog"), dict) else {}
    watchdog_state = (
        watchdog.get("state") if isinstance(watchdog.get("state"), str) else None
    )

    codex = root.get("codex") if isinstance(root.get("codex"), dict) else {}
    alignment = codex.get("alignment") if isinstance(codex.get("alignment"), str) else None

    alerts: list[str] = []
    if alignment and alignment != "aligned":
        alerts.append(f"Codex {alignment}")

    raw_channels = root.get("channels") if isinstance(root.get("channels"), list) else []
    channels: list[BridgeChannel] = []
    for ch in raw_channels:
        if not isinstance(ch, dict):
            continue
        ident = ch.get("identity_id")
        if not isinstance(ident, str):
            continue
        kind = str(ch.get("kind") or "")
        fp8 = ch.get("fp8") if isinstance(ch.get("fp8"), str) else None
        fp_status = str(ch.get("fp_status") or "unknown")
        last_action = ch.get("last_action") if isinstance(ch.get("last_action"), str) else None
        last_action_state = (
            ch.get("last_action_state")
            if isinstance(ch.get("last_action_state"), str)
            else None
        )
        needs_refresh = bool(ch.get("needs_app_refresh", False))
        channels.append(
            BridgeChannel(
                identity_id=ident,
                kind=kind,
                fp8=fp8,
                fp_status=fp_status,
                last_change_age_s=as_float(ch.get("last_change_age_s")),
                last_action=last_action,
                last_action_state=last_action_state,
                needs_app_refresh=needs_refresh,
            )
        )

        if last_action_state and last_action_state not in _NON_ALERT_ACTION_STATES:
            alerts.append(f"{ident} {_translate_ao_state(last_action_state)}")
            continue
        if fp_status in {"missing", "unreachable"}:
            if ident == "workbuddy_billing" and fp_status == "missing":
                continue
            if kind == "monitor":
                continue
            alerts.append(f"{ident} {_translate_ao_state(fp_status)}")
            continue
        if needs_refresh and kind != "monitor":
            alerts.append(f"{ident} 待刷新")

    auto_refresh = (
        root.get("auto_refresh") if isinstance(root.get("auto_refresh"), dict) else {}
    )
    auto_refresh_enabled = (
        auto_refresh.get("enabled")
        if isinstance(auto_refresh.get("enabled"), bool)
        else True
    )

    bailian_credits: str | None = None
    provider_credits = (
        root.get("provider_credits")
        if isinstance(root.get("provider_credits"), dict)
        else {}
    )
    bailian_raw = provider_credits.get("bailian")
    if isinstance(bailian_raw, dict):
        rem = as_float(bailian_raw.get("remaining"))
        tot = as_float(bailian_raw.get("total"))
        if rem is not None and tot is not None and tot > 0:
            bailian_credits = format_full_credits(rem, tot)

    provider_resets = root.get("provider_resets")
    kimi_monthly_reset_at = None
    if isinstance(provider_resets, dict):
        kimi_monthly_reset_at = valid_reset_date(parse_iso(provider_resets.get("kimi_monthly")))

    omitted_count = worker_pool.omitted_count

    return AOSnapshot(
        online=root.get("error") not in ("snapshot_unavailable", "snapshot_stale"),
        rotation_error=_text(rotation.get("error")),
        snapshot_error=_text(root.get("error")),
        pools_path=_text(root.get("pools_path"), 4096),
        pools_revision=_text(root.get("pools_revision"), 128),
        pools_source_mismatch=root.get("error") == "POOLS_SOURCE_MISMATCH",
        generated_at=generated_at,
        next_model=next_model,
        next_model_remaining=next_remaining,
        watchdog_state=watchdog_state,
        codex_alignment=alignment,
        codex_active_fp8=codex.get("active_fp8")
        if isinstance(codex.get("active_fp8"), str)
        else None,
        codex_device_fp8=codex.get("device_fp8")
        if isinstance(codex.get("device_fp8"), str)
        else None,
        codex_plan=codex.get("plan") if isinstance(codex.get("plan"), str) else None,
        codex_account_count=codex.get("account_count")
        if isinstance(codex.get("account_count"), int)
        else None,
        alerts=alerts,
        auto_refresh_enabled=auto_refresh_enabled,
        bailian_credits=bailian_credits,
        kimi_monthly_reset_at=kimi_monthly_reset_at,
        preview=preview,
        candidates=candidates,
        rotation_roles=rotation_roles,
        channels=channels,
        omitted_count=omitted_count,
        health=health,
        # The /v1/snapshot request start (bridge computation time), not the response arrival.
        ao_fetched_at=fetched_at or datetime.now(timezone.utc),
        radar_next_boundary_ts=valid_reset_date(parse_iso(root.get("radar_next_boundary_ts"))),
    )


# ---------------------------------------------------------------------------
# Read-only loaders (proxy disabled)
# ---------------------------------------------------------------------------


_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def ao_endpoints(ao_url: str) -> tuple[str, str]:
    base = ao_url.strip().rstrip("/")
    for suffix in ("/v1/snapshot", "/health"):
        if base.endswith(suffix):
            base = base[: -len(suffix)]
            break
    return f"{base}/v1/snapshot", f"{base}/health"


def fetch_json_no_proxy(url: str, timeout: float = 2.0) -> dict[str, Any] | None:
    req = urllib.request.Request(
        url,
        headers={"Cache-Control": "no-cache", "Accept": "application/json"},
    )
    try:
        try:
            response = _NO_PROXY_OPENER.open(req, timeout=timeout)
        except urllib.error.HTTPError as exc:
            with exc:
                if exc.code == 503 and url.endswith("/v1/snapshot"):
                    obj = json.load(exc)
                    if isinstance(obj, dict) and obj.get("error") in ("snapshot_unavailable", "snapshot_stale"):
                        return {"error": obj["error"]}
                return None
        with response as resp:
            if getattr(resp, "status", 200) >= 400:
                return None
            raw = resp.read().decode("utf-8")
            obj = json.loads(raw)
            return obj if isinstance(obj, dict) else None
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError, ValueError):
        return None


def _read_snapshot_root(path: Path) -> dict[str, Any] | None:
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else None
    except (OSError, json.JSONDecodeError, ValueError):
        return None


def pick_newer_root(
    a: dict[str, Any] | None, b: dict[str, Any] | None
) -> dict[str, Any] | None:
    """双快照择新：谁 generatedAt 更新读谁；任一缺失/无合法时间戳用另一份。"""
    if a is None:
        return b
    if b is None:
        return a
    ta = parse_iso(a.get("generatedAt"))
    tb = parse_iso(b.get("generatedAt"))
    if ta is not None and tb is not None:
        return b if tb > ta else a
    if ta is None and tb is not None:
        return b
    if tb is None and ta is not None:
        return a
    return a


def load_widget_snapshot(
    path: Path,
    manual_path: Path | None = None,
    *,
    account_hints: dict[str, dict[str, LocalAccountHint]] | None = None,
) -> WidgetSnapshot:
    root = _read_snapshot_root(path)
    if root and root.get("schema_version") == 2 and isinstance(root.get("channels"), list):
        hints = load_local_account_hints(path) if account_hints is None else account_hints
        return parse_widget_snapshot(root, account_hints=hints)
    if manual_path is not None:
        root = pick_newer_root(root, _read_snapshot_root(manual_path))
    return parse_widget_snapshot(root or {})


def load_all_data(
    snapshot_path: Path,
    ao_url: str,
    timeout: float = 2.0,
    manual_snapshot_path: Path | None = None,
    *,
    account_hints: dict[str, dict[str, LocalAccountHint]] | None = None,
) -> tuple[WidgetSnapshot, AOSnapshot]:
    hints = load_local_account_hints(snapshot_path) if account_hints is None else account_hints
    widget = load_widget_snapshot(snapshot_path, manual_snapshot_path, account_hints=hints)
    snap_url, health_url = ao_endpoints(ao_url)
    health_raw = fetch_json_no_proxy(health_url, timeout=timeout)
    snap_started_at = datetime.now(timezone.utc)
    ao_raw = fetch_json_no_proxy(snap_url, timeout=timeout) if health_raw is not None else None
    ao = parse_ao_snapshot(ao_raw, health_raw, account_hints=hints, fetched_at=snap_started_at)
    return widget, ao


# ---------------------------------------------------------------------------
# Rich rendering
# ---------------------------------------------------------------------------


def quota_color(remaining: float | None) -> str:
    if remaining is None:
        return "bright_black"
    if remaining >= 50.0:
        return "#33CC73"
    if remaining >= 20.0:
        return "#F2A626"
    return "#F56157"


def watchdog_style(state: str | None, online: bool) -> str:
    if not online or state is None:
        return "bright_black"
    if state == "healthy":
        return "#33CC73"
    if state in {"degraded", "warning", "busy"}:
        return "#F2A626"
    return "#F56157"


def format_percent(remaining: float | None) -> str:
    if remaining is None:
        return "  --"
    if remaining < 10.0 and abs(remaining - round(remaining)) >= 0.05:
        return f"{remaining:4.1f}%"
    return f"{int(round(remaining)):3d}%"


def make_bar(remaining: float | None, width: int = 8, force_ok: bool = False) -> Text:
    if force_ok:
        return Text("█" * width, style="#33CC73")
    if remaining is None:
        return Text("─" * width, style="bright_black")
    clamped = max(0.0, min(100.0, remaining))
    filled = int(round((clamped / 100.0) * width))
    if clamped > 0 and filled == 0:
        filled = 1
    empty = max(0, width - filled)
    t = Text()
    if filled > 0:
        t.append("█" * filled, style=quota_color(clamped))
    if empty > 0:
        t.append("░" * empty, style="grey37")
    return t


def _reset_rich_style(style: str) -> str:
    if style == "hourly":
        return "#2DD4BF"
    if style == "normal":
        return "grey70"
    return "bright_black"


def build_header_panel(
    widget: WidgetSnapshot,
    ao: AOSnapshot,
    term_width: int = 108,
) -> Panel:
    dot_color = watchdog_style(ao.watchdog_state, ao.online)
    ts = header_timestamp(widget.generated_at or ao.generated_at)

    left = Text()
    if ao.online:
        left.append("● ", style=dot_color)
    left.append(_t("AI 余量"), style="bold")
    left.append(f"  {ts}", style="grey74")

    mid = Text()
    enabled = widget.auto_refresh_enabled if widget.auto_refresh_enabled is not None else ao.auto_refresh_enabled
    if enabled:
        mid.append(_t("● 自动刷新: 开启"), style="#33CC73")
    else:
        mid.append(_t("⏸ 自动刷新: 已暂停"), style="bold #F2A626")

    right = Text()
    if ao.online:
        wd_label = {
            "healthy": _t("守护正常"),
            "degraded": _t("守护降级"),
            "warning": _t("守护告警"),
            "busy": _t("守护忙碌"),
        }.get(ao.watchdog_state or "", _tf("守护 {0}", ao.watchdog_state or _t("未知")))
        right.append(wd_label, style=watchdog_style(ao.watchdog_state, True))
        if ao.health and ao.health.total_units > 0:
            u_ok = ao.health.online_units
            u_tot = ao.health.total_units
            u_style = "#33CC73" if u_ok == u_tot else "#F2A626"
            right.append(" | ", style="grey50")
            right.append(_tf("服务 {0}/{1} 在线", u_ok, u_tot), style=u_style)
        else:
            right.append(" | ", style="grey50")
            right.append(_t("服务在线"), style="#33CC73")

    if ao.alerts:
        alert = _tf("告警: {0}", " · ".join(_display_alert(a) for a in ao.alerts[:2]))
        # Reserve the panel edges and a space between each pair of columns.
        inline = left.cell_len + mid.cell_len + right.cell_len + cell_len(" | " + alert) <= term_width - 6
        right.append((" | " if inline else "\n") + alert, style="#F2A626")

    grid = Table.grid(expand=True)
    grid.add_column(justify="left", no_wrap=True)
    grid.add_column(justify="center", no_wrap=True)
    grid.add_column(justify="right", overflow="fold")
    grid.add_row(left, mid, right)

    return Panel(
        grid,
        box=box.ROUNDED,
        border_style="grey42",
        padding=(0, 1),
    )


def _pad_card_line(text: Text, inner_width: int, pad_side: bool) -> Text:
    if pad_side and cell_len(text.plain) <= inner_width - 2:
        out = Text(" ")
        out.append_text(text)
        return out
    return text


def _render_provider_card(
    channel: ChannelQuota,
    bar_width: int,
    cell_width: int,
    bailian_credits: str | None,
    now: datetime | None = None,
) -> Panel:
    now = now or datetime.now(timezone.utc)
    use_panel_pad = cell_width >= 29
    inner_width = max(16, cell_width - (4 if use_panel_pad else 2))
    soft_indent = not use_panel_pad

    lines: list[Text] = []

    title_line = Text()
    title_style = "bold grey62" if channel.is_stale else "bold"
    if channel.symbol:
        title_line.append(channel.symbol + " ", style=title_style)
    title_line.append(_t(channel.name), style=title_style)
    if channel.symbol and channel.gauges:
        lowest = min(channel.gauges, key=lambda g: g.remaining)
        title_line.append(f" · {_period(lowest.period, lowest.period_id, True)} {format_percent(lowest.remaining).strip()}", style=title_style)
    if channel.badge:
        title_line.append(" " + _t(channel.badge), style="#F2A626")
    elif channel.is_stale:
        title_line.append(_t(" (陈旧)"), style="bright_black")
    else:
        # Reset-radar hint (badge and staleness win); skipped when the title row has no room left.
        sign = channel_radar_sign(channel, now)
        if sign and title_line.cell_len + 1 + cell_len(sign[0]) <= inner_width:
            title_line.append(" " + sign[0], style="#2DD4BF")
    lines.append(_pad_card_line(title_line, inner_width, soft_indent))

    mode_label = "" if channel.badge else _account_mode_label(channel)
    if channel.account_label:
        account = _display_account(channel.account_label) if channel.selected_key else _t(channel.account_label)
        label = Text(account, style="cyan" if channel.selected_key else "yellow")
        if channel.selected_key and mode_label and cell_len(account) + 3 + cell_len(mode_label) <= inner_width:
            label.append(" · ", style="grey50")
            label.append(mode_label, style="yellow")
            mode_label = ""
        label.truncate(inner_width, overflow="ellipsis")
        lines.append(_pad_card_line(label, inner_width, soft_indent))
    if mode_label:
        m_line = Text(mode_label, style="yellow")
        m_line.truncate(inner_width, overflow="ellipsis")
        lines.append(_pad_card_line(m_line, inner_width, soft_indent))

    for g in channel.gauges:
        row = Text()
        row.append(_period(g.period, g.period_id, True).ljust(2), style="grey74")
        row.append(" ")
        row.append_text(make_bar(g.remaining, width=bar_width))
        row.append(" ")
        pct = format_percent(g.remaining)
        pct_style = "bright_black" if g.remaining is None else "bold"
        row.append(pct, style=pct_style)
        row.append(" ")
        reset_text, reset_style = effective_reset(g, now)
        row.append(_t(reset_text), style=_reset_rich_style(reset_style))
        lines.append(_pad_card_line(row, inner_width, soft_indent))

    credits = channel.credits_text
    if channel.id == "alibabatokenplan" and not credits and bailian_credits:
        credits = bailian_credits
    if credits:
        c_line = Text(_display_credits(credits), style="#FBBF24")
        lines.append(_pad_card_line(c_line, inner_width, soft_indent))

    while len(lines) < 4:
        lines.append(Text(""))

    border = "grey30" if channel.is_stale else "grey46"
    return Panel(
        Group(*lines),
        box=box.ROUNDED,
        border_style=border,
        padding=(0, 1) if use_panel_pad else (0, 0),
        height=len(lines) + 2,
    )


def _render_ao_card(ao: AOSnapshot, bar_width: int, cell_width: int) -> Panel:
    use_panel_pad = cell_width >= 29
    inner_width = max(16, cell_width - (4 if use_panel_pad else 2))
    soft_indent = not use_panel_pad

    model_name = ao.next_model if ao.online and ao.next_model else "--"
    header = Table.grid(expand=True, padding=(0, 1) if soft_indent else 0, pad_edge=soft_indent)
    title_width = cell_len(_t("AO 路由"))
    header.add_column(justify="left", width=title_width, no_wrap=True)
    header.add_column(justify="right", overflow="ellipsis", no_wrap=True)
    left_hdr = Text(_t("AO 路由"), style="bold")
    right_hdr = Text(
        model_name,
        style="cyan" if ao.online and ao.next_model else "bright_black",
    )
    right_hdr.truncate(max(1, inner_width - title_width - (4 if soft_indent else 1)), overflow="ellipsis")
    header.add_row(left_hdr, right_hdr)

    force_ok = ao.online and ao.next_model_remaining is None and ao.watchdog_state == "healthy"
    rem = ao.next_model_remaining if ao.online else None
    bar_row = Text()
    bar_row.append("AO ")
    bar_row.append_text(make_bar(rem, width=bar_width, force_ok=force_ok))
    bar_row.append(" ")
    if force_ok:
        bar_row.append("  OK", style="bold #33CC73")
    else:
        bar_row.append(format_percent(rem), style="bold" if rem is not None else "bright_black")

    if not ao.online:
        status_text = Text(_t("离线"), style="bright_black")
    else:
        wd_ok = ao.watchdog_state == "healthy"
        aligned = ao.codex_alignment == "aligned"
        if wd_ok and aligned:
            status_text = Text(_t("运行正常"), style="#33CC73")
        elif wd_ok:
            status_text = Text(_t("守护正常 · 账号未同步"), style="#F2A626")
        else:
            status_text = Text(_tf("守护异常 ({0})", ao.watchdog_state or "--"), style="#F56157")

    alert_line = Text(_display_alert(ao.alerts[0]), style="#F2A626") if ao.alerts else Text("")

    return Panel(
        Group(
            header,
            _pad_card_line(bar_row, inner_width, soft_indent),
            _pad_card_line(status_text, inner_width, soft_indent),
            _pad_card_line(alert_line, inner_width, soft_indent),
        ),
        box=box.ROUNDED,
        border_style="grey46" if ao.online else "grey30",
        padding=(0, 1) if use_panel_pad else (0, 0),
        height=6,
    )


def apply_kimi_monthly_reset(
    channel: ChannelQuota,
    reset_dt: datetime | None,
) -> ChannelQuota:
    if channel.id != "kimi":
        return channel
    valid = valid_reset_date(reset_dt)
    if valid is None:
        return channel
    mmdd = local_dt(valid).strftime("%m-%d")
    updated: list[GaugeDatum] = []
    changed = False
    for g in channel.gauges:
        if g.period == "月" and g.reset_style == "muted" and g.reset_text in (None, "—"):
            updated.append(replace(g, reset_text=mmdd, reset_style="normal"))
            changed = True
        else:
            updated.append(g)
    if not changed:
        return channel
    return ChannelQuota(
        id=channel.id,
        name=channel.name,
        gauges=updated,
        credits_text=channel.credits_text,
        is_stale=channel.is_stale,
    )


def build_cards_grid(
    widget: WidgetSnapshot,
    ao: AOSnapshot,
    term_width: int,
    now: datetime | None = None,
) -> Table:
    cols = 4 if term_width >= 92 else 2
    cell_width = max(18, term_width // cols)
    bar_width = max(4, min(9, cell_width - 20))

    cards: list[Panel] = [
        _render_provider_card(
            ch if widget.auto_refresh_enabled is not None else apply_kimi_monthly_reset(ch, ao.kimi_monthly_reset_at),
            bar_width=bar_width,
            cell_width=cell_width,
            bailian_credits=ao.bailian_credits if widget.auto_refresh_enabled is None else None,
            now=now,
        )
        for ch in widget.channels
    ]
    if not cards:
        cards.append(Panel(Text(_t("未检测到已配置的 AI 工具"))))
    if ao.online:
        cards.append(_render_ao_card(ao, bar_width=bar_width, cell_width=cell_width))
    cols = min(cols, len(cards))

    grid = Table.grid(expand=True)
    for _ in range(cols):
        grid.add_column(ratio=1)

    for i in range(0, len(cards), cols):
        row_cards = cards[i : i + cols]
        while len(row_cards) < cols:
            row_cards.append(Text(""))
        grid.add_row(*row_cards)
    return grid


def _translate_candidate_pacing(p: PacingInfo | None) -> tuple[str, str]:
    if p is None:
        return ("--", "bright_black")
    if p.surge_24h:
        if p.boost_preview and p.boost_preview != "MAX":
            return (_t("🔥24h ↑升档"), "bold #2DD4BF")
        return (_t("🔥24h 满配"), "#2DD4BF")
    if p.rho is not None:
        if p.deficit_guard_disabled and (
            p.rho < 1.0 or p.state in {"deficit", "deficit_severe"}
        ):
            return (_t("免保护"), "bright_black")
        if p.state in {"surplus_urgent", "surplus"}:
            if p.boost_preview:
                style = "bold #2DD4BF" if p.state == "surplus_urgent" else "#2DD4BF"
                return (f"↑{p.boost_preview}", style)
            return (_t("盈余"), "bright_black")
        if p.state in {"deficit_severe", "deficit"}:
            style = "#F56157" if p.state == "deficit_severe" else "#F2A626"
            return (_t("保护中"), style)
        return (_t("均衡"), "bright_black")
    pct_s = f"{int(round(p.surplus_pct)):+d}%" if p.surplus_pct is not None else ""
    if p.state in {"surplus_urgent", "surplus"}:
        if p.boost_preview:
            tag = _tf("↑升档({0})", p.boost_preview)
        elif p.state == "surplus_urgent":
            tag = _t("↑升档")
        else:
            tag = _t("↑盈余")
        style = "bold #2DD4BF" if p.state == "surplus_urgent" else "#2DD4BF"
        return (f"{pct_s} {tag}".strip(), style)
    if p.state in {"deficit_severe", "deficit"}:
        style = "#F56157" if p.state == "deficit_severe" else "#F2A626"
        return (f"{pct_s} {_t('保护中')}".strip(), style)
    if p.surplus_pct is not None:
        return (_t("均衡"), "bright_black")
    return ("--", "bright_black")


_SKIP_REASON_LABELS = {
    "exhausted": "已耗尽",
    "low_quota": "低余量",
    "cooldown": "冷却中",
    "auth_blocked": "需重登",
    "unpaired": "未配对",
    "disabled": "已停用",
    "rebind_required": "需重绑",
    "account_rebind_required": "需重绑",
}


def _translate_candidate_status(c: CandidateEntry) -> tuple[str, str]:
    if not c.eligible:
        reason = public_text(c.skip_reason)
        if reason in _SKIP_REASON_LABELS:
            return (_t(_SKIP_REASON_LABELS[reason]), "#F56157")
        return (_tf("不可用({0})", reason) if reason else _t("不可用"), "#F56157")
    if c.routing_effect == "unknown" or c.quota_state == "unknown":
        return (_t("未知"), "bright_black")
    if c.quota_state == "stale":
        return (_t("缓存"), "#F2A626")
    return (_t("就绪"), "#33CC73")


PRIMARY_ROLES = ("worker", "researcher", "planner", "reviewer")
ROLE_DISPLAY_NAMES = {
    "worker": "Worker",
    "researcher": "Researcher",
    "planner": "Planner",
    "reviewer": "Reviewer",
}


def ordered_role_keys(ao: AOSnapshot) -> list[str]:
    if not ao.rotation_roles:
        return list(PRIMARY_ROLES)
    present = [r for r in PRIMARY_ROLES if r in ao.rotation_roles]
    return present + sorted(r for r in ao.rotation_roles if r not in PRIMARY_ROLES)


def role_display_name(role: str) -> str:
    return ROLE_DISPLAY_NAMES.get(role, role.capitalize())


def cycle_role(current: str, ao: AOSnapshot, step: int) -> str:
    keys = ordered_role_keys(ao)
    if not keys:
        return "worker"
    if current not in keys:
        return keys[0]
    idx = (keys.index(current) + step) % len(keys)
    return keys[idx]


def _format_candidate_thinking(c: CandidateEntry) -> str:
    parts: list[str] = []
    if c.effort:
        parts.append(c.effort)
    if c.fast:
        parts.append("fast")
    return "·".join(parts) if parts else "—"


def _preview_label(entry: PreviewEntry) -> tuple[str, str, str]:
    if entry.masked:
        return (_t("刷新中…"), "--", "grey50")
    # Surge upgrades keep their full model identity (e.g. bailian/glm-5.4) in the top preview.
    name = entry.model if entry.surge_24h else (short_model_name(entry.model) or entry.model)
    if entry.account:
        name += f" · {_display_account(entry.account)}"
    pct = f"{entry.quota_pct:.0f}%" if entry.quota_pct is not None else "--"
    return name, pct, quota_color(entry.quota_pct)


def _build_tab1_content(ao: AOSnapshot, selected_role: str = "worker") -> Group:
    if not ao.online:
        return Group(Text(_t("AO 服务离线 (http://127.0.0.1:17786 不可达)，仅显示本地余量。"), style="#F2A626"))

    role_line = Text()
    role_line.append(_t("角色池: "), style="bold grey78")
    for idx, rkey in enumerate(ordered_role_keys(ao)):
        if idx > 0:
            role_line.append("  ", style="grey50")
        pool = ao.rotation_roles.get(rkey)
        cnt = len(pool.candidates) if pool else 0
        label = f"{role_display_name(rkey)} ({cnt})"
        if rkey == selected_role:
            role_line.append(f"[{label}]", style="bold black on cyan")
        else:
            role_line.append(label, style="grey62")
    if selected_role != "worker":
        role_line.append(_t("   旗舰模型池"), style="grey70")

    active_pool = ao.rotation_roles.get(selected_role)
    if active_pool is None and selected_role == "worker":
        active_pool = RoleRotationPool(
            role="worker",
            preview=ao.preview,
            candidates=ao.candidates,
            omitted_count=ao.omitted_count,
        )

    cands = active_pool.candidates if active_pool else []
    has_acct = any(c.account for c in cands)
    # Any live surge row switches the table to compact gutters so long names survive at 108 columns.
    compact_gutters = has_acct or any(c.pacing and c.pacing.surge_24h for c in cands)
    next_items = (active_pool.preview if active_pool else [])[:5]
    next_line = Text()
    next_line.append(_t("顺序预览: "), style="bold grey78")
    if not next_items:
        next_line.append(_t("暂无候选预览"), style="bright_black")
    else:
        for idx, (label, run) in enumerate(groupby(next_items, key=_preview_label)):
            if idx > 0:
                next_line.append("  →  ", style="grey50")
            name, pct, color = label
            count = len(list(run))
            next_line.append(f"{name} ", style="bold cyan" if idx == 0 else "white")
            next_line.append(f"({pct})", style=color)
            if count > 1:
                next_line.append(f" ×{count}", style="bold cyan" if idx == 0 else "grey70")

    table = Table(
        box=box.SIMPLE_HEAD,
        expand=True,
        pad_edge=False,
        padding=(0, 0 if compact_gutters else 1),
        header_style="bold grey74",
    )
    table.add_column(Text(_t("模型")), overflow="ellipsis", no_wrap=True, ratio=2)
    table.add_column(Text(_t("渠道")), overflow="ellipsis", no_wrap=True)
    table.add_column(Text(_t("权")), justify="right", no_wrap=True)
    table.add_column(Text(_t("思考")), justify="left", no_wrap=True)
    table.add_column(Text(_t("用/活")), justify="right", no_wrap=True)
    table.add_column(Text(_t("分")), justify="right", no_wrap=True)
    table.add_column(Text(_t("余量")), justify="right", no_wrap=True)
    table.add_column(Text(_t("配速")), justify="left", overflow="ellipsis", no_wrap=True)
    table.add_column(Text(_t("状态")), justify="left", no_wrap=True)

    for c in cands:
        w_str = f"{c.weight:g}" if c.weight is not None else "--"
        think_str = _format_candidate_thinking(c)
        s_str = f"{c.score:g}" if c.score is not None else "--"
        q_str = f"{c.quota_pct:.1f}%" if c.quota_pct is not None else "--"
        pace_str, pace_style = _translate_candidate_pacing(c.pacing)
        status_str, status_style = _translate_candidate_status(c)
        table.add_row(
            Text(f"{c.model} · {_display_account(c.account)}" if c.account else c.model),
            c.provider,
            w_str,
            Text(think_str, style="#2DD4BF" if c.fast else ("white" if c.effort else "bright_black")),
            f"{c.used}/{c.active}",
            s_str,
            Text(q_str, style=quota_color(c.quota_pct)),
            Text(pace_str, style=pace_style),
            Text(status_str, style=status_style),
        )

    if not cands:
        return Group(role_line, next_line, Text(_t("暂无候选模型数据"), style="bright_black"))
    return Group(role_line, next_line, table)


_BRIDGE_CHANNEL_LABELS = {
    "bailian": "百炼",
    "workbuddy_billing": "WorkBuddy 计费",
    "minimax_exec": "MiniMax 执行",
    "codex_device": "Codex 设备",
    "minimax_harness": "MiniMax 客户端",
    "workbuddy_chrome": "WorkBuddy 浏览器",
}

_BRIDGE_CHANNEL_NAMES = {
    "codex": "Codex",
    "antigravity": "Antigravity",
    "kimi": "Kimi",
    "minimax": "MiniMax",
}

_BRIDGE_KIND_LABELS = {
    "routing": "路由",
    "exec": "运行",
    "monitor": "监控",
}

_BRIDGE_ACTION_LABELS = {
    "ao_pool_refresh": "池刷新",
    "workbuddy_billing_refresh": "账单刷新",
    "minimax_sync": "密钥同步",
    "codex_switch": "切号",
    "switch": "切号",
}

_BRIDGE_ACTION_STATE_LABELS = {
    "done": "完成",
    "superseded": "已覆盖",
    "skipped": "已跳过",
    "pending": "待确认",
    "needs_confirm": "待确认",
    "failed": "失败",
    "error": "失败",
    "app_user_confirmed": "已确认",
    "verify_unsupported": "不支持校验",
}


def _display_bridge_channel(identity_id: str) -> str:
    if identity_id in _BRIDGE_CHANNEL_NAMES:
        return _BRIDGE_CHANNEL_NAMES[identity_id]
    label = _BRIDGE_CHANNEL_LABELS.get(identity_id)
    if label is not None:
        return _t(label)
    return public_text(identity_id) or _t("未知")


def _display_bridge_kind(kind: str) -> str:
    label = _BRIDGE_KIND_LABELS.get(kind)
    if label is not None:
        return _t(label)
    return public_text(kind) or _t("未知")


def _display_fp_status(ch: BridgeChannel) -> tuple[str, str]:
    if ch.fp_status == "ok":
        return (_t("已验证") + (f" ({ch.fp8})" if ch.fp8 else ""), "#33CC73")
    if ch.fp_status == "unsupported":
        return (_t("无需指纹"), "grey62")
    if ch.fp_status == "missing":
        if ch.identity_id == "workbuddy_billing":
            return (_t("未启用"), "grey62")
        return (_t("缺失"), "#F56157")
    if ch.fp_status == "unreachable":
        return (_t("不可达"), "grey62" if ch.kind == "monitor" else "#F56157")
    style = "grey62" if ch.kind == "monitor" else "#F2A626"
    return (public_text(ch.fp_status) or _t("未知"), style)


def _display_bridge_action(ch: BridgeChannel) -> str:
    if ch.last_action:
        act = _BRIDGE_ACTION_LABELS.get(ch.last_action)
        act_label = _t(act) if act is not None else (public_text(ch.last_action) or _t("未知"))
        parts = [act_label]
        if ch.last_action_state:
            st = _BRIDGE_ACTION_STATE_LABELS.get(ch.last_action_state)
            if st is not None:
                st_label = _t(st)
            else:
                translated = _translate_ao_state(ch.last_action_state)
                st_label = _t(translated) if translated != ch.last_action_state else (public_text(translated) or _t("未知"))
            parts.append(st_label)
        act_str = " · ".join(parts)
        if ch.last_change_age_s is not None:
            act_str += f" ({format_age(ch.last_change_age_s)})"
        return act_str
    if ch.last_change_age_s is not None:
        return f"— ({format_age(ch.last_change_age_s)})"
    return "—"


def _translate_channel_status(ch: BridgeChannel) -> tuple[str, str]:
    if ch.identity_id == "workbuddy_billing" and ch.fp_status == "missing":
        return (_t("无需凭据"), "grey62")
    if ch.last_action_state and ch.last_action_state not in _NON_ALERT_ACTION_STATES:
        translated = _translate_ao_state(ch.last_action_state)
        label = _t(translated) if translated != ch.last_action_state else (public_text(translated) or _t("未知"))
        return (label, "#F2A626")
    if ch.fp_status == "missing":
        return (_t("指纹缺失"), "#F56157")
    if ch.fp_status == "unreachable":
        style = "grey62" if ch.kind == "monitor" else "#F56157"
        return (_t("不可达"), style)
    if ch.needs_app_refresh:
        style = "grey62" if ch.kind == "monitor" else "#F2A626"
        return (_t("待刷新"), style)
    return (_t("正常"), "#33CC73")


def _build_tab2_content(ao: AOSnapshot) -> Group:
    if not ao.online:
        return Group(Text(_t("AO 服务离线，无法读取连接与身份状态。"), style="#F2A626"))

    summary = Text()
    align_ok = ao.codex_alignment == "aligned"
    summary.append(_t("账号同步: "), style="bold grey78")
    summary.append(
        _t("已同步") if align_ok else ao.codex_alignment or _t("未知"),
        style="#33CC73" if align_ok else "#F2A626",
    )
    if ao.codex_active_fp8:
        summary.append(f"  active={ao.codex_active_fp8}", style="grey70")
    if ao.codex_device_fp8:
        summary.append(f"  device={ao.codex_device_fp8}", style="grey70")
    if ao.codex_plan and ao.codex_plan.strip().lower() != "other":
        summary.append(f"  plan={ao.codex_plan}", style="grey70")

    table = Table(
        box=box.SIMPLE_HEAD,
        expand=True,
        pad_edge=False,
        padding=(0, 1),
        header_style="bold grey74",
    )
    table.add_column(Text(_t("渠道")), no_wrap=True)
    table.add_column(Text(_t("类型")), no_wrap=True)
    table.add_column(Text(_t("身份识别")), no_wrap=True)
    table.add_column(Text(_t("最近同步")), overflow="ellipsis", no_wrap=True)
    table.add_column(Text(_t("状态")), no_wrap=True)

    for ch in ao.channels:
        fp_label, fp_style = _display_fp_status(ch)
        st_label, st_style = _translate_channel_status(ch)
        table.add_row(
            _display_bridge_channel(ch.identity_id),
            _display_bridge_kind(ch.kind),
            Text(fp_label, style=fp_style),
            _display_bridge_action(ch),
            Text(st_label, style=st_style),
        )

    if not ao.channels:
        return Group(summary, Text(_t("暂无通道指纹数据"), style="bright_black"))
    return Group(summary, table)


def build_details_panel(ao: AOSnapshot, active_tab: int, selected_role: str = "worker") -> Panel:
    tabs = Text()
    role_lbl = role_display_name(selected_role)
    if active_tab == 1:
        tabs.append(_tf(" [1. AO 模型轮转 · {0}] ", role_lbl), style="bold black on cyan")
        tabs.append(_t("   2. 连接与身份状态 "), style="grey62")
    else:
        tabs.append(_t(" 1. AO 模型轮转 "), style="grey62")
        tabs.append(_t("   [2. 连接与身份状态] "), style="bold black on cyan")

    content = _build_tab1_content(ao, selected_role=selected_role) if active_tab == 1 else _build_tab2_content(ao)
    return Panel(
        content,
        title=tabs,
        title_align="left",
        box=box.ROUNDED,
        border_style="grey42",
        padding=(0, 1),
    )


def build_footer(status_msg: str | None = None, online: bool = True, editable: bool = False, accounts: bool = False) -> Table:
    hints = Text()
    pairs = [
        ("[r]", _t(" 刷新快照  ")),
        ("[R]", _t(" 探测全部  ")),
        ("[p]", _t(" 暂停/开启自动刷新  ")),
        ("[/]", _t(" 切换角色池  ")),
        ("[Tab]", _t(" 切换底部详情  ")),
        ("[v]", _t(" 完整/极简  ")),
        ("[s]", _t(" 采集设置  ")),
        ("[q]", _t(" 退出")),
    ]
    if accounts:
        pairs[2] = ("[p]", _t(" 自动刷新开关  "))
        pairs.insert(1, ("[a]", _t(" 账号  ")))
    if editable and online:
        pairs.insert(-1, ("[m]", _t(" 模型池  ")))
    for key, desc in pairs:
        if not online and key in ("[/]", "[Tab]", "[v]"):
            continue
        hints.append(key, style="bold cyan")
        hints.append(desc, style="grey74")

    grid = Table.grid(expand=True)
    grid.add_column(justify="left")
    if status_msg:
        grid.add_column(justify="right", no_wrap=True)
        grid.add_row(hints, Text(status_msg, style="bold #F2A626"))
    else:
        grid.add_row(hints)
    return grid


# ---------------------------------------------------------------------------
# Collection settings (daemon-config.json) shared with daemon and HUD
# ---------------------------------------------------------------------------

DAEMON_CONFIG_FILENAME = "daemon-config.json"
DAEMON_CONFIG_LOCK_FILENAME = "daemon-config.json.lock"
DAEMON_SNAPSHOT_FILENAME = "quota-snapshot.json"
DAEMON_SCHEMA_VERSION = 1

DAEMON_INTERVAL_RANGE = (60.0, 7200.0)
DAEMON_TIMEOUT_RANGE = (5.0, 180.0)
DAEMON_RETRY_RANGE = (0, 3)
VALID_DAEMON_LANES = frozenset({"fast", "slow"})
_VALID_PROVIDER_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")


@dataclass(frozen=True)
class ChannelMeta:
    name: str
    periods: dict[str, str]
    symbol: str


@dataclass(frozen=True)
class DaemonProviderMeta:
    id: str
    display_name: str
    default_lane: str = "fast"
    default_timeout: float = 15.0
    default_retries: int = 0
    aliases: tuple[str, ...] = ()
    channel_ids: tuple[str, ...] = ()
    channels: dict[str, ChannelMeta] = field(default_factory=dict)
    quota_scope: str = "single_only"
    manage_mode: str = "local_registry"
    isolation_verified: bool = False
    supports_add_remove: bool = False
    capabilities_declared: bool = False


SETTINGS_SAVED_HINT = "已保存 · 守护进程自动热生效（无需重启）"


class DaemonConfigError(RuntimeError):
    """Raised when daemon-config.json cannot be read as JSON or cannot be written."""


@dataclass
class ProviderProxy:
    enabled: bool = False
    port: int = 7890


@dataclass
class DaemonSettings:
    polling_lanes: dict[str, dict] = field(default_factory=lambda: {
        "fast": dict(id="fast", name="快通道", interval_sec=300.0),
        "slow": dict(id="slow", name="慢通道", interval_sec=600.0),
    })
    baseline: DaemonSettings | None = field(default=None, compare=False, repr=False)
    timeouts: dict[str, float] = field(default_factory=lambda: dict(DEFAULT_DAEMON_TIMEOUTS))
    retries: dict[str, int] = field(default_factory=lambda: dict(DEFAULT_DAEMON_RETRIES))
    lanes: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_DAEMON_LANES))
    proxy: dict[str, ProviderProxy] = field(default_factory=lambda: {m.id: ProviderProxy() for m in DEFAULT_DAEMON_REGISTRY})
    warning: str | None = field(default=None, compare=False)

    @classmethod
    def defaults_for(cls, registry: list[DaemonProviderMeta] | tuple[DaemonProviderMeta, ...] | None = None) -> "DaemonSettings":
        base = list(registry) if registry else list(DEFAULT_DAEMON_REGISTRY)
        return cls(
            timeouts={m.id: float(m.default_timeout) for m in base},
            retries={m.id: int(m.default_retries) for m in base},
            lanes={m.id: (m.default_lane if m.default_lane in VALID_DAEMON_LANES else "fast") for m in base},
            proxy={m.id: ProviderProxy() for m in base},
        )


@dataclass(frozen=True)
class SettingsRow:
    kind: str  # "interval" | "timeout" | "retry" | "proxy"
    provider: str | None
    label: str
    range_text: str
    lane_id: str | None = None


def _lane_name(name):
    return _t(name) if name in ("快通道", "慢通道") else name


def settings_rows(
    registry: list[DaemonProviderMeta] | tuple[DaemonProviderMeta, ...] | None = None,
    settings: DaemonSettings | None = None,
) -> list[SettingsRow]:
    providers = list(registry) if registry else list(DEFAULT_DAEMON_REGISTRY)
    rows = [SettingsRow("interval", None, _tf("{0}周期", _lane_name(row["name"])), _t("1–120 分钟"), key)
            for key, row in (settings or DaemonSettings()).polling_lanes.items()]
    for meta in providers:
        rows.append(SettingsRow("timeout", meta.id, _tf("{0} 超时", _t(meta.display_name)), _t("5–180 秒")))
    for meta in providers:
        rows.append(SettingsRow("retry", meta.id, _tf("{0} 超时重试", _t(meta.display_name)), _t("0–3 次")))
    for meta in providers:
        rows.append(SettingsRow("proxy", meta.id, _tf("{0} 本地代理", _t(meta.display_name)), "127.0.0.1:1–65535"))
    return rows


def daemon_config_dir() -> Path:
    override = os.environ.get("AI_QUOTA_HOME", "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".config" / "ai-quota-hud"


def daemon_config_path() -> Path:
    return daemon_config_dir() / DAEMON_CONFIG_FILENAME


def _canonical_provider(raw: str, registry=None) -> str | None:
    key = raw.strip().casefold()
    if not _VALID_PROVIDER_ID_RE.fullmatch(key):
        return None
    providers = registry or DEFAULT_DAEMON_REGISTRY
    for provider in providers:
        if provider.id == key or key in provider.channel_ids:
            return provider.id
    matches = [p.id for p in providers if key in p.aliases]
    return matches[0] if len(matches) == 1 else key


def _channel_meta(row: dict) -> ChannelMeta | None:
    name = _text(row.get("name"))
    periods = {}
    values = _array(row.get("periods"))
    if not name or not 1 <= len(values) <= 8:
        return None
    for p in values:
        if not isinstance(p, dict):
            return None
        key, label = _text(p.get("id")), _text(p.get("label"), 6)
        if not _VALID_PROVIDER_ID_RE.fullmatch(key) or not label.isalnum() or label in periods or key in periods.values():
            return None
        periods[label] = key
    return ChannelMeta(name, periods, _text(row.get("symbol"), 1))


def parse_provider_registry(root: dict[str, Any] | None) -> list[DaemonProviderMeta]:
    if not isinstance(root, dict):
        return []
    base = {p.id: p for p in DEFAULT_DAEMON_REGISTRY}
    owners = {key: p.id for p in base.values() for key in (p.id, *p.channel_ids, *p.aliases)}
    result = []
    seen = set()
    for row in _array(root.get("provider_registry")):
        if not isinstance(row, dict):
            continue
        pid = _text(row.get("id"))
        if not _VALID_PROVIDER_ID_RE.fullmatch(pid) or pid in seen or owners.get(pid, pid) != pid:
            continue
        old = base.get(pid)
        fallback = list(old.channel_ids) if old and old.channel_ids else [pid]
        ids = tuple(dict.fromkeys(cid for cid in _array(row.get("channel_ids", fallback))[:16]
                                  if isinstance(cid, str) and _VALID_PROVIDER_ID_RE.fullmatch(cid)
                                  and owners.get(cid, pid) == pid))
        if not ids:
            continue
        seen.add(pid)
        owners.update(dict.fromkeys((pid, *ids), pid))
        aliases = _array(row.get("aliases", list(old.aliases) if old else []))
        channels = {}
        for ch in _array(row.get("channels")):
            if isinstance(ch, dict) and ch.get("id") in ids and (meta := _channel_meta(ch)):
                channels.setdefault(ch["id"], meta)
        cap_keys = ("quota_scope", "manage_mode", "isolation_verified", "supports_add_remove")
        capabilities_declared = any(k in row for k in cap_keys)
        raw_scope = row.get("quota_scope")
        quota_scope = raw_scope if raw_scope in ("single_only", "multi_isolated") else "single_only"
        raw_manage = row.get("manage_mode")
        manage_mode = "local_registry" if raw_manage in (None, "local_registry") else ""
        isolation_verified = (quota_scope == "multi_isolated") and (row.get("isolation_verified") is True)
        supports_add_remove = (quota_scope == "multi_isolated") and (row.get("supports_add_remove") is True)
        result.append(DaemonProviderMeta(
            id=pid, display_name=_text(row.get("display_name")) or (old.display_name if old else pid.title()),
            default_lane="slow" if row.get("default_lane") == "slow" else "fast",
            default_timeout=_tolerant_float(row.get("default_timeout"), DAEMON_TIMEOUT_RANGE, 15.0),
            default_retries=_tolerant_int(row.get("default_retries"), DAEMON_RETRY_RANGE, 0),
            aliases=tuple(a for a in aliases[:16] if isinstance(a, str) and _VALID_PROVIDER_ID_RE.fullmatch(a)
                          and owners.get(a, pid) == pid),
            channel_ids=ids, channels=channels,
            quota_scope=quota_scope, manage_mode=manage_mode,
            isolation_verified=isolation_verified, supports_add_remove=supports_add_remove,
            capabilities_declared=capabilities_declared,
        ))
    return result


def load_provider_registry(snapshot_path: Path | None = None) -> list[DaemonProviderMeta]:
    candidates: list[Path] = []
    if snapshot_path is not None:
        candidates.append(snapshot_path)
    candidates.append(daemon_config_dir() / DAEMON_SNAPSHOT_FILENAME)
    for path in candidates:
        root = _read_snapshot_root(path)
        parsed = parse_provider_registry(root)
        if parsed:
            return parsed
    return list(DEFAULT_DAEMON_REGISTRY)


def _tolerant_float(raw: Any, bounds: tuple[float, float], fallback: float) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return fallback
    return float(raw) if bounds[0] <= raw <= bounds[1] else fallback


def _tolerant_int(raw: Any, bounds: tuple[int, int], fallback: int) -> int:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return fallback
    if isinstance(raw, float) and not float(raw).is_integer():
        return fallback
    value = int(raw)
    return value if bounds[0] <= value <= bounds[1] else fallback


DEFAULT_DAEMON_REGISTRY: tuple[DaemonProviderMeta, ...] = ()


def _installed_registry() -> tuple[DaemonProviderMeta, ...]:
    path = Path(__file__).resolve().with_name("provider-registry.json")
    try:
        if path.is_file() and not path.is_symlink():
            return tuple(parse_provider_registry(json.loads(path.read_text(encoding="utf-8"))))
    except (OSError, ValueError):
        pass
    return ()


# Compatibility for the standalone script without a registry or companion files.
DEFAULT_DAEMON_REGISTRY = _installed_registry() or (
    DaemonProviderMeta("codex", "Codex"),
    DaemonProviderMeta("antigravity", "Antigravity", "slow", 45, 1, ("agy",), ("agy-gemini", "agy-claude")),
    DaemonProviderMeta("kimi", "Kimi", aliases=("kimi-code",)),
    DaemonProviderMeta("alibabatokenplan", "百炼", default_timeout=30, aliases=("bailian",)),
    DaemonProviderMeta("minimax", "MiniMax"),
    DaemonProviderMeta("workbuddy", "WorkBuddy", aliases=("codebuddy",)),
    DaemonProviderMeta("claude-code", "Claude Code"),
)

DAEMON_PROVIDERS = tuple((m.id, m.display_name) for m in DEFAULT_DAEMON_REGISTRY)

DEFAULT_DAEMON_TIMEOUTS: dict[str, float] = {
    m.id: m.default_timeout for m in DEFAULT_DAEMON_REGISTRY
}

DEFAULT_DAEMON_RETRIES: dict[str, int] = {
    m.id: m.default_retries for m in DEFAULT_DAEMON_REGISTRY
}

DEFAULT_DAEMON_LANES: dict[str, str] = {
    m.id: m.default_lane for m in DEFAULT_DAEMON_REGISTRY
}

DAEMON_BYTE_LIMIT = 256 * 1024
FORBIDDEN_PROXY_KEYS = frozenset({"host", "url", "socks", "auth"})
RESERVED_PROXY_KEYS = frozenset({"enabled", "port", "providers", "reset_radar"})


def _proxy_id(raw, registry):
    key = raw.strip().lower() if isinstance(raw, str) else ""
    if key in FORBIDDEN_PROXY_KEYS or key in RESERVED_PROXY_KEYS or not _VALID_PROVIDER_ID_RE.fullmatch(key):
        return None
    return _canonical_provider(key, registry)


def _valid_port(value):
    return type(value) is int and 1 <= value <= 65535


def _parse_port(text: str) -> int | None:
    if not text.isascii() or not text.isdigit():
        return None
    digits = text.lstrip("0")
    if 1 <= len(digits) <= 5 and _valid_port(port := int(digits)):
        return port
    return None


def parse_system_proxy_port(output: str) -> int | None:
    fields = {}
    for line in output.splitlines():
        key, _, value = line.partition(":")
        fields[key.strip()] = value.strip()
    for scheme in ("HTTPS", "HTTP"):
        if (fields.get(scheme + "Enable") == "1"
                and fields.get(scheme + "Proxy") in ("127.0.0.1", "localhost")):
            if port := _parse_port(fields.get(scheme + "Port", "")):
                return port
    return None


def detect_system_proxy_port() -> int | None:
    try:
        result = subprocess.run(
            ["/usr/sbin/scutil", "--proxy"], timeout=2, stdin=subprocess.DEVNULL,
            env=_clean_subprocess_env(), capture_output=True, text=True,
        )
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        return None
    return parse_system_proxy_port(result.stdout) if result.returncode == 0 else None


class _ProxyDocument:
    """Keep disk rows for the locked merge, including offline plugins and extensions."""

    def __init__(self, raw, registry):
        self.groups: dict[str, dict[str, dict]] = {}
        self.values: dict[str, ProviderProxy] = {}
        self.repairs: set[str] = set()
        self.needs_reset = False
        for key, entry in raw.items():
            if isinstance(key, str) and key.strip().lower() in FORBIDDEN_PROXY_KEYS:
                continue
            cid = _proxy_id(key, registry)
            if cid is None:
                self.needs_reset = True
                continue
            row = entry if isinstance(entry, dict) else {}
            self.groups.setdefault(cid, {})[key] = {
                k: v for k, v in row.items() if k.strip().lower() not in FORBIDDEN_PROXY_KEYS
            }
        for cid, group in self.groups.items():
            switches = [row.get("enabled") for row in group.values()]
            ports, primary = set(), set()
            for key, row in group.items():
                if "port" in row:
                    if not _valid_port(row["port"]):
                        self.repairs.add(cid)
                        continue
                    ports.add(row["port"])
                    if key.strip().lower() == cid:
                        primary.add(row["port"])
            # Only an unambiguously disabled group can be shown as off.
            enabled = not all(s is False for s in switches)
            port = min(primary or ports, default=7890)
            if enabled and any("port" not in row for row in group.values()):
                ports.add(7890)
            if not all(s is enabled for s in switches) or len(ports) > 1:
                self.repairs.add(cid)
            self.values[cid] = ProviderProxy(enabled, port)

    def warning(self, confirmed_ids=()):
        if self.needs_reset:
            return _t("代理配置含无效渠道，请恢复默认值")
        pending = self.repairs.difference(confirmed_ids)
        if pending:
            return _tf("请确认这些渠道的代理设置或恢复默认值：{0}", ", ".join(sorted(pending)))
        return None

    def merged(self, settings, base, registry, confirmed_ids, reset):
        def target(key):
            cid = _proxy_id(key, registry)
            if cid is None:
                raise DaemonConfigError(_t("无效的代理渠道"))
            return cid

        registered = {m.id for m in registry or DEFAULT_DAEMON_REGISTRY}
        edits = {}
        if not reset:
            confirmed = {target(k) for k in confirmed_ids}
            if warning := self.warning(confirmed):
                raise DaemonConfigError(warning)
            for key, value in settings.proxy.items():
                cid = target(key)
                if not isinstance(value, ProviderProxy) or type(value.enabled) is not bool or not _valid_port(value.port):
                    raise DaemonConfigError(_t("请检查代理开关和端口（1–65535）"))
                if cid in confirmed or value != base.proxy.get(cid):
                    if cid in edits and edits[cid] != value:
                        raise DaemonConfigError(_t("无效的代理渠道"))
                    edits[cid] = value
            if not confirmed.issubset(edits):
                raise DaemonConfigError(_t("无效的代理渠道"))

        result = {}
        for cid, group in self.groups.items():
            if cid not in registered and cid not in edits and cid not in self.repairs:
                result.update(group)
        for cid in registered | edits.keys():
            target(cid)
            group = self.groups.get(cid, {})
            row = {}
            # Prefer extensions on the canonical key regardless of JSON order.
            for key in sorted(group, key=lambda k: (k == cid, k)):
                row.update(group[key])
            value = ProviderProxy() if reset else edits.get(cid, self.values.get(cid, ProviderProxy()))
            result[cid] = dict(row, enabled=value.enabled, port=value.port)
        return result


def _read_daemon_document(path: Path) -> dict[str, Any]:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise DaemonConfigError(_tf("无法读取 {0}: {1}", path, exc)) from exc
    try:
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > DAEMON_BYTE_LIMIT:
                raise DaemonConfigError(_t("采集配置须为不超过 256 KiB 的普通文件"))
            data = handle.read(DAEMON_BYTE_LIMIT + 1)
            if len(data) != info.st_size:
                raise DaemonConfigError(_t("采集配置读取不完整，请重试"))
            raw = data.decode("utf-8")
    except (OSError, UnicodeError) as exc:
        raise DaemonConfigError(_tf("无法读取 {0}: {1}", path, exc)) from exc
    if not raw.strip():
        raise DaemonConfigError(_tf("{0} 为空文件，已保留原文件", path))
    try:
        def invalid_constant(value):
            raise ValueError(value)

        data = json.loads(raw, parse_constant=invalid_constant)
    except (ValueError, RecursionError) as exc:
        raise DaemonConfigError(_tf("{0} 不是合法 JSON，已保留原文件", path)) from exc
    if not isinstance(data, dict):
        raise DaemonConfigError(_tf("{0} 须为 JSON 对象，已保留原文件", path))
    if not isinstance(data.get("proxy", {}), dict):
        raise DaemonConfigError(_t("代理配置须为 JSON 对象，已保留原文件"))
    return data


def load_daemon_settings(
    path: Path | None = None,
    *,
    registry: list[DaemonProviderMeta] | tuple[DaemonProviderMeta, ...] | None = None,
) -> DaemonSettings:
    """Load effective settings; missing, partial or corrupt input falls back to defaults."""
    target = path or daemon_config_path()
    try:
        settings, _ = _decode_settings(_read_daemon_document(target), registry)
    except DaemonConfigError as exc:
        settings = DaemonSettings.defaults_for(registry)
        settings.warning = str(exc)
    settings.baseline = deepcopy(settings)
    return settings


def _decode_settings(doc, registry):
    settings = DaemonSettings.defaults_for(registry)
    rows = {}
    for row in _array(doc.get("polling_lanes")):
        if not isinstance(row, dict):
            continue
        key = row.get("id")
        name = row.get("name")
        if not isinstance(key, str) or not isinstance(name, str):
            continue
        key, name = key.strip().casefold(), name.strip()
        interval = _tolerant_float(row.get("interval_sec"), DAEMON_INTERVAL_RANGE, -1)
        if (_VALID_PROVIDER_ID_RE.fullmatch(key) and interval > 0
                and 1 <= len(name) <= 24 and name.isprintable()):
            rows.setdefault(key, dict(row, id=key, name=name, interval_sec=interval))
    if rows:
        settings.polling_lanes = rows
    else:
        for key, row in settings.polling_lanes.items():
            row["interval_sec"] = _tolerant_float(doc.get(key + "_interval_sec"),
                                                   DAEMON_INTERVAL_RANGE, row["interval_sec"])
    for pid, lane in settings.lanes.items():
        if lane not in settings.polling_lanes:
            settings.lanes[pid] = "fast" if "fast" in rows else next(iter(settings.polling_lanes))
    for field in ("timeouts", "retries", "lanes"):
        raw = doc.get("provider_" + field)
        values = getattr(settings, field)
        if not isinstance(raw, dict):
            continue
        for key in sorted(raw, key=lambda k: k in values):
            pid = _canonical_provider(key, registry)
            if pid not in values:
                continue
            value = raw[key]
            if field == "timeouts":
                values[pid] = _tolerant_float(value, DAEMON_TIMEOUT_RANGE, values[pid])
            elif field == "retries":
                values[pid] = _tolerant_int(value, DAEMON_RETRY_RANGE, values[pid])
            elif isinstance(value, str) and value.strip().casefold() in settings.polling_lanes:
                values[pid] = value.strip().casefold()
    proxy = _ProxyDocument(doc.get("proxy", {}), registry)
    settings.proxy.update(proxy.values)
    settings.warning = proxy.warning()
    return settings, proxy


@contextlib.contextmanager
def _daemon_config_lock(path: Path) -> Iterator[None]:
    """Exclusive flock on daemon-config.json.lock, shared with daemon and HUD."""
    lock_file = path.with_name(DAEMON_CONFIG_LOCK_FILENAME)
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_file, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            os.chmod(lock_file, 0o600)
        except OSError:
            pass
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            yield
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
    finally:
        os.close(fd)


def _atomic_write_json(path: Path, payload: dict[str, Any], *, limit: int | None = None) -> None:
    if limit is not None:
        data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        if len(data.encode("utf-8")) > limit:
            raise ValueError(_t("ui-preferences.json 超过 64 KiB，无法保存"))
    else:
        data = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    _atomic_write_text(path, data)


def _atomic_write_text(path: Path, data: str) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(data)
            handle.flush()
            os.fchmod(handle.fileno(), 0o600)
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def save_daemon_settings(
    settings: DaemonSettings,
    path: Path | None = None,
    *,
    registry: list[DaemonProviderMeta] | tuple[DaemonProviderMeta, ...] | None = None,
    reset: bool = False,
    confirmed_ids: set[str] | frozenset[str] = frozenset(),
) -> Path:
    """Compare with the loaded draft, then apply just those changes under the shared lock."""
    target = path or daemon_config_path()
    base = settings.baseline or DaemonSettings.defaults_for(registry)
    with _daemon_config_lock(target):
        doc = _read_daemon_document(target)
        latest, proxy = _decode_settings(doc, registry)
        doc["proxy"] = proxy.merged(settings, base, registry, confirmed_ids, reset)
        merged = DaemonSettings.defaults_for(registry) if reset else latest
        if reset:
            for key, row in merged.polling_lanes.items():
                merged.polling_lanes[key] = latest.polling_lanes.get(key, {}) | row
        elif settings.polling_lanes != base.polling_lanes:
            if latest.polling_lanes != base.polling_lanes:
                raise DaemonConfigError(_t("采集通道已变化，请重新打开设置"))
            for key, row in settings.polling_lanes.items():
                interval = _tolerant_float(row["interval_sec"], DAEMON_INTERVAL_RANGE, -1)
                if interval < 0 or key not in merged.polling_lanes:
                    raise DaemonConfigError(_t("通道或刷新周期无效"))
                merged.polling_lanes[key]["interval_sec"] = interval

        for field in ("timeouts", "retries", "lanes"):
            values = getattr(merged, field)
            if not reset:
                for key, value in getattr(settings, field).items():
                    if value == getattr(base, field).get(key):
                        continue
                    if field == "timeouts":
                        value = _tolerant_float(value, DAEMON_TIMEOUT_RANGE, -1)
                        if value < 0:
                            raise DaemonConfigError(_t("超时须为 5–180 秒"))
                    elif field == "retries":
                        value = _tolerant_int(value, DAEMON_RETRY_RANGE, -1)
                        if value < 0:
                            raise DaemonConfigError(_t("重试须为 0–3 次"))
                    elif value not in merged.polling_lanes:
                        raise DaemonConfigError(_t("目标通道不存在，请重新打开设置"))
                    values[key] = value
            raw = doc.get("provider_" + field)
            offline = {k: v for k, v in raw.items()
                       if _canonical_provider(k, registry) not in values} if isinstance(raw, dict) else {}
            if reset and field == "lanes":
                offline = {k: "slow" if str(v).strip().casefold() == "slow" else "fast"
                           for k, v in offline.items()}
            doc["provider_" + field] = offline | values
        doc["version"] = DAEMON_SCHEMA_VERSION
        doc["polling_lanes"] = list(merged.polling_lanes.values())
        for key in ("fast", "slow"):
            doc.pop(key + "_interval_sec", None)
            if key in merged.polling_lanes:
                doc[key + "_interval_sec"] = merged.polling_lanes[key]["interval_sec"]
        data = json.dumps(doc, ensure_ascii=False, indent=2) + "\n"
        if len(data.encode("utf-8")) > DAEMON_BYTE_LIMIT:
            raise DaemonConfigError(_t("采集配置须为不超过 256 KiB 的普通文件"))
        _atomic_write_text(target, data)
    return target


def toggle_provider_lane(settings: DaemonSettings, provider: str) -> str:
    ids = list(settings.polling_lanes)
    current = settings.lanes[provider]
    settings.lanes[provider] = ids[(ids.index(current) + 1) % len(ids)]
    return settings.lanes[provider]


def step_settings_value(settings: DaemonSettings, row: SettingsRow, direction: int) -> bool:
    """Apply one step to the selected row. Returns True when the value changed."""
    step = 1 if direction > 0 else -1
    if row.lane_id is not None:
        lane = settings.polling_lanes[row.lane_id]
        old = lane["interval_sec"]
        lane["interval_sec"] = min(120, max(1, round(old / 60) + step)) * 60
        return lane["interval_sec"] != old
    if row.provider is None:
        return False
    if row.kind == "timeout":
        current = settings.timeouts.get(row.provider, DEFAULT_DAEMON_TIMEOUTS.get(row.provider, 15.0))
        new_value = float(min(max(int(round(current)) + step * 5, 5), 180))
        changed = new_value != current
        settings.timeouts[row.provider] = new_value
        return changed
    if row.kind == "retry":
        current = settings.retries.get(row.provider, DEFAULT_DAEMON_RETRIES.get(row.provider, 0))
        new_value = int(min(max(int(current) + step, 0), 3))
        changed = new_value != current
        settings.retries[row.provider] = new_value
        return changed
    if row.kind == "proxy":
        proxy = settings.proxy[row.provider]
        old = proxy.port
        proxy.port = min(65535, max(1, old + step))
        return proxy.port != old
    return False


def settings_row_value(settings: DaemonSettings, row: SettingsRow, port_draft: tuple[str, str] | None = None) -> str:
    if row.lane_id is not None:
        seconds = settings.polling_lanes[row.lane_id]["interval_sec"]
        return _tf("{0} 分钟（{1}s）", f"{seconds / 60:g}", f"{seconds:g}")
    if row.provider is None:
        return "-"
    if row.kind == "timeout":
        value = settings.timeouts.get(row.provider, DEFAULT_DAEMON_TIMEOUTS.get(row.provider, 15.0))
        return f"{value:g}s"
    if row.kind == "proxy":
        proxy = settings.proxy[row.provider]
        state = _t("已开启") if proxy.enabled else _t("已关闭")
        port = port_draft[1] + "_" if port_draft and port_draft[0] == row.provider else str(proxy.port)
        return f"{state} 127.0.0.1:{port}"
    value = settings.retries.get(row.provider, DEFAULT_DAEMON_RETRIES.get(row.provider, 0))
    return _tf("{0} 次", int(value))


def build_settings_panel(
    settings: DaemonSettings,
    selected: int,
    error: str | None = None,
    *,
    port_draft: tuple[str, str] | None = None,
    registry: list[DaemonProviderMeta] | tuple[DaemonProviderMeta, ...] | None = None,
) -> Panel:
    providers = registry or DEFAULT_DAEMON_REGISTRY
    rows = settings_rows(providers, settings)
    lane_by_id = {m.id: settings.lanes.get(m.id, m.default_lane) for m in providers}
    table = Table(box=box.SIMPLE_HEAVY, expand=True, show_edge=False, pad_edge=False)
    table.add_column(Text(_t("项目")), style="bold", no_wrap=True)
    table.add_column(Text(_t("当前值")), justify="right", no_wrap=True)
    table.add_column(Text(_t("通道")), justify="center", ratio=1)
    table.add_column(Text(_t("可调范围")), justify="right", style="grey62", no_wrap=True)
    height = max(1, shutil.get_terminal_size().lines - 8)
    start = max(0, min(selected - height // 2, len(rows) - height))
    for index, row in enumerate(rows[start:start+height], start):
        style = "bold #38BDF8" if index == selected else ""
        marker = "▶ " if index == selected else "  "
        if row.lane_id is not None:
            names = [_t(p.display_name) for p in providers if lane_by_id[p.id] == row.lane_id]
            lane_cell = Text(_t("当前: ") + (" · ".join(names) or _t("无")), style="grey74")
        else:
            lane_id = lane_by_id[row.provider]
            lane_cell = Text(_lane_name(settings.polling_lanes[lane_id]["name"]), style="bold cyan")
        table.add_row(
            Text(marker + row.label, style=style),
            Text(settings_row_value(settings, row, port_draft), style=style),
            lane_cell,
            Text(row.range_text, style=style or "grey62"),
        )
    body: Any = table
    if error:
        body = Group(table, Text(error, style="bold #F87171"))
    return Panel(
        body,
        title=Text(_t("采集设置") + " · daemon-config.json"),
        title_align="left",
        border_style="grey42",
        padding=(0, 1),
    )


def build_settings_footer(status_msg: str | None = None, *, proxy: bool = False) -> Table:
    hints = Text()
    actions = (
        (_t("[l/空格]"), _t(" 代理开关  ")),
        ("[-/+]", _t(" 调端口  ")),
        ("[0-9/⌫]", _t(" 编辑  ")),
        ("\n[p]", _t(" 读取系统代理  ")),
        ("[Enter]", _t(" 确认  ")),
    ) if proxy else (
        ("[-/+]", _t(" 调整当前项  ")),
        (_t("[l/空格]"), _t(" 切换通道  ")),
    )
    for key, desc in (
        ("[↑/↓]", _t(" 选择行  ")),
        *actions,
        ("[r]", _t(" 恢复默认  ")),
        ("[s]", _t(" 返回主面板")),
    ):
        hints.append(key, style="bold cyan")
        hints.append(desc, style="grey74")
    pack = i18n.packs.get((i18n.code or "").lower())
    language = pack.display_name if pack else _t("跟随系统")
    if pack and i18n.selection == "system" and not os.getenv("AI_QUOTA_LANG"):
        language = _t("跟随系统") + " (" + language + ")"
    hints.append("\n[g]", style="bold cyan")
    hints.append(" " + _t("语言 / Language") + ": " + language, style="grey74")
    hints.append("  [G]", style="bold cyan")
    hints.append(" ★ " + _t("在 GitHub 点 Star"), style="grey74")
    grid = Table.grid(expand=True)
    grid.add_column(justify="left")
    if status_msg:
        grid.add_column(justify="right", no_wrap=True)
        grid.add_row(hints, Text(status_msg, style="bold #F2A626"))
    else:
        grid.add_row(hints)
    return grid


def build_settings_renderable(
    settings: DaemonSettings,
    selected: int,
    *,
    status_msg: str | None = None,
    error: str | None = None,
    port_draft: tuple[str, str] | None = None,
    registry: list[DaemonProviderMeta] | tuple[DaemonProviderMeta, ...] | None = None,
) -> Group:
    return Group(
        build_settings_panel(settings, selected, error=error, registry=registry, port_draft=port_draft),
        build_settings_footer(status_msg=status_msg, proxy=settings_rows(registry, settings)[selected].kind == "proxy"),
    )


def build_renderable(
    widget: WidgetSnapshot,
    ao: AOSnapshot,
    *,
    compact: bool = False,
    active_tab: int = 1,
    selected_role: str = "worker",
    status_msg: str | None = None,
    term_width: int = 108,
    editable: bool = False,
    now: datetime | None = None,
) -> Group:
    items: list[Any] = [
        build_header_panel(widget, ao, term_width),
        build_cards_grid(widget, ao, term_width=term_width, now=now),
    ]
    if not compact and ao.online:
        items.append(build_details_panel(ao, active_tab=active_tab, selected_role=selected_role))
    items.append(build_footer(status_msg=status_msg, online=ao.online, editable=editable,
                              accounts=any(ch.account_label for ch in widget.channels)))
    return Group(*items)


# ---------------------------------------------------------------------------
# Interactive controller & background workers
# ---------------------------------------------------------------------------


def _clean_subprocess_env() -> dict[str, str]:
    home = str(Path.home())
    env = os.environ.copy()
    env["HOME"] = home
    local_bin = str(Path.home() / ".local" / "bin")
    path_parts = [local_bin, "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
    existing = env.get("PATH", "")
    if existing:
        path_parts.append(existing)
    env["PATH"] = ":".join(dict.fromkeys(path_parts))
    env.setdefault("LANG", "en_US.UTF-8")
    return env


def _resolve_tool(name: str) -> str | None:
    candidate = Path.home() / ".local" / "bin" / name
    if candidate.exists() and os.access(candidate, os.X_OK):
        return str(candidate)
    return shutil.which(name)


def parse_stream_event(line: str) -> dict[str, Any] | None:
    """解析一行 `ao-quota-bridge refresh-now --stream` NDJSON；非事件行返回 None。"""
    text = (line or "").strip()
    if not text:
        return None
    try:
        obj = json.loads(text)
    except (ValueError, TypeError):
        return None
    if not isinstance(obj, dict) or not isinstance(obj.get("event"), str):
        return None
    return obj


def stream_progress_text(done: Any, total: Any) -> str:
    """状态栏进度文字：「刷新中 3/6…」；total 未知时「刷新中…」。"""
    try:
        total_i = int(total)
        done_i = int(done)
    except (TypeError, ValueError):
        return _t("刷新中…")
    if total_i <= 0:
        return _t("刷新中…")
    return _tf("刷新中 {0}/{1}…", done_i, total_i)


def read_key(fd: int, timeout: float) -> str | None:
    readable, _, _ = select.select([fd], [], [], max(0.0, timeout))
    if not readable:
        return None
    ch = os.read(fd, 1)
    if not ch:
        return None
    if ch == b"\x03":
        return "CTRL_C"
    if ch == b"\t":
        return "TAB"
    if ch == b"\x1b":
        # Check if this is an escape sequence (e.g. Shift-Tab \x1b[Z or arrows)
        more, _, _ = select.select([fd], [], [], 0.02)
        if not more:
            return "ESC"
        seq = os.read(fd, 16)
        if seq == b"[Z":
            return "TAB"
        if seq in (b"[A", b"OA"):
            return "UP"
        if seq in (b"[B", b"OB"):
            return "DOWN"
        return None
    try:
        return ch.decode("utf-8")
    except UnicodeDecodeError:
        return None


# Optional loopback plugin. The service owns every model and effort choice.
def load_pools(ao_url: str) -> dict | None:
    snapshot, _ = ao_endpoints(ao_url)
    if not re.fullmatch(r"http://(?:127\.0\.0\.1|localhost):\d+/v1/snapshot", snapshot):
        return None
    data = fetch_json_no_proxy(snapshot.removesuffix("snapshot") + "pools", timeout=1.5)
    if (data and data.get("ok") is True and isinstance(data.get("roles"), dict)
            and isinstance(data.get("channels"), list) and isinstance(data.get("model_capabilities"), dict)):
        return data
    return None


def save_pool(ao_url: str, change: dict) -> tuple[dict | None, str]:
    endpoint = ao_endpoints(ao_url)[0].removesuffix("snapshot") + "pools/update"
    request = urllib.request.Request(endpoint, data=json.dumps(change).encode(),
                                     headers={"Content-Type": "application/json"})
    try:
        try:
            with _NO_PROXY_OPENER.open(request, timeout=25) as response:
                result = json.load(response)
        except urllib.error.HTTPError as exc:
            if exc.code in (400, 503):
                with exc:
                    return None, public_text(json.load(exc).get("error")) or "提交失败"
            raise
        if result.get("ok") and isinstance(result.get("pools"), dict):
            return result["pools"], "已保存"
    except OSError as exc:
        if isinstance(exc, TimeoutError) or isinstance(getattr(exc, "reason", None), TimeoutError):
            return None, "保存请求超时，配置可能已写入，请刷新后核对"
    except (ValueError, AttributeError):
        pass
    return None, "未确认保存结果，请刷新后检查"


def binding_error(member: dict) -> str:
    if member.get("quota_scope") == "single_only":
        return "单账号来源不支持固定账号"
    if member.get("exec_scope") not in ("native_selectable", "isolated_exec"):
        return "仅查看，不能固定账号执行"
    if member.get("runtime_lock_basis") != "platform_native_lock" or member.get("runtime_lock_verified") is not True:
        return "尚未验证运行期全程锁定，不能固定账号"
    if member.get("exec_verified") is not True:
        return "账号执行能力未验证"
    if member.get("auth_state") in ("signed_out", "broken", "unauthorized", "auth_blocked", "account_missing"):
        return "账号缺失或认证异常"
    return ""


class PoolPanel:
    roles = PRIMARY_ROLES

    def __init__(self, data: dict, account_hints: dict[str, dict[str, LocalAccountHint]] | None = None):
        self.data = data
        self.account_hints = account_hints or {}
        self.role = self.available_roles[0]
        self.index = 0
        self.message = ""
        self.confirm_delete = False

    @property
    def available_roles(self) -> tuple[str, ...]:
        present = tuple(r for r in self.roles if r in (self.data.get("roles") or {}))
        return present or self.roles

    @property
    def rows(self) -> list[dict]:
        return self.data["roles"].get(self.role, [])

    @staticmethod
    def cycle(items, current):
        return items[(items.index(current) + 1) % len(items)] if current in items else items[0]

    def members(self, channel: str) -> dict[str, dict]:
        directory = self.data.get("channel_accounts")
        rows = _array(directory.get(channel)) if isinstance(directory, dict) else []
        return {key: row for row in rows if isinstance(row, dict)
                and (key := account_key(row.get("account_key"))) and key != "default"}

    def account_display(self, row: dict) -> tuple[str, str]:
        channel, raw = row["channel"], row.get("account") or "default"
        members = self.members(channel)
        automatic = raw == "default"
        key = _non_default_account_key(row.get("resolved_account") if automatic else raw) or (
            next((k for k, m in members.items() if m.get("is_default") is True), "") if automatic else ""
        )
        member = members.get(key, {})
        cap = self.data["model_capabilities"].get(channel, {}).get(row["model"], {})
        provider = _text(cap.get("quota_provider"))
        entries: list[dict[str, Any]] = []
        for m_key, m in members.items():
            m_buckets = m.get("buckets")
            m_bucket = m_buckets.get(provider) if (provider and isinstance(m_buckets, dict)) else None
            paired = isinstance(m_bucket, dict) and m_bucket.get("paired") is True
            qkey = (_clean_quota_account_key(row.get("quota_account_key")) if (m_key == key and "quota_account_key" in row)
                    else _clean_quota_account_key(m.get("quota_account_key"))) if paired else ""
            hint = _match_local_hint(self.account_hints, channel=channel, quota_account_key=qkey) if qkey else None
            dtag = hint.domain_tag if hint else ""
            entries.append({
                "key": m_key, "domain_tag": dtag, "is_default": m.get("is_default") is True,
                "alias": _clean_readable_label(m.get("alias") or m.get("account_alias"), domain_tag=dtag) or (hint.alias if hint else ""),
                "email_prefix": hint.email_prefix if hint else "",
                "org_name": _clean_readable_label(m.get("org_name"), domain_tag=dtag) or (hint.org_name if hint else ""),
            })
        missing: dict[str, dict[str, Any]] = {}
        for role_rows in self.data.get("roles", {}).values():
            for r in (role_rows if isinstance(role_rows, list) else ()):
                if not isinstance(r, dict) or r.get("channel") != channel:
                    continue
                r_raw = r.get("account") or "default"
                r_key = _non_default_account_key(r.get("resolved_account") if r_raw == "default" else r_raw)
                if not r_key or r_key in members:
                    continue
                cur = missing.setdefault(r_key, {"key": r_key, "alias": "", "email_prefix": "", "org_name": "", "is_default": False})
                cur["alias"] = cur["alias"] or _clean_readable_label(r.get("account_alias") or r.get("alias"))
                cur["org_name"] = cur["org_name"] or _clean_readable_label(r.get("org_name"))
        entries.extend(missing.values())
        label = _display_account(_resolve_account_display_labels(entries).get(key, "")) if key else ""
        if automatic:
            label = _t("自动") + ("→" + label if label else "")
        buckets = member.get("buckets")
        bucket = buckets.get(provider) if (provider and isinstance(buckets, dict)) else None
        pct = bucket.get("remaining_pct") if isinstance(bucket, dict) else None
        quota = format_percent(pct).strip() if type(pct) in (float, int) and 0 <= pct <= 100 else _t("未知")
        return label or _t("账号缺失"), quota

    def next_account(self, row: dict, copy: bool) -> str | None:
        if "channel_accounts" not in self.data:
            self.message = "当前桥接版本不支持账号选择"
            return None
        members = self.members(row["channel"])
        current = row.get("account") or "default"
        choices = ["default", *(k for k, member in members.items() if not binding_error(member))]
        if len(choices) == 1 and (current == "default" or copy):
            self.message = next((binding_error(m) for m in members.values()), "没有可执行账号")
            return None
        occupied = {r.get("account") or "default" for r in self.rows
                    if r["enabled"] and row["enabled"] and r["channel"] == row["channel"]
                    and r["model"] == row["model"]}
        if copy:
            occupied.update(("default", row.get("resolved_account")))
        start = choices.index(current) + 1 if current in choices else 0
        for key in choices[start:] + choices[:start]:
            if key != current and key not in occupied:
                return key
        self.message = "没有其他可用账号，不能重复启用相同配置"
        return None

    def preview_error(self, ao: AOSnapshot) -> str:
        if ao.snapshot_error in ("snapshot_unavailable", "snapshot_stale"):
            return "路由快照暂不可用或已过期，请稍后重试（未保存）"
        if not ao.snapshot_error and not ao.pools_path and ao.rotation_error == "timeout":
            return "路由预览刷新超时，暂无法核对来源，请稍后重试（未保存）"
        return ""

    def source_matches(self, ao: AOSnapshot) -> bool:
        if not ao.online or ao.pools_source_mismatch or ao.snapshot_error or ao.rotation_error:
            return False
        if ao.pools_path:
            return ao.pools_path == self.data.get("pools_path")
        # Only legacy single-account bridges omit source metadata on both endpoints.
        return not ao.pools_revision and "pools_path" not in self.data and "channel_accounts" not in self.data

    def handle(self, key: str, url: str) -> bool:
        confirm, self.confirm_delete = self.confirm_delete, False
        self.message = ""
        if key in ("[", "]"):
            step = 1 if key == "]" else -1
            roles = self.available_roles
            self.role = roles[(roles.index(self.role) + step) % len(roles)]
            self.index = 0
            return True
        if not self.rows:
            return True
        if key in ("UP", "k", "DOWN", "j"):
            self.index = (self.index + (1 if key in ("DOWN", "j") else -1)) % len(self.rows)
            return True
        row = self.rows[self.index]
        change = dict(role=self.role, action="update", index=row["index"], revision=self.data.get("revision"))
        if key in ("a", "A"):
            account = self.next_account(row, copy=key == "A")
            if not account:
                return True
            change["account"] = account
            if key == "A":
                del change["index"]
                change.update(action="add", **{field: row.get(field) for field in
                              ("channel", "model", "weight", "enabled", "effort", "fast")})
        elif key == "d":
            if not confirm:
                self.confirm_delete = True
                self.message = "再按 d 删除当前行，其他键取消"
                return True
            change["action"] = "delete"
        elif key == "e":
            efforts = row["allowed_efforts"]
            if row["effort_mode"] == "none" or not efforts:
                self.message = row["effort_hint"]
                return True
            change["effort"] = self.cycle(efforts, row.get("effort"))
        elif key == " ":
            change["enabled"] = not row["enabled"]
        elif key in ("-", "+"):
            change["weight"] = min(10, max(0.5, row["weight"] + (0.5 if key == "+" else -0.5)))
            if change["weight"] == row["weight"]:
                self.message = "已到权重边界"
                return True
        elif key == "f":
            if not row["supports_fast"]:
                self.message = row.get("effort_hint") or "该模型不支持 Fast"
                return True
            change["fast"] = not row["fast"]
        elif key in ("c", "n"):
            channels = {item["channel"]: item["models"] for item in self.data["channels"] if item["models"]}
            channel = row["channel"]
            if key == "c" and channels:
                channel = self.cycle(list(channels), channel)
            models = channels.get(channel, [])
            if not models or (key == "c" and channel == row["channel"]) or (key == "n" and len(models) == 1):
                self.message = "暂无其他可选项"
                return True
            model = models[0] if key == "c" else self.cycle(models, row["model"])
            cap = self.data["model_capabilities"][channel][model]
            options = cap["allowed_efforts"]
            change.update(channel=channel, model=model, fast=False)
            if options and cap["effort_mode"] != "none":
                change["effort"] = row.get("effort") if row.get("effort") in options else options[0]
        else:
            return True
        if not change["revision"]:
            self.message = "缺少模型池版本，请重新打开"
            return True
        account = change.get("account", row.get("account")) or "default"
        if account != "default" and change["action"] != "delete" and change.get("enabled") is not False:
            if change.get("channel", row["channel"]) != row["channel"]:
                self.message = "固定账号不可跨来源，请先切回自动"
                return True
            member = self.members(row["channel"]).get(account_key(account))
            self.message = binding_error(member) if member else "固定账号已不可用"
            if self.message:
                return True
        old_path = self.data.get("pools_path")
        latest = load_pools(url)
        preview = parse_ao_snapshot(fetch_json_no_proxy(ao_endpoints(url)[0]))
        if (not latest or not self.source_matches(preview) or latest.get("pools_path") != old_path
                or (not old_path and "channel_accounts" in latest)):
            self.message = "预览和编辑配置来源不一致，无法保存"
            if latest and latest.get("pools_path") == old_path:
                self.message = self.preview_error(preview) or self.message
            return False
        if latest.get("revision") != change["revision"] or (
            preview.pools_revision and preview.pools_revision != change["revision"]
        ):
            self.message = "模型池版本已变更，请刷新后重试"
            return False
        if old_path:
            change["pools_path"] = old_path
        data, self.message = save_pool(url, change)
        self.data = data or load_pools(url)
        if self.data and old_path and self.data.get("pools_path") != old_path:
            self.message = "模型池配置来源不一致，无法确认保存"
            return False
        if data and "account" in change:
            index = len(self.rows) - 1 if change["action"] == "add" else row["index"]
            saved = next((r for r in self.rows if r["index"] == index), None)
            if (not saved or (saved.get("account") or "default") != account
                    or saved["model"] != row["model"] or saved["channel"] != row["channel"]):
                self.message = "账号回读不一致，无法确认保存"
            elif change["action"] == "add":
                self.index = len(self.rows) - 1
        if not self.data:
            return False
        self.index = min(self.index, max(0, len(self.rows) - 1))
        return True

    def render(self) -> Group:
        table = Table.grid(expand=True, padding=(0, 1))
        show_accounts = bool(self.data.get("channel_accounts")) or any(r.get("account") for r in self.rows)
        columns = [("status", "状态"), ("source", "来源"), ("model", "模型")]
        if show_accounts:
            columns.extend([("account", "账号"), ("remaining", "余量")])
        columns.extend([("strength", "强度"), ("weight", "权重"), ("fast", "Fast")])
        ratios = {"model": 4, "account": 5, "source": 3}
        for column_id, _ in columns:
            table.add_column(ratio=ratios.get(column_id), no_wrap=True, overflow="ellipsis")
        table.add_row(*(Text(_t(name)) for _, name in columns), style="bold cyan")
        height = max(1, shutil.get_terminal_size().lines - 9)
        start = max(0, self.index - height + 1)
        for i, row in enumerate(self.rows[start:start + height], start):
            style = "reverse" if i == self.index else ("" if row["enabled"] else "dim")
            table.add_row(Text(("› " if i == self.index else "  ") + (_t("启用") if row["enabled"] else _t("停用"))),
                          Text(row["channel"]), Text(row["model"]),
                          *(map(Text, self.account_display(row)) if show_accounts else ()),
                          Text(row.get("effort") or "—"),
                          f'{row["weight"]:g}', Text(_t("开") if row["fast"] else _t("关")) if row["supports_fast"] else "—",
                          style=style)
        tabs = "  ".join(f"[{role_display_name(r)}]" if r == self.role else role_display_name(r)
                         for r in self.available_roles)
        return Group(
            Panel(table, title=Text(_tf("模型池配置 · {0} · {1}", tabs, len(self.rows))), border_style="cyan"),
            Text(_t(self.message) if self.message else (_t("即时保存") if self.rows else _t("暂无候选")), style="yellow"),
            Text(_t("[ / ] 角色   ↑↓ 或 j/k 选择   空格 启停   -/+ 权重   e 思考强度")),
            Text(_t("c 来源   n 模型   f Fast   d 删除   m / Esc / q 返回")),
            *([Text(_t("a 切换账号   A 复制为异号行"), style="cyan")] if show_accounts else []),
        )


class AccountPanel:
    def __init__(self, channel: ChannelQuota):
        self.channel_id = channel.id
        self.key = channel.selected_key
        self.message = ""

    def render(self, widget: WidgetSnapshot, status: str | None) -> Group:
        ch = next((c for c in widget.channels if c.id == self.channel_id), None)
        if ch is None:
            return Group(Text(_t("渠道已移除 · Esc 返回"), style="yellow"))
        table = Table.grid(expand=True, padding=(0, 1))
        for ratio in (3, 2):
            table.add_column(ratio=ratio, no_wrap=True, overflow="ellipsis")
        table.add_column(ratio=3, overflow="fold")
        table.add_row(Text(_t("账号 / 组织")), Text(_t("标识")), Text(_t("余量")), style="bold cyan")
        rows = ch.accounts
        index = next((i for i, r in enumerate(rows) if r.key == self.key), -1)
        position = f"{index + 1}/{len(rows)}" if index >= 0 else _tf("{0} 项", len(rows))
        height = max(1, shutil.get_terminal_size().lines - 8)
        start = max(0, index - height + 1)
        for row in rows[start:start + height]:
            prefix = "● " if row.key == ch.selected_key else "  "
            row_iso_blocked = row.iso_blocked(ch.channel_isolation_unverified)
            row_blocked = row_iso_blocked or not row.identity_verified
            quota = [] if row_blocked else [
                f"{_period(g.period, g.period_id, True)} {format_percent(g.remaining).strip()}" for g in row.gauges
            ]
            credits = _display_credits(row.credits) if row.credits and not row_blocked else None
            row_state = row.badge or (
                "隔离未证" if row_iso_blocked else ("已就绪" if row.identity_verified else "待校验")
            )
            info = [_t(row_state), _t("陈旧") if row.stale else "", *quota, credits]
            table.add_row(Text(prefix + _display_account(row.label)), Text(row.key), Text("  ".join(filter(None, info))),
                          style="reverse" if row.key == self.key else "")
        mode_label = _account_mode_label(ch)
        title_parts = [_tf("账号 · {0} · {1}", _t(ch.name), ch.id), *([mode_label] if mode_label else []), _t("本地视图"), position]
        acct = _display_account(ch.account_label) if ch.selected_key else _t(ch.account_label)
        return Group(
            Panel(table, title=Text(" · ".join(title_parts)), border_style="cyan"),
            Text(_t(self.message) if self.message else status or _tf("当前显示  {0}", acct or ch.selected_key), style="yellow"),
            Text(_tf("[ / ] 渠道   ↑↓ 或 j/k 选择   {0}   r 更新此账号   Esc 返回", _t("Enter 设为显示"))),
        )


class TUIController:
    def __init__(
        self,
        snapshot_path: Path,
        ao_url: str,
        interval: float,
        compact: bool,
        manual_snapshot_path: Path | None = None,
    ) -> None:
        self.snapshot_path = snapshot_path
        self.manual_snapshot_path = manual_snapshot_path
        self.ao_url = ao_url
        self.interval = max(0.5, interval)
        self.compact = compact
        self.active_tab = 1
        self.selected_role = "worker"

        self.lock = threading.Lock()
        self.wake_event = threading.Event()
        self.stop_event = threading.Event()

        # The sidecar clock starts before the first bridge request so a boundary crossed while
        # that request is in flight is still detected right after it lands.
        self.radar_signature = reset_radar_signature()
        self.radar: ResetRadar | None = read_reset_radar()
        init_started_at = datetime.now(timezone.utc)
        self.radar_mark: datetime | None = init_started_at
        self.account_hints = load_local_account_hints(snapshot_path)
        self.widget, self.ao = load_all_data(
            snapshot_path,
            ao_url,
            manual_snapshot_path=manual_snapshot_path,
            account_hints=self.account_hints,
        )
        self.auto_refresh_enabled = (self.widget.auto_refresh_enabled if self.widget.auto_refresh_enabled is not None
                                     else self.ao.auto_refresh_enabled)
        self.probing = False
        self.probe_progress: str | None = None
        self.toggling = False
        self.status_msg: str | None = None
        self.status_expires_at: float = 0.0
        # Reset radar: bypass bridge re-pull request (sidecar cache and clock live above).
        self.force_ao_refresh = False
        self._handled_boundary: datetime | None = None

        self.pools = load_pools(ao_url) if self.ao.online else None
        self.pool_panel: PoolPanel | None = None
        self.account_panel: AccountPanel | None = None
        self.settings_open = False
        self.settings_row = 0
        self.settings_status: str | None = None
        self.settings_error: str | None = None
        self.port_draft: tuple[str, str] | None = None
        self.confirmed_ids: set[str] = set()
        self.settings_providers: list[DaemonProviderMeta] = load_provider_registry(snapshot_path)
        self.settings = load_daemon_settings(registry=self.settings_providers)
        self.radar_tick()  # catch a boundary crossed or a sidecar change during the first load

    def set_status(self, msg: str | None, ttl: float | None = 3.0) -> None:
        with self.lock:
            self.status_msg = msg
            self.status_expires_at = (time.monotonic() + ttl) if (msg and ttl) else 0.0
        self.wake_event.set()

    def set_probe_progress(self, text: str | None) -> None:
        with self.lock:
            self.probe_progress = text
        self.wake_event.set()

    def current_status(self) -> str | None:
        with self.lock:
            if self.probing:
                return self.probe_progress or _t("探测中...")
            if self.toggling:
                return _t("切换自动刷新中...")
            if self.status_msg and self.status_expires_at and time.monotonic() > self.status_expires_at:
                self.status_msg = None
                self.status_expires_at = 0.0
            return self.status_msg

    def radar_tick(self, now: datetime | None = None) -> None:
        """1s throttled sidecar check (runs while auto-refresh is paused too): re-read the sidecar on
        signature change, mask expired surge in memory and request a bridge re-pull past --interval."""
        now = now or datetime.now(timezone.utc)
        signature = reset_radar_signature()
        changed = False
        if signature != self.radar_signature:
            self.radar_signature = signature
            radar = read_reset_radar(now=now)
            if radar != self.radar:
                self.radar = radar
                self.radar_mark = now
                changed = True
        with self.lock:
            ao = self.ao
        masked = mask_expired_ao_surge(ao, now, radar=self.radar)
        if masked != ao:
            with self.lock:
                if self.ao is ao:
                    self.ao = masked
                else:
                    masked = self.ao
            pools = [ao.candidates] + [p.candidates for p in ao.rotation_roles.values()]
            if any(c.pacing and c.pacing.surge_24h for pool in pools for c in pool):
                changed = True
        # Silent clock crossings: sidecar expiry, a target passing, or a target entering its 24h
        # window. Computed from the local sidecar; a bridge-reported boundary only caps it further.
        local = self.radar.next_boundary(self.radar_mark) if self.radar and self.radar.valid_at(now) else None
        if local and now >= local:
            self.radar_mark = now
            changed = True
        reported = ao.radar_next_boundary_ts
        if reported and now >= reported and self._handled_boundary != reported:
            self._handled_boundary = reported
            changed = True
        if changed:
            self.force_ao_refresh = True
            self.wake_event.set()

    def take_ao_refresh_request(self) -> bool:
        with self.lock:
            pending = self.force_ao_refresh
            self.force_ao_refresh = False
        return pending

    def refresh_data(self) -> None:
        hints = load_local_account_hints(self.snapshot_path)
        w, a = load_all_data(
            self.snapshot_path,
            self.ao_url,
            manual_snapshot_path=self.manual_snapshot_path,
            account_hints=hints,
        )
        pools = load_pools(self.ao_url) if a.online else None
        # A reply computed before a radar boundary may land after it: mask on arrival so a late
        # early-window 200 never rewrites the surge that was already withdrawn, then re-pull once.
        arrival_now = datetime.now(timezone.utc)
        candidate_pools = [a.candidates] + [p.candidates for p in a.rotation_roles.values()]
        has_surge = any(c.pacing and c.pacing.surge_24h for pool in candidate_pools for c in pool)
        radar_changed = False
        with self.lock:
            if has_surge:
                signature = reset_radar_signature()
                if signature != self.radar_signature:
                    self.radar_signature = signature
                    new_radar = read_reset_radar(now=arrival_now)
                    if new_radar != self.radar:
                        self.radar = new_radar
                        self.radar_mark = arrival_now
                        radar_changed = True
            radar = self.radar
        start_ts = a.ao_fetched_at or arrival_now
        masked_at_start = mask_expired_ao_surge(a, start_ts, radar=radar)
        masked_a = mask_expired_ao_surge(a, arrival_now, radar=radar)
        late = masked_a != masked_at_start
        with self.lock:
            self.account_hints = hints
            self.pools = pools
            if pools is None:
                self.pool_panel = None
            elif self.pool_panel is not None:
                self.pool_panel.account_hints = hints
            self.widget = w
            self.ao = masked_a
            if late or radar_changed:
                self.force_ao_refresh = True
            if w.auto_refresh_enabled is not None and not self.toggling:
                self.auto_refresh_enabled = w.auto_refresh_enabled
            elif a.online and not self.toggling:
                self.auto_refresh_enabled = a.auto_refresh_enabled
        self.wake_event.set()

    def _run_refresh_now_stream(self, bridge: str) -> tuple[bool, str]:
        """调用 refresh-now --stream，逐行读 NDJSON；每完成一家立即刷新画面。"""
        proc = subprocess.Popen(
            [str(bridge), "refresh-now", "--stream"],
            env=_clean_subprocess_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            bufsize=1,
        )
        watchdog = threading.Timer(60.0, proc.kill)
        watchdog.daemon = True
        watchdog.start()
        ok = False
        detail = ""
        done_seen = False
        total = completed = 0
        try:
            stream = proc.stdout
            if stream is not None:
                for line in stream:
                    event = parse_stream_event(line)
                    if not event:
                        continue
                    kind = event.get("event")
                    if kind == "start":
                        total = len(event.get("providers") or [])
                        self.set_probe_progress(
                            stream_progress_text(event.get("done", 0), event.get("total", total))
                        )
                    elif kind == "provider":
                        completed += 1
                        self.set_probe_progress(
                            stream_progress_text(event.get("done", completed), event.get("total", total))
                        )
                        self.refresh_data()
                    elif kind == "ao_pool_fast":
                        self.refresh_data()
                    elif kind == "done":
                        done_seen = True
                        ok = bool(event.get("ok", "channels" in event))
                        if event.get("busy"):
                            detail = _t("刷新进行中")
            proc.wait(timeout=5)
            if not done_seen:
                ok = proc.returncode == 0
                detail = _t("refresh-now 超时") if proc.returncode == -9 else _tf("refresh-now 退出码 {0}", proc.returncode)
        except OSError as exc:
            detail = _tf("refresh-now 失败: {0}", exc.strerror or 'error')
        finally:
            watchdog.cancel()
            if proc.stdout is not None:
                try:
                    proc.stdout.close()
                except OSError:
                    pass
            if proc.poll() is None:
                proc.kill()
        return ok, detail

    def refresh_account(self, cid: str, key: str) -> None:
        with self.lock:
            if self.probing:
                return
            self.probing = True
            self.probe_progress = _tf("更新中 · {0} · {1}", cid, key)

        def worker() -> None:
            message = _t("账号更新失败")
            try:
                daemon = Path.home() / ".local/bin/ai-quota-daemon"
                result = subprocess.run(
                    [str(daemon), "refresh-now", "--provider", cid, "--account", key, "--json"],
                    env=_clean_subprocess_env(), stdin=subprocess.DEVNULL,
                    capture_output=True, text=True, timeout=90, check=True,
                )
                root = json.loads(result.stdout)
                if isinstance(root, dict) and root.get("schema_version") == 2 and isinstance(root.get("channels"), list):
                    hints = load_local_account_hints(self.snapshot_path)
                    widget = parse_widget_snapshot(root, account_hints=hints)
                    channel = next((ch for ch in widget.channels if ch.id == cid), None)
                    if channel:
                        with self.lock:
                            self.account_hints = hints
                            self.widget = widget
                        target = next((row for row in channel.accounts if row.key == key), None)
                        if target:
                            message = f"{cid} · {key} · " + (_t(target.badge) if target.badge else _t("已更新"))
                        elif not channel.selected_key and channel.account_label:
                            message = _t(channel.account_label)
                        else:
                            message = _t("更新失败，未返回所选账号")
            except subprocess.TimeoutExpired:
                message = _t("账号更新超时")
            except (OSError, subprocess.CalledProcessError, ValueError):
                pass
            finally:
                self.set_status(message)
                with self.lock:
                    self.probing = False
                    self.probe_progress = None
                self.wake_event.set()

        threading.Thread(target=worker, daemon=True).start()

    def trigger_probe_all(self) -> None:
        with self.lock:
            if self.probing:
                return
            self.probing = True
            self.probe_progress = None
        self.wake_event.set()

        def worker() -> None:
            try:
                ok = False
                detail = ""
                daemon = Path.home() / ".local/bin/ai-quota-daemon"
                use_daemon = os.access(daemon, os.X_OK)
                tool_path = daemon if use_daemon else daemon.with_name("ao-quota-bridge")
                if os.access(tool_path, os.X_OK):
                    ok, detail = self._run_refresh_now_stream(str(tool_path))
                if not ok and not use_daemon:
                    tool = _resolve_tool("ao-pool")
                    if not tool:
                        self.set_status(detail or _t("未找到 ao-pool"), ttl=4.0)
                        return
                    res = subprocess.run(
                        [tool, "quota", "--refresh"],
                        env=_clean_subprocess_env(),
                        stdin=subprocess.DEVNULL,
                        capture_output=True,
                        text=True,
                        timeout=90,
                    )
                    ok = res.returncode == 0
                    detail = _tf("探测退出码 {0}", res.returncode)
                self.refresh_data()
                if ok:
                    self.set_status(_t("全渠道探测完成"), ttl=3.0)
                else:
                    self.set_status(detail, ttl=4.0)
            except subprocess.TimeoutExpired:
                self.set_status(_t("探测超时"), ttl=4.0)
            except OSError as exc:
                self.set_status(_tf("探测失败: {0}", exc.strerror or 'error'), ttl=4.0)
            finally:
                with self.lock:
                    self.probing = False
                self.wake_event.set()

        threading.Thread(target=worker, daemon=True).start()

    def trigger_toggle_auto_refresh(self) -> None:
        with self.lock:
            if self.toggling:
                return
            self.toggling = True
            target_enabled = not self.auto_refresh_enabled
        self.wake_event.set()

        def worker() -> None:
            try:
                daemon = Path.home() / ".local/bin/ai-quota-daemon"
                bridge = daemon if os.access(daemon, os.X_OK) else daemon.with_name("ao-quota-bridge")
                if not bridge.exists():
                    self.set_status(_t("未找到 ao-quota-bridge"), ttl=4.0)
                    return
                mode = "on" if target_enabled else "off"
                res = subprocess.run(
                    [str(bridge), "auto-refresh", mode],
                    env=_clean_subprocess_env(),
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=20,
                )
                if res.returncode == 0:
                    with self.lock:
                        self.auto_refresh_enabled = target_enabled
                    self.refresh_data()
                    self.set_status(
                        _t("已开启自动刷新") if target_enabled else _t("已暂停自动刷新"),
                        ttl=3.0,
                    )
                else:
                    self.refresh_data()
                    self.set_status(_tf("切换失败 ({0})", res.returncode), ttl=4.0)
            except subprocess.TimeoutExpired:
                self.set_status(_t("切换超时"), ttl=4.0)
            except OSError as exc:
                self.set_status(_tf("切换失败: {0}", exc.strerror or 'error'), ttl=4.0)
            finally:
                with self.lock:
                    self.toggling = False
                self.wake_event.set()

        threading.Thread(target=worker, daemon=True).start()

    def handle_account_key(self, panel: AccountPanel, key: str) -> bool:
        if key == "CTRL_C":
            return False
        channels = [ch for ch in self.widget.channels if ch.account_label]
        if key in ("a", "ESC", "q") or not channels:
            self.account_panel = None
            return True
        panel.message = ""
        i = next((i for i, ch in enumerate(channels) if ch.id == panel.channel_id), -1)
        if key in ("[", "]"):
            ch = channels[(i + (1 if key == "]" else -1)) % len(channels)]
            self.account_panel = AccountPanel(ch)
            return True
        if i < 0:
            return True
        ch = channels[i]
        keys = [row.key for row in ch.accounts]
        if keys and key in ("UP", "k", "DOWN", "j"):
            step = 1 if key in ("DOWN", "j") else -1
            pos = keys.index(panel.key) if panel.key in keys else (-1 if step == 1 else 0)
            panel.key = keys[(pos + step) % len(keys)]
        elif panel.key not in keys:
            panel.message = "请重新选择账号"
        elif key == "r":
            self.refresh_account(ch.id, panel.key)
        elif key in ("\r", "\n", "ENTER"):
            try:
                target = view_selection_path(ch.id)
                _ensure_local_view_dir(target)
                _atomic_write_json(target,
                                   dict(version=1, account_key=panel.key,
                                        updated_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")))
            except OSError:
                panel.message = "无法保存查看选择"
                return True
            self.account_panel = None
            self.widget = load_widget_snapshot(self.snapshot_path, self.manual_snapshot_path)
        return True

    def handle_key(self, key: str) -> bool:
        """Handles one keypress. Returns False when the TUI should exit."""
        if self.settings_open:
            return self._handle_settings_key(key)
        panel = self.pool_panel
        if panel is not None:
            if key == "CTRL_C":
                return False
            if key in ("m", "ESC", "q"):
                self.pool_panel = None
                self.refresh_data()
            elif not panel.source_matches(self.ao):
                self.pool_panel = None
                self.set_status(_t(panel.preview_error(self.ao) or "预览和编辑配置来源不一致，无法编辑"))
            elif not panel.handle(key, self.ao_url):
                self.pool_panel = None
                self.pools = None
                self.set_status(_t(panel.message))
            return True
        if self.account_panel is not None:
            return self.handle_account_key(self.account_panel, key)
        if key == "a":
            channel = next((ch for ch in self.widget.channels if ch.account_label), None)
            if channel:
                self.account_panel = AccountPanel(channel)
            return True
        if key == "m" and self.pools:
            panel = PoolPanel(self.pools, account_hints=self.account_hints)
            if not panel.source_matches(self.ao):
                self.set_status(_t(panel.preview_error(self.ao) or "预览和编辑配置来源不一致，无法编辑"))
                return True
            self.pool_panel = panel
            if self.ao.pools_revision and self.ao.pools_revision != self.pools.get("revision"):
                self.pool_panel.message = "路由预览版本与当前配置不同，请刷新核对"
            return True
        if key == "s":
            self.open_settings()
            return True
        if key in {"q", "ESC", "CTRL_C"}:
            return False
        if key == "v":
            with self.lock:
                self.compact = not self.compact
            self.wake_event.set()
        elif key == "TAB":
            with self.lock:
                self.active_tab = 2 if self.active_tab == 1 else 1
            self.wake_event.set()
        elif key == "1":
            with self.lock:
                self.active_tab = 1
                self.compact = False
            self.wake_event.set()
        elif key == "2":
            with self.lock:
                self.active_tab = 2
                self.compact = False
            self.wake_event.set()
        elif key in {"[", "]", "/"}:
            step = -1 if key == "[" else 1
            with self.lock:
                self.selected_role = cycle_role(self.selected_role, self.ao, step)
                self.active_tab = 1
                self.compact = False
            self.wake_event.set()
        elif key in {",", ".", "<", ">"}:
            self.cycle_account_view(1 if key in {".", ">"} else -1)
        elif key == "r":
            self.set_status(_t("刷新中..."), ttl=1.5)
            threading.Thread(target=self._manual_refresh_worker, daemon=True).start()
        elif key == "R":
            self.trigger_probe_all()
        elif key == "p":
            self.trigger_toggle_auto_refresh()
        return True

    def cycle_account_view(self, step: int) -> None:
        def _switchable(ch: ChannelQuota) -> bool:
            keys = [r.key for r in ch.accounts]
            return not ch.channel_isolation_unverified and len(keys) >= 2 and bool(ch.selected_key) and ch.selected_key in keys

        def _default_account_key(ch: ChannelQuota) -> str:
            keys = [r.key for r in ch.accounts]
            return ch.default_key if (ch.default_key and ch.default_key in keys) else next((r.key for r in ch.accounts if r.default), keys[0] if keys else "")

        def _disk_active_key(ch: ChannelQuota) -> str:
            saved = read_view(ch.id)
            if saved == "":
                return ""
            return saved if (saved is not None and any(r.key == saved for r in ch.accounts)) else _default_account_key(ch)

        with self.lock:
            multi = [ch for ch in self.widget.channels if _switchable(ch)]
        if not multi:
            return
        primary = multi[0]
        keys = [row.key for row in primary.accounts]
        disk_primary = _disk_active_key(primary)
        if not disk_primary or disk_primary not in keys:
            return
        next_key = keys[(keys.index(disk_primary) + step) % len(keys)]
        targets = [primary]
        if primary.id in ("agy-gemini", "agy-claude"):
            for other in multi[1:]:
                if other.id in ("agy-gemini", "agy-claude") and any(r.key == next_key for r in other.accounts):
                    if _disk_active_key(other) == disk_primary:
                        targets.append(other)
        updated_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        written, write_error = 0, False
        for target in targets:
            try:
                path = view_selection_path(target.id)
                _ensure_local_view_dir(path)
                _atomic_write_json(path, dict(version=1, account_key=next_key, updated_at=updated_at))
                written += 1
            except OSError:
                write_error = True
                break
        hints = load_local_account_hints(self.snapshot_path)
        widget = load_widget_snapshot(self.snapshot_path, self.manual_snapshot_path, account_hints=hints)
        with self.lock:
            self.account_hints, self.widget = hints, widget
        if write_error:
            self.set_status(_t("部分保存失败，请刷新确认") if written else _t("无法保存查看选择"), ttl=3.0)
            return
        if not all(read_view(t.id) == next_key and next((c.selected_key for c in widget.channels if c.id == t.id), "") == next_key for t in targets):
            self.set_status(_t("保存校验失败，请刷新确认"), ttl=3.0)
            return
        updated_primary = next((ch for ch in widget.channels if ch.id == primary.id), None)
        account = _display_account(updated_primary.account_label) if updated_primary else ""
        self.set_status(_tf("已切换账号 -> {0}", account or _t("已切换")), ttl=3.0)

    def _manual_refresh_worker(self) -> None:
        self.refresh_data()
        self.set_status(_t("已刷新"), ttl=2.0)

    # -- collection settings -------------------------------------------------

    def open_settings(self) -> None:
        with self.lock:
            registry = load_provider_registry(self.snapshot_path)
            loaded = load_daemon_settings(registry=registry)
            self.settings_providers = registry
            self.settings = loaded
            self.settings_row = 0
            self.settings_status = None
            self.settings_error = loaded.warning
            self.port_draft = None
            self.confirmed_ids.clear()
            self.settings_open = True
        self.wake_event.set()

    def close_settings(self) -> None:
        with self.lock:
            self.settings_open = False
            self.port_draft = None
            self.confirmed_ids.clear()
            self.settings_status = None
        self.wake_event.set()

    def _persist_settings(self, settings: DaemonSettings, hint: str, *, reset=False) -> None:
        try:
            save_daemon_settings(settings, registry=self.settings_providers, reset=reset,
                                 confirmed_ids=self.confirmed_ids)
            settings = load_daemon_settings(registry=self.settings_providers)
        except (DaemonConfigError, OSError) as exc:
            with self.lock:
                self.settings_error = str(exc)
                self.settings_status = None
            self.wake_event.set()
            return
        with self.lock:
            self.settings = settings
            self.settings_row = min(self.settings_row, len(settings_rows(self.settings_providers, settings)) - 1)
            self.settings_error = settings.warning
            self.confirmed_ids.clear()
            self.settings_status = hint
        self.wake_event.set()

    def _handle_settings_key(self, key: str) -> bool:
        rows = settings_rows(self.settings_providers, self.settings)
        row = rows[self.settings_row]
        cid = row.provider if row.kind == "proxy" else None
        if key == "p":
            if cid is None:
                self.settings_status = _t("请先选择本地代理行")
            elif port := detect_system_proxy_port():
                self.port_draft = (cid, str(port))
                self.settings_status = _t("按 Enter 保存端口")
            else:
                self.settings_status = _t("未找到可用的本地系统代理")
            self.wake_event.set()
            return True
        digit = len(key) == 1 and key in "0123456789"
        if cid and (digit or key in {"\x7f", "\b", "BACKSPACE"}):
            draft = self.port_draft[1] if self.port_draft else ("" if digit else str(self.settings.proxy[cid].port))
            self.port_draft = (cid, draft + key if digit else draft[:-1])
            self.settings_status = None
            self.wake_event.set()
            return True
        if cid and key in {"\r", "\n", "ENTER"}:
            if self.port_draft and self.port_draft[0] == cid:
                port = _parse_port(self.port_draft[1])
                if port is None:
                    self.settings_error = _t("请检查代理开关和端口（1–65535）")
                    self.wake_event.set()
                    return True
                self.port_draft = None
                self.settings.proxy[cid].port = port
                self.confirmed_ids.add(cid)
                self._persist_settings(self.settings, _t(SETTINGS_SAVED_HINT))
            return True
        if self.port_draft:
            self.port_draft = None
            self.settings_status = None
            self.settings_error = self.settings.warning
        if key in {"s", "ESC", "q"}:
            self.close_settings()
            return True
        if key in {"UP", "k"}:
            with self.lock:
                self.settings_row = (self.settings_row - 1) % len(rows)
            self.wake_event.set()
            return True
        if key in {"DOWN", "j"}:
            with self.lock:
                self.settings_row = (self.settings_row + 1) % len(rows)
            self.wake_event.set()
            return True
        if key == "G":
            try:
                opened = webbrowser.open(GITHUB_URL)
            except (OSError, webbrowser.Error):
                opened = False
            self.settings_status = _t("已打开 GitHub") if opened else _t("无法打开 GitHub")
            return True
        if key == "g":
            choices = ["system", *(code for code, _ in i18n.available_languages)]
            index = next((i for i, code in enumerate(choices) if code.lower() == i18n.selection.lower()), 0)
            try:
                i18n.select(choices[(index + 1) % len(choices)])
                self.settings_error = self.settings.warning
            except (ValueError, OSError) as exc:
                self.settings_error = str(exc)
            self.settings_status = None
            return True
        toggle = key in {"l", "L", " "}
        if key in {"-", "[", "_"}:
            direction = -1
        elif key in {"+", "=", "]"}:
            direction = 1
        else:
            direction = 0
        if direction or (toggle and row.provider):
            with self.lock:
                # Keep explicit confirmations across multiple pending repairs, never failed lane edits.
                settings = self.settings if cid else deepcopy(self.settings)
                if direction:
                    step_settings_value(settings, row, direction)
                elif cid:
                    settings.proxy[cid].enabled = not settings.proxy[cid].enabled
                else:
                    toggle_provider_lane(settings, row.provider)
                if cid:
                    self.confirmed_ids.add(cid)
            self._persist_settings(settings, _t(SETTINGS_SAVED_HINT))
            return True
        if key in {"r", "0"}:
            self._persist_settings(
                DaemonSettings.defaults_for(self.settings_providers),
                _tf("已恢复默认值 · {0}", _t(SETTINGS_SAVED_HINT)), reset=True,
            )
            return True
        return True

    def snapshot_renderable(self, term_width: int) -> Group:
        with self.lock:
            if self.pool_panel is not None:
                return self.pool_panel.render()
            if self.settings_open:
                return build_settings_renderable(
                    self.settings,
                    self.settings_row,
                    status_msg=self.settings_status,
                    error=self.settings_error,
                    port_draft=self.port_draft,
                    registry=self.settings_providers,
                )
        status = self.current_status()
        with self.lock:
            if self.account_panel is not None:
                return self.account_panel.render(self.widget, status)
            w = self.widget
            a = self.ao
            radar = self.radar
            compact = self.compact
            tab = self.active_tab
            role = self.selected_role
        # Every frame evaluates the live clock: countdowns tick, expired surge stays hidden.
        now = datetime.now(timezone.utc)
        a = mask_expired_ao_surge(a, now, radar=radar)
        w = apply_reset_radar(w, radar, now)
        return build_renderable(
            w,
            a,
            compact=compact,
            active_tab=tab,
            selected_role=role,
            editable=self.pools is not None,
            status_msg=status,
            term_width=term_width,
            now=now,
        )


def run_interactive(controller: TUIController, console: Console) -> int:
    import termios
    import tty

    if not sys.stdin.isatty():
        console.print(controller.snapshot_renderable(console.width))
        return 0

    fd = sys.stdin.fileno()
    old_attrs = termios.tcgetattr(fd)
    old_winch = signal.getsignal(signal.SIGWINCH)

    def on_winch(_signum: int, _frame: Any) -> None:
        controller.wake_event.set()

    def auto_poller() -> None:
        last_poll = time.monotonic()
        while not controller.stop_event.is_set():
            controller.wake_event.wait(timeout=0.25)
            controller.wake_event.clear()
            if controller.stop_event.is_set():
                break
            with controller.lock:
                enabled = controller.auto_refresh_enabled or controller.widget.auto_refresh_enabled is not None
            now = time.monotonic()
            # Radar events (sidecar change, surge expiry, boundary crossing) bypass --interval and the pause.
            forced = controller.take_ao_refresh_request()
            if forced or (enabled and (now - last_poll) >= controller.interval):
                last_poll = now
                controller.refresh_data()

    signal.signal(signal.SIGWINCH, on_winch)
    poller_thread = threading.Thread(target=auto_poller, daemon=True)
    poller_thread.start()

    try:
        tty.setcbreak(fd)
        new_attrs = termios.tcgetattr(fd)
        new_attrs[3] &= ~termios.ECHO
        termios.tcsetattr(fd, termios.TCSADRAIN, new_attrs)

        with Live(
            controller.snapshot_renderable(console.width),
            console=console,
            screen=True,
            auto_refresh=False,
        ) as live:
            last_locale_check = time.monotonic()
            while True:
                key = read_key(fd, timeout=0.2)
                now = time.monotonic()
                if now - last_locale_check >= 1.0:
                    i18n.check_for_changes()
                    controller.radar_tick()
                    last_locale_check = now
                if key is not None:
                    if not controller.handle_key(key):
                        break
                live.update(controller.snapshot_renderable(console.width), refresh=True)
    except KeyboardInterrupt:
        pass
    finally:
        controller.stop_event.set()
        controller.wake_event.set()
        signal.signal(signal.SIGWINCH, old_winch)
        termios.tcsetattr(fd, termios.TCSADRAIN, old_attrs)
        console.show_cursor(True)

    return 0


# ---------------------------------------------------------------------------
# CLI entrypoint
# ---------------------------------------------------------------------------


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="ai-quota-tui",
        description="Terminal dashboard for local quota snapshots and optional AO routes.",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Render a single frame to stdout and exit 0.",
    )
    parser.add_argument(
        "--compact",
        action="store_true",
        help="Start in compact mode (hide lower AO details panel).",
    )
    parser.add_argument(
        "--snapshot",
        type=Path,
        default=DEFAULT_SNAPSHOT_PATH,
        help="Path to a v2 or legacy widget snapshot.",
    )
    parser.add_argument(
        "--manual-snapshot",
        type=Path,
        default=None,
        help="Path to bridge manual-widget-snapshot.json (newer generatedAt wins).",
    )
    parser.add_argument(
        "--ao-url",
        default=DEFAULT_AO_URL,
        help="Base URL (or /v1/snapshot URL) of AO quota bridge.",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=2.0,
        help="Auto-refresh interval in seconds (default: 2.0).",
    )
    args = parser.parse_args(argv)
    if args.snapshot == DEFAULT_SNAPSHOT_PATH and args.manual_snapshot is None:
        args.manual_snapshot = DEFAULT_MANUAL_SNAPSHOT_PATH
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    width_override: int | None = None
    if not sys.stdout.isatty():
        raw_cols = os.environ.get("COLUMNS")
        if raw_cols and raw_cols.isdigit() and int(raw_cols) > 0:
            width_override = int(raw_cols)
    console = Console(width=width_override)

    if args.once:
        widget, ao = load_all_data(args.snapshot, args.ao_url, manual_snapshot_path=args.manual_snapshot)
        # Single frame: apply the same radar projection and expired-surge masking as the interactive loop.
        now = datetime.now(timezone.utc)
        radar = read_reset_radar(now=now)
        ao = mask_expired_ao_surge(ao, now, radar=radar)
        widget = apply_reset_radar(widget, radar, now)
        renderable = build_renderable(
            widget,
            ao,
            compact=args.compact,
            editable=ao.online and load_pools(args.ao_url) is not None,
            active_tab=1,
            term_width=console.width,
            now=now,
        )
        console.print(renderable)
        return 0

    controller = TUIController(
        snapshot_path=args.snapshot,
        ao_url=args.ao_url,
        interval=args.interval,
        compact=args.compact,
        manual_snapshot_path=args.manual_snapshot,
    )
    return run_interactive(controller, console)


i18n = LocaleCatalog()


if __name__ == "__main__":
    raise SystemExit(main())
