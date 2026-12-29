import copy
import json
import os
import plistlib
import subprocess
import threading
import urllib.error
import urllib.request
from pathlib import Path

import jsonschema
import dashboard as bridge
import pytest

ROOT = Path(__file__).resolve().parents[1]


BINDING = {
    "candidate_key": {"type": "string", "pattern": "^[^|]+[|][^|]+[|][^|]+$"},
    "account": {"type": "string"}, "resolved_account": {"type": "string"},
    "binding_mode": {"enum": ["auto", "strict"]},
    "merged_indices": {"type": "array", "items": {"type": "integer", "minimum": 0}},
    "account_alias": {"type": ["string", "null"]}, "org_name": {"type": ["string", "null"]},
    "bucket_key": {"type": "string", "pattern": "^.+::.+$"},
    "quota_account_key": {"type": "string", "pattern": "^acc_[0-9a-f]{12}$"},
}


def closed(properties, optional=()):
    return {"type": "object", "properties": properties, "additionalProperties": False,
            "required": sorted(set(properties) - set(optional))}


COMMON = {
    **BINDING,
    "model": {"type": "string", "not": {"pattern": "[0-9a-fA-F]{16}"}},
    "provider": {"enum": sorted(bridge.VALID_PROVIDERS)},
    "score": {"type": "number"},
    "quota_pct": {"type": ["number", "null"], "minimum": 0, "maximum": 100},
    "quota_state": {"enum": sorted(bridge.VALID_QUOTA_STATES)},
}
CANDIDATE = closed({
    **COMMON,
    "channel": {"enum": sorted(bridge.VALID_CHANNELS)}, "effort": {"enum": [None, *bridge.VALID_EFFORTS]},
    "fast": {"type": "boolean"}, "eligible": {"type": "boolean"},
    "recommendation_eligible": {"type": "boolean"}, "weight": {"type": "number"},
    "active": {"type": "integer", "minimum": 0}, "used": {"type": "integer", "minimum": 0},
    "routing_effect": {"enum": ["normal", "unknown", "blocked"]},
    "skip_reason": {"enum": [None, "cooldown", "low_quota", "auth_blocked", "account_missing",
                             "exhausted", "ACCOUNT_REBIND_REQUIRED", "unpaired"]},
    "pacing": {
        "type": ["object", "null"],
        "additionalProperties": False,
        "properties": {
            "state": {"enum": ["surplus_urgent", "surplus", "neutral", "deficit", "deficit_severe"]},
            "surplus_pct": {"type": ["number", "null"]},
            "days_left": {"type": ["number", "null"], "minimum": 0},
            "rho": {"type": ["number", "null"], "minimum": 0, "maximum": 3},
            "mult": {"type": "number", "minimum": 0, "maximum": 3},
            "burst_mult": {"type": "number", "minimum": 0, "maximum": 1},
            "score_delta": {"type": "number"},
            "deficit_guard_disabled": {"type": "boolean"},
            "label": {"const": "免保护"},
            "boost_preview": {
                "anyOf": [
                    {"type": "null"},
                    {"type": "string", "maxLength": 24, "not": {"pattern": "[0-9a-fA-F]{16}|[\\r\\n]"}},
                ]
            },
            "surge_24h": {"type": "boolean"},
            "surge_eta_sec": {
                "anyOf": [
                    {"type": "null"},
                    {"type": "integer", "minimum": 1, "maximum": 86400},
                ]
            },
        },
    },
}, optional=["pacing", "quota_account_key"])
PREVIEW = closed({**COMMON, "step": {"type": "integer", "minimum": 1},
                  "tie_band_size": {"type": "integer", "minimum": 1}}, optional=["quota_account_key"])
