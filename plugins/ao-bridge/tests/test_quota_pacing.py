"""跨周期余量配速加减权与周额盈余自动升档单元测试。"""
from __future__ import annotations

import json
import os
import pathlib
import time

import jsonschema
import pytest
from helpers_quota import (
    FakeAOAPI,
    mk_obs,
    run_pool_cli,
    seed_v2,
    write_bailian_config,
    write_codex_auth,
    write_kimi_creds,
    write_minimax_toml,
)

NOW = 1796400000.0
DAY = 86400.0


def _worker_pools() -> dict[str, list[dict]]:
    return {
        "worker": [
            {
                "channel": "ao-codex",
                "harness": "codex",
                "model": "gpt-6.2-sol",
                "effort": "high",
                "fast": False,
                "family": "openai",
                "weight": 3,
                "enabled": True,
            },
            {
                "channel": "ao-kimi",
                "harness": "kimi",
                "model": "bailian/qwen4-max",
                "effort": "on",
                "family": "qwen",
                "weight": 3,
                "enabled": True,
            },
            {
                "channel": "ao-agy",
                "harness": "agy",
                "model": "gemini-4-hydrogen-high",
                "family": "gemini",
                "weight": 2,
                "enabled": True,
            },
            {
                "channel": "ao-kimi",
                "harness": "kimi",
                "model": "minimax/minimax-m4",
                "effort": "medium",
                "family": "minimax",
                "weight": 2,
                "enabled": True,
            },
            {
                "channel": "ao-kimi",
                "harness": "kimi",
                "model": "kimi-code/k3",
                "effort": "high",
                "family": "kimi",
                "weight": 2,
                "enabled": True,
            },
        ],
        "planner": [
            {
                "channel": "ao-codex",
                "harness": "codex",
                "model": "gpt-6.2-sol",
                "effort": "high",
                "fast": False,
                "family": "openai",
                "weight": 3,
                "enabled": True,
            },
        ],
        "reviewer": [
            {
                "channel": "ao-kimi",
                "harness": "kimi",
                "model": "kimi-code/k3",
                "effort": "high",
                "family": "kimi",
                "weight": 3,
                "enabled": True,
            },
        ],
    }


def _view(
    prov: str,
    pct: float | None,
    *,
    period: str | None = None,
    reset_at: float | None = None,
    cycle_pct: float | None = None,
    routing_effect: str = "normal",
    quota_state: str = "measured",
) -> dict:
    return {
        "provider": prov,
        "routing_effect": routing_effect,
        "quota_state": quota_state,
        "remaining_pct": pct,
        "cycle_period": period,
        "cycle_reset_at": reset_at,
        "cycle_remaining_pct": cycle_pct,
    }


def test_compute_pacing_backward_compatible_without_cycle_fields(pool):
    for rec in (
        None,
        {},
        {"remaining_pct": 80.0},
        {"remaining_pct": 80.0, "cycle_period": None, "cycle_reset_at": None},
        {"remaining_pct": None, "cycle_period": "weekly", "cycle_reset_at": NOW + 2 * DAY},
    ):
        p = pool.compute_pacing(rec, now=NOW)
        assert p == {
            "rho": None, "mult": 1.0, "burst_mult": 1.0, "long_rem_pct": None,
            "state": "neutral",
            "surplus_pct": None,
            "days_left": None,
            "score_delta": 0.0,
            "boost_tier": None,
            "label": "-",
            "deficit_guard_disabled": False,
        }


def test_compute_pacing_weekly_urgent_and_moderate_and_deficit(pool):
    for days, rem, state, tier in [(2, 43, "surplus_urgent", "urgent"),
                                   (5, 90, "surplus", "high"),
                                   (5, 30, "deficit_severe", None)]:
        rec = _view("codex", rem, period="weekly", reset_at=NOW+days*DAY, cycle_pct=rem)
        p = pool.compute_pacing(rec, NOW)
        assert (p["state"], p["boost_tier"], p["days_left"]) == (state, tier, days)
        assert p["score_delta"] == 0 and p["rho"] == pytest.approx(rem/100*7/days)
        assert p["surplus_pct"] == round(rem-days/7*100, 1)


def test_compute_pacing_monthly_bailian_deficit_severe_and_end_surplus(pool):
    for days, rem, state, tier, mult in [
        (20, 4.9, "deficit_severe", None, 0.25),
        (15, 35, "deficit_severe", None, 0.25),
        (15, 47, "deficit", None, 0.625),
        (4, 35, "surplus_urgent", "urgent", 1.0),
    ]:
        rec = _view("bailian", rem, period="monthly", reset_at=NOW+days*DAY, cycle_pct=rem)
        p = pool.compute_pacing(rec, NOW)
        assert (p["state"], p["boost_tier"], p["days_left"]) == (state, tier, days)
        assert p["score_delta"] == 0 and p["surplus_pct"] == round(rem-days/30*100, 1)
        assert p["mult"] == pytest.approx(mult)


def test_apply_surplus_boost_all_providers_and_immutability(pool):
    urgent_view = lambda p: _view(p, 43.0, period="weekly", reset_at=NOW + 2 * DAY, cycle_pct=43.0)
    high_view = lambda p: _view(p, 90.0, period="weekly", reset_at=NOW + 5 * DAY, cycle_pct=90.0)

    # Codex: urgent -> gpt-6.3-astra ultra; high -> gpt-6.2-sol ultra
    codex_entry = {"channel": "ao-codex", "harness": "codex", "model": "gpt-6.2-sol", "effort": "high", "fast": False}
    orig_snapshot = dict(codex_entry)
    b_urgent, m_urgent = pool.apply_surplus_boost(codex_entry, urgent_view("codex"), "worker", now=NOW)
    assert codex_entry == orig_snapshot  # 绝不修改原 dict
    assert b_urgent["model"] == "gpt-6.3-astra"
    assert b_urgent["effort"] == "ultra"
    assert b_urgent["fast"] is False
    assert m_urgent is not None and m_urgent["applied"] is True and m_urgent["tier"] == "urgent"
    assert m_urgent["from"]["model"] == "gpt-6.2-sol" and m_urgent["to"]["model"] == "gpt-6.3-astra"

    b_high, m_high = pool.apply_surplus_boost(codex_entry, high_view("codex"), "worker", now=NOW)
    assert b_high["model"] == "gpt-6.2-sol"
    assert b_high["effort"] == "ultra"
    assert b_high["fast"] is False
    assert m_high is not None and m_high["tier"] == "high"

    # agy-gemini has no default cross-model boost (must not switch out of user pool)
    gem_entry = {"channel": "ao-agy", "harness": "agy", "model": "gemini-4-hydrogen-high", "family": "gemini"}
    b_gem, m_gem = pool.apply_surplus_boost(gem_entry, high_view("agy-gemini"), "worker", now=NOW)
    assert b_gem["model"] == "gemini-4-hydrogen-high"
    assert m_gem is None

    # minimax -> effort="max"
    mm_entry = {"channel": "ao-kimi", "harness": "kimi", "model": "minimax/minimax-m4", "effort": "medium", "family": "minimax"}
    b_mm, m_mm = pool.apply_surplus_boost(mm_entry, high_view("minimax"), "worker", now=NOW)
    assert b_mm["model"] == "minimax/minimax-m4"
    assert b_mm["effort"] == "max"
    assert m_mm is not None and m_mm["to"]["effort"] == "max"

    # kimi-code -> model="kimi-code/k3.1-pro", effort="max"
    k_entry = {"channel": "ao-kimi", "harness": "kimi", "model": "kimi-code/k3", "effort": "high", "family": "kimi"}
    b_k, m_k = pool.apply_surplus_boost(k_entry, high_view("kimi-code"), "worker", now=NOW)
    assert b_k["model"] == "kimi-code/k3.1-pro"
    assert b_k["effort"] == "max"
    assert m_k is not None and m_k["to"] == {"model": "kimi-code/k3.1-pro", "effort": "max"}


def test_5h_low_bucket_blocks_boost_even_with_weekly_surplus(pool):
    codex_entry = {"channel": "ao-codex", "harness": "codex", "model": "gpt-6.2-sol", "effort": "high", "fast": False}
    view_low_5h = dict(_view("kimi-code", 19.9, period="weekly", reset_at=NOW + 2 * DAY, cycle_pct=80),
                       burst_remaining_pct=19.9)
    kimi_entry = {"channel": "ao-kimi", "harness": "kimi", "model": "kimi-code/k3", "effort": "high", "family": "kimi"}
    b, m = pool.apply_surplus_boost(kimi_entry, view_low_5h, "worker", now=NOW)
    assert m is None
    assert b["model"] == "kimi-code/k3" and b["effort"] == "high"

    view_ok_5h = dict(_view("codex", 20, period="weekly", reset_at=NOW + 2 * DAY, cycle_pct=43),
                      burst_remaining_pct=20)
    b2, m2 = pool.apply_surplus_boost(codex_entry, view_ok_5h, "worker", now=NOW)
    assert m2 is not None and b2["model"] == "gpt-6.3-astra"


def test_roles_entry_flag_and_env_toggles(pool, monkeypatch):
    codex_entry = {"channel": "ao-codex", "harness": "codex", "model": "gpt-6.2-sol", "effort": "high", "fast": False}
    kimi_entry = {"channel": "ao-kimi", "harness": "kimi", "model": "kimi-code/k3", "effort": "high", "family": "kimi"}
    v_codex = _view("codex", 43.0, period="weekly", reset_at=NOW + 2 * DAY, cycle_pct=43.0)
    v_kimi = _view("kimi-code", 86.0, period="weekly", reset_at=NOW + 5 * DAY, cycle_pct=86.0)

    # planner / reviewer 不触发 worker 自动升档
    assert pool.apply_surplus_boost(codex_entry, v_codex, "planner", now=NOW)[1] is None
    assert pool.apply_surplus_boost(kimi_entry, v_kimi, "reviewer", now=NOW)[1] is None

    # allow_surplus_boost=False 不触发升档
    opt_out = {**codex_entry, "allow_surplus_boost": False}
    assert pool.apply_surplus_boost(opt_out, v_codex, "worker", now=NOW)[1] is None

    # AO_POOL_SURPLUS_BOOST=0 关闭升档但保留配速计算
    monkeypatch.setenv("AO_POOL_SURPLUS_BOOST", "0")
    assert pool.compute_pacing(v_codex, now=NOW)["rho"] == pytest.approx(1.505)
    assert pool.apply_surplus_boost(codex_entry, v_codex, "worker", now=NOW)[1] is None
    monkeypatch.delenv("AO_POOL_SURPLUS_BOOST")

    # AO_POOL_PACING=0 全局关闭配速与升档
    monkeypatch.setenv("AO_POOL_PACING", "0")
    assert pool.compute_pacing(v_codex, now=NOW)["score_delta"] == 0.0
    assert pool.apply_surplus_boost(codex_entry, v_codex, "worker", now=NOW)[1] is None


