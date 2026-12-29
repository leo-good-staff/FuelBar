"""Reset surge test suite: surge_windows, reset radar reader, unified reset surge operator, and benchmark fixture."""
from __future__ import annotations

import copy
import datetime
import io
import json
import os
import pathlib
import sys
from argparse import Namespace

import jsonschema
import pytest

import ao_widget_snapshot as widget

T0_ISO = "2026-12-29T06:00:00Z"
T0 = datetime.datetime(2026, 12, 29, 6, 0, 0, tzinfo=datetime.timezone.utc).timestamp()
HOUR = 3600.0
DAY = 86400.0


def _pool_source(pool, pools_file: pathlib.Path) -> dict:
    fn = getattr(pool, "pool_source", None) or pool.routing.pool_source
    return fn(pools_file, pools_file.read_bytes())


def _iso(ts: float) -> str:
    return datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_radar(path: pathlib.Path, data: dict) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.chmod(path, 0o600)
    return path


def _radar_doc(
    *,
    generated_at: float = T0,
    expires_at: float = T0 + 900.0,
    providers: dict | None = None,
    quota_buckets: dict | None = None,
    channels: dict | None = None,
) -> dict:
    return {
        "schema_version": 1,
        "generated_at": _iso(generated_at),
        "expires_at": _iso(expires_at),
        "external_status": "ok",
        "channels": channels if channels is not None else {},
        "ao_surge": {
            "providers": providers if providers is not None else {},
            "quota_buckets": quota_buckets if quota_buckets is not None else {},
        },
    }


def _managed_view(
    provider: str,
    ao_key: str,
    quota_key: str | None,
    *,
    rem: float = 80.0,
    paired: bool = True,
    unpaired_default: bool = False,
    identity_version: str | None = "v1:01234567-89ab0123-cdef4567-89abcdef",
    surge_windows: dict | None = None,
    extra: dict | None = None,
) -> dict:
    sw = surge_windows if surge_windows is not None else {
        "burst_remaining_pct": 80.0,
        "weekly_remaining_pct": rem,
        "weekly_reset_at": T0 + 20 * HOUR,
        "monthly_remaining_pct": None,
        "monthly_reset_at": None,
    }
    view = {
        "account_key": ao_key,
        "alias": ao_key,
        "org_name": None,
        "identity_version": identity_version if paired else None,
        "legacy_keys": [],
        "is_default": True,
        "paired": paired,
        "link_state": "paired" if paired else "unpaired",
        "quota_account_key": quota_key if paired else None,
        "remaining_pct": rem,
        "status": "ok",
        "error_code": None,
        "routing_effect": "normal",
        "quota_state": "measured",
        "unpaired_default": unpaired_default,
        "recommendation_eligible": rem > 0,
        "burst_remaining_pct": sw["burst_remaining_pct"],
        "weekly_remaining_pct": sw["weekly_remaining_pct"],
        "weekly_reset_at": sw["weekly_reset_at"],
        "monthly_remaining_pct": sw["monthly_remaining_pct"],
        "monthly_reset_at": sw["monthly_reset_at"],
        "surge_windows": dict(sw),
    }
    if extra:
        view.update(extra)
    return view


def _default_cfg(*, enabled: bool = True, disabled_providers: list[str] | None = None) -> dict:
    return {
        "version": 2,
        "rho_max": 1.0,
        "enabled": enabled,
        "surplus_boost_enabled": True,
        "deficit_guard_disabled_providers": list(disabled_providers or []),
        "min_effective_pct_for_boost": 25.0,
        "boost_rules": {},
    }


def test_gauge_view_surge_windows_conflict_priority_and_passthrough(pool, iso_home):
    # 1. Conflict: period_id=5h with window_minutes=10080 and 10%
    v_conflict_5h = widget._gauge_view(
        {}, "codex",
        [{"period_id": "5h", "period": "5h", "window_minutes": 10080, "remaining_pct": 10.0, "resets_at": _iso(T0 + 10 * HOUR)}],
        T0,
    )
    # Baseline fields remain intact
    assert v_conflict_5h["weekly_remaining_pct"] == 10.0
    sw = v_conflict_5h["surge_windows"]
    assert set(sw.keys()) == {
        "burst_remaining_pct", "weekly_remaining_pct", "weekly_reset_at",
        "monthly_remaining_pct", "monthly_reset_at",
    }
    assert sw["burst_remaining_pct"] == 10.0
    assert sw["weekly_remaining_pct"] is None and sw["weekly_reset_at"] is None
    assert sw["monthly_remaining_pct"] is None and sw["monthly_reset_at"] is None

    # 2. Conflict: period_id=week with window_minutes=300 and 70%
    v_conflict_wk = widget._gauge_view(
        {}, "codex",
        [{"period_id": "week", "period": "周", "window_minutes": 300, "remaining_pct": 70.0, "resets_at": _iso(T0 + 4 * HOUR)}],
        T0,
    )
    sw_wk = v_conflict_wk["surge_windows"]
    assert sw_wk["burst_remaining_pct"] == 70.0
    assert sw_wk["weekly_remaining_pct"] is None and sw_wk["monthly_remaining_pct"] is None

    # 3. Day window excluded from long windows and NOT counted as short burst
    v_day = widget._gauge_view(
        {}, "codex",
        [{"period_id": "day", "period": "日", "window_minutes": 1440, "remaining_pct": 80.0, "resets_at": _iso(T0 + 6 * HOUR)}],
        T0,
    )
    assert v_day["surge_windows"] == {
        "burst_remaining_pct": None,
        "weekly_remaining_pct": None,
        "weekly_reset_at": None,
        "monthly_remaining_pct": None,
        "monthly_reset_at": None,
    }

    # 4. 8h suffix rule with window_minutes=361
    v_8h = widget._gauge_view(
        {}, "minimax",
        [{"period": "8h", "window_minutes": 361, "remaining_pct": 9.0, "resets_at": _iso(T0 + 2 * HOUR)}],
        T0,
    )
    assert v_8h["surge_windows"]["burst_remaining_pct"] == 9.0
    assert v_8h["surge_windows"]["weekly_remaining_pct"] is None

    # 5. Valid weekly (10080m) & monthly (43200m) and no-window_minutes fallback
    v_ok = widget._gauge_view(
        {}, "codex",
        [
            {"period_id": "week", "period": "周", "window_minutes": 10080, "remaining_pct": 70.0, "resets_at": _iso(T0 + 20 * HOUR)},
            {"period_id": "month", "period": "月", "window_minutes": 43200, "remaining_pct": 75.0, "resets_at": _iso(T0 + 10 * HOUR)},
        ],
        T0,
    )
    assert v_ok["surge_windows"] == {
        "burst_remaining_pct": None,
        "weekly_remaining_pct": 70.0,
        "weekly_reset_at": T0 + 20 * HOUR,
        "monthly_remaining_pct": 75.0,
        "monthly_reset_at": T0 + 10 * HOUR,
    }

    # 6. Passthrough through daemon_quotas, _daemon_view, _extract_workbuddy_from_v2_snapshot; NEVER in WINDOW_FIELDS or V2 schema
    assert "surge_windows" not in pool.WINDOW_FIELDS
    v2_props = pool.V2_CACHE_SCHEMA["properties"]["providers"]["additionalProperties"]["properties"]
    assert "surge_windows" not in v2_props

    snap_path = iso_home / ".config/ai-quota-hud/quota-snapshot.json"
    snap_path.parent.mkdir(parents=True, exist_ok=True)
    snap_path.write_text(json.dumps({
        "schema_version": 2,
        "generated_at": _iso(T0),
        "channels": [{
            "id": "workbuddy", "status": "ok", "detected": True, "updated_at": _iso(T0),
            "gauges": [
                {"period_id": "5h", "period": "5h", "window_minutes": 10080, "remaining_pct": 10.0, "resets_at": _iso(T0 + 5 * HOUR)},
            ],
        }],
    }), encoding="utf-8")
    dq = widget.daemon_quotas(snap_path, T0)
    assert dq["codebuddy"]["surge_windows"]["burst_remaining_pct"] == 10.0
    assert dq["codebuddy"]["surge_windows"]["weekly_remaining_pct"] is None
    dv = pool._daemon_view("codebuddy", dq["codebuddy"], T0)
    assert dv["surge_windows"] == dq["codebuddy"]["surge_windows"]
    wb = pool._extract_workbuddy_from_v2_snapshot(T0, daemon_snapshot_path=snap_path)
    assert wb is not None and wb["surge_windows"] == dq["codebuddy"]["surge_windows"]