ROLE = closed({
    "role": {"enum": ["worker", "researcher", "planner", "reviewer"]}, "state": {"enum": ["ok", "all_blocked"]},
    "window_minutes": {"type": "number"}, "omitted_count": {"type": "integer", "minimum": 0},
    "candidates": {"type": "array", "items": CANDIDATE},
    "preview": {"type": "array", "items": PREVIEW, "maxItems": 3},
})
DASHBOARD_SCHEMA = closed({
    "version": {"const": 1}, "pools_path": {"type": "string"},
    "revision": {"type": "string"}, "pools_revision": {"type": "string"},
    "rotation": ROLE,
    "rotation_roles": closed(dict.fromkeys(("worker", "researcher", "planner", "reviewer"), ROLE),
                             ["researcher", "planner", "reviewer"]),
    "watchdog": closed({"state": {"enum": ["healthy", "stale", "stopped", "unknown"]}}),
    "codex": closed({"alignment": {"enum": ["aligned", "unverified", "drift", "unknown"]}}),
    "channels": {"const": []},
})


def check_dashboard(data):
    schema = DASHBOARD_SCHEMA
    jsonschema.validate(data, schema)
    pace = data["rotation"]["candidates"][0]["pacing"]
    assert (pace["rho"], pace["mult"], pace["burst_mult"]) == (0, 0.25, 0.5)
    for key, value in (("extra", 1), ("rho", 3.1), ("mult", -1), ("burst_mult", 1.1),
                       ("boost_preview", "0123456789abcdef")):
        bad = copy.deepcopy(data)
        bad["rotation"]["candidates"][0]["pacing"][key] = value
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(bad, schema)


def test_researcher_snapshot(monkeypatch):
    monkeypatch.setenv("AI_QUOTA_POOLS", str(ROOT / "MODEL-POOLS.example.json"))
    monkeypatch.setattr(bridge, "alignment", lambda: "unknown")
    roles = dict(planner={}, reviewer={}, researcher={}, worker={}, other={})
    monkeypatch.setattr(bridge, "pool", lambda *args: {"roles": roles} if args[0] == "rotation" else {})
    data = bridge.snapshot()
    jsonschema.validate(data, DASHBOARD_SCHEMA)
    assert list(data["rotation_roles"]) == ["worker", "researcher", "planner", "reviewer"]
    assert data["rotation_roles"]["researcher"]["role"] == "researcher"


def test_http(monkeypatch, tmp_path):
    config = ROOT / "MODEL-POOLS.example.json"
    monkeypatch.setenv("AI_QUOTA_POOLS", str(config))
    model = json.loads(config.read_text())["pools"]["worker"][0]["model"]

    disabled = False

    def pool(*args):
        if args[0] == "rotation":
            row = {
                "model": model, "candidate_key": f"ao-codex|{model}|default",
                "provider": "codex",
                "quota_pct": 65,
                "quota_state": "measured",
                "eligible": True,
                "email": "private",
                "score": 3.0 if disabled else 2.5,
                "pacing": {"rho": 0, "mult": 0.25, "burst_mult": 0.5, "extra": "private",
                           "state": "neutral" if disabled else "deficit",
                           "deficit_guard_disabled": disabled, "boost_preview": "private@invalid",
                           "label": "免保护" if disabled else "private"},
            }
            return {
                "roles": {
                    "worker": {"current": [row], "next_picks": [row]},
                    "planner": {},
                    "reviewer": {},
                }
            }
        return {"running": False}

    monkeypatch.setattr(bridge, "pool", pool)
    monkeypatch.setattr(bridge, "alignment", lambda: "aligned")
    with bridge.server(0) as srv:
        thread = threading.Thread(target=srv.serve_forever)
        thread.start()
        try:
            url = "http://127.0.0.1:" + str(srv.server_port)
            assert json.load(urllib.request.urlopen(url + "/health"))["ok"]
            data = json.load(urllib.request.urlopen(url + "/v1/snapshot"))
            check_dashboard(data)
            assert data["rotation"]["preview"][0]["model"] == model
            assert data["watchdog"]["state"] == "stopped"
            assert set(data["rotation_roles"]) == {"worker", "planner", "reviewer"}
            assert data["codex"]["alignment"] == "aligned" and "private" not in str(
                data
            )
            with pytest.raises(urllib.error.HTTPError) as err:
                urllib.request.urlopen(url + "/unknown")
            assert err.value.code == 404
            assert data["rotation"]["candidates"][0]["score"] == 2.5
            refresh = url + "/v1/snapshot/refresh"
            disabled = True
            with pytest.raises(urllib.error.HTTPError) as err:
                urllib.request.urlopen(urllib.request.Request(refresh, data=b"", headers={"Origin": "https://foreign.invalid"}))
            assert err.value.code == 403
            refreshed = json.load(urllib.request.urlopen(refresh, data=b""))
            row = refreshed["rotation_roles"]["worker"]["candidates"][0]
            assert row["score"] == 3.0 and row["pacing"]["deficit_guard_disabled"] is True
            assert row["pacing"]["label"] == "免保护"
            assert json.load(urllib.request.urlopen(url + "/v1/snapshot"))["rotation_roles"] == refreshed["rotation_roles"]
        finally:
            srv.shutdown()
            thread.join()