def test_routing_prefers_weekly_surplus_over_monthly_deficit_and_tracks_base_model(pool, iso_home):
    pools = _worker_pools()
    pools["worker"].insert(0, {
        "channel": "ao-codex", "harness": "codex", "model": "gpt-6.3-astra",
        "effort": "high", "fast": False, "family": "openai", "weight": 0, "enabled": True,
    })
    quotas = {
        "codex": _view("codex", 43.0, period="weekly", reset_at=NOW + 2 * DAY, cycle_pct=43.0),
        "bailian": _view("bailian", 4.9, period="monthly", reset_at=NOW + 20 * DAY, cycle_pct=4.9),
        "agy-gemini": _view("agy-gemini", 86.0, period="weekly", reset_at=NOW + 5 * DAY, cycle_pct=86.0),
        "minimax": _view("minimax", 50.0, period="weekly", reset_at=NOW + 3.5 * DAY, cycle_pct=50.0),
        "kimi-code": _view("kimi-code", 50.0, period="weekly", reset_at=NOW + 3.5 * DAY, cycle_pct=50.0),
    }
    rot_state = {"version": 1, "roles": {"worker": {"events": []}}}
    chosen1, _, _, _, meta1 = pool.select_candidate(
        pools, "worker", set(), set(), {},
        quotas=quotas, use_quota=True, use_rotation=True,
        rotation_state=rot_state, active_counts={},
    )
    # 现时 now 与 NOW+2*DAY 仅作相对测试时直接把 reset_at 设为 time.time()+...
    now_real = time.time()
    quotas_live = {
        "codex": _view("codex", 43.0, period="weekly", reset_at=now_real + 2 * DAY, cycle_pct=43.0),
        "bailian": _view("bailian", 4.9, period="monthly", reset_at=now_real + 20 * DAY, cycle_pct=4.9),
        "agy-gemini": _view("agy-gemini", 86.0, period="weekly", reset_at=now_real + 5 * DAY, cycle_pct=86.0),
        "minimax": _view("minimax", 50.0, period="weekly", reset_at=now_real + 3.5 * DAY, cycle_pct=50.0),
        "kimi-code": _view("kimi-code", 50.0, period="weekly", reset_at=now_real + 3.5 * DAY, cycle_pct=50.0),
    }
    # 写入真实轮转文件，验证 commit_rotation 记录 base_model（gpt-6.2-sol），而非升档后的 gpt-6.3-astra
    chosen, _, _, _, meta = pool.select_candidate(
        pools, "worker", set(), set(), {},
        quotas=quotas_live, use_quota=True, use_rotation=True,
        commit_rotation=True, active_counts={},
    )
    assert chosen["model"] == "gpt-6.3-astra"
    assert chosen["effort"] == "ultra"
    assert chosen["fast"] is False
    assert meta["chosen_score"] == 3.0
    assert meta["pacing_boost"]["applied"] is True
    assert meta["base_model"] == "gpt-6.2-sol"

    saved_rot = json.loads(pathlib.Path(os.environ["AO_POOL_ROTATION_FILE"]).read_text(encoding="utf-8"))
    assert saved_rot["roles"]["worker"]["last_model"] == "gpt-6.2-sol"
    assert saved_rot["roles"]["worker"]["events"][-1]["model"] == "gpt-6.2-sol"

    chosen2, _, _, _, meta2 = pool.select_candidate(
        pools, "worker", set(), set(), {},
        quotas=quotas_live, use_quota=True, use_rotation=True,
        commit_rotation=True, active_counts={},
    )
    assert chosen2["model"] != "bailian/qwen4-max"


def test_fetchers_populate_cycle_fields_and_last_ok_inherit(pool, iso_home, monkeypatch):
    # 1. _agy_build_group: 5h 低但 7d 高，cycle_remaining_pct 不受 5h 桶干扰
    q_agy = {
        "gemini-5h": {"remaining_fraction": 0.15, "reset_time": "2026-12-10T05:00:00Z"},
        "gemini-weekly": {"remaining_fraction": 0.85, "reset_time": "2026-12-14T00:00:00Z"},
    }
    obs_agy = pool._agy_build_group("agy-gemini", q_agy, "gemini-5h", "gemini-weekly", NOW, "a" * 12, "b" * 16, "c" * 12)
    assert (obs_agy["burst_remaining_pct"], obs_agy["weekly_remaining_pct"]) == (15, 85)
    assert obs_agy["remaining_pct"] == 15.0
    assert obs_agy["cycle_period"] == "weekly"
    assert obs_agy["cycle_remaining_pct"] == 85.0
    assert obs_agy["cycle_reset_at"] == pytest.approx(pool._to_epoch_sec("2026-12-14T00:00:00Z"))

    # 2. _fetch_quota_codex
    write_codex_auth(iso_home, "acct-1")
    monkeypatch.setattr(pool.fp, "codex_account_info", lambda timeout=4.0: {
        "fp": type("FP", (), {"status": "ok", "fp_full": "d" * 16})(),
        "evidence_sig": "e" * 12,
        "account_revision": 5,
        "active_account_id": "acct-1",
        "auth_state": "authorized",
        "capacity": {"remainingPercent": 43.0, "resetsAt": "2026-12-11T12:00:00Z", "state": "ok"},
    })
    obs_codex = pool._fetch_quota_codex()
    assert obs_codex["burst_remaining_pct"] is None and obs_codex["weekly_remaining_pct"] == 43
    assert obs_codex["cycle_period"] == "weekly"
    assert obs_codex["cycle_remaining_pct"] == 43.0
    assert obs_codex["cycle_reset_at"] == pytest.approx(pool._to_epoch_sec("2026-12-11T12:00:00Z"))

    # 3. _fetch_quota_bailian (per1MonthResetTime ms -> s)
    write_bailian_config(iso_home, "sess-1")
    bl_bin = pathlib.Path(os.environ["BL_BIN"])
    bl_bin.write_text(
        "#!/usr/bin/env python3\nimport json, sys\n"
        "if 'console' in sys.argv[1:2]: sys.exit(1)\n"
        "print(json.dumps({'hasQuotaData': True, 'per5HourPercentage': 0.1, 'per5HourResetTime': 1796500000000, "
        "'per1WeekPercentage': 0.3, 'per1MonthPercentage': 0.951, 'per1MonthResetTime': 1798128000000}))\n",
        encoding="utf-8",
    )
    bl_bin.chmod(0o755)
    obs_bl = pool._fetch_quota_bailian()
    assert (obs_bl["burst_remaining_pct"], obs_bl["weekly_remaining_pct"], obs_bl["monthly_remaining_pct"]) == (90, 70, 4.9)
    assert obs_bl["cycle_period"] == "monthly"
    assert obs_bl["cycle_remaining_pct"] == pytest.approx(4.9, abs=0.1)
    assert obs_bl["cycle_reset_at"] == pytest.approx(1798128000.0)

    # 4. last_ok 合并：同账号保留有效 cycle_*，异账号不继承
    old = mk_obs("bailian", account_fp="a" * 16, now=NOW - 60, remaining_pct=10.0)
    old["cycle_period"] = "monthly"
    old["cycle_reset_at"] = 1798128000.0
    old["cycle_remaining_pct"] = 10.0
    old["last_ok"].update({"cycle_period": "monthly", "cycle_reset_at": 1798128000.0, "cycle_remaining_pct": 10.0})

    new_same = mk_obs("bailian", account_fp="a" * 16, now=NOW, remaining_pct=8.0)
    merged_same = pool._merge_record(old, new_same, NOW)
    assert merged_same["last_ok"]["cycle_period"] == "monthly"
    assert merged_same["last_ok"]["cycle_reset_at"] == 1798128000.0

    new_other = mk_obs("bailian", account_fp="f" * 16, now=NOW + 10, remaining_pct=90.0)
    merged_other = pool._merge_record(old, new_other, NOW + 10)
    assert merged_other["last_ok"].get("cycle_period") is None


def test_cli_rotation_pick_spawn_and_bridge_snapshot_pacing(tmp_path, iso_home, monkeypatch, quota_fixtures, fp):
    # 准备包含周期字段的 v2 缓存 + pools 文件
    pools_file = tmp_path / "MODEL-POOLS.json"
    cli_pools = _worker_pools()
    cli_pools["worker"].insert(0, {
        "channel": "ao-codex", "harness": "codex", "model": "gpt-6.3-astra",
        "effort": "high", "fast": False, "family": "openai", "weight": 0, "enabled": True,
    })
    pools_file.write_text(json.dumps({"version": 1, "pools": cli_pools}), encoding="utf-8")

    write_codex_auth(iso_home, "acct-codex")
    write_kimi_creds(iso_home, "kimi-u")
    write_bailian_config(iso_home, "bl-u")
    write_minimax_toml(iso_home, "mm-k")

    # 用 FakeAOAPI + seed_v2 写入带周期字段的缓存
    accounts = [
        {
            "id": "acct-codex",
            "active": True,
            "authentication": {"state": "authorized"},
            "capacity": {"remainingPercent": 43.0, "resetsAt": "2026-12-11T12:00:00Z"},
        }
    ]
    with FakeAOAPI(accounts=accounts, active_account_id="acct-codex", account_revision=1) as ao:
        monkeypatch.setenv("AO_API_BASE", ao.base)
        now = time.time()
        codex_fp = fp.codex_account_info()["fp"].fp_full
        bl_fp = fp.identity("bailian").fp_full
        km_fp = fp.identity("kimi").fp_full
        mm_fp = fp.identity("minimax").fp_full

        seed_v2(iso_home, {
            "codex": {
                **mk_obs("codex", account_fp=codex_fp, now=now - 10, remaining_pct=43.0),
                "cycle_period": "weekly", "cycle_reset_at": now + 2 * DAY, "cycle_remaining_pct": 43.0,
                "last_ok": {
                    "remaining_pct": 43.0, "observed_at": now - 10, "account_fp": codex_fp, "generation": "c" * 12,
                    "cycle_period": "weekly", "cycle_reset_at": now + 2 * DAY, "cycle_remaining_pct": 43.0,
                },
            },
            "bailian": {
                **mk_obs("bailian", account_fp=bl_fp, now=now - 10, remaining_pct=4.9),
                "cycle_period": "monthly", "cycle_reset_at": now + 20 * DAY, "cycle_remaining_pct": 4.9,
                "last_ok": {
                    "remaining_pct": 4.9, "observed_at": now - 10, "account_fp": bl_fp, "generation": "c" * 12,
                    "cycle_period": "monthly", "cycle_reset_at": now + 20 * DAY, "cycle_remaining_pct": 4.9,
                },
            },
            "kimi-code": {
                **mk_obs("kimi-code", account_fp=km_fp, now=now - 10, remaining_pct=86.0),
                "cycle_period": "weekly", "cycle_reset_at": now + 5 * DAY, "cycle_remaining_pct": 86.0,
                "last_ok": {
                    "remaining_pct": 86.0, "observed_at": now - 10, "account_fp": km_fp, "generation": "c" * 12,
                    "cycle_period": "weekly", "cycle_reset_at": now + 5 * DAY, "cycle_remaining_pct": 86.0,
                },
            },
            "minimax": {
                **mk_obs("minimax", account_fp=mm_fp, now=now - 10, remaining_pct=50.0),
                "cycle_period": "weekly", "cycle_reset_at": now + 3.5 * DAY, "cycle_remaining_pct": 50.0,
                "last_ok": {
                    "remaining_pct": 50.0, "observed_at": now - 10, "account_fp": mm_fp, "generation": "c" * 12,
                    "cycle_period": "weekly", "cycle_reset_at": now + 3.5 * DAY, "cycle_remaining_pct": 50.0,
                },
            },
        })

        # 1. quota --json 通过 public_view_schema.json
        pub_schema = json.loads((quota_fixtures / "public_view_schema.json").read_text(encoding="utf-8"))
        pq = run_pool_cli(["quota", "--no-agy", "--json"])
        assert pq.returncode == 0, pq.stderr
        for v in json.loads(pq.stdout)["providers"]:
            jsonschema.validate(v, pub_schema)

        # 2. rotation --json 与文本展示配速与 boost_preview
        pr_json = run_pool_cli(["rotation", "--pools", str(pools_file), "--role", "worker", "--steps", "3", "--cache-only", "--json"])
        assert pr_json.returncode == 0, pr_json.stderr
        rot = json.loads(pr_json.stdout)["roles"]["worker"]
        by_m = {c["model"]: c for c in rot["current"]}
        assert by_m["gpt-6.2-sol"]["pacing"]["state"] == "surplus_urgent"
        assert by_m["gpt-6.2-sol"]["pacing"]["mult"] == 1.0
        assert by_m["gpt-6.2-sol"]["pacing"]["boost_preview"] == "astra"
        assert by_m["bailian/qwen4-max"]["pacing"]["state"] == "deficit_severe"
        assert by_m["bailian/qwen4-max"]["pacing"]["mult"] == 0.25
        assert by_m["bailian/qwen4-max"]["pacing"]["boost_preview"] is None
        assert by_m["bailian/qwen4-max"]["skip_reason"] == "exhausted"
        assert by_m["bailian/qwen4-max"]["score"] == 0.0
        assert rot["next_picks"][0]["model"] == "gpt-6.3-astra"

        pr_txt = run_pool_cli(["rotation", "--pools", str(pools_file), "--role", "worker", "--steps", "3", "--cache-only"])
        assert pr_txt.returncode == 0, pr_txt.stderr
        assert "↑升档" in pr_txt.stdout
        assert "↓保护" in pr_txt.stdout

        assert run_pool_cli(["pacing", "--disable-deficit", "bailian"]).returncode == 0
        refreshed = run_pool_cli(["rotation", "--pools", str(pools_file), "--role", "worker", "--cache-only", "--json"])
        rows = {c["provider"]: c for c in json.loads(refreshed.stdout)["roles"]["worker"]["current"]}
        assert rows["bailian"]["pacing"]["deficit_guard_disabled"] is True
        assert rows["bailian"]["pacing"]["label"] == "免保护"
        assert rows["bailian"]["pacing"]["mult"] == by_m["bailian/qwen4-max"]["pacing"]["mult"] * 4
        assert rows["bailian"]["skip_reason"] == "low_quota"
        assert rows["bailian"]["score"] == by_m["bailian/qwen4-max"]["weight"]
        assert rows["codex"]["pacing"]["deficit_guard_disabled"] is False
        assert rows["codex"]["pacing"]["boost_preview"] == "astra"
        assert run_pool_cli(["pacing", "--enable-deficit", "bailian"]).returncode == 0

        # 3. pick --json 与 spawn --dry-run 反映升档后模型与 quota.pacing_boost
        pp = run_pool_cli(["pick", "--pools", str(pools_file), "--role", "worker", "--peek", "--json"])
        assert pp.returncode == 0, pp.stderr
        pick_out = json.loads(pp.stdout)
        assert pick_out["model"] == "gpt-6.3-astra"
        assert pick_out["effort"] == "ultra"
        assert pick_out["fast"] is False
        assert pick_out["quota"]["pacing_boost"]["applied"] is True

        ps = run_pool_cli(["spawn", "--pools", str(pools_file), "--role", "worker", "--project", "p1", "--name", "w1", "--prompt", "hi", "--dry-run"])
        assert ps.returncode == 0, ps.stderr
        spawn_out = json.loads(ps.stdout)
        assert spawn_out["model"] == "gpt-6.3-astra"
        assert spawn_out["effort"] == "ultra"
        assert spawn_out["fast"] is False
        assert spawn_out.get("fastMode", False) is False
        assert spawn_out["quota"]["pacing_boost"]["applied"] is True