def test_read_reset_radar_limits_symlinks_and_ttl(pool, iso_home, tmp_path, monkeypatch):
    radar_file = iso_home / ".config/ai-quota-hud/reset-radar.json"
    assert pool.read_reset_radar(now=T0) is None

    # Valid file <= 256 KiB
    base_doc = _radar_doc(generated_at=T0, expires_at=T0 + 900.0)
    _write_radar(radar_file, base_doc)
    loaded = pool.read_reset_radar(now=T0)
    assert loaded is not None and loaded["schema_version"] == 1

    # Exactly 256 KiB (262144 bytes) passes
    prefix = json.dumps(base_doc)[:-1] + ', "pad": "'
    pad_len = 262144 - len(prefix.encode("utf-8")) - 2
    exact_bytes = (prefix + ("x" * pad_len) + '"}').encode("utf-8")
    assert len(exact_bytes) == 262144
    radar_file.write_bytes(exact_bytes)
    assert pool.read_reset_radar(now=T0) is not None

    # 256 KiB + 1 byte rejected
    over_bytes = (prefix + ("x" * (pad_len + 1)) + '"}').encode("utf-8")
    assert len(over_bytes) == 262145
    radar_file.write_bytes(over_bytes)
    assert pool.read_reset_radar(now=T0) is None

    # Symlink rejected (O_NOFOLLOW)
    real_target = _write_radar(tmp_path / "real-radar.json", base_doc)
    sym_path = tmp_path / "sym-radar.json"
    sym_path.symlink_to(real_target)
    monkeypatch.setenv("AI_QUOTA_RESET_RADAR_FILE", str(sym_path))
    assert pool.read_reset_radar(now=T0) is None

    # Schema version bool True / 2 rejected
    for bad_ver in (True, 2, "1"):
        _write_radar(real_target, {**base_doc, "schema_version": bad_ver})
        monkeypatch.setenv("AI_QUOTA_RESET_RADAR_FILE", str(real_target))
        assert pool.read_reset_radar(now=T0) is None

    # TTL bounds: generated_at <= ts_now < expires_at <= generated_at + 7200
    _write_radar(real_target, base_doc)
    assert pool.read_reset_radar(now=T0 - 1) is None
    assert pool.read_reset_radar(now=T0) is not None
    assert pool.read_reset_radar(now=T0 + 899.9) is not None
    assert pool.read_reset_radar(now=T0 + 900.0) is None
    _write_radar(real_target, _radar_doc(generated_at=T0, expires_at=T0 + 7201.0))
    assert pool.read_reset_radar(now=T0) is None

    # Pure date / naive timestamps rejected
    for bad_ts in ("2026-12-29", "2026-12-29T06:00:00", 1798524000):
        bad_doc = {**base_doc, "generated_at": bad_ts}
        _write_radar(real_target, bad_doc)
        assert pool.read_reset_radar(now=T0) is None


def test_bucket_reset_surge_conflicts_thresholds_and_identities(pool):
    entry = {"channel": "ao-codex", "model": "gpt-6.2-sol", "resolved_account": "aoa_0123456789ab"}
    radar_ext = _radar_doc(providers={"codex": {"target_at": _iso(T0 + 12 * HOUR), "kind": "advance_notice"}})
    cfg = _default_cfg()

    # Conflict 1: 5h + 10080m + 10% + official notice -> REFUSE
    sw_c1 = widget._gauge_view(
        {}, "codex",
        [{"period_id": "5h", "period": "5h", "window_minutes": 10080, "remaining_pct": 10.0, "resets_at": _iso(T0 + 10 * HOUR)}],
        T0,
    )["surge_windows"]
    v_c1 = _managed_view("codex", "aoa_0123456789ab", "acc_0123456789ab", rem=10.0, surge_windows=sw_c1)
    assert pool._bucket_reset_surge(entry, v_c1, "codex", {"codex::aoa_0123456789ab": v_c1}, radar_ext, cfg, T0, use_pacing=True) == (False, None)

    # Conflict 2: week + 300m + 70% + official notice -> REFUSE
    sw_c2 = widget._gauge_view(
        {}, "codex",
        [{"period_id": "week", "period": "周", "window_minutes": 300, "remaining_pct": 70.0, "resets_at": _iso(T0 + 4 * HOUR)}],
        T0,
    )["surge_windows"]
    v_c2 = _managed_view("codex", "aoa_0123456789ab", "acc_0123456789ab", rem=70.0, surge_windows=sw_c2)
    assert pool._bucket_reset_surge(entry, v_c2, "codex", {"codex::aoa_0123456789ab": v_c2}, radar_ext, cfg, T0, use_pacing=True) == (False, None)

    # Control: normal week + 10080m + 70% + official notice -> SURGE
    sw_ok = widget._gauge_view(
        {}, "codex",
        [{"period_id": "week", "period": "周", "window_minutes": 10080, "remaining_pct": 70.0, "resets_at": _iso(T0 + 20 * HOUR)}],
        T0,
    )["surge_windows"]
    v_ok = _managed_view("codex", "aoa_0123456789ab", "acc_0123456789ab", rem=70.0, surge_windows=sw_ok)
    assert pool._bucket_reset_surge(entry, v_ok, "codex", {"codex::aoa_0123456789ab": v_ok}, radar_ext, cfg, T0, use_pacing=True) == (True, 12 * 3600)

    # Only 300m short window + official notice -> REFUSE
    sw_short_only = {"burst_remaining_pct": 100.0, "weekly_remaining_pct": None, "weekly_reset_at": None, "monthly_remaining_pct": None, "monthly_reset_at": None}
    v_short = _managed_view("codex", "aoa_0123456789ab", "acc_0123456789ab", rem=100.0, surge_windows=sw_short_only)
    assert pool._bucket_reset_surge(entry, v_short, "codex", {"codex::aoa_0123456789ab": v_short}, radar_ext, cfg, T0, use_pacing=True) == (False, None)

    # Thresholds: 5.0% vs 5.1%; 19.9% vs 20.0%
    v_50 = _managed_view("codex", "aoa_0123456789ab", "acc_0123456789ab", rem=5.0)
    v_51 = _managed_view("codex", "aoa_0123456789ab", "acc_0123456789ab", rem=5.1)
    assert pool._bucket_reset_surge(entry, v_50, "codex", {"codex::aoa_0123456789ab": v_50}, radar_ext, cfg, T0, use_pacing=True) == (False, None)
    assert pool._bucket_reset_surge(entry, v_51, "codex", {"codex::aoa_0123456789ab": v_51}, radar_ext, cfg, T0, use_pacing=True) == (True, 12 * 3600)

    sw_199 = {**sw_ok, "burst_remaining_pct": 19.9}
    sw_200 = {**sw_ok, "burst_remaining_pct": 20.0}
    v_199 = _managed_view("codex", "aoa_0123456789ab", "acc_0123456789ab", rem=70.0, surge_windows=sw_199)
    v_200 = _managed_view("codex", "aoa_0123456789ab", "acc_0123456789ab", rem=70.0, surge_windows=sw_200)
    assert pool._bucket_reset_surge(entry, v_199, "codex", {"codex::aoa_0123456789ab": v_199}, radar_ext, cfg, T0, use_pacing=True) == (False, None)
    assert pool._bucket_reset_surge(entry, v_200, "codex", {"codex::aoa_0123456789ab": v_200}, radar_ext, cfg, T0, use_pacing=True) == (True, 12 * 3600)

    # Monthly rolling weekly budget depleted STILL refuses even with deficit_guard_disabled_providers!
    b_entry = {"channel": "ao-kimi", "model": "bailian/qwen4-max", "resolved_account": "default"}
    sw_m_spent = {
        "burst_remaining_pct": None,
        "weekly_remaining_pct": None,
        "weekly_reset_at": None,
        "monthly_remaining_pct": 67.0,
        "monthly_reset_at": T0 + 29 * DAY,
    }
    v_m_spent = {
        "provider": "bailian", "source": "daemon_snapshot", "routing_effect": "normal",
        "quota_state": "measured", "remaining_pct": 67.0, "identity_state": "unverified",
        "surge_windows": sw_m_spent,
    }
    radar_b = _radar_doc(providers={"bailian": {"target_at": _iso(T0 + 10 * HOUR), "kind": "advance_notice"}})
    cfg_exempt = _default_cfg(disabled_providers=["bailian"])
    assert pool._bucket_reset_surge(b_entry, v_m_spent, "bailian", {"bailian": v_m_spent}, radar_b, cfg_exempt, T0, use_pacing=True) == (False, None)

    # Pure manual override with no long window -> REFUSE
    v_ovr_no_long = {
        "provider": "bailian", "source": "manual_override", "routing_effect": "normal",
        "quota_state": "override", "remaining_pct": 80.0, "identity_state": "bound",
    }
    assert pool._bucket_reset_surge(b_entry, v_ovr_no_long, "bailian", {"bailian": v_ovr_no_long}, radar_b, cfg, T0, use_pacing=True) == (False, None)

    # Time boundary: 0 / 86400 / 86401 and local mismatch > 1.0s
    local_radar_86400 = _radar_doc(quota_buckets={"codex::acc_0123456789ab": {"weekly": _iso(T0 + DAY), "monthly": None}})
    local_radar_86401 = _radar_doc(quota_buckets={"codex::acc_0123456789ab": {"weekly": _iso(T0 + DAY + 1), "monthly": None}})
    local_radar_0 = _radar_doc(quota_buckets={"codex::acc_0123456789ab": {"weekly": _iso(T0), "monthly": None}})
    sw_86400 = {**sw_ok, "weekly_reset_at": T0 + DAY}
    sw_86401 = {**sw_ok, "weekly_reset_at": T0 + DAY + 1}
    sw_0 = {**sw_ok, "weekly_reset_at": T0}
    assert pool._bucket_reset_surge(entry, _managed_view("codex", "aoa_0123456789ab", "acc_0123456789ab", surge_windows=sw_86400), "codex", {}, local_radar_86400, cfg, T0, use_pacing=True) == (True, 86400)
    assert pool._bucket_reset_surge(entry, _managed_view("codex", "aoa_0123456789ab", "acc_0123456789ab", surge_windows=sw_86401), "codex", {}, local_radar_86401, cfg, T0, use_pacing=True) == (False, None)
    assert pool._bucket_reset_surge(entry, _managed_view("codex", "aoa_0123456789ab", "acc_0123456789ab", surge_windows=sw_0), "codex", {}, local_radar_0, cfg, T0, use_pacing=True) == (False, None)
    # 1.5s skew rejected
    local_radar_skew = _radar_doc(quota_buckets={"codex::acc_0123456789ab": {"weekly": _iso(T0 + 20 * HOUR + 2), "monthly": None}})
    assert pool._bucket_reset_surge(entry, v_ok, "codex", {}, local_radar_skew, cfg, T0, use_pacing=True) == (False, None)

    # Identity predicates
    v_unpaired = _managed_view("codex", "aoa_0123456789ab", None, paired=False, unpaired_default=False, surge_windows=sw_ok)
    assert pool._bucket_reset_surge(entry, v_unpaired, "codex", {"codex::aoa_0123456789ab": v_unpaired}, radar_ext, cfg, T0, use_pacing=True) == (False, None)

    v_unpaired_def = _managed_view("codex", "aoa_0123456789ab", None, paired=False, unpaired_default=True, surge_windows=sw_ok)
    local_def = _radar_doc(quota_buckets={"codex::default": {"weekly": _iso(T0 + 20 * HOUR), "monthly": None}})
    assert pool._bucket_reset_surge(entry, v_unpaired_def, "codex", {"codex::aoa_0123456789ab": v_unpaired_def}, local_def, cfg, T0, use_pacing=True) == (True, 20 * 3600)

    v_missing_iv = _managed_view("codex", "aoa_0123456789ab", "acc_0123456789ab", paired=True, identity_version=None, surge_windows=sw_ok)
    assert pool._bucket_reset_surge(entry, v_missing_iv, "codex", {"codex::aoa_0123456789ab": v_missing_iv}, radar_ext, cfg, T0, use_pacing=True) == (False, None)

    # Unmanaged unknown non-daemon view rejected; codebuddy widget_snapshot accepted
    v_unk = {"provider": "minimax", "source": "other_probe", "routing_effect": "normal", "quota_state": "measured", "remaining_pct": 80.0, "identity_state": "unknown", "surge_windows": sw_ok}
    mm_entry = {"channel": "ao-kimi", "model": "minimax/minimax-m4", "resolved_account": "default"}
    radar_mm = _radar_doc(providers={"minimax": {"target_at": _iso(T0 + 12 * HOUR), "kind": "advance_notice"}})
    assert pool._bucket_reset_surge(mm_entry, v_unk, "minimax", {"minimax": v_unk}, radar_mm, cfg, T0, use_pacing=True) == (False, None)

    v_cb = {"provider": "codebuddy", "source": "widget_snapshot", "routing_effect": "normal", "quota_state": "measured", "remaining_pct": 80.0, "identity_state": "unknown", "fp_match": None, "surge_windows": sw_ok}
    cb_entry = {"channel": "codebuddy-cli", "model": "glm-5.4", "resolved_account": "default"}
    radar_cb = _radar_doc(providers={"codebuddy": {"target_at": _iso(T0 + 12 * HOUR), "kind": "advance_notice"}})
    assert pool._bucket_reset_surge(cb_entry, v_cb, "codebuddy", {"codebuddy": v_cb}, radar_cb, cfg, T0, use_pacing=True) == (True, 12 * 3600)

    # Disabled / cooldown / relaxed / weekly depleted
    assert pool._bucket_reset_surge(entry, v_ok, "codex", {}, radar_ext, cfg, T0, use_pacing=False) == (False, None)
    assert pool._bucket_reset_surge(entry, v_ok, "codex", {}, radar_ext, _default_cfg(enabled=False), T0, use_pacing=True) == (False, None)
    assert pool._bucket_reset_surge(entry, v_ok, "codex", {}, radar_ext, cfg, T0, use_pacing=True, cooldown=True) == (False, None)
    assert pool._bucket_reset_surge(entry, v_ok, "codex", {}, radar_ext, cfg, T0, use_pacing=True, relaxed=True) == (False, None)