def test_install(tmp_path):
    env = dict(os.environ, HOME=str(tmp_path))
    cmd = [ROOT / "install.sh", "--no-launchd"]
    subprocess.run(cmd + ["--dry-run"], env=env, check=True)
    assert not list(tmp_path.iterdir())
    subprocess.run(cmd, env=env, check=True)
    config = tmp_path / ".config/ai-quota-hud/MODEL-POOLS.json"
    assert "pools" in json.loads(config.read_text())
    config.write_text("{}")
    subprocess.run(cmd, env=env, check=True)
    assert config.read_text() == "{}"
    assert (tmp_path / ".local/bin/ao-quota-bridge").is_symlink()
    plist = next((tmp_path / "Library/LaunchAgents").glob("*.plist"))
    assert Path(plistlib.loads(plist.read_bytes())["ProgramArguments"][0]).exists()
    subprocess.run(cmd + ["--uninstall"], env=env, check=True)
    assert not plist.exists() and config.exists()


def test_input_changes_and_idle_timeout(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(bridge, "snapshot", lambda: calls.append(1) or {})
    with bridge.server(0) as srv:
        srv.service_actions()
        assert len(calls) == 1
        assert 29 < srv.next_refresh - bridge.time.monotonic() <= 30
        for i, name in enumerate((".config/ai-quota-hud/quota-snapshot.json",
                                  ".ao/state/quota-pacing.json",
                                  ".ao/state/watchdogs/_global.json"), 2):
            path = tmp_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
            srv.service_actions()
            srv.service_actions()
            assert len(calls) == i
        srv.refresh()
        assert len(calls) == 5


def test_binding_forwards_only_valid_quota_account_key(monkeypatch):
    config = ROOT / "MODEL-POOLS.example.json"
    model = json.loads(config.read_text())["pools"]["worker"][0]["model"]
    base = {
        "candidate_key": f"ao-codex|{model}|aoa_00000000000a",
        "account": "default",
        "provider": "codex",
    }
    valid = bridge._binding({**base, "quota_account_key": "acc_0123456789ab"}, {model})
    assert valid["quota_account_key"] == "acc_0123456789ab"
    for bad in (None, "", "acc_a", "aoa_0123456789ab", "user" + "@example.invalid", "acc_" + "a" * 16):
        assert "quota_account_key" not in bridge._binding({**base, "quota_account_key": bad}, {model})


def test_pacing_surge_schema_and_radar_boundary_invalidation(tmp_path, monkeypatch):
    import datetime

    config = ROOT / "MODEL-POOLS.example.json"
    monkeypatch.setenv("AI_QUOTA_POOLS", str(config))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("AI_QUOTA_HOME", str(tmp_path / ".config/ai-quota-hud"))
    model = json.loads(config.read_text())["pools"]["worker"][0]["model"]
    monkeypatch.setattr(bridge, "alignment", lambda: "unknown")

    # Positive surge case + invalid surge_eta_sec dropped in projection
    pacing_in = {"state": "surplus_urgent", "surge_24h": True, "surge_eta_sec": 43200, "boost_preview": "astra/ultra+fast"}
    monkeypatch.setattr(bridge, "pool", lambda *args: {
        "roles": {"worker": {"current": [{"model": model, "candidate_key": f"ao-codex|{model}|default", "provider": "codex", "eligible": True, "quota_pct": 80, "quota_state": "measured", "pacing": pacing_in}], "next_picks": []}}
    } if args[0] == "rotation" else {})
    data = bridge.snapshot()
    jsonschema.validate(data, DASHBOARD_SCHEMA)
    pace = data["rotation"]["candidates"][0]["pacing"]
    assert pace["surge_24h"] is True and pace["surge_eta_sec"] == 43200 and pace["boost_preview"] == "astra/ultra+fast"

    # Negative schema checks: bool impersonating int, 0, 86401, unknown key, 16-hex, non-bool surge_24h
    for bad_key, bad_val in (
        ("surge_eta_sec", True),
        ("surge_eta_sec", 0),
        ("surge_eta_sec", 86401),
        ("surge_eta_sec", 12.5),
        ("surge_24h", "true"),
        ("extra_unknown", 1),
        ("boost_preview", "0123456789abcdef"),
    ):
        bad = copy.deepcopy(data)
        bad["rotation"]["candidates"][0]["pacing"][bad_key] = bad_val
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(bad, DASHBOARD_SCHEMA)

    # Projection omits surge keys when surge_eta_sec is bool/0/86401
    for bad_eta in (True, 0, 86401):
        proj = bridge._project_rotation_role("worker", {"current": [{"model": model, "provider": "codex", "pacing": {"state": "neutral", "surge_24h": True, "surge_eta_sec": bad_eta}}]}, 60, {model})
        assert "surge_24h" not in proj["candidates"][0]["pacing"]
        assert "surge_eta_sec" not in proj["candidates"][0]["pacing"]

    # Index 9 in _EXTERNAL_INPUT_INDICES and silent boundary invalidation (enter 24h & expire)
    assert 9 in bridge._EXTERNAL_INPUT_INDICES
    t0 = datetime.datetime(2026, 12, 29, 6, 0, 0, tzinfo=datetime.timezone.utc).timestamp()

    def iso(ts):
        return datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    radar_path = tmp_path / ".config/ai-quota-hud/reset-radar.json"
    radar_path.parent.mkdir(parents=True, exist_ok=True)
    radar_path.write_text(json.dumps({
        "schema_version": 1, "generated_at": iso(t0), "expires_at": iso(t0 + 900),
        "ao_surge": {"providers": {"codex": {"target_at": iso(t0 + 86401), "kind": "advance_notice"}}, "quota_buckets": {}},
    }), encoding="utf-8")
    calls = []
    cur_wall = [t0]
    monkeypatch.setattr(bridge.time, "time", lambda: cur_wall[0])
    monkeypatch.setattr(bridge, "snapshot", lambda: calls.append(cur_wall[0]) or {"rotation": {"state": "unavailable"}})
    with bridge.server(0) as srv:
        assert len(calls) == 1
        assert srv._radar_next_boundary_ts == pytest.approx(t0 + 1.0)
        srv.service_actions()
        assert len(calls) == 1
        # Cross enter-24h boundary (86401s -> 86400s) WITHOUT touching file
        cur_wall[0] = t0 + 1.0
        srv.service_actions()
        assert len(calls) == 2
        assert srv._radar_next_boundary_ts == pytest.approx(t0 + 900.0)
        # Cross expires_at WITHOUT touching file
        cur_wall[0] = t0 + 900.0
        srv.service_actions()
        assert len(calls) == 3
        assert srv._radar_next_boundary_ts is None
        # File touch at index 9 invalidates immediately
        radar_path.write_text("{}", encoding="utf-8")
        os.utime(radar_path, (t0 + 10, t0 + 10))
        srv.service_actions()
        assert len(calls) == 4