def test_codex_48h_guardrail_blocks_mild_deficit_boost(pool):
    # 剩 47h (time_left=28.0%) 但仅余 26% -> surplus_pct=-2.0 (< 5.0%)，不应误升档
    rec_deficit = _view("codex", 26.0, period="weekly", reset_at=NOW + 47 * 3600.0, cycle_pct=26.0)
    p = pool.compute_pacing(rec_deficit, now=NOW)
    assert p["surplus_pct"] == pytest.approx(-2.0, abs=0.1)
    assert p["state"] == "neutral"
    assert p["score_delta"] == 0.0
    assert p["boost_tier"] is None
    codex_entry = {"channel": "ao-codex", "harness": "codex", "model": "gpt-6.2-sol", "effort": "high", "fast": False}
    boosted, meta = pool.apply_surplus_boost(codex_entry, rec_deficit, "worker", now=NOW)
    assert meta is None
    assert boosted["model"] == "gpt-6.2-sol"

    # 剩 47h 但余 35% -> surplus_pct=+7.0 (>= 5.0%)，允许 urgent 升档
    rec_surplus = _view("codex", 35.0, period="weekly", reset_at=NOW + 47 * 3600.0, cycle_pct=35.0)
    p2 = pool.compute_pacing(rec_surplus, now=NOW)
    assert p2["state"] == "surplus_urgent"
    assert p2["boost_tier"] == "urgent"


def test_kimi_tightest_valid_window(pool, iso_home, monkeypatch):
    rec_sev = {
        **_view("kimi-code", 95.0, period="weekly", reset_at=NOW + 5 * DAY, cycle_pct=95.0),
        "monthly_remaining_pct": 10.0,
        "monthly_reset_at": NOW + 20 * DAY,
    }
    p_sev = pool.compute_pacing(rec_sev, now=NOW)
    assert p_sev["state"] == "deficit_severe"
    assert p_sev["mult"] == 0.25
    assert p_sev["boost_tier"] is None
    kimi_entry = {"channel": "ao-kimi", "harness": "kimi", "model": "kimi-code/k3", "effort": "high", "family": "kimi"}
    b, m = pool.apply_surplus_boost(kimi_entry, rec_sev, "worker", now=NOW)
    assert m is None and b["model"] == "kimi-code/k3" and b["effort"] == "high"

    rec_low = {
        **_view("kimi-code", 95.0, period="weekly", reset_at=NOW + 5 * DAY, cycle_pct=95.0),
        "monthly_remaining_pct": 20.0,
        "monthly_reset_at": None,
    }
    p_low = pool.compute_pacing(rec_low, now=NOW)
    assert p_low["state"] == "surplus"
    assert p_low["mult"] == 1.0
    assert p_low["boost_tier"] == "high"

    rec_pace_def = {
        **_view("kimi-code", 95.0, period="weekly", reset_at=NOW + 5 * DAY, cycle_pct=95.0),
        "monthly_remaining_pct": 45.0,
        "monthly_reset_at": NOW + 20 * DAY,
    }
    p_pd = pool.compute_pacing(rec_pace_def, now=NOW)
    assert p_pd["state"] == "deficit"
    assert p_pd["mult"] == pytest.approx(0.675)
    assert p_pd["boost_tier"] is None

    rec_ok = {
        **_view("kimi-code", 95.0, period="weekly", reset_at=NOW + 5 * DAY, cycle_pct=95.0),
        "monthly_remaining_pct": 70.0,
        "monthly_reset_at": NOW + 15 * DAY,
    }
    p_ok = pool.compute_pacing(rec_ok, now=NOW)
    assert p_ok["state"] == "surplus"
    assert p_ok["mult"] == 1.0
    assert p_ok["boost_tier"] == "high"
    b_ok, m_ok = pool.apply_surplus_boost(kimi_entry, rec_ok, "worker", now=NOW)
    assert m_ok is not None and b_ok["model"] == "kimi-code/k3.1-pro" and b_ok["effort"] == "max"

    # 5. _fetch_quota_kimi 择新读取同账号本地快照 kimi-monthly 与 provider-resets.json
    write_kimi_creds(iso_home, "kimi-user-1")
    kimi_fp8 = pool.fp.identity("kimi").fp_full[:8]
    cb_snap = iso_home / ".config/ai-quota-hud/widget-snapshot.json"
    cb_snap.parent.mkdir(parents=True, exist_ok=True)
    cb_snap.write_text(json.dumps({
        "generatedAt": "2026-12-09T10:00:00Z",
        "entries": [{"provider": "kimi", "account_fp8": kimi_fp8, "usageRows": [{"id": "kimi-monthly", "percentLeft": 40.0}]}],
    }), encoding="utf-8")
    man_snap = iso_home / ".ao/state/quota-bridge/manual-widget-snapshot.json"
    man_snap.parent.mkdir(parents=True, exist_ok=True)
    man_snap.write_text(json.dumps({
        "generatedAt": "2026-12-09T12:00:00Z",
        "entries": [{"provider": "kimi", "account_fp8": kimi_fp8, "usageRows": [{"id": "kimi-monthly", "percentLeft": 12.3}]}],
    }), encoding="utf-8")
    pr_file = iso_home / ".ao/state/quota-bridge/provider-resets.json"
    pr_file.write_text(json.dumps({"kimi_fp8": kimi_fp8, "kimi_monthly": "2026-12-28T04:44:44Z"}), encoding="utf-8")

    class _Resp:
        def __init__(self, payload):
            self._p = payload
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def read(self):
            return json.dumps(self._p).encode()

    monkeypatch.setattr(
        pool.urllib.request,
        "urlopen",
        lambda req, timeout=5.0: _Resp({
            "usages": {
                "limit_5h": {"used_ratio": 0.0, "reset_time": "2026-12-09T17:00:00Z"},
                "limit_7d": {"used_ratio": 0.05, "reset_time": "2026-12-16T04:44:44Z"},
            }
        }),
    )
    obs = pool._fetch_quota_kimi()
    assert obs is not None and obs["status"] == "ok"
    assert obs["monthly_remaining_pct"] == 12.3
    assert obs["monthly_reset_at"] == pytest.approx(pool._to_epoch_sec("2026-12-28T04:44:44Z"))


def test_workbuddy_snapshot_fallback_and_gate2_skip(pool, iso_home, quota_fixtures):
    # 1. 无凭据且无快照 -> 保持原 auth_required / probe_denied
    obs_none = pool._fetch_quota_codebuddy()
    assert obs_none["status"] == "auth_required"
    assert obs_none["status_class"] == "probe_denied"

    # 2. 快照过期 (> 3600s) -> 保持 auth_required
    cb_snap = iso_home / ".config/ai-quota-hud/widget-snapshot.json"
    cb_snap.parent.mkdir(parents=True, exist_ok=True)
    cb_snap.write_text(json.dumps({
        "generatedAt": "2020-01-01T00:00:00Z",
        "entries": [{
            "provider": "workbuddy",
            "updatedAt": "2020-01-01T00:00:00Z",
            "primary": {"resetsAt": "2020-01-20T00:00:00Z", "usedPercent": 100},
            "usageRows": [{"id": "primary", "percentLeft": 0}],
        }],
    }), encoding="utf-8")
    assert pool._fetch_quota_codebuddy()["status"] == "auth_required"

    # 3. 新鲜本地快照 0% -> 读出 ok (source=widget_snapshot)，Gate 2 自动跳过 codebuddy-cli
    now = time.time()
    now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 30))
    reset_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now + 15 * DAY))
    cb_snap.write_text(json.dumps({
        "generatedAt": now_iso,
        "entries": [{
            "provider": "workbuddy",
            "updatedAt": now_iso,
            "primary": {"resetsAt": reset_iso, "usedPercent": 100, "resetDescription": "0 / 52,200 credits left"},
            "usageRows": [{"id": "primary", "percentLeft": 0}],
        }],
    }), encoding="utf-8")

    assert pool._observe_and_commit("codebuddy", pool._fetch_quota_codebuddy) is True
    views = pool.load_quotas(refresh_fast=False, refresh_agy=False, cache_only=True)
    wb_view = views["codebuddy"]
    pub_schema = json.loads((quota_fixtures / "public_view_schema.json").read_text(encoding="utf-8"))
    jsonschema.validate(wb_view, pub_schema)
    assert wb_view["source"] == "widget_snapshot"
    assert wb_view["quota_state"] == "measured"
    assert wb_view["routing_effect"] == "normal"
    assert wb_view["remaining_pct"] == 0.0
    assert wb_view["credits_remaining"] == 0 and wb_view["credits_total"] == 52200
    assert wb_view["burst_remaining_pct"] is None and wb_view["monthly_remaining_pct"] == wb_view["cycle_remaining_pct"]
    assert wb_view["cycle_period"] == "monthly"
    assert wb_view["cycle_remaining_pct"] == 0.0

    pools = {
        "worker": [
            {"channel": "codebuddy-cli", "model": "deepseek-v4.1-flash", "weight": 2, "enabled": True},
            {"channel": "codebuddy-cli", "model": "glm-5.4", "effort": "max", "family": "glm", "weight": 3, "enabled": True},
            {"channel": "ao-codex", "harness": "codex", "model": "gpt-6.2-sol", "effort": "high", "fast": False, "family": "openai", "weight": 2, "enabled": True},
        ]
    }
    views["codex"] = _view("codex", 60.0, period="weekly", reset_at=now + 4 * DAY, cycle_pct=60.0)
    chosen, _, _, _, meta = pool.select_candidate(
        pools, "worker", set(), set(), {},
        quotas=views, use_quota=True, use_rotation=True,
        rotation_state={"version": 1, "roles": {}}, active_counts={},
    )
    assert chosen["model"] == "gpt-6.2-sol"
    assert any(s["model"] == "glm-5.4" and s["provider"] == "codebuddy" for s in meta["low_quota_skipped"])
    assert any(s["model"] == "deepseek-v4.1-flash" for s in meta["low_quota_skipped"])