def test_apply_reset_surge_zero_hardcode_dhondt_and_cooldowns(pool):
    # 1. Zero-hardcode dynamic custom top flagship in research role
    pools = {
        "worker": [
            {"channel": "ao-kimi", "harness": "kimi", "model": "bailian/deepseek-v4.1-flash", "effort": "on", "family": "deepseek", "tier": "standard", "weight": 1, "enabled": True},
        ],
        "researcher": [
            {"channel": "ao-kimi", "harness": "kimi", "model": "bailian/custom-flagship-z", "effort": "low", "family": "qwen", "tier": "top", "weight": 3, "enabled": True},
        ],
    }
    base_b = {**pools["worker"][0], "resolved_account": "default", "candidate_key": "ao-kimi|bailian/deepseek-v4.1-flash|default"}
    boosted, meta = pool.apply_reset_surge(base_b, pools, {}, surge_eta_sec=36000, deterministic=True)
    assert boosted["model"] == "bailian/custom-flagship-z"
    assert boosted["effort"] == "on" and boosted["fast"] is False
    assert boosted["candidate_key"] == base_b["candidate_key"]
    assert meta["surge_24h"] is True and meta["already_max"] is False

    # Disabling custom flagship falls back to base model and still maxes capability
    pools["researcher"][0]["enabled"] = False
    boosted_off, meta_off = pool.apply_reset_surge(base_b, pools, {}, surge_eta_sec=36000, deterministic=True)
    assert boosted_off["model"] == "bailian/deepseek-v4.1-flash"
    assert boosted_off["effort"] == "on" and meta_off["already_max"] is True
    assert pool._surge_boost_preview_tag("bailian", base_b, meta_off) == "MAX"

    # 2. Multi-top D'Hondt rotation (w=3 vs w=2)
    b_pools = {
        "worker": [
            {"channel": "ao-kimi", "harness": "kimi", "model": "bailian/deepseek-v4.1-flash", "effort": "on", "family": "deepseek", "tier": "standard", "weight": 1, "enabled": True},
            {"channel": "ao-kimi", "harness": "kimi", "model": "bailian/qwen4-max", "effort": "on", "family": "qwen", "tier": "top", "weight": 3, "enabled": True},
            {"channel": "ao-kimi", "harness": "kimi", "model": "bailian/glm-5.4", "effort": "high", "family": "glm", "tier": "top", "weight": 2, "enabled": True},
        ],
    }
    b1, _ = pool.apply_reset_surge(base_b, b_pools, {}, events=[], surge_eta_sec=36000, deterministic=True)
    assert (b1["model"], b1["effort"]) == ("bailian/qwen4-max", "on")
    ev1 = [{"ts": T0, "model": base_b["model"], "candidate_key": base_b["candidate_key"], "surge_target_key": "ao-kimi|bailian/qwen4-max|default"}]
    b2, _ = pool.apply_reset_surge(base_b, b_pools, {}, events=ev1, surge_eta_sec=36000, deterministic=True)
    assert (b2["model"], b2["effort"]) == ("bailian/glm-5.4", "max")
    ev2 = ev1 + [{"ts": T0, "model": base_b["model"], "candidate_key": base_b["candidate_key"], "surge_target_key": "ao-kimi|bailian/glm-5.4|default"}]
    b3, _ = pool.apply_reset_surge(base_b, b_pools, {}, events=ev2, surge_eta_sec=36000, deterministic=True)
    assert b3["model"] == "bailian/qwen4-max"

    # 3. ao-agy suffix priority (-xhigh > -high) and effort key removal
    agy_pools = {
        "worker": [{"channel": "ao-agy", "harness": "agy", "model": "gemini-helium-xhigh", "effort": "high", "family": "gemini", "tier": "standard", "weight": 2, "enabled": True}],
        "researcher": [
            {"channel": "ao-agy", "harness": "agy", "model": "gemini-4-neon-xhigh", "family": "gemini", "tier": "top", "weight": 3, "enabled": True},
            {"channel": "ao-agy", "harness": "agy", "model": "gemini-4-carbon-high", "family": "gemini", "tier": "top", "weight": 3, "enabled": True},
        ],
    }
    base_agy = {**agy_pools["worker"][0], "resolved_account": "default", "candidate_key": "ao-agy|gemini-helium-xhigh|default"}
    ba, ma = pool.apply_reset_surge(base_agy, agy_pools, {}, surge_eta_sec=3600, deterministic=True)
    assert ba["model"] == "gemini-4-neon-xhigh" and "effort" not in ba and ba["fast"] is False
    assert pool._surge_boost_preview_tag("agy-gemini", base_agy, ma) == "neon-xhigh"
    # Cool down neon-xhigh -> fallback to carbon-high
    ba2, ma2 = pool.apply_reset_surge(
        base_agy, agy_pools, {"ao-agy|gemini-4-neon-xhigh|default": {"until": T0 + 600}},
        surge_eta_sec=3600, deterministic=True,
    )
    assert ba2["model"] == "gemini-4-carbon-high" and "effort" not in ba2
    assert pool._surge_boost_preview_tag("agy-gemini", base_agy, ma2) == "carbon-high"

    # 4. Target cooldown across two accounts & account-restricted flagship
    codex_pools = {
        "worker": [{"channel": "ao-codex", "harness": "codex", "model": "gpt-6.2-sol", "effort": "high", "fast": False, "family": "openai", "tier": "standard", "weight": 3, "enabled": True}],
        "researcher": [
            {"channel": "ao-codex", "harness": "codex", "model": "gpt-6.3-astra", "effort": "ultra", "fast": True, "family": "openai", "tier": "top", "weight": 3, "enabled": True},
            {"channel": "ao-codex", "harness": "codex", "model": "gpt-6.3-vip", "effort": "ultra", "fast": True, "family": "openai", "tier": "top", "weight": 5, "enabled": True, "account": "aoa_special"},
        ],
    }
    base_a = {**codex_pools["worker"][0], "resolved_account": "aoa_a", "candidate_key": "ao-codex|gpt-6.2-sol|aoa_a"}
    base_b = {**codex_pools["worker"][0], "resolved_account": "aoa_b", "candidate_key": "ao-codex|gpt-6.2-sol|aoa_b"}
    cds = {"ao-codex|gpt-6.3-astra|aoa_a": {"until": T0 + 600}}
    # aoa_a: astra cooled, vip restricted to aoa_special -> stays gpt-6.2-sol but maxed to ultra+fast
    ca, ma_a = pool.apply_reset_surge(base_a, codex_pools, cds, surge_eta_sec=3600, deterministic=True)
    assert (ca["model"], ca["effort"], ca["fast"]) == ("gpt-6.2-sol", "ultra", True)
    assert pool._surge_boost_preview_tag("codex", base_a, ma_a) == "ultra+fast"
    # aoa_b: astra hot, vip restricted -> upgrades to gpt-6.3-astra ultra+fast
    cb, mb_b = pool.apply_reset_surge(base_b, codex_pools, cds, surge_eta_sec=3600, deterministic=True)
    assert (cb["model"], cb["effort"], cb["fast"]) == ("gpt-6.3-astra", "ultra", True)
    assert pool._surge_boost_preview_tag("codex", base_b, mb_b) == "astra/ultra+fast"