def test_workbuddy_prefers_v2_daemon_snapshot_and_falls_back(pool, iso_home):
    now = time.time()
    fresh_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 20))
    reset_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now + 10 * DAY))
    stale_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 7200))

    v2_path = iso_home / ".config" / "ai-quota-hud" / "quota-snapshot.json"
    v2_path.parent.mkdir(parents=True, exist_ok=True)
    v2_path.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "generated_at": fresh_iso,
                "channels": [
                    {
                        "id": "workbuddy",
                        "name": "WorkBuddy",
                        "detected": True,
                        "status": "ok",
                        "updated_at": fresh_iso,
                        "gauges": [
                            {"period": "月", "window_minutes": 43200, "remaining_pct": 0.4, "resets_at": reset_iso}
                        ],
                        "credits": {"total": 52600.0, "used": 52402.03, "remaining": 197.97, "unit": "分"},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    obs = pool._fetch_quota_codebuddy()
    assert obs["status"] == "ok"
    assert obs["source"] == "widget_snapshot"
    assert obs["remaining_pct"] == pytest.approx(0.4)
    assert obs["credits_remaining"] == pytest.approx(197.97)
    assert obs["credits_total"] == pytest.approx(52600.0)
    assert obs["cycle_reset_at"] == pytest.approx(pool._to_epoch_sec(reset_iso))

    cb_snap = iso_home / ".config/ai-quota-hud/widget-snapshot.json"
    cb_snap.parent.mkdir(parents=True, exist_ok=True)
    cb_snap.write_text(
        json.dumps(
            {
                "generatedAt": fresh_iso,
                "entries": [
                    {
                        "provider": "workbuddy",
                        "updatedAt": fresh_iso,
                        "primary": {"resetsAt": reset_iso, "usedPercent": 80, "resetDescription": "10,000 / 50,000 credits left"},
                        "usageRows": [{"id": "primary", "percentLeft": 20}],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    v2_path.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "generated_at": stale_iso,
                "channels": [
                    {
                        "id": "workbuddy",
                        "status": "auth_required",
                        "updated_at": fresh_iso,
                        "gauges": [{"period": "月", "remaining_pct": 99.0, "resets_at": reset_iso}],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    obs_fb = pool._fetch_quota_codebuddy()
    assert obs_fb["status"] == "ok"
    assert obs_fb["remaining_pct"] == pytest.approx(20.0)
    assert obs_fb["credits_remaining"] == pytest.approx(10000.0)


def test_pacing_file_and_environment(pool, tmp_path, monkeypatch):
    path = tmp_path / "custom.json"
    monkeypatch.setenv("AO_POOL_PACING_CONFIG", str(path))
    path.write_text(json.dumps({
        "version": 2, "rho_max": 1.3,
        "boost_rules": {"codex": {"high": {"model": "custom", "effort": "max", "fast": True}}},
    }))
    entry = {"channel": "ao-codex", "model": "base"}
    view = _view("codex", 95, period="weekly", reset_at=NOW + 5 * DAY, cycle_pct=95)
    assert pool.compute_pacing(view, now=NOW)["mult"] == 1.3
    boosted, _ = pool.apply_surplus_boost(entry, view, "worker", now=NOW)
    assert (boosted["model"], boosted["effort"], boosted["fast"]) == ("custom", "max", False)
    monkeypatch.setenv("AO_POOL_SURPLUS_BOOST", "0")
    assert pool.apply_surplus_boost(entry, view, "worker", now=NOW)[1] is None
    monkeypatch.setenv("AO_POOL_PACING", "0")
    assert pool.compute_pacing(view, now=NOW)["score_delta"] == 0
    assert pool.load_pacing_config()["enabled"] is False


def test_pacing_init_and_show(pool, tmp_path, monkeypatch):
    path = tmp_path / "state" / "pacing.json"
    monkeypatch.setenv("AO_POOL_PACING_CONFIG", str(path))
    assert run_pool_cli(["pacing", "--init"]).returncode == 0
    assert (path.stat().st_mode & 0o777) == 0o600
    path.write_text("{")
    run_pool_cli(["pacing", "--init"])
    assert path.read_text() == "{"
    assert json.loads(run_pool_cli(["pacing", "--show"]).stdout) == pool.DEFAULT_PACING_CONFIG
    assert run_pool_cli(["pacing", "--init", "--force"]).returncode == 0
    assert json.loads(path.read_text()) == pool.DEFAULT_PACING_CONFIG


@pytest.mark.parametrize("date,days", [("2026-03-31",31), ("2026-03-29",29),
                                      ("2026-05-31",31), ("2027-01-24",31), ("2024-03-31",31),
                                      ("2026-03-01",28)])
def test_runway_calendar_and_week_equivalence(pool, date, days):
    from datetime import datetime
    end = datetime.fromisoformat(date+"T00:00:00+00:00").timestamp()
    assert pool._calendar_month_duration_sec(end) == days*DAY
    p_wk_surp = pool.compute_pacing({"weekly_remaining_pct": 60, "weekly_reset_at": end}, end - 7 * DAY / 2)
    p_mo_surp = pool.compute_pacing({"monthly_remaining_pct": 60, "monthly_reset_at": end}, end - days * DAY / 2)
    assert p_wk_surp["rho"] == pytest.approx(1.2, abs=1e-6)
    assert p_mo_surp["rho"] == pytest.approx(1.2, abs=1e-6)
    assert abs(p_wk_surp["rho"] - p_mo_surp["rho"]) <= 1e-6
    ts_half = end - days * DAY / 2
    p_wk_def = pool.compute_pacing({"weekly_remaining_pct": 30, "weekly_reset_at": end}, end - 7 * DAY / 2)
    p_dual_def = pool.compute_pacing(
        {"weekly_remaining_pct": 30, "weekly_reset_at": ts_half + 7 * DAY / 2,
         "monthly_remaining_pct": 30, "monthly_reset_at": end},
        ts_half,
    )
    assert p_wk_def["rho"] == pytest.approx(0.6, abs=1e-6)
    assert abs(p_wk_def["rho"] - p_dual_def["rho"]) <= 1e-6
    p_mo_def = pool.compute_pacing({"monthly_remaining_pct": 30, "monthly_reset_at": end}, ts_half)
    assert p_mo_def["rho"] == 0.0


def test_runway_burst_expiry_and_kimi(pool, monkeypatch):
    rec = dict(burst_remaining_pct=10, weekly_remaining_pct=95, weekly_reset_at=NOW,
               monthly_remaining_pct=100, monthly_reset_at=NOW-1)
    p = pool.compute_pacing(rec, NOW)
    assert (p["rho"], p["mult"], p["burst_mult"], p["boost_tier"]) == (None, 1, 0.5, None)
    rec.update(monthly_remaining_pct=12.9, monthly_reset_at=NOW+2.9*DAY)
    p = pool.compute_pacing(rec, NOW, "kimi-code")
    assert p["rho"] == pytest.approx(1.33, abs=0.01) and p["state"] == "surplus"
    assert p["boost_tier"] is None and p["mult"] == 1 and p["burst_mult"] == 0.5
    for disabled in (False, True):
        if disabled:
            monkeypatch.setenv("AO_POOL_PACING", "0")
        p = pool.compute_pacing(rec, NOW, use_pacing=disabled)
        assert (p["rho"], p["mult"], p["burst_mult"], p["boost_tier"]) == (None, 1, 1, None)


def test_runway_migration(pool, tmp_path, monkeypatch):
    path = tmp_path / "quota-pacing.json"
    monkeypatch.setenv("AO_POOL_PACING_CONFIG", str(path))
    def run(*args):
        result = run_pool_cli(["pacing", *args])
        assert result.returncode == 0, result.stderr
        return json.loads(path.read_text())
    assert run("--disable") == {"version": 1, "enabled": False}
    orig = dict(version=1, enabled=False, min_effective_pct_for_boost=50, extra=[1],
                deficit_guard_disabled_providers=["codex"], boost_rules={"codex":{"high":{"effort":"max"}}})
    path.write_text(json.dumps(orig))
    assert run("--enable") == dict(orig, enabled=True)
    rec = dict(weekly_remaining_pct=45, weekly_reset_at=NOW+DAY)
    assert pool.compute_pacing(rec, NOW)["boost_tier"] is None
    assert run("--disable") == orig
    assert run("--set-rho-max","1.5") == dict(orig, version=2, rho_max=1.5)
    backup = tmp_path/"quota-pacing.v1.bak.json"
    assert backup.stat().st_mode & 0o777 == 0o600
    assert run("--enable") == dict(orig, version=2, rho_max=1.5, enabled=True)
    assert pool.compute_pacing(rec, NOW)["boost_tier"] is None
    run("--disable")
    run("--set-rho-max","2")
    assert run("--downgrade-v1") == json.loads(backup.read_text()) == orig
    for bad in (0.99, 2.01, None, "2", True):
        path.write_text(json.dumps(dict(orig, version=2, rho_max=bad)))
        cfg = pool.load_pacing_config()
        assert cfg["rho_max"] == 1 and not cfg["enabled"] and cfg["min_effective_pct_for_boost"] == 50


def test_widget_snapshot_native_read_timeout_falls_back_to_manual(pool, tmp_path, monkeypatch):
    import threading
    import time

    native = tmp_path / "native.json"
    native.touch()
    manual = tmp_path / "manual.json"
    manual_snapshot = {"generatedAt": "2026-12-11T00:00:00Z", "entries": []}
    manual.write_text(json.dumps(manual_snapshot), encoding="utf-8")
    started = threading.Event()
    release = threading.Event()
    real_read = type(native).read_text

    def blocked_read(path, *args, **kwargs):
        if path == native:
            started.set()
            release.wait(3.0)
            return '{"generatedAt":"2026-12-11T01:00:00Z","entries":[]}'
        return real_read(path, *args, **kwargs)

    monkeypatch.setattr(type(native), "read_text", blocked_read)
    try:
        t0 = time.monotonic()
        assert pool._load_latest_widget_snapshot(native, manual) == manual_snapshot
        assert started.is_set()
        assert time.monotonic() - t0 < 2.5
    finally:
        release.set()


GUARD_KEY = "deficit_guard_disabled_providers"


def test_guard_settings_and_cli(pool, tmp_path, monkeypatch):
    path = tmp_path / "quota-pacing.json"
    monkeypatch.setenv("AO_POOL_PACING_CONFIG", str(path))
    assert pool.load_pacing_config()[GUARD_KEY] == []
    for invalid in ("codex", 1, None, {"codex": True}):
        path.write_text(json.dumps({GUARD_KEY: invalid}))
        assert pool.load_pacing_config()[GUARD_KEY] == []
    original = {"version": 1, "enabled": False, "surplus_boost_enabled": False,
                "extra": {"nested": [1, False]}, "kimi_monthly_guard": {"enabled": True}}
    path.write_text(json.dumps({**original, GUARD_KEY: ["minimax", None, "bad", [], "codex", "codex", 42]}))
    assert pool.load_pacing_config()[GUARD_KEY] == ["codex", "minimax"]
    with path.open() as before:
        proc = run_pool_cli(["pacing", "--disable-deficit", "agy-gemini,codex",
                             "--disable-deficit", "bailian", "--enable-deficit", "minimax"])
        assert proc.returncode == 0, proc.stderr
        expected = ["agy-gemini", "bailian", "codex"]
        assert json.loads(proc.stdout)[GUARD_KEY] == expected
        assert json.loads(path.read_text()) == {**original, GUARD_KEY: expected}
        assert os.fstat(before.fileno()).st_ino != path.stat().st_ino
    assert path.stat().st_mode & 0o777 == 0o600
    proc = run_pool_cli(["pacing", "--enable-deficit", "codex,bailian", "--enable-deficit", "agy-gemini"])
    assert proc.returncode == 0 and json.loads(proc.stdout)[GUARD_KEY] == []
    for args in (["--disable-deficit", "codex,invalid"],
                 ["--disable-deficit", "codex", "--enable-deficit", "codex"],
                 ["--init", "--force", "--disable-deficit", "codex"]):
        assert run_pool_cli(["pacing", *args]).returncode != 0
        assert json.loads(path.read_text()) == {**original, GUARD_KEY: []}
    for corrupt in ("{", "[]", '{"version":3}'):
        path.write_text(corrupt)
        assert run_pool_cli(["pacing", "--disable-deficit", "codex"]).returncode != 0
        assert path.read_text() == corrupt


@pytest.mark.parametrize("provider,period,days,pct,monthly,state", [
    ("codex", "weekly", 5, 30, None, "deficit_severe"),
    ("bailian", "monthly", 15, 35, None, "deficit_severe"),
    ("bailian", "monthly", 15, 47, None, "deficit"),
    ("bailian", "monthly", 20, 20, None, "deficit_severe"),
    ("kimi-code", "weekly", 1, 95, 20, "deficit"),
    ("kimi-code", "weekly", 1, 95, 10, "deficit_severe"),
    ("kimi-code", "weekly", 1, 95, 45, "deficit"),
])
def test_guard_exemption(pool, tmp_path, monkeypatch, provider, period, days, pct, monthly, state):
    path = tmp_path / "pacing.json"
    monkeypatch.setenv("AO_POOL_PACING_CONFIG", str(path))
    view = _view(provider, pct, period=period, reset_at=NOW + days * DAY, cycle_pct=pct)
    if monthly is not None:
        view["monthly_remaining_pct"] = monthly
        view["monthly_reset_at"] = NOW + (10 if monthly == 20 else 20) * DAY
    baseline = pool.compute_pacing(view, NOW)
    assert baseline["state"] == state and baseline["deficit_guard_disabled"] is False
    path.write_text(json.dumps({GUARD_KEY: [provider]}))
    result = pool.compute_pacing(view, NOW)
    assert result["state"] == "neutral" and result["deficit_guard_disabled"] is True
    assert result["score_delta"] == 0 and result["boost_tier"] is None
    assert result["surplus_pct"] == baseline["surplus_pct"] and "免保护" in result["label"]
    assert result["mult"] == 1 and baseline["mult"] < 1
    if provider == "kimi-code":
        assert pool.apply_surplus_boost(_worker_pools()["worker"][-1], view, "worker", NOW)[1] is None
    else:
        assert pool.compute_pacing(view, NOW, provider="agy-gemini") == baseline


def test_guard_preserves_surplus_and_hard_skip(pool, tmp_path, monkeypatch):
    path = tmp_path / "pacing.json"
    monkeypatch.setenv("AO_POOL_PACING_CONFIG", str(path))
    path.write_text(json.dumps({GUARD_KEY: ["codex", "kimi-code"]}))
    workers = _worker_pools()["worker"]
    for entry, provider in [(workers[0], "codex"), (workers[-1], "kimi-code")]:
        view = _view(provider, 95, period="weekly", reset_at=NOW + DAY, cycle_pct=95)
        if provider == "kimi-code":
            view["monthly_remaining_pct"] = 90
        assert pool.compute_pacing(view, NOW)["boost_tier"] == "urgent"
        assert pool.apply_surplus_boost(entry, view, "worker", NOW)[1]["applied"]
    quotas = {"codex": {"remaining_pct": 0}, "bailian": {"remaining_pct": 50}}
    _, _, _, _, meta = pool.select_candidate(
        {"worker": workers[:2]}, "worker", set(), set(), {}, quotas=quotas,
        use_quota=True, use_rotation=True, active_counts={})
    assert meta["chosen_provider"] == "bailian" and meta["low_quota_skipped"][0]["provider"] == "codex"
    quotas["codex"] = {"remaining_pct": 30, "cycle_period": "weekly", "cycle_reset_at": time.time() + 5 * DAY}
    _, _, _, _, meta = pool.select_candidate(
        {"worker": workers[:1]}, "worker", set(), set(), {}, quotas=quotas,
        use_quota=True, use_rotation=True, active_counts={})
    assert meta["pacing"]["deficit_guard_disabled"] and meta["chosen_score"] == workers[0]["weight"]


def test_bucket_aggregate_and_stale_last(pool, monkeypatch):
    from io import BytesIO
    from unittest.mock import Mock
    jobs = [("", dict(state="running", pid=pid, model="cb-old")) for pid in (1, 2)]
    monkeypatch.setattr(pool, "codebuddy_jobs", lambda: jobs)
    monkeypatch.setattr(pool, "pid_alive", lambda pid: pid == 1)
    sessions = [dict(harness="codebuddy", model="cb-new", status="working")]
    opener = Mock()
    opener.open.return_value = BytesIO(json.dumps(dict(sessions=sessions)).encode())
    monkeypatch.setattr(pool, "_local_opener", lambda: opener)
    active = pool._fetch_active_ao_counts()
    assert active == {"cb-old": 1, "cb-new": 1}
    active.update({"unattributed": 30, "codebuddy-cli|other|default": 1})
    entries = [dict(channel="codebuddy-cli", model=m, weight=w)
               for m, w in (("cb-old", 12), ("cb-new", 2))]
    state = dict(last_bucket_key="codex::default", events=[dict(ts=NOW, model="cb-old")])
    args = ({"worker": entries}, "worker", set(), set(), {"cb-old": True})
    meta = pool._select_candidate_unlocked(*args, rotation_state={"roles":{"worker": state}},
                                           active_counts=active, now=NOW)[-1]
    assert (meta["bucket_active"], meta["bucket_used"], meta["effective_weight"]) == (3, 1, 2)
    assert meta["chosen_score"] == 0.4
    entries.append(dict(channel="ao-codex", model="gpt", weight=1))
    for _ in range(10):
        chosen = pool._select_candidate_unlocked(*args, rotation_state={"roles":{"worker": state}}, now=NOW)[0]
        assert chosen["model"] == "gpt"


@pytest.mark.parametrize("role,weights", [("worker", (3.5,3,2,2,2)), ("reviewer", (2,4,1,2,2))])
def test_bucket_replay(pool, monkeypatch, role, weights):
    import random
    from collections import Counter
    from datetime import datetime

    start = datetime.fromisoformat("2026-12-25T06:00:00+00:00").timestamp()
    providers = ("codex","kimi-code","agy-gemini","minimax","codebuddy")
    rows = [("ao-codex","gpt"), ("ao-kimi","kimi-code/k3"), ("ao-agy","gemini-high"),
            ("ao-kimi","minimax/m4")]
    entries = [dict(channel=ch, model=m, weight=w) for (ch,m),w in zip(rows,weights)]
    entries.append(dict(channel="ao-kimi", model="bailian/q", weight=3))
    cfg = dict(pool.DEFAULT_PACING_CONFIG, surplus_boost_enabled=False)
    monkeypatch.setattr(pool, "load_pacing_config", lambda: cfg)
    rng = random.Random(219)
    # 每单独立随机流，桶内候选数改变时不消耗下一单的桶级决胜输入。
    monkeypatch.setattr(pool.random, "SystemRandom", lambda: random.Random(rng.getrandbits(64)))

    def replay(live, cb_weights, seed):
        rng.seed(seed)
        candidates = entries + [dict(channel="codebuddy-cli", model=f"cb{i}", weight=w)
                                for i,w in enumerate(cb_weights)]
        role_state = {"events": []}
        totals = Counter()
        for step in range(48):
            now = start + step*300
            active = Counter(e["model"] for e in role_state["events"] if now-e["ts"] < 2400)
            quotas = {"bailian": {"remaining_pct": 0}}
            for prov, rem, days, burst in zip(providers, (42,12.9,77.5,34,85.9),
                                              (5.2,2.9,6.5,5.8,30.1), (None,96.5,96.5,100,None)):
                period = "monthly" if prov in ("kimi-code","codebuddy") else "weekly"
                if not live:
                    rem, days, period = 50, 3.5, "weekly"
                quotas[prov] = dict(remaining_pct=rem, burst_remaining_pct=burst,
                                    **{period+"_remaining_pct":rem, period+"_reset_at":now+days*DAY})
            chosen, _, _, _, meta = pool._select_candidate_unlocked(
                {role:candidates}, role, set(), set(), {}, quotas=quotas, now=now,
                rotation_state={"roles": {role:role_state}}, active_counts=active)
            provider = meta["chosen_provider"]
            assert provider != "bailian"
            totals[provider] += 1
            role_state["events"].append(dict(model=chosen["model"], ts=now, bucket_key=meta["bucket_key"]))
            role_state.update(last_bucket_key=meta["bucket_key"], last_candidate_key=chosen["model"])
        return totals

    for live, cap in ((False,1), (True,1), (True,1.5)):
        cfg["rho_max"] = cap
        totals = Counter()
        for seed in range(300):
            totals.update(replay(live, [2,2], seed))
        shares = {p: totals[p]/14400 for p in providers}
        print(role, live, cap, shares)
        if not live:
            for p,w in zip(providers,weights):
                assert abs(shares[p]-w/sum(weights)) <= 0.04
        elif cap == 1:
            assert shares["codebuddy"] == 0.0
        else:
            assert shares["codebuddy"] == 0.0
    cfg["rho_max"] = 1
    for seed in range(10):
        assert replay(False,[2],seed) == replay(False,[2,2],seed) == replay(False,[2,2,1],seed)


def test_mixed_legacy_and_bound_bucket_history(pool):
    entries = [dict(channel="ao-codex", model="gpt", resolved_account=acct,
                    candidate_key="ao-codex|gpt|" + acct) for acct in ("work", "default")]
    events = [dict(ts=NOW-3, model="gpt", provider="codex"),
              dict(ts=NOW-2, model="gpt", candidate_key="ao-codex|gpt|default"),
              dict(ts=NOW-1, model="old", candidate_key="ao-codex|old|work")]
    active = {"gpt": 1, "ao-codex|gpt|default": 1, "ao-codex|old|work": 1}
    rows, latest = pool._rotation_rows(entries, events, active, {}, NOW, False)
    assert latest[1] == "codex::work"
    assert [(r["bucket_used"], r["bucket_active"]) for r in rows] == [(1, 1), (2, 2)]
    assert [(r["used_in_window"], r["active_running"]) for r in rows] == [(0, 0), (2, 2)]


@pytest.fixture
def budget_pool(monkeypatch):
    monkeypatch.setattr(time, "time", lambda: NOW)
    return {"worker": [
        {"channel": "codebuddy-cli", "model": "cb", "weight": 2, "resolved_account": "default"},
        {"channel": "ao-codex", "model": "gpt", "weight": 1, "resolved_account": "default"},
    ]}


def test_monthly_week_guard_selection_and_fallback(pool, budget_pool):
    rec = {"remaining_pct": 63.6, "monthly_remaining_pct": 63.6, "monthly_reset_at": NOW + 28.9 * DAY}
    quotas = {"codebuddy": rec, "codex": {"remaining_pct": 58}}
    args = (budget_pool, "worker", set(), set(), {})
    chosen, candidates, _, _, meta = pool.select_candidate(*args, quotas=quotas, active_counts={})
    assert [chosen] == candidates == budget_pool["worker"][1:]
    assert meta["low_quota_skipped"] == [
        {"model": "cb", "provider": "codebuddy", "remaining_pct": 63.6, "skip_reason": "exhausted"}
    ]
    assert not meta["low_quota_relaxed"]

    # 周折算 0% 已前置硬剔除：对手 4% 时由 4% 渠道走 low_quota_relaxed 承接，不消耗纯月包。
    quotas["codex"]["remaining_pct"] = 4
    chosen, _, _, _, meta = pool.select_candidate(*args, quotas=quotas, active_counts={})
    assert chosen["model"] == "gpt" and meta["low_quota_relaxed"]
    assert meta["chosen_remaining_pct"] == 4
    assert meta["low_quota_skipped"] == [
        {"model": "cb", "provider": "codebuddy", "remaining_pct": 63.6, "skip_reason": "exhausted"}
    ]

    # 对手 0% 时全池耗尽，抛 NO_AVAILABLE_MODEL(all_exhausted)。
    quotas["codex"]["remaining_pct"] = 0
    with pytest.raises(RuntimeError) as exc:
        pool.select_candidate(*args, quotas=quotas, active_counts={})
    assert json.loads(str(exc.value))["reason"] == "all_exhausted"

    # 0 < equiv <= 5（days=15, pct=26.0 -> equiv=4.0%）保留 low_quota 语义与低余量兜底。
    rec_low = {"remaining_pct": 26.0, "monthly_remaining_pct": 26.0, "monthly_reset_at": NOW + 15 * DAY}
    assert pool.monthly_weekly_equiv_pct(rec_low, NOW) == pytest.approx(4.0)
    quotas = {"codebuddy": rec_low, "codex": {"remaining_pct": 58}}
    chosen, candidates, _, _, meta = pool.select_candidate(*args, quotas=quotas, active_counts={})
    assert [chosen] == candidates == budget_pool["worker"][1:]
    assert meta["low_quota_skipped"] == [{"provider": "codebuddy", "model": "cb", "remaining_pct": 26.0}]
    assert not meta["low_quota_relaxed"]
    quotas["codex"]["remaining_pct"] = 4
    chosen, _, _, _, meta = pool.select_candidate(*args, quotas=quotas, active_counts={})
    assert chosen["model"] == "gpt" and meta["low_quota_relaxed"]
    assert meta["chosen_remaining_pct"] == 4
    assert all(item["provider"] != "codebuddy" for item in meta["low_quota_skipped"])
    quotas["codex"]["remaining_pct"] = 0
    chosen, _, _, _, meta = pool.select_candidate(*args, quotas=quotas, active_counts={})
    assert chosen["model"] == "cb" and meta["low_quota_relaxed"]
    assert meta["chosen_remaining_pct"] == 26.0
    assert all(item["provider"] != "codebuddy" for item in meta["low_quota_skipped"])
    pacing = meta["pacing"]
    assert pacing["label"].endswith("·周额耗尽")
    assert pacing["rho"] == 0.0 and pacing["mult"] == 0.25


def test_monthly_week_exhausted_never_leaks_via_exclude_family(pool, monkeypatch):
    monkeypatch.setattr(time, "time", lambda: NOW)
    pools = {"worker": [
        {"channel": "codebuddy-cli", "model": "cb", "family": "glm", "weight": 2, "resolved_account": "default"},
        {"channel": "ao-codex", "model": "gpt", "family": "openai", "weight": 1, "resolved_account": "default"},
        {"channel": "ao-kimi", "model": "bailian/q", "family": "qwen", "weight": 1, "resolved_account": "default"},
    ]}
    quotas = {
        "codebuddy": {"remaining_pct": 37.6, "monthly_remaining_pct": 37.6, "monthly_reset_at": NOW + 28.9 * DAY},
        "codex": {"remaining_pct": 58},
        "bailian": {"remaining_pct": 0},
    }
    assert pool.monthly_weekly_equiv_pct(quotas["codebuddy"], NOW) == 0.0
    chosen, candidates, family_relaxed, model_relaxed, meta = pool.select_candidate(
        pools, "worker", set(), {"openai"}, {}, quotas=quotas, active_counts={},
    )
    assert chosen["model"] == "gpt"
    assert [c["model"] for c in candidates] == ["gpt"]
    assert family_relaxed is True and model_relaxed is False
    assert meta["low_quota_relaxed"] is False
    assert {item["provider"]: item for item in meta["low_quota_skipped"]} == {
        "codebuddy": {"model": "cb", "provider": "codebuddy", "remaining_pct": 37.6, "skip_reason": "exhausted"},
        "bailian": {"model": "bailian/q", "provider": "bailian", "remaining_pct": 0, "skip_reason": "exhausted"},
    }


def test_monthly_week_guard_cli(pool, budget_pool, pools_file, monkeypatch, capsys):
    from argparse import Namespace

    # 周折算 0%：展示 exhausted(week=0%, auto-skip)，权重与 score 归 0。
    quotas = {"codebuddy": _view("codebuddy", 63.6, period="monthly", cycle_pct=63.6,
                                reset_at=NOW + 28.9 * DAY), "codex": {"remaining_pct": 58}}
    monkeypatch.setattr(pool, "routing_inputs", lambda *a, **kw: (budget_pool, quotas, {}))
    args = Namespace(pools=str(pools_file), role="worker", json=False, dashboard=True, cache_only=True)
    assert pool.cmd_list(args) == 0
    assert "exhausted(week=0%, auto-skip)" in capsys.readouterr().out
    args.json = True
    assert pool.cmd_rotation(args) == 0
    role = json.loads(capsys.readouterr().out)["roles"]["worker"]
    cb = role["current"][0]
    assert cb["skip_reason"] == "exhausted" and not cb["eligible"]
    assert cb["effective_weight"] == 0 and cb["score"] == 0
    assert {pick["model"] for pick in role["next_picks"]} == {"gpt"}
    args.no_quota = True
    assert pool.cmd_rotation(args) == 0
    cb = json.loads(capsys.readouterr().out)["roles"]["worker"]["current"][0]
    assert cb["eligible"] and cb["skip_reason"] is None

    # 0 < equiv <= 5：保留 low-quota(week<=5%, auto-skip) 与非零兜底 score。
    quotas_low = {"codebuddy": _view("codebuddy", 26.0, period="monthly", cycle_pct=26.0,
                                    reset_at=NOW + 15 * DAY), "codex": {"remaining_pct": 58}}
    monkeypatch.setattr(pool, "routing_inputs", lambda *a, **kw: (budget_pool, quotas_low, {}))
    args_low = Namespace(pools=str(pools_file), role="worker", json=False, dashboard=True, cache_only=True)
    assert pool.cmd_list(args_low) == 0
    assert "low-quota(week<=5%, auto-skip)" in capsys.readouterr().out
    args_low.json = True
    assert pool.cmd_rotation(args_low) == 0
    role_low = json.loads(capsys.readouterr().out)["roles"]["worker"]
    cb_low = role_low["current"][0]
    assert cb_low["skip_reason"] == "low_quota" and not cb_low["eligible"] and cb_low["score"] > 0
    assert {pick["model"] for pick in role_low["next_picks"]} == {"gpt"}


@pytest.mark.parametrize("days,pct,equiv", [
    (28.9, 63.6, 0), (30.1, 85.9, (85.9 - (30.1 / 31 * 100 - 25)) * 4),
    (2.9, 6, 6 * 30 / 2.9), (15, 26.25, 5), (15, 26.26, 5.04), (1, 95, 100),
])
def test_monthly_week_budget(pool, budget_pool, days, pct, equiv):
    rec = {"remaining_pct": pct, "monthly_remaining_pct": pct, "monthly_reset_at": NOW + days * DAY}
    assert pool.monthly_weekly_equiv_pct(rec, NOW) == pytest.approx(equiv)
    quotas = {"codebuddy": rec, "codex": {"remaining_pct": 58}}
    _, candidates, *_ = pool.select_candidate(budget_pool, "worker", set(), set(), {},
                                              quotas=quotas, active_counts={})
    assert (budget_pool["worker"][0] in candidates) == (
        equiv > 5 and round(pool.monthly_short_equiv_pct(rec, NOW), 9) > 5
    )


@pytest.mark.parametrize("mode", ["exempt", "disabled", "no_pacing", "native_week"])
def test_monthly_week_guard_bypass(pool, budget_pool, monkeypatch, mode):
    rec = {"remaining_pct": 63.6, "monthly_remaining_pct": 63.6, "monthly_reset_at": NOW + 28.9 * DAY}
    config = dict(pool.DEFAULT_PACING_CONFIG, enabled=mode != "disabled",
                  deficit_guard_disabled_providers=["codebuddy"] if mode == "exempt" else [])
    monkeypatch.setattr(pool, "load_pacing_config", lambda: config)
    if mode == "native_week":
        rec.update(weekly_remaining_pct=80, weekly_reset_at=NOW + DAY)
    quotas = {"codebuddy": rec, "codex": {"remaining_pct": 58}}
    _, candidates, _, _, meta = pool.select_candidate(
        budget_pool, "worker", set(), set(), {}, quotas=quotas, active_counts={}, use_pacing=mode != "no_pacing")
    assert candidates == budget_pool["worker"] and not meta["low_quota_skipped"]
    assert "周额耗尽" not in meta["pacing"]["label"]


def test_monthly_week_guard_window_validity(pool):
    rec = {"monthly_remaining_pct": 63.6, "monthly_reset_at": NOW + 28.9 * DAY,
           "weekly_remaining_pct": 90, "weekly_reset_at": NOW}
    assert pool.monthly_weekly_equiv_pct(rec, NOW) == 0
    assert pool.monthly_weekly_equiv_pct(dict(rec, weekly_reset_at=NOW + DAY), NOW) is None
    for invalid in ({"monthly_remaining_pct": True}, {"monthly_reset_at": NOW},
                    {"monthly_reset_at": float("inf")}, {"monthly_remaining_pct": -1}):
        assert pool.monthly_weekly_equiv_pct(dict(rec, **invalid), NOW) is None


@pytest.fixture
def shared_rotation():
    return {"roles": {
        "worker": {"events": [{"ts": NOW - 90, "model": "cb"}]},
        "reviewer": {"events": [
            {"ts": NOW - 3600, "model": "cb"},
            {"ts": NOW - 60, "model": "cb-old", "provider": "codebuddy"},
            {"ts": NOW - 30, "model": "cb-old", "candidate_key": "codebuddy-cli|cb-old|default"},
            {"ts": NOW + 5, "model": "cb-new", "bucket_key": "codebuddy::default"},
            {"ts": NOW - 3601, "model": "cb"},
            {"ts": NOW + 6, "model": "cb"},
        ]},
    }}


def test_cross_role_bucket_only(pool, budget_pool, shared_rotation):
    entries = budget_pool["worker"]
    shared_rotation["roles"]["planner"] = {"events": [{"ts": NOW, "model": "gpt"}]}
    original = json.dumps(shared_rotation)
    args = (budget_pool, "worker", set(), set(), {})
    _, _, _, _, meta = pool.select_candidate(
        budget_pool, "worker", {"gpt"}, set(), {}, rotation_state=shared_rotation,
        active_counts={"cb": 1}, use_quota=False, window_minutes=60)
    assert meta["bucket_used"] == 5 and meta["chosen_used_in_window"] == 1
    assert meta["chosen_score"] == round(2 / 7, 3) and meta["last_model"] == "cb"
    # Tie at 3/6 == 1/2. Only the worker's most recent bucket should be avoided.
    entries[0]["weight"] = 3
    chosen, _, _, _, meta = pool.select_candidate(*args, rotation_state=shared_rotation,
                                                  active_counts={}, use_quota=False, window_minutes=60)
    assert chosen["model"] == "gpt" and meta["anti_repeat_applied"]
    assert meta["bucket_used"] == 1 and meta["chosen_used_in_window"] == 0
    assert json.dumps(shared_rotation) == original


def test_cross_role_list_and_rotation(pool, budget_pool, shared_rotation, pools_file, monkeypatch, capsys):
    from argparse import Namespace

    pool.DEFAULT_ROTATION_PATH.write_text(json.dumps(shared_rotation))
    monkeypatch.setattr(pool, "routing_inputs", lambda *a, **kw: (budget_pool, {}, {}))
    args = Namespace(pools=str(pools_file), role="worker", json=True, dashboard=True, cache_only=True,
                     window_min=60, steps=2)
    assert pool.cmd_list(args) == 0
    row = json.loads(capsys.readouterr().out)["roles"]["worker"][0]
    assert (row["bucket_used"], row["used_in_window"], row["rotation_score"]) == (5, 1, 0.333)
    assert pool.cmd_rotation(args) == 0
    role = json.loads(capsys.readouterr().out)["roles"]["worker"]
    row = role["current"][0]
    assert (row["bucket_used"], row["used"], row["score"]) == (5, 1, 0.333)
    assert [pick["model"] for pick in role["next_picks"]] == ["gpt", "gpt"]
    assert json.loads(pool.DEFAULT_ROTATION_PATH.read_text()) == shared_rotation


def test_cross_role_ignores_invalid_timestamp(pool, budget_pool, shared_rotation):
    shared_rotation["roles"]["reviewer"]["events"].append({"ts": "invalid", "model": "cb"})
    *_, meta = pool.select_candidate(
        budget_pool, "worker", {"gpt"}, set(), {}, rotation_state=shared_rotation,
        active_counts={}, use_quota=False, window_minutes=60)
    assert meta["bucket_used"] == 5


def test_surplus_boost_pool_boundary_guard(pool, tmp_path, monkeypatch):
    pacing_file = tmp_path / "quota-pacing.json"
    monkeypatch.setenv("AO_POOL_PACING_CONFIG", str(pacing_file))
    pacing_file.write_text(json.dumps({
        "version": 2,
        "surplus_boost_enabled": True,
        "boost_rules": {
            "agy-gemini": {
                "high": {"model": "gemini-4-hydrogen-xhigh"},
                "urgent": {"model": "gemini-4-hydrogen-xhigh"},
            },
            "codex": {
                "urgent": {"model": "gpt-6.3-astra", "effort": "ultra", "fast": False},
            },
        },
    }), encoding="utf-8")
    now_real = time.time()
    gem_view = _view("agy-gemini", 90.0, period="weekly", reset_at=now_real + 5 * DAY, cycle_pct=90.0)
    codex_view = _view("codex", 43.0, period="weekly", reset_at=now_real + 2 * DAY, cycle_pct=43.0)
    gem_entry = {"channel": "ao-agy", "harness": "agy", "model": "gemini-helium-xhigh", "family": "gemini", "weight": 2, "enabled": True}
    codex_entry = {"channel": "ao-codex", "harness": "codex", "model": "gpt-6.2-sol", "effort": "high", "fast": False, "family": "openai", "weight": 3, "enabled": True}

    # Stale quota-pacing.json cannot switch agy-gemini to an out-of-pool model.
    b_gem, m_gem = pool.apply_surplus_boost(
        gem_entry, gem_view, "worker", now=now_real, allowed_models={"gemini-helium-xhigh"}
    )
    assert b_gem["model"] == "gemini-helium-xhigh" and m_gem is None

    # In-pool target model is still allowed when explicitly enabled in the role pool.
    b_gem_ok, m_gem_ok = pool.apply_surplus_boost(
        gem_entry, gem_view, "worker", now=now_real,
        allowed_models={"gemini-helium-xhigh", "gemini-4-hydrogen-xhigh"},
    )
    assert b_gem_ok["model"] == "gemini-4-hydrogen-xhigh" and m_gem_ok is not None

    # Codex strips out-of-pool model while preserving same-model effort/fast boost.
    b_codex, m_codex = pool.apply_surplus_boost(
        codex_entry, codex_view, "worker", now=now_real, allowed_models={"gpt-6.2-sol"}
    )
    assert (b_codex["model"], b_codex["effort"], b_codex["fast"]) == ("gpt-6.2-sol", "ultra", False)
    assert m_codex is not None and m_codex["from"]["model"] == "gpt-6.2-sol" and m_codex["to"]["model"] == "gpt-6.2-sol"
    b_codex_same, m_codex_same = pool.apply_surplus_boost(
        {**codex_entry, "effort": "ultra"}, codex_view, "worker", now=now_real, allowed_models={"gpt-6.2-sol"}
    )
    assert b_codex_same["model"] == "gpt-6.2-sol" and m_codex_same is None

    # Disabled pool entry must not unlock cross-model boost in select_candidate or rotation preview.
    pools = {
        "worker": [
            {**gem_entry, "resolved_account": "default"},
            {"channel": "ao-agy", "harness": "agy", "model": "gemini-4-hydrogen-xhigh", "family": "gemini", "weight": 1, "enabled": False, "resolved_account": "default"},
        ]
    }
    chosen, _, _, _, meta = pool.select_candidate(
        pools, "worker", set(), set(), {}, quotas={"agy-gemini": gem_view},
        use_quota=True, use_rotation=True, active_counts={},
    )
    assert chosen["model"] == "gemini-helium-xhigh" and meta["pacing_boost"] is None

    pools_codex = {
        "worker": [
            codex_entry,
            {"channel": "ao-codex", "harness": "codex", "model": "gpt-6.3-astra", "family": "openai", "weight": 1, "enabled": False},
        ]
    }
    chosen_c, _, _, _, meta_c = pool.select_candidate(
        pools_codex, "worker", set(), set(), {}, quotas={"codex": codex_view},
        use_quota=True, use_rotation=True, active_counts={},
    )
    assert (chosen_c["model"], chosen_c["effort"]) == ("gpt-6.2-sol", "ultra")
    assert meta_c["pacing_boost"]["to"] == {"model": "gpt-6.2-sol", "effort": "ultra", "fast": False}

    # cmd_rotation boost_preview and next_picks obey the same guard.
    pools_file = tmp_path / "MODEL-POOLS.json"
    pools_file.write_text(json.dumps({"version": 1, "pools": pools}), encoding="utf-8")
    monkeypatch.setattr(pool, "routing_inputs", lambda *a, **kw: (pools, {"agy-gemini": gem_view}, {}))
    monkeypatch.setattr(pool, "_fetch_active_ao_counts", lambda: {})
    from argparse import Namespace
    import io
    buf = io.StringIO()
    monkeypatch.setattr(pool.sys, "stdout", buf)
    rc = pool.cmd_rotation(Namespace(
        pools=str(pools_file), role="worker", steps=2, cache_only=True,
        dashboard=True, json=True, window_min=60, no_quota=False, no_pacing=False,
    ))
    assert rc == 0
    rot = json.loads(buf.getvalue())["roles"]["worker"]
    assert rot["current"][0]["pacing"]["boost_preview"] is None
    assert [p["model"] for p in rot["next_picks"]] == ["gemini-helium-xhigh", "gemini-helium-xhigh"]


def test_subhorizon_constants_and_math_invariants(pool):
    import random
    from datetime import datetime

    assert pool.MONTHLY_WEEKLY_BUDGET_PCT == 25.0
    assert pool.MONTHLY_SHORT_BUDGET_PCT == 8.0

    end30 = datetime.fromisoformat("2026-12-19T00:00:00+00:00").timestamp()
    end31 = datetime.fromisoformat("2027-01-29T00:00:00+00:00").timestamp()
    assert pool._calendar_month_duration_sec(end30) == 30 * DAY
    assert pool._calendar_month_duration_sec(end31) == 31 * DAY

    valid_rec = {"remaining_pct": 80.0, "monthly_remaining_pct": 80.0, "monthly_reset_at": end30}
    ts_half = end30 - 15 * DAY
    for bad_rec in (None, [], "bad", 42):
        assert pool.monthly_subhorizon_equiv_pct(bad_rec, ts_half, 8.0) is None
    for bad_h in (None, True, False, 0, 0.0, -5.0, 100.1, float("nan"), float("inf"), "8"):
        assert pool.monthly_subhorizon_equiv_pct(valid_rec, ts_half, bad_h) is None

    def _old_wk_equiv(rem: float, left: float) -> float:
        t_pct = left * 100.0
        floor_pct = max(0.0, t_pct - 25.0)
        span_pct = max(1e-6, min(25.0, t_pct))
        return max(0.0, min(100.0, (float(rem) - floor_pct) / span_pct * 100.0))

    # 1. 30d 月包整秒等进度线 1000 点：直返区间 IEEE-754 逐位恒等（0 ULP）
    direct_count = 0
    for i in range(1, 1001):
        rem = i / 10.0
        secs = 2592 * i
        ts = end30 - secs
        left = min(1.0, secs / (30 * DAY))
        t_pct = left * 100.0
        rho_mo = min(3.0, (rem / 100.0) / max(left, pool.TL_FLOOR))
        rec = {"remaining_pct": rem, "monthly_remaining_pct": rem, "monthly_reset_at": end30}
        p = pool.compute_pacing(rec, ts)
        if float(rem) >= t_pct or t_pct <= 8.0:
            direct_count += 1
            assert p["rho"].hex() == rho_mo.hex()
        else:
            assert p["rho"] <= rho_mo
        assert pool.monthly_weekly_equiv_pct(rec, ts).hex() == _old_wk_equiv(rem, left).hex()
        assert pool.monthly_short_equiv_pct(rec, ts) == pool.monthly_subhorizon_equiv_pct(rec, ts, 8.0)
    assert direct_count > 0

    # 2. >= 10000 点网格 + 随机样本：0 ULP 直返、无假升档、固定 t_pct 下随 rem 单调不降
    samples: list[tuple[float, float]] = []
    for t_idx in range(1, 101):
        left = t_idx / 100.0
        for r_idx in range(0, 101, 2):
            samples.append((left, float(r_idx)))
    rng = random.Random(14)
    for _ in range(6000):
        samples.append((rng.uniform(1e-4, 1.0), rng.uniform(0.0, 100.0)))
    assert len(samples) >= 10000
    for left, rem in samples:
        ts = end30 - left * 30 * DAY
        left_eff = min(1.0, (end30 - ts) / (30 * DAY))
        t_pct = left_eff * 100.0
        rho_mo = min(3.0, (rem / 100.0) / max(left_eff, pool.TL_FLOOR))
        rec = {"remaining_pct": rem, "monthly_remaining_pct": rem, "monthly_reset_at": end30}
        p = pool.compute_pacing(rec, ts)
        if float(rem) >= t_pct or t_pct <= 8.0:
            assert p["rho"].hex() == rho_mo.hex()
        else:
            assert p["rho"] <= rho_mo
            assert p["rho"] <= 1.0 + 1e-12
            assert p["boost_tier"] is None
        if rem <= 99.99:
            rec_hi = {"remaining_pct": rem + 0.01, "monthly_remaining_pct": rem + 0.01, "monthly_reset_at": end30}
            p_hi = pool.compute_pacing(rec_hi, ts)
            assert p_hi["rho"] >= p["rho"]
        assert pool.monthly_weekly_equiv_pct(rec, ts) == pool.monthly_subhorizon_equiv_pct(rec, ts, 25.0)

    # 3. 拼接点 t_pct in {25.0, 8.0} 左右极限差 <= 1e-9（C0 连续）
    eps = 1e-10
    for stitch in (25.0, 8.0):
        ts_lo = end30 - ((stitch - eps) / 100.0) * 30 * DAY
        ts_hi = end30 - ((stitch + eps) / 100.0) * 30 * DAY
        for r_idx in range(0, 1001):
            rem = r_idx / 10.0
            rec = {"remaining_pct": rem, "monthly_remaining_pct": rem, "monthly_reset_at": end30}
            rho_lo = pool.compute_pacing(rec, ts_lo)["rho"]
            rho_hi = pool.compute_pacing(rec, ts_hi)["rho"]
            assert abs(rho_hi - rho_lo) <= 1e-9

    # 4. t_pct=98.06% 与月初急烧场景（30.4/31, 86.84%）
    ts_9806 = end31 - 0.9806 * 31 * DAY
    p_330 = pool.compute_pacing(_view("bailian", 96.70, period="monthly", reset_at=end31, cycle_pct=96.70), ts_9806)
    assert p_330["rho"] == pytest.approx(0.830, abs=1e-6)
    assert p_330["state"] == "deficit"

    p_600 = pool.compute_pacing(_view("bailian", 94.00, period="monthly", reset_at=end31, cycle_pct=94.00), ts_9806)
    assert p_600["rho"] == pytest.approx(0.4925, abs=1e-6)
    assert p_600["state"] == "deficit_severe"

    ts_issue7 = end31 - 30.4 * DAY
    rec_issue7 = _view("bailian", 86.84, period="monthly", reset_at=end31, cycle_pct=86.84)
    p_issue7 = pool.compute_pacing(rec_issue7, ts_issue7)
    assert p_issue7["rho"] == 0.0
    assert p_issue7["mult"] == 0.25
    assert p_issue7["state"] == "deficit_severe"
    assert p_issue7["surplus_pct"] == -11.2
    assert p_issue7["label"].endswith("·短窗透支")
    cfg = pool.load_pacing_config()
    assert pool._monthly_budget_guard_detail(rec_issue7, ts_issue7, cfg, "bailian", True) == ("low_quota", "short_low")
    assert pool._weekly_budget_skip(rec_issue7, ts_issue7, cfg, "bailian", True) == "low_quota"


def test_monthly_short_budget_calendars_boundary_healing_and_relaxed(pool, budget_pool, pools_file, monkeypatch, capsys):
    from argparse import Namespace
    from datetime import datetime

    cfg = pool.load_pacing_config()
    # 1. 四种日历月 28/29/30/31d 在 t_pct=98.06% 下：90.46% 4/4 必拦，90.47% 全放行
    for date, days in (("2026-03-01", 28), ("2026-03-29", 29), ("2026-12-19", 30), ("2027-01-29", 31)):
        end = datetime.fromisoformat(date + "T00:00:00+00:00").timestamp()
        assert pool._calendar_month_duration_sec(end) == days * DAY
        ts = end - 0.9806 * days * DAY
        monkeypatch.setattr(time, "time", lambda t=ts: t)

        rec_block = _view("codebuddy", 90.46, period="monthly", reset_at=end, cycle_pct=90.46)
        assert round(pool.monthly_short_equiv_pct(rec_block, ts), 9) == 5.0
        assert pool._monthly_budget_guard_detail(rec_block, ts, cfg, "codebuddy", True) == ("low_quota", "short_low")
        p_block = pool.compute_pacing(rec_block, ts, provider="codebuddy")
        assert p_block["label"].endswith("·短窗透支")

        quotas_block = {"codebuddy": rec_block, "codex": {"remaining_pct": 58}}
        _, cands_b, _, _, meta_b = pool.select_candidate(
            budget_pool, "worker", set(), set(), {}, quotas=quotas_block, active_counts={},
        )
        assert cands_b == budget_pool["worker"][1:]
        assert meta_b["low_quota_skipped"] == [{"model": "cb", "provider": "codebuddy", "remaining_pct": 90.46}]

        monkeypatch.setattr(pool, "routing_inputs", lambda *a, q=quotas_block, **kw: (budget_pool, q, {}))
        args_txt = Namespace(pools=str(pools_file), role="worker", json=False, dashboard=True, cache_only=True)
        assert pool.cmd_list(args_txt) == 0
        out_txt = capsys.readouterr().out
        assert "low-quota(burst<=5%, auto-skip)" in out_txt
        assert "low-quota(week<=5%, auto-skip)" not in out_txt

        args_json = Namespace(pools=str(pools_file), role="worker", json=True, dashboard=True, cache_only=True)
        assert pool.cmd_list(args_json) == 0
        cb_json = json.loads(capsys.readouterr().out)["roles"]["worker"][0]
        assert set(cb_json.keys()) == {
            "resolved_account", "channel", "provider", "model", "effort", "fast", "family", "weight",
            "used_in_window", "active_running", "rotation_score", "bucket_used", "skip_reason",
            "enabled", "quota_remaining_pct", "quota_reset_local", "cooldown_remaining_sec", "cooldown_reason",
        }
        assert cb_json["skip_reason"] == "low_quota"

        rec_pass = _view("codebuddy", 90.47, period="monthly", reset_at=end, cycle_pct=90.47)
        assert pool.monthly_short_equiv_pct(rec_pass, ts) == pytest.approx(5.125, abs=1e-6)
        assert pool._monthly_budget_guard_detail(rec_pass, ts, cfg, "codebuddy", True) == (None, None)
        _, cands_p, _, _, meta_p = pool.select_candidate(
            budget_pool, "worker", set(), set(), {}, quotas={"codebuddy": rec_pass, "codex": {"remaining_pct": 58}},
            active_counts={},
        )
        assert budget_pool["worker"][0] in cands_p and not meta_p["low_quota_skipped"]

    # 2. 基于 30.4/31 未舍入时钟静置 27.0h 免状态自动恢复
    end31 = datetime.fromisoformat("2027-01-29T00:00:00+00:00").timestamp()
    ts_start = end31 - 30.4 * DAY
    rec_heal = _view("bailian", 86.84, period="monthly", reset_at=end31, cycle_pct=86.84)
    assert pool.monthly_short_equiv_pct(rec_heal, ts_start) == 0.0
    assert pool._monthly_budget_guard_detail(rec_heal, ts_start, cfg, "bailian", True) == ("low_quota", "short_low")
    ts_healed = ts_start + 27.0 * 3600.0
    assert pool.monthly_short_equiv_pct(rec_heal, ts_healed) == pytest.approx(5.0564516129, abs=1e-6)
    assert pool._monthly_budget_guard_detail(rec_heal, ts_healed, cfg, "bailian", True) == (None, None)
    p_healed = pool.compute_pacing(rec_heal, ts_healed, provider="bailian")
    assert p_healed["state"] == "deficit_severe" and p_healed["mult"] == 0.25
    assert "·短窗透支" not in p_healed["label"]

    # 3. 保留 week_low / week_exhausted 标签与硬耗尽语义，且短窗透支在全池 <=5% 时走 low_quota_relaxed
    monkeypatch.setattr(time, "time", lambda: NOW)
    rec_wk_low = _view("codebuddy", 26.0, period="monthly", reset_at=NOW + 15 * DAY, cycle_pct=26.0)
    assert pool._monthly_budget_guard_detail(rec_wk_low, NOW, cfg, "codebuddy", True) == ("low_quota", "week_low")
    assert pool.compute_pacing(rec_wk_low, NOW, provider="codebuddy")["label"].endswith("·周额耗尽")
    rec_wk_ex = _view("codebuddy", 63.6, period="monthly", reset_at=NOW + 28.9 * DAY, cycle_pct=63.6)
    assert pool._monthly_budget_guard_detail(rec_wk_ex, NOW, cfg, "codebuddy", True) == ("exhausted", "week_exhausted")
    assert pool.compute_pacing(rec_wk_ex, NOW, provider="codebuddy")["label"].endswith("·周额耗尽")

    monkeypatch.setattr(time, "time", lambda: ts_start)
    quotas_all_low = {"codebuddy": _view("codebuddy", 86.84, period="monthly", reset_at=end31, cycle_pct=86.84),
                      "codex": {"remaining_pct": 4}}
    chosen, _, _, _, meta_rel = pool.select_candidate(
        budget_pool, "worker", set(), set(), {}, quotas=quotas_all_low, active_counts={},
    )
    assert meta_rel["low_quota_relaxed"] is True
    assert chosen["model"] == "gpt"
    assert all(item["provider"] != "codebuddy" for item in meta_rel["low_quota_skipped"])
    heavy_pool = {"worker": [
        {"channel": "codebuddy-cli", "model": "cb", "weight": 5, "resolved_account": "default"},
        {"channel": "ao-codex", "model": "gpt", "weight": 1, "resolved_account": "default"},
    ]}
    chosen_h, _, _, _, meta_h = pool.select_candidate(
        heavy_pool, "worker", set(), set(), {}, quotas=quotas_all_low, active_counts={},
    )
    assert meta_h["low_quota_relaxed"] is True and chosen_h["model"] == "cb"
    quotas_all_low["codex"]["remaining_pct"] = 0
    chosen_0, _, _, _, meta_0 = pool.select_candidate(
        budget_pool, "worker", set(), set(), {}, quotas=quotas_all_low, active_counts={},
    )
    assert meta_0["low_quota_relaxed"] is True and chosen_0["model"] == "cb"

    # 4. 6 组 test_monthly_week_budget 存活向量为 [False, False, True, False, False, True]
    monkeypatch.setattr(time, "time", lambda: NOW)
    survivors = []
    for days, pct in ((28.9, 63.6), (30.1, 85.9), (2.9, 6), (15, 26.25), (15, 26.26), (1, 95)):
        rec = {"remaining_pct": pct, "monthly_remaining_pct": pct, "monthly_reset_at": NOW + days * DAY}
        _, cands, *_ = pool.select_candidate(
            budget_pool, "worker", set(), set(), {}, quotas={"codebuddy": rec, "codex": {"remaining_pct": 58}},
            active_counts={},
        )
        survivors.append(budget_pool["worker"][0] in cands)
    assert survivors == [False, False, True, False, False, True]


def test_subhorizon_native_week_isolation_and_cr013_surge_compat(pool):
    from datetime import datetime, timezone

    def _iso(ts: float) -> str:
        return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    end31 = datetime.fromisoformat("2027-01-29T00:00:00+00:00").timestamp()
    end28 = datetime.fromisoformat("2026-03-01T00:00:00+00:00").timestamp()
    cfg = pool.load_pacing_config()

    # 1. 含有效原生 weekly 窗时 0 影响；weekly_reset_at <= ts 过期时回落纯月包保护
    ts = end31 - 30.4 * DAY
    rec_dual = {
        "provider": "kimi-code",
        "remaining_pct": 86.84,
        "weekly_remaining_pct": 95.0,
        "weekly_reset_at": ts + 5 * DAY,
        "monthly_remaining_pct": 86.84,
        "monthly_reset_at": end31,
    }
    assert pool.monthly_weekly_equiv_pct(rec_dual, ts) is None
    assert pool.monthly_short_equiv_pct(rec_dual, ts) is None
    assert pool._monthly_budget_guard_detail(rec_dual, ts, cfg, "kimi-code", True) == (None, None)
    p_dual = pool.compute_pacing(rec_dual, ts, provider="kimi-code")
    raw_rho_mo = (86.84 / 100.0) / (30.4 / 31.0)
    assert p_dual["rho"] == pytest.approx(raw_rho_mo, abs=1e-9)

    rec_expired_wk = dict(rec_dual, weekly_reset_at=ts)
    assert pool.monthly_short_equiv_pct(rec_expired_wk, ts) == 0.0
    assert pool._monthly_budget_guard_detail(rec_expired_wk, ts, cfg, "kimi-code", True) == ("low_quota", "short_low")
    p_exp = pool.compute_pacing(rec_expired_wk, ts, provider="kimi-code")
    assert p_exp["rho"] == 0.0 and p_exp["state"] == "deficit_severe"

    # 2. 月末 <=24h 联动 24h 临期冲刺 surge_24h=True 100% 放行（10h/31d 75% 与 20h/28d 5.1%）
    pools = {"worker": [
        {"channel": "ao-kimi", "harness": "kimi", "model": "bailian/qwen4-max", "effort": "on", "family": "qwen", "weight": 3, "enabled": True, "resolved_account": "default"},
        {"channel": "ao-codex", "harness": "codex", "model": "gpt-6.2-sol", "effort": "high", "family": "openai", "weight": 2, "enabled": True, "resolved_account": "default"},
    ]}
    for end, eta_h, rem, exp_rho in (
        (end31, 10.0, 75.0, 3.0),
        (end28, 20.0, 5.1, (5.1 / 100.0) / (20.0 / (28.0 * 24.0))),
    ):
        ts_surge = end - eta_h * 3600.0
        bl_view = {
            "provider": "bailian",
            "routing_effect": "normal",
            "quota_state": "measured",
            "identity_state": "bound",
            "remaining_pct": rem,
            "monthly_remaining_pct": rem,
            "monthly_reset_at": end,
            "cycle_period": "monthly",
            "cycle_reset_at": end,
            "cycle_remaining_pct": rem,
        }
        assert pool.monthly_short_equiv_pct(bl_view, ts_surge) == 100.0
        assert pool.monthly_weekly_equiv_pct(bl_view, ts_surge) == 100.0
        assert pool._monthly_budget_guard_detail(bl_view, ts_surge, cfg, "bailian", True) == (None, None)
        p_s = pool.compute_pacing(bl_view, ts_surge, provider="bailian")
        assert p_s["rho"] == pytest.approx(exp_rho, abs=1e-9)
        radar = {
            "schema_version": 1,
            "generated_at": _iso(ts_surge),
            "expires_at": _iso(ts_surge + 900.0),
            "external_status": "ok",
            "channels": {},
            "ao_surge": {"providers": {}, "quota_buckets": {"bailian::default": {"monthly": _iso(end)}}},
        }
        quotas = {"bailian": bl_view, "codex": {"provider": "codex", "remaining_pct": 50.0, "routing_effect": "normal", "quota_state": "measured"}}
        ok, eta_sec = pool._bucket_reset_surge(
            pools["worker"][0], bl_view, "bailian", quotas, radar, cfg, ts_surge, use_pacing=True,
        )
        assert ok is True and eta_sec == int(eta_h * 3600.0)
        _, _, _, _, meta = pool._select_candidate_unlocked(
            pools, "worker", set(), set(), {}, quotas=quotas, use_quota=True, use_pacing=True,
            use_rotation=True, active_counts={}, now=ts_surge, radar=radar, deterministic=True,
        )
        assert meta["chosen_provider"] == "bailian"
        assert meta["pacing"]["surge_24h"] is True
        assert meta["pacing"]["surge_eta_sec"] == int(eta_h * 3600.0)