def test_stage1_narrowing_relaxation_guard_and_strict_spawn_target_cooldown(pool, iso_home, tmp_path, monkeypatch):
    pools = {
        "worker": [
            {"channel": "ao-codex", "harness": "codex", "model": "gpt-6.2-sol", "effort": "high", "fast": False, "family": "openai", "weight": 1, "enabled": True, "resolved_account": "default", "candidate_key": "ao-codex|gpt-6.2-sol|default"},
            {"channel": "ao-kimi", "harness": "kimi", "model": "minimax/minimax-m4", "effort": "medium", "family": "minimax", "weight": 10, "enabled": True, "resolved_account": "default", "candidate_key": "ao-kimi|minimax/minimax-m4|default"},
        ],
        "researcher": [
            {"channel": "ao-codex", "harness": "codex", "model": "gpt-6.3-astra", "effort": "ultra", "fast": True, "family": "openai", "tier": "top", "weight": 3, "enabled": True, "resolved_account": "default"},
        ],
    }
    sw_codex = {"burst_remaining_pct": 80.0, "weekly_remaining_pct": 80.0, "weekly_reset_at": T0 + 12 * HOUR, "monthly_remaining_pct": None, "monthly_reset_at": None}
    sw_mm = {"burst_remaining_pct": 80.0, "weekly_remaining_pct": 80.0, "weekly_reset_at": T0 + 5 * DAY, "monthly_remaining_pct": None, "monthly_reset_at": None}
    quotas = {
        "codex": {"provider": "codex", "source": "daemon_snapshot", "routing_effect": "normal", "quota_state": "measured", "remaining_pct": 80.0, "surge_windows": sw_codex},
        "minimax": {"provider": "minimax", "source": "daemon_snapshot", "routing_effect": "normal", "quota_state": "measured", "remaining_pct": 80.0, "surge_windows": sw_mm},
    }
    radar = _radar_doc(providers={"codex": {"target_at": _iso(T0 + 12 * HOUR), "kind": "advance_notice"}})

    # Rotation narrows to codex despite minimax weight 10
    chosen, cands, fam_r, mod_r, meta = pool._select_candidate_unlocked(
        pools, "worker", set(), set(), {}, quotas=quotas, use_quota=True, use_pacing=True,
        use_rotation=True, active_counts={}, now=T0, radar=radar, deterministic=True,
    )
    assert not fam_r and not mod_r
    assert (chosen["model"], chosen["effort"], chosen["fast"]) == ("gpt-6.3-astra", "ultra", True)
    assert meta["pacing"]["surge_24h"] is True and meta["pacing"]["surge_eta_sec"] == 43200
    assert [c["model"] for c in cands] == ["gpt-6.2-sol"]

    # Legacy --no-rotate also narrows to surge_24h bucket
    chosen_nr, _, _, _, meta_nr = pool._select_candidate_unlocked(
        pools, "worker", set(), set(), {}, quotas=quotas, use_quota=True, use_pacing=True,
        use_rotation=False, active_counts={}, now=T0, radar=radar, deterministic=True,
    )
    assert (chosen_nr["model"], chosen_nr["effort"], chosen_nr["fast"]) == ("gpt-6.3-astra", "ultra", True)
    assert meta_nr["pacing"]["surge_24h"] is True

    # Family relaxed / model relaxed / low_quota relaxed -> surge_24h MUST NOT fire
    _, _, fam_r2, _, meta_fr = pool._select_candidate_unlocked(
        pools, "worker", set(), {"openai", "minimax"}, {}, quotas=quotas, use_quota=True, use_pacing=True,
        use_rotation=True, active_counts={}, now=T0, radar=radar, deterministic=True,
    )
    assert fam_r2 is True and not meta_fr["pacing"].get("surge_24h")

    _, _, _, mod_r2, meta_mr = pool._select_candidate_unlocked(
        pools, "worker", {"gpt-6.2-sol", "minimax/minimax-m4"}, set(), {}, quotas=quotas, use_quota=True, use_pacing=True,
        use_rotation=True, active_counts={}, now=T0, radar=radar, deterministic=True,
    )
    assert mod_r2 is True and not meta_mr["pacing"].get("surge_24h")

    q_low = {
        "codex": {**quotas["codex"], "remaining_pct": 3.0, "surge_windows": {**sw_codex, "weekly_remaining_pct": 3.0}},
        "minimax": {**quotas["minimax"], "remaining_pct": 3.0, "surge_windows": {**sw_mm, "weekly_remaining_pct": 3.0}},
    }
    _, _, _, _, meta_lq = pool._select_candidate_unlocked(
        pools, "worker", set(), set(), {}, quotas=q_low, use_quota=True, use_pacing=True,
        use_rotation=True, active_counts={}, now=T0, radar=radar, deterministic=True,
    )
    assert meta_lq["low_quota_relaxed"] is True and not meta_lq["pacing"].get("surge_24h")

    # Strict cmd_spawn pre-delivery re-check blocks when surge target cooled down (even if base model isn't)
    pools_file = tmp_path / "MODEL-POOLS.json"
    strict_pools = {
        "worker": [{"channel": "ao-codex", "harness": "codex", "model": "gpt-6.2-sol", "effort": "high", "fast": False, "family": "openai", "weight": 3, "enabled": True, "account": "aoa_0123456789ab"}],
        "researcher": [{"channel": "ao-codex", "harness": "codex", "model": "gpt-6.3-astra", "effort": "ultra", "fast": True, "family": "openai", "tier": "top", "weight": 3, "enabled": True}],
    }
    pools_file.write_text(json.dumps({"version": 1, "pools": strict_pools}), encoding="utf-8")
    ver = "v1:01234567-89ab0123-cdef4567-89abcdef"
    member = {
        "channel": "ao-codex", "ao_account_key": "aoa_0123456789ab", "alias": "a1",
        "state": "active", "identity_verified": True, "ao_identity_version": ver,
        "external_ref": "ext-1", "is_default": True,
    }
    v_strict = _managed_view("codex", "aoa_0123456789ab", "acc_0123456789ab", rem=80.0, identity_version=ver, surge_windows=sw_codex)
    cd_file = iso_home / ".ao/state/model-pool-cooldown.json"
    cd_file.write_text("{}", encoding="utf-8")
    # Seed target cooldown right before strict pre-delivery re-check via monkeypatched load_cooldowns
    calls = {"cd": 0}
    orig_load_cd = pool.load_cooldowns

    def fake_load_cd(path):
        calls["cd"] += 1
        if calls["cd"] == 1:
            return {}
        return {"ao-codex|gpt-6.3-astra|aoa_0123456789ab": {"until": T0 + 3600}}

    class FakePlatform:
        def capability(self, prov):
            return {
                "exec_scope": "native_selectable", "quota_scope": "multi_native",
                "pre_delivery_verify": True, "runtime_lock_basis": "platform_native_lock",
                "runtime_lock_verified": True, "exec_verified": True,
            }

        def deliver(self, *a, **kw):
            raise AssertionError("Must not deliver when surge target is in cooldown")

    monkeypatch.setattr(pool, "load_cooldowns", fake_load_cd)
    monkeypatch.setattr(pool, "read_reset_radar", lambda *a, **kw: radar)
    monkeypatch.setattr(pool, "_account_member", lambda ch, acct: member)
    monkeypatch.setattr(pool, "account_buckets", lambda **kw: {"codex::aoa_0123456789ab": v_strict})
    monkeypatch.setattr(pool, "read_ao_action", lambda *a, **kw: {"accountHandoff": False})
    monkeypatch.setattr(pool, "routing_inputs", lambda *a, **kw: (
        {"worker": [{**strict_pools["worker"][0], "resolved_account": "aoa_0123456789ab", "binding_mode": "strict", "bucket_key": "codex::aoa_0123456789ab", "candidate_key": "ao-codex|gpt-6.2-sol|aoa_0123456789ab"}], "researcher": strict_pools["researcher"]},
        {"codex::aoa_0123456789ab": v_strict},
        pool.pool_source(pools_file, pools_file.read_bytes()),
    ))
    monkeypatch.setattr(pool, "_fetch_active_ao_counts", lambda: {})
    monkeypatch.setattr(pool.time, "time", lambda: T0)
    err_buf = io.StringIO()
    monkeypatch.setattr(pool.sys, "stderr", err_buf)
    rc = pool.cmd_spawn(Namespace(
        pools=str(pools_file), role="worker", kind=None, project="p1", name="w-surge",
        prompt="test", prompt_file=None, parent_session=None, branch=None, base=None,
        account="aoa_0123456789ab", exclude_model=[], exclude_family=[],
        no_rotate=False, no_quota=False, window_min=60, dry_run=False,
        client_request_id="req-surge-strict-1", no_watchdog=True,
        cold_start_minutes=10, stall_minutes=20, idle_grace_seconds=60,
        axis=None, no_report_template=True,
    ), platform=FakePlatform())
    assert rc == 1
    assert json.loads(err_buf.getvalue())["error"] == "COOLDOWN"


def test_shared_cr013_benchmark_fixture_end_to_end(pool, iso_home, tmp_path, monkeypatch):
    """Shared reset-surge benchmark fixture across codex (2 paired accts), agy-claude, and bailian."""
    ver_a = "v1:01234567-89ab0123-cdef4567-89abcdef"
    ver_b = "v1:fedcba98-76543210-fedcba98-76543210"
    radar = _radar_doc(
        generated_at=T0,
        expires_at=T0 + 900.0,
        providers={"codex": {"target_at": _iso(T0 + 12 * HOUR), "kind": "advance_notice"}},
        quota_buckets={
            "codex::acc_0123456789ab": {"weekly": _iso(T0 + 20 * HOUR), "monthly": None},
            "codex::acc_fedcba987654": {"weekly": _iso(T0 + 120 * HOUR), "monthly": None},
            "agy-claude::default": {"weekly": _iso(T0 + 114 * HOUR), "monthly": None},
            "bailian::default": {"weekly": None, "monthly": _iso(T0 + 10 * HOUR)},
        },
        channels={
            "agy-claude": {
                "official_event": {"event_id": "google:banked:2026-12-29", "kind": "banked_deadline", "target_at": _iso(T0 + 14 * HOUR), "occurred_at": None},
                "accounts": {"default": {"gauges": {"week": _iso(T0 + 114 * HOUR)}, "just_reset_until": None, "idle_5h_ready": True}},
            }
        },
    )
    sw_a = widget._gauge_view({}, "codex", [
        {"period_id": "week", "period": "周", "window_minutes": 10080, "remaining_pct": 80.0, "resets_at": _iso(T0 + 20 * HOUR)},
        {"period_id": "day", "period": "日", "window_minutes": 1440, "remaining_pct": 90.0, "resets_at": _iso(T0 + 6 * HOUR)},
    ], T0)["surge_windows"]
    sw_b = widget._gauge_view({}, "codex", [
        {"period_id": "week", "period": "周", "window_minutes": 10080, "remaining_pct": 85.0, "resets_at": _iso(T0 + 120 * HOUR)},
    ], T0)["surge_windows"]
    sw_c = widget._gauge_view({}, "agy-claude", [
        {"period_id": "week", "period": "周", "window_minutes": 10080, "remaining_pct": 70.0, "resets_at": _iso(T0 + 114 * HOUR)},
        {"period_id": "5h", "period": "5h", "window_minutes": 300, "remaining_pct": 100.0, "resets_at": None},
    ], T0)["surge_windows"]
    sw_bl = widget._gauge_view({}, "bailian", [
        {"period_id": "month", "period": "月", "window_minutes": 43200, "remaining_pct": 75.0, "resets_at": _iso(T0 + 10 * HOUR)},
    ], T0)["surge_windows"]

    quotas = {
        "codex::aoa_0123456789ab": _managed_view("codex", "aoa_0123456789ab", "acc_0123456789ab", rem=80.0, identity_version=ver_a, surge_windows=sw_a),
        "codex::aoa_fedcba987654": _managed_view("codex", "aoa_fedcba987654", "acc_fedcba987654", rem=85.0, identity_version=ver_b, surge_windows=sw_b),
        "agy-claude": {"provider": "agy-claude", "source": "daemon_snapshot", "routing_effect": "normal", "quota_state": "measured", "remaining_pct": 70.0, "surge_windows": sw_c},
        "bailian": {"provider": "bailian", "source": "daemon_snapshot", "routing_effect": "normal", "quota_state": "measured", "remaining_pct": 75.0, "surge_windows": sw_bl},
    }
    pools = {
        "worker": [
            {"channel": "ao-codex", "harness": "codex", "model": "gpt-6.2-sol", "effort": "high", "fast": False, "family": "openai", "weight": 3, "enabled": True, "resolved_account": "aoa_0123456789ab", "candidate_key": "ao-codex|gpt-6.2-sol|aoa_0123456789ab", "bucket_key": "codex::aoa_0123456789ab", "binding_mode": "auto"},
            {"channel": "ao-codex", "harness": "codex", "model": "gpt-6.2-sol", "effort": "high", "fast": False, "family": "openai", "weight": 3, "enabled": True, "resolved_account": "aoa_fedcba987654", "candidate_key": "ao-codex|gpt-6.2-sol|aoa_fedcba987654", "bucket_key": "codex::aoa_fedcba987654", "binding_mode": "auto"},
            {"channel": "ao-agy", "harness": "agy", "model": "claude-sonnet-4", "family": "claude", "weight": 2, "enabled": True, "resolved_account": "default", "candidate_key": "ao-agy|claude-sonnet-4|default", "bucket_key": "agy-claude::default", "binding_mode": "auto"},
            {"channel": "ao-kimi", "harness": "kimi", "model": "bailian/deepseek-v4.1-flash", "effort": "on", "family": "deepseek", "weight": 2, "enabled": True, "resolved_account": "default", "candidate_key": "ao-kimi|bailian/deepseek-v4.1-flash|default", "bucket_key": "bailian::default", "binding_mode": "auto"},
            {"channel": "ao-kimi", "harness": "kimi", "model": "bailian/qwen4-max", "effort": "on", "family": "qwen", "tier": "top", "weight": 3, "enabled": True, "resolved_account": "default", "candidate_key": "ao-kimi|bailian/qwen4-max|default", "bucket_key": "bailian::default", "binding_mode": "auto"},
            {"channel": "ao-kimi", "harness": "kimi", "model": "bailian/glm-5.4", "effort": "high", "family": "glm", "tier": "top", "weight": 2, "enabled": True, "resolved_account": "default", "candidate_key": "ao-kimi|bailian/glm-5.4|default", "bucket_key": "bailian::default", "binding_mode": "auto"},
        ],
        "researcher": [
            {"channel": "ao-codex", "harness": "codex", "model": "gpt-6.3-astra", "effort": "ultra", "fast": True, "family": "openai", "tier": "top", "weight": 3, "enabled": True, "resolved_account": "default"},
        ],
    }
    pools_file = tmp_path / "MODEL-POOLS.json"
    pools_file.write_text(json.dumps({"version": 1, "pools": pools}), encoding="utf-8")
    cd_file = iso_home / ".ao/state/model-pool-cooldown.json"
    cd_file.write_text(json.dumps({"ao-kimi|bailian/qwen4-max|default": {"until": T0 + 3600}}), encoding="utf-8")
    radar_file = _write_radar(iso_home / ".config/ai-quota-hud/reset-radar.json", radar)

    monkeypatch.setattr(pool, "routing_inputs", lambda *a, **kw: (copy.deepcopy(pools), copy.deepcopy(quotas), pool.pool_source(pools_file, pools_file.read_bytes())))
    monkeypatch.setattr(pool, "_fetch_active_ao_counts", lambda: {})
    monkeypatch.setattr(pool.time, "time", lambda: T0)

    def _run_rot():
        buf = io.StringIO()
        monkeypatch.setattr(pool.sys, "stdout", buf)
        rc = pool.cmd_rotation(Namespace(
            pools=str(pools_file), role="worker", steps=3, cache_only=True,
            dashboard=True, json=True, window_min=60, no_quota=False, no_pacing=False,
        ))
        assert rc == 0
        return json.loads(buf.getvalue())["roles"]["worker"]

    rot = _run_rot()
    by_key = {c["candidate_key"]: c for c in rot["current"]}
    assert by_key["ao-codex|gpt-6.2-sol|aoa_0123456789ab"]["pacing"]["surge_24h"] is True
    assert by_key["ao-codex|gpt-6.2-sol|aoa_0123456789ab"]["pacing"]["surge_eta_sec"] == 43200
    assert by_key["ao-codex|gpt-6.2-sol|aoa_fedcba987654"]["pacing"]["surge_24h"] is True
    assert by_key["ao-codex|gpt-6.2-sol|aoa_fedcba987654"]["pacing"]["surge_eta_sec"] == 43200
    # agy-claude banked deadline does NOT enter ao_surge.providers
    assert "surge_24h" not in by_key["ao-agy|claude-sonnet-4|default"]["pacing"]
    assert "surge_eta_sec" not in by_key["ao-agy|claude-sonnet-4|default"]["pacing"]
    # bailian qwen4-max cooled -> upgrades deepseek to glm-5.4 preserving candidate_key
    bl_row = by_key["ao-kimi|bailian/deepseek-v4.1-flash|default"]
    assert bl_row["pacing"]["surge_24h"] is True
    assert bl_row["pacing"]["surge_eta_sec"] == 36000
    assert bl_row["pacing"]["boost_preview"] == "bailian/glm-5.4"

    # Cross 18:00:00Z with renewed heartbeat -> aoa_0123456789ab continues on weekly window, aoa_fedcba987654 drops surge!
    t_after = T0 + 12 * HOUR + 1
    _write_radar(radar_file, {**radar, "generated_at": _iso(t_after), "expires_at": _iso(t_after + 900)})
    monkeypatch.setattr(pool.time, "time", lambda: t_after)
    rot_after = _run_rot()
    by_key_after = {c["candidate_key"]: c for c in rot_after["current"]}
    assert by_key_after["ao-codex|gpt-6.2-sol|aoa_0123456789ab"]["pacing"]["surge_24h"] is True
    assert by_key_after["ao-codex|gpt-6.2-sol|aoa_0123456789ab"]["pacing"]["surge_eta_sec"] == 28799
    assert "surge_24h" not in by_key_after["ao-codex|gpt-6.2-sol|aoa_fedcba987654"]["pacing"]

    # Cross expires_at (T0 + 15m + 1s) without rewriting file -> immediate withdrawal
    _write_radar(radar_file, radar)
    monkeypatch.setattr(pool.time, "time", lambda: T0 + 901.0)
    rot_exp = _run_rot()
    for c in rot_exp["current"]:
        assert "surge_24h" not in c["pacing"]
        assert "surge_eta_sec" not in c["pacing"]


def test_r1_p0_1_strict_lock_propagation_and_rebind_block(pool, iso_home, tmp_path, monkeypatch):
    ver_b = "v1:fedcba98-76543210-fedcba98-76543210"
    sw = {"burst_remaining_pct": 80.0, "weekly_remaining_pct": 80.0, "weekly_reset_at": T0 + 12 * HOUR, "monthly_remaining_pct": None, "monthly_reset_at": None}
    radar = _radar_doc(providers={"codex": {"target_at": _iso(T0 + 12 * HOUR), "kind": "advance_notice"}})
    v_b = _managed_view("codex", "aoa_b", "acc_fedcba987654", rem=80.0, identity_version=ver_b, surge_windows=sw)
    member_b = {
        "channel": "ao-codex", "ao_account_key": "aoa_b", "alias": "b",
        "state": "active", "identity_verified": True, "ao_identity_version": ver_b,
        "external_ref": "ext-b", "is_default": False,
    }
    raw_pools = {
        "worker": [
            {"channel": "ao-codex", "harness": "codex", "model": "gpt-test", "effort": "high", "fast": False, "family": "openai", "weight": 5, "enabled": True, "resolved_account": "aoa_b", "account": "default", "binding_mode": "auto", "bucket_key": "codex::aoa_b", "candidate_key": "ao-codex|gpt-test|aoa_b", "merged_indices": [0]},
            {"channel": "ao-codex", "harness": "codex", "model": "gpt-best", "effort": "high", "fast": False, "family": "openai", "tier": "top", "weight": 1, "enabled": True, "resolved_account": "aoa_b", "account": "aoa_b", "binding_mode": "strict", "bucket_key": "codex::aoa_b", "candidate_key": "ao-codex|gpt-best|aoa_b", "merged_indices": [1, 2]},
        ],
    }
    pools_file = tmp_path / "MODEL-POOLS.json"
    pools_file.write_text(json.dumps({"version": 1, "pools": raw_pools}), encoding="utf-8")

    # 1. Direct apply_reset_surge propagates strict binding and merges indices while preserving base candidate_key
    boosted, meta = pool.apply_reset_surge(raw_pools["worker"][0], raw_pools, {}, role="worker", surge_eta_sec=3600, deterministic=True)
    assert boosted["model"] == "gpt-best"
    assert boosted["binding_mode"] == "strict"
    assert boosted["account"] == "aoa_b"
    assert boosted["candidate_key"] == "ao-codex|gpt-test|aoa_b"
    assert sorted(boosted["merged_indices"]) == [0, 1, 2]
    assert meta["target_binding_mode"] == "strict"

    # 2. cmd_spawn hits strict lock gate (1 capability query, 0 auto startup checks, ACCOUNT_HANDOFF_ENABLED_FOR_STRICT_PIN)
    calls = {"cap": 0, "startup": 0}

    class LockProbePlatform:
        def capability(self, prov):
            calls["cap"] += 1
            return {"exec_scope": "native_selectable", "quota_scope": "multi_native", "runtime_lock_basis": "observable_only", "runtime_lock_verified": False, "exec_verified": False}

    def forbid_startup(*a, **kw):
        calls["startup"] += 1
        return None

    monkeypatch.setattr(pool, "read_reset_radar", lambda *a, **kw: radar)
    monkeypatch.setattr(pool, "load_cooldowns", lambda *a, **kw: {})
    monkeypatch.setattr(pool, "_account_member", lambda ch, acct: member_b)
    monkeypatch.setattr(pool, "account_buckets", lambda **kw: {"codex::aoa_b": v_b})
    monkeypatch.setattr(pool, "startup_target", forbid_startup)
    monkeypatch.setattr(pool, "read_ao_action", lambda *a, **kw: {"accountHandoff": True})
    monkeypatch.setattr(pool, "routing_inputs", lambda *a, **kw: (copy.deepcopy(raw_pools), {"codex::aoa_b": v_b}, _pool_source(pool, pools_file)))
    monkeypatch.setattr(pool, "_fetch_active_ao_counts", lambda: {})
    monkeypatch.setattr(pool.time, "time", lambda: T0)
    err = io.StringIO()
    monkeypatch.setattr(pool.sys, "stderr", err)
    rc = pool.cmd_spawn(Namespace(
        pools=str(pools_file), role="worker", kind=None, project="p1", name="w-strict-surge",
        prompt="test", prompt_file=None, parent_session=None, branch=None, base=None,
        account=None, exclude_model=[], exclude_family=[],
        no_rotate=False, no_quota=False, window_min=60, dry_run=False,
        client_request_id="req-r1-p0-1", no_watchdog=True,
        cold_start_minutes=10, stall_minutes=20, idle_grace_seconds=60,
        axis=None, no_report_template=True,
    ), platform=LockProbePlatform())
    assert rc == 1
    assert json.loads(err.getvalue())["error"] == "ACCOUNT_HANDOFF_ENABLED_FOR_STRICT_PIN"
    assert calls == {"cap": 1, "startup": 0}
    ledger = json.loads((iso_home / ".ao/state/model-pool-rotation.json").read_text())
    assert not ledger["roles"]
    disp = ledger["dispatches"]["req-r1-p0-1"]
    assert disp["binding_mode"] == "strict" and disp["model"] == "gpt-best" and disp["candidate_key"] == "ao-codex|gpt-test|aoa_b"
    assert disp["state"] == "rejected_pregate"

    # 3. ACCOUNT_REBIND_REQUIRED in current role blocks borrowing auto top row from another role
    rebind_pools = {
        "worker": [
            raw_pools["worker"][0],
            {"channel": "ao-codex", "harness": "codex", "model": "gpt-best", "family": "openai", "tier": "top", "weight": 1, "enabled": True, "resolved_account": "acc_old123456789", "account": "acc_old123456789", "rebind_required": True},
        ],
        "researcher": [
            {"channel": "ao-codex", "harness": "codex", "model": "gpt-best", "family": "openai", "tier": "top", "weight": 3, "enabled": True, "account": "default"},
        ],
    }
    b_rb, _ = pool.apply_reset_surge(rebind_pools["worker"][0], rebind_pools, {}, role="worker", surge_eta_sec=3600, deterministic=True)
    assert b_rb["model"] == "gpt-test"


def test_r1_p1_1_workbuddy_cache_hit_restores_v2_surge_windows(pool, iso_home, monkeypatch):
    snap_path = iso_home / ".config/ai-quota-hud/quota-snapshot.json"
    snap_path.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("AI_QUOTA_SNAPSHOT_FILE", str(snap_path))
    now_t = pool.time.time()
    radar = _radar_doc(
        generated_at=now_t - 10,
        expires_at=now_t + 900,
        quota_buckets={"codebuddy::default": {"weekly": None, "monthly": _iso(now_t + 10 * HOUR)}},
    )
    cfg = _default_cfg()
    cb_entry = {"channel": "codebuddy-cli", "model": "glm-5.4", "resolved_account": "default"}

    # Conflict / low 5h (10%) + monthly (70%): MUST stay blocked after force_refresh cache hit
    snap_path.write_text(json.dumps({
        "schema_version": 2,
        "generated_at": _iso(now_t - 5),
        "channels": [{
            "id": "workbuddy", "status": "ok", "detected": True, "updated_at": _iso(now_t - 5),
            "gauges": [
                {"period_id": "5h", "period": "5h", "window_minutes": 300, "remaining_pct": 10.0, "resets_at": _iso(now_t + 3 * HOUR)},
                {"period_id": "month", "period": "月", "window_minutes": 43200, "remaining_pct": 70.0, "resets_at": _iso(now_t + 10 * HOUR)},
            ],
        }],
    }), encoding="utf-8")
    v1 = pool.load_quotas(providers=["codebuddy"], non_native=True, cache_only=True, include_surge_windows=True)["codebuddy"]
    assert v1["surge_windows"]["burst_remaining_pct"] == 10.0
    assert pool._bucket_reset_surge(cb_entry, v1, "codebuddy", {"codebuddy": v1}, radar, cfg, now_t, use_pacing=True) == (False, None)
    v2 = pool.load_quotas(providers=["codebuddy"], non_native=True, force_refresh=True, include_surge_windows=True)["codebuddy"]
    assert v2["surge_windows"]["burst_remaining_pct"] == 10.0
    assert pool._bucket_reset_surge(cb_entry, v2, "codebuddy", {"codebuddy": v2}, radar, cfg, now_t, use_pacing=True) == (False, None)
    v3 = pool.load_quotas(providers=["codebuddy"], non_native=True, cache_only=True, include_surge_windows=True)["codebuddy"]
    assert v3["surge_windows"]["burst_remaining_pct"] == 10.0
    assert pool._bucket_reset_surge(cb_entry, v3, "codebuddy", {"codebuddy": v3}, radar, cfg, now_t, use_pacing=True) == (False, None)

    # Positive control: 5h=70%, monthly=70% -> BOTH repos surge even after cache hit!
    snap_path.write_text(json.dumps({
        "schema_version": 2,
        "generated_at": _iso(now_t),
        "channels": [{
            "id": "workbuddy", "status": "ok", "detected": True, "updated_at": _iso(now_t),
            "gauges": [
                {"period_id": "5h", "period": "5h", "window_minutes": 300, "remaining_pct": 70.0, "resets_at": _iso(now_t + 3 * HOUR)},
                {"period_id": "month", "period": "月", "window_minutes": 43200, "remaining_pct": 70.0, "resets_at": _iso(now_t + 10 * HOUR)},
            ],
        }],
    }), encoding="utf-8")
    p_ref = pool.load_quotas(providers=["codebuddy"], non_native=True, force_refresh=True, include_surge_windows=True)["codebuddy"]
    assert pool._bucket_reset_surge(cb_entry, p_ref, "codebuddy", {"codebuddy": p_ref}, radar, cfg, now_t, use_pacing=True)[0] is True
    p_cache = pool.load_quotas(providers=["codebuddy"], non_native=True, cache_only=True, include_surge_windows=True)["codebuddy"]
    assert pool._bucket_reset_surge(cb_entry, p_cache, "codebuddy", {"codebuddy": p_cache}, radar, cfg, now_t, use_pacing=True)[0] is True

    # Collapsed legacy App cache without v2 surge_windows MUST NOT surge
    for src in ("widget_snapshot", "codexbar_snapshot"):
        legacy_view = {
            "provider": "codebuddy", "source": src, "routing_effect": "normal",
            "quota_state": "measured", "remaining_pct": 70.0, "identity_state": "unknown",
            "fp_match": None, "monthly_remaining_pct": 70.0, "monthly_reset_at": now_t + 10 * HOUR,
        }
        assert pool._bucket_reset_surge(cb_entry, legacy_view, "codebuddy", {"codebuddy": legacy_view}, radar, cfg, now_t, use_pacing=True) == (False, None)

    # v2 cache file itself stays clean (no surge_windows or _surge_v2_verified persisted)
    cache_raw = json.loads(pool.DEFAULT_QUOTA_CACHE_V2_PATH.read_text(encoding="utf-8"))
    cb_rec = cache_raw["providers"]["codebuddy"]
    assert "surge_windows" not in cb_rec and "_surge_v2_verified" not in cb_rec


def test_r1_p1_2_bare_cooldown_blocks_surge_fallback_and_p2_kind(pool, tmp_path, monkeypatch):
    ver_b = "v1:fedcba98-76543210-fedcba98-76543210"
    sw = {"burst_remaining_pct": 80.0, "weekly_remaining_pct": 80.0, "weekly_reset_at": T0 + 12 * HOUR, "monthly_remaining_pct": None, "monthly_reset_at": None}
    radar = _radar_doc(providers={"codex": {"target_at": _iso(T0 + 12 * HOUR), "kind": "advance_notice"}})
    v_b = _managed_view("codex", "aoa_b", "acc_fedcba987654", rem=80.0, identity_version=ver_b, surge_windows=sw)
    pools = {
        "worker": [
            {"channel": "ao-codex", "harness": "codex", "model": "gpt-best", "effort": "high", "fast": False, "family": "openai", "tier": "top", "weight": 3, "enabled": True, "resolved_account": "aoa_b", "candidate_key": "ao-codex|gpt-best|aoa_b", "bucket_key": "codex::aoa_b", "binding_mode": "auto"},
        ],
    }
    bare_cd = {"gpt-best": {"until": T0 + 3600}}

    # Bare cooldown blocks surge in both rotation and --no-rotate
    for use_rot in (True, False):
        _, _, _, _, meta = pool._select_candidate_unlocked(
            pools, "worker", set(), set(), bare_cd, quotas={"codex::aoa_b": v_b},
            use_quota=True, use_pacing=True, use_rotation=use_rot, active_counts={}, now=T0, radar=radar,
        )
        assert not meta["pacing"].get("surge_24h")

    # cmd_rotation omits surge_24h and surge preview when bare cooldown hits fallback base model
    pools_file = tmp_path / "MODEL-POOLS.json"
    pools_file.write_text(json.dumps({"version": 1, "pools": pools}), encoding="utf-8")
    (pathlib.Path(os.environ["AO_POOL_COOLDOWN_FILE"])).write_text(json.dumps(bare_cd), encoding="utf-8")
    monkeypatch.setattr(pool, "routing_inputs", lambda *a, **kw: (copy.deepcopy(pools), {"codex::aoa_b": v_b}, _pool_source(pool, pools_file)))
    monkeypatch.setattr(pool, "_fetch_active_ao_counts", lambda: {})
    monkeypatch.setattr(pool, "read_reset_radar", lambda *a, **kw: radar)
    monkeypatch.setattr(pool.time, "time", lambda: T0)
    buf = io.StringIO()
    monkeypatch.setattr(pool.sys, "stdout", buf)
    rc = pool.cmd_rotation(Namespace(
        pools=str(pools_file), role="worker", steps=2, cache_only=True,
        dashboard=True, json=True, window_min=60, no_quota=False, no_pacing=False,
    ))
    assert rc == 0
    row = json.loads(buf.getvalue())["roles"]["worker"]["current"][0]
    assert "surge_24h" not in row["pacing"]
    assert row["pacing"]["boost_preview"] is None

    # P2: ao_surge.providers[prov].kind must be "advance_notice"
    for bad_kind in ("banked_deadline", "recent_reset", None):
        bad_radar = _radar_doc(providers={"codex": {"target_at": _iso(T0 + 12 * HOUR), **({"kind": bad_kind} if bad_kind is not None else {})}})
        assert pool._bucket_reset_surge(pools["worker"][0], v_b, "codex", {"codex::aoa_b": v_b}, bad_radar, _default_cfg(), T0, use_pacing=True) == (False, None)


def test_r1_p1_3_dhondt_3_to_2_no_double_count_when_base_is_top(pool, tmp_path, monkeypatch):
    sw = {"burst_remaining_pct": 80.0, "weekly_remaining_pct": None, "weekly_reset_at": None, "monthly_remaining_pct": 80.0, "monthly_reset_at": T0 + 10 * HOUR}
    radar = _radar_doc(quota_buckets={"bailian::default": {"weekly": None, "monthly": _iso(T0 + 10 * HOUR)}})
    quotas = {"bailian": {"provider": "bailian", "source": "daemon_snapshot", "routing_effect": "normal", "quota_state": "measured", "remaining_pct": 80.0, "surge_windows": sw}}
    pools = {
        "worker": [
            {"channel": "ao-kimi", "harness": "kimi", "model": "bailian/glm-5.4", "effort": "high", "family": "glm", "tier": "top", "weight": 2, "enabled": True, "resolved_account": "default", "candidate_key": "ao-kimi|bailian/glm-5.4|default", "bucket_key": "bailian::default", "binding_mode": "auto"},
        ],
        "researcher": [
            {"channel": "ao-kimi", "harness": "kimi", "model": "bailian/qwen4-max", "effort": "on", "family": "qwen", "tier": "top", "weight": 3, "enabled": True, "resolved_account": "default"},
        ],
    }
    pools_file = tmp_path / "MODEL-POOLS.json"
    pools_file.write_text(json.dumps({"version": 1, "pools": pools}), encoding="utf-8")
    monkeypatch.setattr(pool, "routing_inputs", lambda *a, **kw: (copy.deepcopy(pools), copy.deepcopy(quotas), _pool_source(pool, pools_file)))
    monkeypatch.setattr(pool, "_fetch_active_ao_counts", lambda: {})
    monkeypatch.setattr(pool, "read_reset_radar", lambda *a, **kw: radar)
    monkeypatch.setattr(pool.time, "time", lambda: T0)
    buf = io.StringIO()
    monkeypatch.setattr(pool.sys, "stdout", buf)
    rc = pool.cmd_rotation(Namespace(
        pools=str(pools_file), role="worker", steps=10, cache_only=True,
        dashboard=True, json=True, window_min=60, no_quota=False, no_pacing=False,
    ))
    assert rc == 0
    picks = [p["model"] for p in json.loads(buf.getvalue())["roles"]["worker"]["next_picks"]]
    assert picks.count("bailian/qwen4-max") == 6
    assert picks.count("bailian/glm-5.4") == 4
    assert picks[:2] == ["bailian/qwen4-max", "bailian/glm-5.4"]


def test_r1_p1_4_codebuddy_active_jobs_attributed_to_actual_model(pool, iso_home, monkeypatch):
    jobs_dir = iso_home / ".ao/state/codebuddy-jobs"
    jobs_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(pool, "CODEBUDDY_JOBS", jobs_dir)
    (jobs_dir / "j1.json").write_text(json.dumps({
        "job_id": "j1", "pid": os.getpid(), "state": "running",
        "candidate_key": "codebuddy-cli|demo|default", "model": "glm-5.4",
    }), encoding="utf-8")
    active = pool._fetch_active_ao_counts()
    assert active.get("codebuddy-cli|glm-5.4|default") == 1
    assert "codebuddy-cli|demo|default" not in active
    pools = {
        "worker": [
            {"channel": "codebuddy-cli", "model": "demo", "effort": "high", "family": "other", "tier": "standard", "weight": 2, "enabled": True, "resolved_account": "default", "candidate_key": "codebuddy-cli|demo|default"},
            {"channel": "codebuddy-cli", "model": "glm-5.4", "effort": "max", "family": "glm", "tier": "top", "weight": 2, "enabled": True, "resolved_account": "default"},
            {"channel": "codebuddy-cli", "model": "kimi-k3.1-pro", "effort": "max", "family": "kimi", "tier": "top", "weight": 2, "enabled": True, "resolved_account": "default"},
        ],
    }
    boosted, _ = pool.apply_reset_surge(pools["worker"][0], pools, {}, role="worker", active_counts=active, surge_eta_sec=3600, deterministic=True)
    assert boosted["model"] == "kimi-k3.1-pro"


def test_r1_p1_5_no_rotate_surge_reads_history_and_active_counts(pool, monkeypatch):
    sw = {"burst_remaining_pct": 80.0, "weekly_remaining_pct": None, "weekly_reset_at": None, "monthly_remaining_pct": 80.0, "monthly_reset_at": T0 + 10 * HOUR}
    radar = _radar_doc(quota_buckets={"bailian::default": {"weekly": None, "monthly": _iso(T0 + 10 * HOUR)}})
    quotas = {"bailian": {"provider": "bailian", "source": "daemon_snapshot", "routing_effect": "normal", "quota_state": "measured", "remaining_pct": 80.0, "surge_windows": sw}}
    pools = {
        "worker": [
            {"channel": "ao-kimi", "harness": "kimi", "model": "bailian/deepseek-v4.1-flash", "effort": "on", "family": "deepseek", "tier": "standard", "weight": 1, "enabled": True, "resolved_account": "default", "candidate_key": "ao-kimi|bailian/deepseek-v4.1-flash|default", "bucket_key": "bailian::default"},
        ],
        "researcher": [
            {"channel": "ao-kimi", "harness": "kimi", "model": "bailian/qwen4-max", "effort": "on", "family": "qwen", "tier": "top", "weight": 3, "enabled": True, "resolved_account": "default"},
            {"channel": "ao-kimi", "harness": "kimi", "model": "bailian/glm-5.4", "effort": "high", "family": "glm", "tier": "top", "weight": 2, "enabled": True, "resolved_account": "default"},
        ],
    }
    rot_state = {"version": 1, "roles": {"worker": {"events": [{"ts": T0 - 60, "model": "bailian/qwen4-max", "candidate_key": "ao-kimi|bailian/qwen4-max|default"}] * 3}}}
    monkeypatch.setattr(pool, "read_reset_radar", lambda *a, **kw: radar)
    monkeypatch.setattr(pool.time, "time", lambda: T0)
    monkeypatch.setattr(pool, "_load_rotation_state", lambda *a, **kw: rot_state)
    monkeypatch.setattr(pool, "_fetch_active_ao_counts", lambda: {})
    chosen, _, _, _, _ = pool.select_candidate(
        pools, "worker", set(), set(), {}, quotas=quotas,
        use_quota=True, use_pacing=True, use_rotation=False,
    )
    assert chosen["model"] == "bailian/glm-5.4"
    # Active count fetched lazily for --no-rotate surge when active_counts is None
    monkeypatch.setattr(pool, "_load_rotation_state", lambda *a, **kw: {"version": 1, "roles": {}})
    monkeypatch.setattr(pool, "_fetch_active_ao_counts", lambda: {"ao-kimi|bailian/qwen4-max|default": 2})
    chosen_act, _, _, _, _ = pool.select_candidate(
        pools, "worker", set(), set(), {}, quotas=quotas,
        use_quota=True, use_pacing=True, use_rotation=False,
    )
    assert chosen_act["model"] == "bailian/glm-5.4"


def test_r1_p1_7_no_radar_preserves_random_tie_break_in_preview(pool, tmp_path, monkeypatch):
    pools = {
        "worker": [
            {"channel": "ao-kimi", "harness": "kimi", "model": "bailian/glm-5.4", "effort": "high", "family": "glm", "tier": "top", "weight": 2, "enabled": True, "resolved_account": "default", "candidate_key": "ao-kimi|bailian/glm-5.4|default", "bucket_key": "bailian::default"},
            {"channel": "ao-kimi", "harness": "kimi", "model": "bailian/qwen4-max", "effort": "on", "family": "qwen", "tier": "top", "weight": 2, "enabled": True, "resolved_account": "default", "candidate_key": "ao-kimi|bailian/qwen4-max|default", "bucket_key": "bailian::default"},
        ],
    }
    pools_file = tmp_path / "MODEL-POOLS.json"
    pools_file.write_text(json.dumps({"version": 1, "pools": pools}), encoding="utf-8")
    quotas = {"bailian": {"provider": "bailian", "source": "daemon_snapshot", "routing_effect": "normal", "quota_state": "measured", "remaining_pct": 80.0}}

    class LastChoiceRng:
        def choice(self, seq):
            return seq[-1]

        def choices(self, seq, weights=None, k=1):
            return [seq[-1]] * k

    monkeypatch.setattr(pool.random, "SystemRandom", LastChoiceRng)
    monkeypatch.setattr(pool, "routing_inputs", lambda *a, **kw: (copy.deepcopy(pools), copy.deepcopy(quotas), _pool_source(pool, pools_file)))
    monkeypatch.setattr(pool, "_fetch_active_ao_counts", lambda: {})
    monkeypatch.setattr(pool, "read_reset_radar", lambda *a, **kw: None)
    monkeypatch.setattr(pool.time, "time", lambda: T0)
    buf = io.StringIO()
    monkeypatch.setattr(pool.sys, "stdout", buf)
    rc = pool.cmd_rotation(Namespace(
        pools=str(pools_file), role="worker", steps=1, cache_only=True,
        dashboard=True, json=True, window_min=60, no_quota=False, no_pacing=False,
    ))
    assert rc == 0
    assert json.loads(buf.getvalue())["roles"]["worker"]["next_picks"][0]["model"] == "bailian/qwen4-max"


def test_r2_p1_2_verified_strict_flagship_coexists_with_rebind_legacy(pool, tmp_path, monkeypatch):
    ver_b = "v1:fedcba98-76543210-fedcba98-76543210"
    sw = {"burst_remaining_pct": 80.0, "weekly_remaining_pct": 80.0, "weekly_reset_at": T0 + 12 * HOUR, "monthly_remaining_pct": None, "monthly_reset_at": None}
    radar = _radar_doc(providers={"codex": {"target_at": _iso(T0 + 12 * HOUR), "kind": "advance_notice"}})
    v_b = _managed_view("codex", "aoa_b", "acc_fedcba987654", rem=80.0, identity_version=ver_b, surge_windows=sw)

    def _run_case(worker_rows, researcher_rows=()):
        pools = {"worker": worker_rows, **({"researcher": list(researcher_rows)} if researcher_rows else {})}
        pools_file = tmp_path / "MODEL-POOLS.json"
        pools_file.write_text(json.dumps({"version": 1, "pools": pools}), encoding="utf-8")
        chosen, _, _, _, meta = pool._select_candidate_unlocked(
            copy.deepcopy(pools), "worker", set(), set(), {}, quotas={"codex::aoa_b": v_b},
            use_quota=True, use_pacing=True, use_rotation=True, rotation_state={"version": 1, "roles": {}},
            active_counts={}, now=T0, radar=radar, deterministic=True,
        )
        monkeypatch.setattr(pool, "routing_inputs", lambda *a, **kw: (copy.deepcopy(pools), {"codex::aoa_b": v_b}, _pool_source(pool, pools_file)))
        monkeypatch.setattr(pool, "_fetch_active_ao_counts", lambda: {})
        monkeypatch.setattr(pool, "read_reset_radar", lambda *a, **kw: radar)
        monkeypatch.setattr(pool.time, "time", lambda: T0)
        buf = io.StringIO()
        monkeypatch.setattr(pool.sys, "stdout", buf)
        rc = pool.cmd_rotation(Namespace(
            pools=str(pools_file), role="worker", steps=1, cache_only=True,
            dashboard=True, json=True, window_min=60, no_quota=False, no_pacing=False,
        ))
        assert rc == 0
        rot = json.loads(buf.getvalue())["roles"]["worker"]
        return chosen, meta, rot

    base_b = {"channel": "ao-codex", "harness": "codex", "model": "gpt-6.2-sol", "effort": "high", "fast": False, "family": "openai", "weight": 5, "enabled": True, "resolved_account": "aoa_b", "account": "aoa_b", "binding_mode": "strict", "bucket_key": "codex::aoa_b", "candidate_key": "ao-codex|gpt-6.2-sol|aoa_b", "merged_indices": [0]}
    strict_b_top = {"channel": "ao-codex", "harness": "codex", "model": "gpt-6.3-astra", "effort": "high", "fast": False, "family": "openai", "tier": "top", "weight": 1, "enabled": True, "resolved_account": "aoa_b", "account": "aoa_b", "binding_mode": "strict", "bucket_key": "codex::aoa_b", "candidate_key": "ao-codex|gpt-6.3-astra|aoa_b", "merged_indices": [1]}
    legacy_c_rb = {"channel": "ao-codex", "harness": "codex", "model": "gpt-6.3-astra", "effort": "high", "fast": False, "family": "openai", "tier": "top", "weight": 9, "enabled": True, "resolved_account": "acc_old012345678", "account": "acc_old012345678", "binding_mode": "strict", "bucket_key": "codex::acc_old012345678", "candidate_key": "ao-codex|gpt-6.3-astra|acc_old012345678", "rebind_required": True, "merged_indices": [2]}
    other_role_auto = {"channel": "ao-codex", "harness": "codex", "model": "gpt-6.3-astra", "effort": "ultra", "fast": True, "family": "openai", "tier": "top", "weight": 5, "enabled": True, "account": "default"}

    # 1. Three rows coexist: verified strict B flagship kept (strict lock + base candidate_key), legacy C & other-role auto blocked (weight stays 1)
    chosen, _, rot = _run_case([base_b, strict_b_top, legacy_c_rb], [other_role_auto])
    assert (chosen["model"], chosen["binding_mode"], chosen["candidate_key"]) == ("gpt-6.3-astra", "strict", "ao-codex|gpt-6.2-sol|aoa_b")
    assert rot["next_picks"][0]["model"] == "gpt-6.3-astra"
    assert rot["next_picks"][0]["binding_mode"] == "strict"
    # Verify only qualified strict B weight (1) is used, NOT other-role auto (5) or legacy C (9)
    alt_top = {"channel": "ao-codex", "harness": "codex", "model": "gpt-6.3-alt", "effort": "ultra", "fast": True, "family": "openai", "tier": "top", "weight": 2, "enabled": True, "resolved_account": "aoa_b", "account": "aoa_b", "binding_mode": "strict", "bucket_key": "codex::aoa_b", "candidate_key": "ao-codex|gpt-6.3-alt|aoa_b", "merged_indices": [3]}
    chosen_w, _ = pool.apply_reset_surge(base_b, {"worker": [base_b, strict_b_top, legacy_c_rb, alt_top], "researcher": [other_role_auto]}, {}, role="worker", surge_eta_sec=3600, deterministic=True)
    assert chosen_w["model"] == "gpt-6.3-alt"

    # 2. Legacy C disabled -> verified strict B flagship still picked
    chosen_dis, _, rot_dis = _run_case([base_b, strict_b_top, {**legacy_c_rb, "enabled": False}])
    assert (chosen_dis["model"], chosen_dis["binding_mode"]) == ("gpt-6.3-astra", "strict")
    assert rot_dis["next_picks"][0]["model"] == "gpt-6.3-astra"

    # 3. Verified strict B removed (only legacy C + other-role auto) -> blocked, stays base model
    chosen_rm, _, rot_rm = _run_case([base_b, legacy_c_rb], [other_role_auto])
    assert chosen_rm["model"] == "gpt-6.2-sol"
    assert rot_rm["next_picks"][0]["model"] == "gpt-6.2-sol"
