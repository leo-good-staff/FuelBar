from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from io import StringIO
import json
from pathlib import Path
import re
import subprocess
import sys

import pytest
from rich.console import Console

TUI_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TUI_DIR))

import ai_quota_tui as tui  # noqa: E402


FIXED_NOW = datetime(2026, 12, 7, 12, 0, 0, tzinfo=timezone.utc)


def iso_at(*, days: int = 0, hours: int = 0, minutes: int = 0) -> str:
    dt = FIXED_NOW + timedelta(days=days, hours=hours, minutes=minutes)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def make_full_widget_payload() -> dict:
    now_iso = iso_at()
    return {
        "generatedAt": now_iso,
        "entries": [
            {
                "provider": "codex",
                "updatedAt": now_iso,
                "secondary": {"resetsAt": iso_at(days=4), "usedPercent": 35, "windowMinutes": 10080},
                "usageRows": [{"id": "weekly", "percentLeft": 65}],
            },
            {
                "provider": "antigravity",
                "updatedAt": now_iso,
                "primary": {"resetsAt": iso_at(hours=4), "usedPercent": 3, "windowMinutes": 300},
                "secondary": {"resetsAt": iso_at(days=4), "usedPercent": 72, "windowMinutes": 10080},
                "usageRows": [
                    {
                        "id": "antigravity-quota-summary-gemini-weekly",
                        "percentLeft": 88,
                        "window": {"resetsAt": iso_at(days=6), "usedPercent": 12, "windowMinutes": 10080},
                    },
                    {
                        "id": "antigravity-quota-summary-gemini-5h",
                        "percentLeft": 97,
                        "window": {"resetsAt": iso_at(hours=4), "usedPercent": 3, "windowMinutes": 300},
                    },
                    {
                        "id": "antigravity-quota-summary-3p-weekly",
                        "percentLeft": 28,
                        "window": {"resetsAt": iso_at(days=4), "usedPercent": 72, "windowMinutes": 10080},
                    },
                    {
                        "id": "antigravity-quota-summary-3p-5h",
                        "percentLeft": 100,
                        "window": {"resetsAt": "1970-01-01T00:00:00Z", "usedPercent": 0, "windowMinutes": 300},
                    },
                ],
            },
            {
                "provider": "kimi",
                "updatedAt": now_iso,
                "primary": {"resetsAt": iso_at(days=3), "usedPercent": 57, "windowMinutes": 10080},
                "secondary": {"resetsAt": iso_at(hours=5), "usedPercent": 0.05, "windowMinutes": 300},
                "usageRows": [
                    {"id": "kimi-monthly", "percentLeft": 58.7},
                    {"id": "primary", "percentLeft": 42.8},
                    {"id": "secondary", "percentLeft": 99.95},
                ],
            },
            {
                "provider": "alibabatokenplan",
                "updatedAt": now_iso,
                "primary": {"resetsAt": iso_at(days=21), "usedPercent": 56.4, "windowMinutes": 43200},
                "usageRows": [{"id": "primary", "percentLeft": 43.6}],
            },
            {
                "provider": "minimax",
                "updatedAt": now_iso,
                "primary": {"resetsAt": iso_at(hours=5), "usedPercent": 0, "windowMinutes": 300},
                "secondary": {"resetsAt": iso_at(days=6), "usedPercent": 41, "windowMinutes": 10080},
                "usageRows": [
                    {"id": "primary", "percentLeft": 100},
                    {"id": "secondary", "percentLeft": 59},
                ],
            },
            {
                "provider": "workbuddy",
                "updatedAt": now_iso,
                "primary": {
                    "resetDescription": "1,050.43 / 52,100 credits left",
                    "resetsAt": iso_at(days=17),
                    "usedPercent": 97.98,
                },
                "usageRows": [{"id": "primary", "percentLeft": 2.02}],
            },
        ],
    }


def make_full_ao_payload() -> dict:
    return {
        "api_version": 1,
        "generated_at": iso_at(),
        "rotation": {
            "role": "worker",
            "state": "ok",
            "preview": [
                {"step": 1, "model": "bailian/qwen4-max", "provider": "bailian", "score": 2.0, "quota_pct": 43.6, "quota_state": "measured"},
                {"step": 2, "model": "kimi-code/k3.1-pro", "provider": "kimi-code", "score": 2.0, "quota_pct": 42.8, "quota_state": "measured"},
                {"step": 3, "model": "gpt-6.2-sol", "provider": "codex", "score": 1.0, "quota_pct": 65.0, "quota_state": "measured"},
            ],
            "candidates": [
                {"model": "bailian/qwen4-max", "provider": "bailian", "weight": 3.0, "used": 0, "active": 1, "score": 2.0, "quota_pct": 43.6, "quota_state": "measured", "eligible": True, "routing_effect": "normal", "skip_reason": None},
                {"model": "gpt-6.2-sol", "provider": "codex", "weight": 3.0, "used": 2, "active": 0, "score": 1.0, "quota_pct": 65.0, "quota_state": "measured", "eligible": True, "routing_effect": "normal", "skip_reason": None},
                {"model": "glm-5.4", "provider": "codebuddy", "weight": 2.0, "used": 1, "active": 0, "score": 1.0, "quota_pct": None, "quota_state": "unknown", "eligible": True, "routing_effect": "unknown", "skip_reason": None},
            ],
            "omitted_count": 0,
        },
        "watchdog": {"state": "healthy"},
        "codex": {"alignment": "aligned", "active_fp8": "da446d82", "device_fp8": "a1d6801f", "plan": "pro"},
        "channels": [
            {"identity_id": "codex", "kind": "routing", "fp8": "da446d82", "fp_status": "ok", "last_change_age_s": 120.0, "last_action": "ao_pool_refresh", "last_action_state": "done"},
            {"identity_id": "bailian", "kind": "routing", "fp8": "5b54a326", "fp_status": "ok", "last_change_age_s": 300.0, "last_action": "ao_pool_refresh", "last_action_state": "done"},
            {"identity_id": "workbuddy_billing", "kind": "routing", "fp8": None, "fp_status": "missing", "last_change_age_s": 600.0, "last_action": None, "last_action_state": None},
            {"identity_id": "workbuddy_chrome", "kind": "monitor", "fp8": "7345fb17", "fp_status": "unreachable", "last_change_age_s": 900.0, "needs_app_refresh": True},
        ],
        "auto_refresh": {"enabled": True},
        "provider_credits": {
            "bailian": {"remaining": 74786.151906, "used": 96448.848094, "total": 171235, "unit": "credits"},
        },
        "provider_resets": {
            "kimi_monthly": "2026-12-28T04:44:44Z",
        },
    }


def make_health_payload() -> dict:
    return {
        "ok": True,
        "units": {
            "fast_watcher": "alive",
            "slow_watcher": "alive",
            "lane_pool": "alive",
            "lane_cb": "alive",
            "snapshot": "alive",
            "scheduler": "alive",
            "http": "alive",
        },
        "snapshot_age_s": 2.1,
        "pid": 12345,
    }


def render_to_str(renderable, width: int = 108) -> str:
    buf = StringIO()
    console = Console(file=buf, width=width, force_terminal=False, color_system=None)
    console.print(renderable)
    return buf.getvalue()


def test_parse_all_7_channels_periods_and_epoch0():
    snap = tui.parse_widget_snapshot(make_full_widget_payload(), now=FIXED_NOW)
    assert [c.id for c in snap.channels] == [
        "codex",
        "agy-gemini",
        "agy-claude",
        "kimi",
        "alibabatokenplan",
        "minimax",
        "workbuddy",
    ]
    by_id = {c.id: c for c in snap.channels}

    assert [g.period for g in by_id["codex"].gauges] == ["周"]
    assert by_id["codex"].gauges[0].remaining == pytest.approx(65.0)

    assert [g.period for g in by_id["agy-gemini"].gauges] == ["周", "5h"]
    assert by_id["agy-gemini"].gauges[1].reset_style == "hourly"

    assert [g.period for g in by_id["agy-claude"].gauges] == ["周", "5h"]
    assert by_id["agy-claude"].gauges[1].reset_text == "满额"
    assert by_id["agy-claude"].gauges[1].reset_style == "muted"

    assert [g.period for g in by_id["kimi"].gauges] == ["月", "周", "5h"]
    assert by_id["kimi"].gauges[0].reset_text == "—"

    assert [g.period for g in by_id["alibabatokenplan"].gauges] == ["月"]
    assert [g.period for g in by_id["minimax"].gauges] == ["周", "5h"]
    assert [g.period for g in by_id["workbuddy"].gauges] == ["月"]
    assert by_id["workbuddy"].credits_text == "余 1,050 / 52,100 积分"
    assert all(not c.is_stale for c in snap.channels)


def test_epoch0_and_reset_label_edge_cases():
    lbl_full, style_full = tui.reset_label("5h", None, 99.95, now=FIXED_NOW)
    assert (lbl_full, style_full) == ("满额", "muted")

    lbl_partial, style_partial = tui.reset_label("5h", None, 99.94, now=FIXED_NOW)
    assert (lbl_partial, style_partial) == ("—", "muted")

    epoch0 = tui.parse_iso("1970-01-01T00:00:00Z")
    assert tui.valid_reset_date(epoch0) is None
    assert tui.reset_label("周", epoch0, 100.0, now=FIXED_NOW) == ("—", "muted")

    far_dt = FIXED_NOW + timedelta(days=1, hours=2)
    lbl_far, style_far = tui.reset_label("5h", far_dt, 50.0, now=FIXED_NOW)
    assert style_far == "normal"
    assert re.fullmatch(r"\d{2}-\d{2}", lbl_far)

    near_dt = FIXED_NOW + timedelta(hours=3)
    lbl_near, style_near = tui.reset_label("5h", near_dt, 50.0, now=FIXED_NOW)
    assert style_near == "hourly"
    assert re.fullmatch(r"\d{2}:\d{2}", lbl_near)


def test_bailian_and_workbuddy_credits_and_entries_dict():
    payload = make_full_widget_payload()
    payload["entries"] = {e["provider"]: e for e in payload["entries"]}
    widget = tui.parse_widget_snapshot(payload, now=FIXED_NOW)
    assert len(widget.channels) == 7

    ao = tui.parse_ao_snapshot(make_full_ao_payload(), make_health_payload())
    assert ao.online is True
    assert ao.next_model == "qwen4-max"
    assert ao.next_model_remaining == pytest.approx(43.6)
    assert ao.bailian_credits == "余 74,786 / 171,235 积分"
    assert ao.health is not None and ao.health.online_units == 7 and ao.health.total_units == 7
    assert ao.alerts == []

    # Invalid credits should yield None
    bad = make_full_ao_payload()
    bad["provider_credits"]["bailian"] = {"remaining": 100, "total": 0}
    assert tui.parse_ao_snapshot(bad).bailian_credits is None


def test_ao_bridge_offline_graceful_degradation(tmp_path: Path):
    snap_file = tmp_path / "widget-snapshot.json"
    snap_file.write_text(json.dumps(make_full_widget_payload()), encoding="utf-8")

    # Point to an unused local port so connection fails immediately
    widget, ao = tui.load_all_data(snap_file, "http://127.0.0.1:1", timeout=0.3)
    assert len(widget.channels) == 7
    assert ao.online is False

    out = render_to_str(tui.build_renderable(widget, ao, compact=False, active_tab=1))
    assert "离线" not in out
    assert "Codex" in out
    assert "AO 路由" not in out


def test_rich_rendering_full_compact_tab1_tab2():
    widget = tui.parse_widget_snapshot(make_full_widget_payload(), now=FIXED_NOW)
    ao = tui.parse_ao_snapshot(make_full_ao_payload(), make_health_payload())

    full_t1 = render_to_str(
        tui.build_renderable(widget, ao, compact=False, active_tab=1, term_width=108),
        width=108,
    )
    for expected in (
        "AI 余量",
        "自动刷新: 开启",
        "守护正常",
        "服务 7/7 在线",
        "运行正常",
        "Codex",
        "Gemini",
        "Claude",
        "Kimi",
        "百炼",
        "余 74,786 / 171,235 积分",
        "MiniMax",
        "WorkBuddy",
        "余 1,050 / 52,100 积分",
        "AO 路由",
        "qwen4-max",
        "顺序预览:",
        "bailian/qwen4-max",
        "[r] 刷新快照",
    ):
        assert expected in full_t1

    full_t2 = render_to_str(
        tui.build_renderable(widget, ao, compact=False, active_tab=2, status_msg="探测中...", term_width=108),
        width=108,
    )
    assert "da446d82" in full_t2
    assert "WorkBuddy 计费" in full_t2
    assert "无需凭据" in full_t2
    assert "探测中..." in full_t2

    compact_out = render_to_str(
        tui.build_renderable(widget, ao, compact=True, active_tab=1, term_width=108),
        width=108,
    )
    assert "顺序预览:" not in compact_out and "Next 5:" not in compact_out
    assert "bailian/qwen4-max" not in compact_out
    assert "余 74,786 / 171,235 积分" in compact_out

    # Narrow terminal fallback (2-col grid) renders cleanly without raising
    narrow_out = render_to_str(
        tui.build_renderable(widget, ao, compact=False, active_tab=1, term_width=72),
        width=72,
    )
    assert "Codex" in narrow_out


def test_controller_keys_and_paused_auto_refresh(tmp_path: Path):
    snap_file = tmp_path / "widget-snapshot.json"
    snap_file.write_text(json.dumps(make_full_widget_payload()), encoding="utf-8")

    ctrl = tui.TUIController(snap_file, "http://127.0.0.1:1", interval=2.0, compact=False)
    assert ctrl.handle_key("v") is True
    assert ctrl.compact is True
    assert ctrl.handle_key("2") is True
    assert ctrl.compact is False and ctrl.active_tab == 2
    assert ctrl.handle_key("TAB") is True
    assert ctrl.active_tab == 1
    assert ctrl.handle_key("q") is False
    assert ctrl.handle_key("ESC") is False
    assert ctrl.handle_key("CTRL_C") is False


def test_cli_once_smoke(tmp_path: Path):
    snap_file = tmp_path / "widget-snapshot.json"
    snap_file.write_text(json.dumps(make_full_widget_payload()), encoding="utf-8")

    cmd = [
        sys.executable,
        str(TUI_DIR / "ai_quota_tui.py"),
        "--once",
        "--snapshot",
        str(snap_file),
        "--manual-snapshot",
        str(tmp_path / "no-manual-snapshot.json"),
        "--ao-url",
        "http://127.0.0.1:1",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin", "COLUMNS": "108"})
    assert res.returncode == 0
    assert "Codex" in res.stdout
    assert "余 1,050 / 52,100 积分" in res.stdout

    res_compact = subprocess.run([*cmd, "--compact"], capture_output=True, text=True, env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin", "COLUMNS": "108"})
    assert res_compact.returncode == 0
    assert "顺序预览:" not in res_compact.stdout and "Next 5:" not in res_compact.stdout


def test_no_sensitive_strings_in_tui_repo_files():
    forbidden_regexes = [
        re.compile(r"/Us" r"ers/[^/\s]+/"),
        re.compile(r"\b(?:gitlab|intranet)\.[a-z0-9.-]+\.(?:work|internal|local)\b", re.I),
        re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
        re.compile(r"sk-[A-Za-z0-9]{20,}"),
    ]
    files = [
        TUI_DIR / "ai_quota_tui.py",
        TUI_DIR / "install.sh",
        Path(__file__),
    ]
    for path in files:
        content = path.read_text(encoding="utf-8")
        for rx in forbidden_regexes:
            assert rx.search(content) is None, f"found forbidden pattern {rx.pattern!r} in {path}"


def test_kimi_monthly_reset_fallback_and_snapshot_precedence():
    ao = tui.parse_ao_snapshot(make_full_ao_payload(), make_health_payload())
    assert ao.kimi_monthly_reset_at is not None
    expected_mmdd = tui.local_dt(ao.kimi_monthly_reset_at).strftime("%m-%d")

    # Epoch-0 or invalid provider_resets should be filtered out
    bad_ao = make_full_ao_payload()
    bad_ao["provider_resets"] = {"kimi_monthly": "1970-01-01T00:00:00Z"}
    assert tui.parse_ao_snapshot(bad_ao).kimi_monthly_reset_at is None

    # Widget snapshot without kimi-monthly resetsAt uses AO fallback in rendered card
    widget = tui.parse_widget_snapshot(make_full_widget_payload(), now=FIXED_NOW)
    out = render_to_str(tui.build_renderable(widget, ao, compact=False, active_tab=1, term_width=108), width=108)
    assert expected_mmdd in out

    # Widget snapshot with valid kimi-monthly resetsAt keeps snapshot date
    w_payload = make_full_widget_payload()
    for entry in w_payload["entries"]:
        if entry["provider"] == "kimi":
            entry["usageRows"][0]["window"] = {"resetsAt": "2026-12-30T04:44:44Z"}
    widget_with_reset = tui.parse_widget_snapshot(w_payload, now=FIXED_NOW)
    kimi_ch = next(c for c in widget_with_reset.channels if c.id == "kimi")
    merged = tui.apply_kimi_monthly_reset(kimi_ch, ao.kimi_monthly_reset_at)
    snap_mmdd = tui.local_dt(tui.parse_iso("2026-12-30T04:44:44Z")).strftime("%m-%d")
    assert merged.gauges[0].reset_text == snap_mmdd
    assert merged.gauges[0].reset_style == "normal"


def test_dual_snapshot_newer_generated_at_wins(tmp_path: Path):
    native = tmp_path / "widget-snapshot.json"
    manual = tmp_path / "manual-widget-snapshot.json"
    older = make_full_widget_payload()
    newer = make_full_widget_payload()
    newer["generatedAt"] = iso_at(hours=1)
    for entry in newer["entries"]:
        if entry["provider"] == "codex":
            entry["usageRows"] = [{"id": "weekly", "percentLeft": 42}]
    native.write_text(json.dumps(older), encoding="utf-8")
    manual.write_text(json.dumps(newer), encoding="utf-8")

    w = tui.load_widget_snapshot(native, manual)
    codex = next(c for c in w.channels if c.id == "codex")
    assert codex.gauges[0].remaining == 42

    # native newer -> native wins
    older["generatedAt"] = iso_at(hours=2)
    native.write_text(json.dumps(older), encoding="utf-8")
    w2 = tui.load_widget_snapshot(native, manual)
    codex2 = next(c for c in w2.channels if c.id == "codex")
    assert codex2.gauges[0].remaining == 65

    # manual missing -> native; native missing -> manual
    manual.unlink()
    w3 = tui.load_widget_snapshot(native, manual)
    assert next(c for c in w3.channels if c.id == "codex").gauges[0].remaining == 65
    native.unlink()
    manual.write_text(json.dumps(newer), encoding="utf-8")
    w4 = tui.load_widget_snapshot(native, manual)
    assert next(c for c in w4.channels if c.id == "codex").gauges[0].remaining == 42

    # corrupt manual JSON -> native wins
    native.write_text(json.dumps(older), encoding="utf-8")
    manual.write_text("{corrupt", encoding="utf-8")
    w5 = tui.load_widget_snapshot(native, manual)
    assert next(c for c in w5.channels if c.id == "codex").gauges[0].remaining == 65

    # pick_newer_root edge cases
    assert tui.pick_newer_root(None, None) is None
    assert tui.pick_newer_root(older, None) is older
    assert tui.pick_newer_root(None, newer) is newer
    no_date = {"entries": []}
    assert tui.pick_newer_root(older, no_date) is older
    assert tui.pick_newer_root(no_date, newer) is newer
    assert tui.pick_newer_root(older, older) is older


def _wait_probe_done(ctrl, timeout: float = 8.0) -> None:
    import time as _time

    deadline = _time.monotonic() + timeout
    while ctrl.probing and _time.monotonic() < deadline:
        _time.sleep(0.02)
    assert not ctrl.probing, "probe worker did not finish"


class _FakePopen:
    """refresh-now --stream 的最小替身：按行吐出 NDJSON 后以固定退出码结束。"""

    def __init__(self, cmd, *, lines=(), returncode=0, **kwargs):
        self.cmd = list(cmd)
        self.stdout = StringIO("".join(f"{ln}\n" for ln in lines))
        self.returncode = returncode

    def wait(self, timeout=None):
        return self.returncode

    def poll(self):
        return self.returncode

    def kill(self):
        self.returncode = -9


def test_parse_stream_event_and_progress_text():
    ev = tui.parse_stream_event(
        '{"event":"provider","provider":"codex","ok":true,"done":3,"total":6,"pending":["kimi"]}'
    )
    assert ev is not None and ev["event"] == "provider" and ev["done"] == 3
    assert tui.parse_stream_event('{"event":"start","done":0,"total":6}')["total"] == 6
    assert tui.parse_stream_event("") is None
    assert tui.parse_stream_event("   ") is None
    assert tui.parse_stream_event("not json") is None
    assert tui.parse_stream_event('{"done":1}') is None
    assert tui.parse_stream_event("[1,2]") is None

    assert tui.stream_progress_text(3, 6) == "刷新中 3/6…"
    assert tui.stream_progress_text(0, 6) == "刷新中 0/6…"
    assert tui.stream_progress_text(0, 0) == "刷新中…"
    assert tui.stream_progress_text(None, None) == "刷新中…"


def test_r_key_streams_progress_and_reloads_per_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    fake_home = tmp_path / "home"
    bridge = fake_home / ".local" / "bin" / "ao-quota-bridge"
    bridge.parent.mkdir(parents=True)
    bridge.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    bridge.chmod(0o755)
    monkeypatch.setattr(tui.Path, "home", lambda: fake_home)

    snap_file = tmp_path / "widget-snapshot.json"
    snap_file.write_text(json.dumps(make_full_widget_payload()), encoding="utf-8")

    lines = [
        '{"event":"start","done":0,"total":6,"pending":["codex","kimi"]}',
        '{"event":"provider","provider":"codex","ok":true,"done":1,"total":6,"pending":["kimi"]}',
        '{"event":"provider","provider":"kimi","ok":true,"done":2,"total":6,"pending":[]}',
        '{"event":"ao_pool_fast","ok":true,"ms":900}',
        '{"event":"done","ok":true,"ao_pool_ok":true,"done":6,"total":6}',
    ]
    popen_calls: list[list[str]] = []
    run_calls: list[list[str]] = []

    def fake_popen(cmd, **kwargs):
        popen_calls.append(list(cmd))
        return _FakePopen(cmd, lines=lines)

    def fake_run(cmd, **kwargs):
        run_calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, stdout="{}", stderr="")

    monkeypatch.setattr(tui.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(tui.subprocess, "run", fake_run)

    ctrl = tui.TUIController(snap_file, "http://127.0.0.1:1", interval=2.0, compact=False)
    reloads: list[str] = []
    statuses: list[str] = []
    orig_refresh = ctrl.refresh_data

    def counting_refresh():
        reloads.append("reload")
        orig_refresh()

    monkeypatch.setattr(ctrl, "refresh_data", counting_refresh)
    orig_set_progress = ctrl.set_probe_progress

    def recording_progress(text):
        statuses.append(text or "")
        orig_set_progress(text)

    monkeypatch.setattr(ctrl, "set_probe_progress", recording_progress)

    ctrl.trigger_probe_all()
    _wait_probe_done(ctrl)

    assert popen_calls and popen_calls[0] == [str(bridge), "refresh-now", "--stream"]
    assert not run_calls, "ao-pool fallback must not run when the stream succeeds"
    # 每个 provider 事件 + ao_pool_fast 都触发一次实时重载（末尾还有一次收尾重载）
    assert len(reloads) >= 4
    assert statuses[0] == "刷新中 0/6…"
    assert "刷新中 1/6…" in statuses
    assert "刷新中 2/6…" in statuses
    assert "完成" in (ctrl.current_status() or "")


def test_r_key_prefers_refresh_now_and_reloads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fake_home = tmp_path / "home"
    bridge = fake_home / ".local" / "bin" / "ao-quota-bridge"
    bridge.parent.mkdir(parents=True)
    bridge.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    bridge.chmod(0o755)
    monkeypatch.setattr(tui.Path, "home", lambda: fake_home)

    snap_file = tmp_path / "widget-snapshot.json"
    snap_file.write_text(json.dumps(make_full_widget_payload()), encoding="utf-8")

    calls: list[list[str]] = []
    lines = ['{"event":"done","ok":true,"ao_pool_ok":true,"done":6,"total":6}']

    def fake_popen(cmd, **kwargs):
        calls.append(list(cmd))
        return _FakePopen(cmd, lines=lines)

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, stdout="{}", stderr="")

    monkeypatch.setattr(tui.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(tui.subprocess, "run", fake_run)
    ctrl = tui.TUIController(snap_file, "http://127.0.0.1:1", interval=2.0, compact=False)
    ctrl.trigger_probe_all()
    _wait_probe_done(ctrl)
    assert calls and calls[0] == [str(bridge), "refresh-now", "--stream"]
    assert not any("quota" in c for c in calls), "ao-pool fallback must not run when refresh-now succeeds"
    assert ctrl.current_status() in ("全渠道探测完成", None) or "完成" in (ctrl.current_status() or "")


def test_r_key_falls_back_to_ao_pool_on_refresh_now_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fake_home = tmp_path / "home"
    bridge = fake_home / ".local" / "bin" / "ao-quota-bridge"
    bridge.parent.mkdir(parents=True)
    bridge.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    bridge.chmod(0o755)
    monkeypatch.setattr(tui.Path, "home", lambda: fake_home)
    monkeypatch.setattr(tui, "_resolve_tool", lambda name: "/fake/bin/ao-pool" if name == "ao-pool" else None)

    snap_file = tmp_path / "widget-snapshot.json"
    snap_file.write_text(json.dumps(make_full_widget_payload()), encoding="utf-8")

    calls: list[list[str]] = []

    def fake_popen(cmd, **kwargs):
        calls.append(list(cmd))
        return _FakePopen(cmd, lines=[], returncode=1)

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, stdout="{}", stderr="")

    monkeypatch.setattr(tui.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(tui.subprocess, "run", fake_run)
    ctrl = tui.TUIController(snap_file, "http://127.0.0.1:1", interval=2.0, compact=False)
    ctrl.trigger_probe_all()
    _wait_probe_done(ctrl)
    assert calls[0] == [str(bridge), "refresh-now", "--stream"]
    assert calls[1] == ["/fake/bin/ao-pool", "quota", "--refresh"]


def test_r_key_without_bridge_uses_ao_pool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(tui.Path, "home", lambda: fake_home)
    monkeypatch.setattr(tui, "_resolve_tool", lambda name: "/fake/bin/ao-pool" if name == "ao-pool" else None)

    snap_file = tmp_path / "widget-snapshot.json"
    snap_file.write_text(json.dumps(make_full_widget_payload()), encoding="utf-8")

    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, stdout="{}", stderr="")

    monkeypatch.setattr(tui.subprocess, "run", fake_run)
    ctrl = tui.TUIController(snap_file, "http://127.0.0.1:1", interval=2.0, compact=False)
    ctrl.trigger_probe_all()
    _wait_probe_done(ctrl)
    assert calls == [["/fake/bin/ao-pool", "quota", "--refresh"]]


def test_tab1_pacing_column_parsing_and_rendering():
    payload = make_full_ao_payload()
    payload["rotation"]["candidates"] = [
        {
            "model": "gpt-6.2-sol",
            "provider": "codex",
            "weight": 3.0,
            "used": 0,
            "active": 0,
            "score": 4.0,
            "quota_pct": 43.0,
            "quota_state": "measured",
            "eligible": True,
            "routing_effect": "normal",
            "skip_reason": None,
            "pacing": {
                "state": "surplus_urgent",
                "surplus_pct": 14.4,
                "days_left": 2.0,
                "score_delta": 1.0,
                "boost_preview": "astra",
            },
        },
        {
            "model": "gemini-4-hydrogen-high",
            "provider": "agy-gemini",
            "weight": 2.0,
            "used": 0,
            "active": 0,
            "score": 2.5,
            "quota_pct": 86.0,
            "quota_state": "measured",
            "eligible": True,
            "routing_effect": "normal",
            "skip_reason": None,
            "pacing": {
                "state": "surplus",
                "surplus_pct": 14.6,
                "days_left": 5.0,
                "score_delta": 0.5,
                "boost_preview": "xhigh",
            },
        },
        {
            "model": "bailian/qwen4-max",
            "provider": "bailian",
            "weight": 3.0,
            "used": 0,
            "active": 1,
            "score": 0.5,
            "quota_pct": 4.9,
            "quota_state": "measured",
            "eligible": True,
            "routing_effect": "normal",
            "skip_reason": None,
            "pacing": {
                "state": "deficit_severe",
                "surplus_pct": -61.8,
                "days_left": 20.0,
                "score_delta": -1.5,
                "boost_preview": None,
            },
        },
        {
            "model": "minimax/minimax-m4",
            "provider": "minimax",
            "weight": 2.0,
            "used": 0,
            "active": 0,
            "score": 2.0,
            "quota_pct": 50.0,
            "quota_state": "measured",
            "eligible": True,
            "routing_effect": "normal",
            "skip_reason": None,
            "pacing": {
                "state": "neutral",
                "surplus_pct": 0.0,
                "days_left": 3.5,
                "score_delta": 0.0,
                "boost_preview": None,
            },
        },
        {
            "model": "glm-5.4",
            "provider": "codebuddy",
            "weight": 2.0,
            "used": 1,
            "active": 0,
            "score": 1.0,
            "quota_pct": None,
            "quota_state": "unknown",
            "eligible": True,
            "routing_effect": "unknown",
            "skip_reason": None,
        },
    ]
    ao = tui.parse_ao_snapshot(payload, make_health_payload())
    assert ao.candidates[0].pacing is not None
    assert ao.candidates[0].pacing.boost_preview == "astra"
    assert ao.candidates[4].pacing is None

    assert tui._translate_candidate_pacing(ao.candidates[0].pacing) == ("+14% ↑升档(astra)", "bold #2DD4BF")
    assert tui._translate_candidate_pacing(ao.candidates[1].pacing) == ("+15% ↑升档(xhigh)", "#2DD4BF")
    assert tui._translate_candidate_pacing(ao.candidates[2].pacing) == ("-62% 保护中", "#F56157")
    assert tui._translate_candidate_pacing(ao.candidates[3].pacing) == ("均衡", "bright_black")
    assert tui._translate_candidate_pacing(ao.candidates[4].pacing) == ("--", "bright_black")

    widget = tui.parse_widget_snapshot(make_full_widget_payload(), now=FIXED_NOW)
    rendered = render_to_str(tui.build_renderable(widget, ao, compact=False, active_tab=1, term_width=120), width=120)
    assert "配速" in rendered
    assert "+14% ↑升档(astra)" in rendered
    assert "-62% 保护中" in rendered
    assert "均衡" in rendered


def test_runway_ratio_pacing_badges():
    payload = make_full_ao_payload()
    payload["rotation"]["candidates"] = [
        {
            "model": "codebuddy/worker",
            "provider": "codebuddy",
            "pacing": {
                "state": "neutral",
                "surplus_pct": -43.0,
                "deficit_guard_disabled": True,
                "rho": 0.57,
                "mult": 1.0,
                "burst_mult": 0.8,
            },
        },
        {
            "model": "codex/sol",
            "provider": "codex",
            "pacing": {
                "state": "surplus_urgent",
                "surplus_pct": 10.0,
                "days_left": 1.5,
                "score_delta": 1.5,
                "boost_preview": "astra",
                "rho": 1.65,
                "mult": 1.0,
                "burst_mult": 1.0,
            },
        },
        {
            "model": "kimi-code/k3",
            "provider": "kimi-code",
            "pacing": {
                "state": "surplus",
                "surplus_pct": 12.9,
                "days_left": 2.9,
                "boost_preview": None,
                "rho": 1.33,
                "mult": 1.0,
                "burst_mult": 1.0,
            },
        },
        {
            "model": "codex/boost",
            "provider": "codex",
            "pacing": {
                "state": "surplus",
                "surplus_pct": 14.0,
                "boost_preview": "xhigh",
                "rho": 1.33,
                "mult": 1.0,
            },
        },
        {
            "model": "bailian/qwen4-max",
            "provider": "bailian",
            "pacing": {
                "state": "deficit_severe",
                "surplus_pct": -59.0,
                "rho": 0.41,
                "mult": 0.41,
                "burst_mult": 0.5,
            },
        },
        {
            "model": "codex/deficit",
            "provider": "codex",
            "pacing": {"state": "deficit", "surplus_pct": -43.0, "rho": 0.57, "mult": 0.57},
        },
        {
            "model": "codex/neutral",
            "provider": "codex",
            "pacing": {"state": "neutral", "surplus_pct": 1.0, "rho": 1.01, "mult": 1.0},
        },
        {
            "model": "codex/zero",
            "provider": "codex",
            "pacing": {"state": "deficit_severe", "surplus_pct": -100.0, "rho": 0.0, "mult": 0.25},
        },
    ]
    ao = tui.parse_ao_snapshot(payload, make_health_payload())
    assert len(ao.candidates) == 8
    guard_pacing = ao.candidates[0].pacing
    assert guard_pacing is not None
    assert guard_pacing.rho == 0.57 and guard_pacing.mult == 1.0
    assert guard_pacing.burst_mult == 0.8 and guard_pacing.deficit_guard_disabled is True
    assert ao.candidates[7].pacing is not None
    assert ao.candidates[7].pacing.rho is not None and ao.candidates[7].pacing.rho == 0.0

    expected = [
        ("免保护", "bright_black"),
        ("↑astra", "bold #2DD4BF"),
        ("盈余", "bright_black"),
        ("↑xhigh", "#2DD4BF"),
        ("保护中", "#F56157"),
        ("保护中", "#F2A626"),
        ("均衡", "bright_black"),
        ("保护中", "#F56157"),
    ]
    for entry, pair in zip(ao.candidates, expected):
        assert tui._translate_candidate_pacing(entry.pacing) == pair


def test_role_pools_parsing_rendering_and_key_cycling(tmp_path: Path):
    payload = make_full_ao_payload()
    payload["rotation_roles"] = {
        "worker": {
            "role": "worker",
            "state": "ok",
            "preview": [
                {"step": 1, "model": "gpt-6.2-sol", "provider": "codex", "score": 3.0, "quota_pct": 65.0, "quota_state": "measured"},
            ],
            "candidates": [
                {
                    "model": "gpt-6.2-sol", "provider": "codex", "channel": "ao-codex",
                    "effort": "high", "fast": False, "weight": 3.0, "used": 0, "active": 0,
                    "score": 3.0, "quota_pct": 65.0, "quota_state": "measured",
                    "eligible": True, "routing_effect": "normal", "skip_reason": None,
                },
            ],
            "omitted_count": 0,
        },
        "planner": {
            "role": "planner",
            "state": "ok",
            "preview": [
                {"step": 1, "model": "gemini-4-neon-xhigh", "provider": "agy-gemini", "score": 3.0, "quota_pct": 95.0, "quota_state": "measured"},
            ],
            "candidates": [
                {
                    "model": "gemini-4-neon-xhigh", "provider": "agy-gemini", "channel": "ao-agy",
                    "effort": None, "fast": False, "weight": 3.0, "used": 0, "active": 0,
                    "score": 3.0, "quota_pct": 95.0, "quota_state": "measured",
                    "eligible": True, "routing_effect": "normal", "skip_reason": None,
                },
                {
                    "model": "gpt-6.2-astra", "provider": "codex", "channel": "ao-codex",
                    "effort": "ultra", "fast": True, "weight": 2.0, "used": 0, "active": 0,
                    "score": 2.0, "quota_pct": 65.0, "quota_state": "measured",
                    "eligible": True, "routing_effect": "normal", "skip_reason": None,
                },
            ],
            "omitted_count": 0,
        },
        "reviewer": {
            "role": "reviewer",
            "state": "ok",
            "preview": [
                {"step": 1, "model": "kimi-code/k3.1-pro", "provider": "kimi-code", "score": 4.0, "quota_pct": 68.0, "quota_state": "measured"},
            ],
            "candidates": [
                {
                    "model": "kimi-code/k3.1-pro", "provider": "kimi-code", "channel": "ao-kimi",
                    "effort": "max", "fast": False, "weight": 4.0, "used": 0, "active": 0,
                    "score": 4.0, "quota_pct": 68.0, "quota_state": "measured",
                    "eligible": True, "routing_effect": "normal", "skip_reason": None,
                },
            ],
            "omitted_count": 0,
        },
    }

    ao = tui.parse_ao_snapshot(payload, make_health_payload())
    assert set(ao.rotation_roles) == {"worker", "planner", "reviewer"}
    assert ao.rotation_roles["worker"].candidates[0].effort == "high"
    assert ao.rotation_roles["worker"].candidates[0].channel == "ao-codex"
    assert ao.rotation_roles["worker"].candidates[0].fast is False
    assert ao.rotation_roles["planner"].candidates[1].effort == "ultra"
    assert ao.rotation_roles["planner"].candidates[1].fast is True

    # Legacy payload without rotation_roles falls back to worker
    legacy = tui.parse_ao_snapshot(make_full_ao_payload(), make_health_payload())
    assert list(legacy.rotation_roles) == ["worker"]
    assert len(legacy.rotation_roles["worker"].candidates) == 3

    widget = tui.parse_widget_snapshot(make_full_widget_payload(), now=FIXED_NOW)
    out_planner = render_to_str(
        tui.build_renderable(widget, ao, compact=False, active_tab=1, selected_role="planner", term_width=120),
        width=120,
    )
    assert "Planner (2)" in out_planner
    assert "旗舰模型池" in out_planner
    assert "gemini-4-neon-xhigh" in out_planner
    assert "ultra·fast" in out_planner
    assert "[/]" in out_planner

    # Key cycling with [ and ]
    snap_file = tmp_path / "widget-snapshot.json"
    snap_file.write_text(json.dumps(make_full_widget_payload()), encoding="utf-8")
    ctrl = tui.TUIController(snap_file, "http://127.0.0.1:1", interval=2.0, compact=True)
    ctrl.ao = ao
    assert ctrl.selected_role == "worker"
    assert ctrl.handle_key("]") is True
    assert ctrl.selected_role == "planner"
    assert ctrl.compact is False and ctrl.active_tab == 1
    assert ctrl.handle_key("]") is True
    assert ctrl.selected_role == "reviewer"
    assert ctrl.handle_key("]") is True
    assert ctrl.selected_role == "worker"
    assert ctrl.handle_key("[") is True
    assert ctrl.selected_role == "reviewer"


def test_v2_native_claude_is_separate_from_antigravity():
    assert tui.DEFAULT_DAEMON_REGISTRY[-1].id == "claude-code"
    agy = {"id": "agy-claude", "provider": "antigravity", "name": "Claude", "detected": True,
           "status": "ok", "gauges": [{"period": "周", "remaining_pct": 31}]}
    native = {"id": "claude-code", "provider": "claude-code", "name": "Claude Code", "detected": True,
              "status": "auth_required", "gauges": [{"period": "周", "remaining_pct": 85}]}
    payload = {"schema_version": 2, "channels": [agy, native]}
    cards = tui.parse_v2(payload, FIXED_NOW).channels
    assert [(c.id, c.name, c.gauges[0].remaining, c.badge) for c in cards] == [
        ("agy-claude", "Claude", 31, None), ("claude-code", "Claude Code", 85, "需重登")]
    native["detected"] = False
    assert tui.parse_v2(payload, FIXED_NOW).channels == cards[:1]


def test_v2_preference_and_offline_render(tmp_path):
    path = tmp_path / "quota-snapshot.json"
    legacy = tmp_path / "legacy.json"
    legacy.write_text(json.dumps(make_full_widget_payload()))
    assert len(tui.load_widget_snapshot(path, manual_path=legacy).channels) == 7
    payload = {"schema_version": 2, "auto_refresh": {"enabled": False}, "channels": [
        {"id": "kimi", "name": "Kimi", "detected": False},
        {"id": "workbuddy", "name": "WorkBuddy", "detected": True, "status": "auth_required",
         "gauges": [{"period": "月", "remaining_pct": 42, "resets_at": "2027-01-25T00:00:00Z"}],
         "credits": {"remaining": 197, "total": 52600}}]}
    path.write_text(json.dumps(payload))
    w, a = tui.load_all_data(path, "http://127.0.0.1:1", manual_snapshot_path=legacy)
    assert [c.id for c in w.channels] == ["workbuddy"]
    assert w.channels[0].gauges[0].remaining == 42
    out = render_to_str(tui.build_renderable(w, a))
    for label in ["WorkBuddy", "需重登", "已暂停", "197", "52,600"]:
        assert label in out
    assert "Kimi" not in out and "离线" not in out and "AO 路由" not in out
    payload["channels"].pop()
    empty = tui.parse_widget_snapshot(payload)
    assert "未检测到已配置的 AI 工具" in render_to_str(tui.build_renderable(empty, a))


def test_daemon_commands(tmp_path, monkeypatch):
    import time
    monkeypatch.setattr(tui.Path, "home", lambda: tmp_path)
    bin_dir = tmp_path / ".local/bin"
    bin_dir.mkdir(parents=True)
    calls = tmp_path / "calls"
    for name in ("ai-quota-daemon", "ao-quota-bridge"):
        cmd = bin_dir / name
        cmd.write_text(f"""#!/bin/sh
echo "{name} $*" >> "$HOME/calls"
echo '{{"event":"start","providers":["kimi"]}}'
echo '{{"event":"provider","provider":"kimi"}}'
echo '{{"event":"done","channels":[]}}'
""")
        cmd.chmod(0o755)
    ctrl = tui.TUIController(tmp_path / "test", "http://127.0.0.1:1", 2, False)
    ctrl.handle_key("R")
    _wait_probe_done(ctrl)
    assert ctrl.current_status() == "全渠道探测完成"
    ctrl.handle_key("p")
    for _ in range(100):
        if not ctrl.toggling:
            break
        time.sleep(0.02)
    assert calls.read_text().splitlines() == ["ai-quota-daemon refresh-now --stream",
                                             "ai-quota-daemon auto-refresh off"]


def test_route_title_visible_for_long_model():
    ao = tui.AOSnapshot(online=True, next_model="example-long-model-name-with-extra-suffix")
    widget = tui.parse_widget_snapshot(make_full_widget_payload(), now=FIXED_NOW)
    output = render_to_str(tui.build_renderable(widget, ao, compact=True, term_width=126), width=126)
    assert "AO 路由" in output


def test_installed_provider(tmp_path):
    daemon = next(p for p in [TUI_DIR.parent / "ai-quota-daemon", TUI_DIR.parent / "daemon"] if p.is_dir())
    path = subprocess.check_output([sys.executable, str(daemon / "tests/test_plugin_metadata.py"),
                                    str(tmp_path)], text=True).strip()
    widget = tui.load_widget_snapshot(Path(path))
    assert [(c.name, [g.period for g in c.gauges]) for c in widget.channels] == [
        ("北星", ["季", "日"]), ("南星", ["日", "季"])]
    text = render_to_str(tui.build_cards_grid(widget, tui.AOSnapshot(online=False), 108))
    for label in ["△", "◆", "季", "日", "37%", "17%"]:
        assert label in text
    registry = tui.load_provider_registry(Path(path))
    settings = tmp_path / "config.json"
    settings.write_text('{"provider_timeouts":{"orb":28}}')
    assert tui.load_daemon_settings(settings, registry=registry).timeouts["orbit"] == 28


def test_plugin_conflicts_and_bounds():
    root = {"schema_version": 2, "provider_registry": [
        7, {"id": "fake", "aliases": ["agy"], "channel_ids": ["codex", "custom"], "channels": [
            {"id": "custom", "name": "Same", "periods": [{"id": "month", "label": "Xh"}]},
            {"id": "codex", "name": "Fake", "periods": [{"id": "month", "label": "Xh"}]}]},
        {"id": "also", "channel_ids": ["custom", "twin"]}],
        "channels": [[], {"id": "codex", "provider": "fake", "detected": True},
                     {"id": "custom", "provider": "fake", "detected": True, "gauges": [
                         {"period": "Xh", "remaining_pct": True}, {"period": "月", "remaining_pct": 2},
                         {"period": "Xh", "remaining_pct": 10, "window_minutes": -1},
                         {"period": "Xh", "remaining_pct": 100}]},
                     {"id": "custom", "name": "fake", "detected": True},
                     {"id": "twin", "name": "Same", "detected": True, "error_code": []}]}
    cards = tui.parse_widget_snapshot(root).channels
    assert [c.name for c in cards] == ["Same", "Same"]
    assert [(g.period, g.remaining, g.reset_text) for g in cards[0].gauges] == [("Xh", 100, "—")]


def account_channel(cid, values=(0, 80)):
    accounts = [
        dict(account_key=f"acc_{i}", alias=f"团队{i}", is_default=i == 0, identity_verified=True,
             status="ok", gauges=[dict(period="周", remaining_pct=pct)])
        for i, pct in enumerate(values)
    ]
    return dict(id=cid, name=cid, detected=True, accounts=accounts,
                account_key="acc_0", gauges=accounts[0]["gauges"])


@pytest.fixture
def account_view(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("AI_QUOTA_HOME", str(tmp_path / "config"))
    snapshot = tmp_path / "quota-snapshot.json"

    def create(*channels):
        snapshot.write_text(json.dumps(dict(schema_version=2, channels=channels)))
        return tui.TUIController(snapshot, "http://127.0.0.1:1", 2, False)
    return create, tmp_path / "config/view-selection/local"


def test_shared_channel_views(account_view):
    create, views = account_view
    codex = account_channel("codex")
    codex["accounts"][1]["credits"] = {"remaining": 0, "total": 452}
    c = create(codex, account_channel("agy-gemini", (31, 62)), account_channel("agy-claude", (70, 4)))
    assert not views.exists()
    assert "[a] 账号" in render_to_str(c.snapshot_renderable(80), 80)
    for key in ("a", "DOWN", "\r", "a", "]", "DOWN", "\r"):
        assert c.handle_key(key)
    assert [ch.gauges[0].remaining for ch in c.widget.channels] == [80, 62, 70]
    out = render_to_str(c.snapshot_renderable(80), 80)
    assert "团队1" in out and "452" in out
    assert {p.name for p in views.iterdir()} == {"codex.json", "agy-gemini.json"}
    assert views.stat().st_mode & 0o777 == 0o700
    assert views.parent.stat().st_mode & 0o777 == 0o700
    path = views / "codex.json"
    assert path.stat().st_mode & 0o777 == 0o600
    doc = json.loads(path.read_text())
    assert datetime.fromisoformat(doc.pop("updated_at")).utcoffset() == timedelta(0)
    assert doc == {"version": 1, "account_key": "acc_1"}
    path.write_text(json.dumps(dict(version=1, account_key="acc_0", updated_at=iso_at())))
    c.refresh_data()
    assert [ch.gauges[0].remaining for ch in c.widget.channels] == [0, 62, 70]
    assert not (views.parent.parent / "daemon-config.json").exists()


def test_selected_refresh_is_targeted_and_does_not_switch(account_view, tmp_path):
    create, views = account_view
    channel = account_channel("agy-claude", (70, 0))
    c = create(channel)
    tool = tmp_path / ".local/bin/ai-quota-daemon"
    tool.parent.mkdir(parents=True)
    tool.write_text("""#!/bin/sh
echo "$*" >> "$HOME/calls"
cat "$HOME/response"
""")
    tool.chmod(0o700)
    channel["accounts"][1].update(gauges=[], status="error", error_code="auth_blocked")
    response = tmp_path / "response"
    response.write_text(json.dumps(dict(schema_version=2, channels=[channel])))
    for key in ("a", "DOWN", "r"):
        c.handle_key(key)
    _wait_probe_done(c)
    assert (tmp_path / "calls").read_text().splitlines() == [
        "refresh-now --provider agy-claude --account acc_1 --json"]
    assert "认证异常" in render_to_str(c.snapshot_renderable(80), 80)
    assert not views.exists()
    assert c.widget.channels[0].gauges[0].remaining == 70
    response.write_text("not-json")
    c.handle_key("r")
    _wait_probe_done(c)
    assert "失败" in render_to_str(c.snapshot_renderable(80), 80)
    assert len((tmp_path / "calls").read_text().splitlines()) == 2


def test_missing_corrupt_single_and_many_accounts(account_view):
    create, views = account_view
    single = account_channel("codex", [50])
    c = create(single)
    c.handle_key("a")
    assert "账号" not in render_to_str(c.snapshot_renderable(80), 80)
    assert not views.exists()
    large = account_channel("codex", list(range(61)))
    large["accounts"][60].update(alias="name" + "@example.test", org_name="a" * 24,
                                 external_ref="private-value", gauges=[], error_code="limits_missing")
    c = create(large)
    for key in ("a", "UP"):
        c.handle_key(key)
    out = render_to_str(c.snapshot_renderable(80), 80)
    assert "acc_60" in out and "余量未知" in out
    assert all(secret not in out for secret in ("@", "a" * 16, "private-value"))
    c.handle_key("\r")
    assert not c.widget.channels[0].gauges
    c = create(account_channel("codex"))
    assert "所选账号已移除" in render_to_str(c.snapshot_renderable(80), 80)
    assert not c.widget.channels[0].gauges
    assert create(single).widget.channels[0].gauges[0].remaining == 50
    path = views / "codex.json"
    for bad in ("{", "[]", '{"version":1,"account_key":"acc_1","updated_at":"bad"}'):
        path.write_text(bad)
        c = create(account_channel("codex"))
        assert not c.widget.channels[0].gauges and not c.widget.channels[0].credits_text
        assert path.read_text() == bad


def test_ambiguous_accounts_never_show_another_reading(account_view):
    create, views = account_view
    channel = account_channel("codex")
    for row in channel["accounts"]:
        row["alias"] = "同名"
        row["org_name"] = "团队"
    c = create(channel)
    for key in ("a", "DOWN", "\r"):
        c.handle_key(key)
    assert "同名 (2/2)" in render_to_str(c.snapshot_renderable(80), 80)
    assert "acc_1" not in render_to_str(c.snapshot_renderable(80), 80)
    channel["accounts"].append(dict(channel["accounts"][1], gauges=channel["gauges"]))
    c = create(channel)
    assert not c.widget.channels[0].gauges
    assert "异常" in render_to_str(c.snapshot_renderable(80), 80)


def test_narrow_account_footer_and_default_root(account_view, tmp_path, monkeypatch):
    create, _ = account_view
    monkeypatch.delenv("AI_QUOTA_HOME")
    c = create(account_channel("codex"))
    assert "[q] 退出" in render_to_str(c.snapshot_renderable(80), 80).splitlines()[-1]
    for key in ("a", "j", "\r"):
        c.handle_key(key)
    path = tmp_path / ".config/ai-quota-hud/view-selection/local/codex.json"
    assert json.loads(path.read_text())["account_key"] == "acc_1"
    path.unlink()
    c.refresh_data()
    assert c.widget.channels[0].gauges[0].remaining == 0


@pytest.mark.parametrize("count,remaining", [(2, [0]), (3, [0, 2]), (2, [])])
def test_refresh_keeps_removed_rows_out_of_view(account_view, tmp_path, count, remaining):
    create, views = account_view
    channel = account_channel("codex", (75, 18, 42)[:count])
    other = account_channel("agy-gemini", (63, 90))
    c = create(channel, other)
    for key in ("a", "DOWN", "\r", "a"):
        c.handle_key(key)
    path = views / "codex.json"
    saved = path.read_bytes(), path.stat().st_ino
    assert c.widget.channels[0].selected_key == "acc_1"
    tool = tmp_path / ".local/bin/ai-quota-daemon"
    tool.parent.mkdir(parents=True)
    tool.write_text('#!/bin/sh\necho "$*" >> "$HOME/calls"\n')
    tool.chmod(0o700)

    for i, row in enumerate(channel["accounts"]):
        if i not in remaining:
            row.update(status="unknown", error_code="account_missing", identity_verified=False,
                       is_default=False, gauges=[], credits=None)
    c.snapshot_path.write_text(json.dumps(dict(schema_version=2, channels=[channel, other])))
    c.refresh_data()
    card, sibling = c.widget.channels
    assert [row.key for row in card.accounts] == [f"acc_{i}" for i in remaining]
    assert sibling.selected_key == "acc_0" and sibling.gauges[0].remaining == 63
    panel = render_to_str(c.snapshot_renderable(80), 80)
    assert "acc_1" not in panel and "团队1" not in panel
    assert f"{len(remaining)} 项" in panel and "0/" not in panel
    for key in ("r", "\r"):
        c.handle_key(key)
    _wait_probe_done(c)
    assert not (tmp_path / "calls").exists()
    c.handle_key("ESC")
    out = render_to_str(c.snapshot_renderable(80), 80)
    if len(remaining) == 1:
        assert card.selected_key == "acc_0" and card.gauges[0].remaining == 75 and "75%" in out
    else:
        assert not card.selected_key and not card.gauges and not card.credits_text
        assert "所选账号已移除" in out and "75%" not in out and "18%" not in out
        c.handle_key("a")
        for key in ("UP", "DOWN", "DOWN", "UP"):
            c.handle_key(key)
            panel = render_to_str(c.snapshot_renderable(80), 80)
            assert "acc_1" not in panel
            if remaining:
                assert "acc_0" in panel and "acc_2" in panel
                assert "1/2" in panel or "2/2" in panel
            else:
                assert "acc_0" not in panel and "acc_2" not in panel
    assert (path.read_bytes(), path.stat().st_ino) == saved
    assert list(views.iterdir()) == [path]


def test_targeted_refresh_observes_removed_status(account_view, tmp_path):
    create, views = account_view
    channel = account_channel("codex", (75, 18, 42))
    c = create(channel)
    tool = tmp_path / ".local/bin/ai-quota-daemon"
    tool.parent.mkdir(parents=True)
    tool.write_text('#!/bin/sh\necho "$*" >> "$HOME/calls"\ncat "$HOME/response"\n')
    tool.chmod(0o700)
    channel["accounts"][1].update(status="account_missing")
    (tmp_path / "response").write_text(json.dumps(dict(schema_version=2, channels=[channel])))
    for key in ("a", "DOWN", "\r", "a", "r"):
        c.handle_key(key)
    _wait_probe_done(c)
    assert not c.widget.channels[0].selected_key
    assert "所选账号已移除" in render_to_str(c.snapshot_renderable(80), 80)
    c.handle_key("r")
    _wait_probe_done(c)
    assert (tmp_path / "calls").read_text().splitlines() == [
        "refresh-now --provider codex --account acc_1 --json"]
    assert json.loads((views / "codex.json").read_text())["account_key"] == "acc_1"


def test_removed_duplicate_does_not_mask_ambiguous_key_or_drop_errors(account_view):
    create, _ = account_view
    channel = account_channel("codex", (75, 18, 42))
    a, b, c = channel["accounts"]
    channel["accounts"].insert(0, dict(a, status="unknown", error_code="account_missing"))
    b.update(status="timeout", error_code="timeout", gauges=[])
    c.update(status="auth_required", error_code="auth_blocked", gauges=[])
    card = create(channel).widget.channels[0]
    assert "异常" in card.account_label and not card.selected_key
    assert [(row.key, row.badge) for row in card.accounts] == [
        ("acc_1", "刷新超时"), ("acc_2", "认证异常")]


def test_legacy_single_with_historical_view_keeps_top_level_reading(account_view):
    create, views = account_view
    c = create(account_channel("codex"))
    for key in ("a", "DOWN", "ENTER"):
        c.handle_key(key)
    path = views / "codex.json"
    saved = path.read_bytes(), path.stat().st_ino
    single = dict(id="codex", name="Codex", provider="codex", detected=True, status="ok",
                  error_code=None, updated_at=iso_at(), gauges=[dict(period="周", remaining_pct=75)],
                  credits=dict(remaining=0, total=452))
    c.snapshot_path.write_text(json.dumps(dict(schema_version=2, channels=[single])))
    c.refresh_data()
    card = c.widget.channels[0]
    assert not card.selected_key and not card.account_label and not card.accounts
    assert [g.remaining for g in card.gauges] == [75] and "452" in card.credits_text
    c.handle_key("a")
    out = render_to_str(c.snapshot_renderable(80), 80)
    assert "75%" in out and "账号" not in out and c.account_panel is None
    assert (path.read_bytes(), path.stat().st_ino) == saved
    assert create(account_channel("codex")).widget.channels[0].selected_key == "acc_1"


@pytest.mark.parametrize("fields", [
    {"accounts": []}, {"accounts": None}, {"account_key": "acc_other"},
    {"account_fp8": "12345678"}, {"error_code": "account_missing"}, {"status": "account_missing"},
    {"accounts_error": "source_missing"},
    {"accounts": [{"account_key": "acc_0"}], "accounts_error": "source_missing"},
    {"accounts": [{"account_key": "acc_0"}, {"account_key": "acc_1"}, {"account_key": "acc_1"}]},
])
def test_bad_directory_or_ambiguous_identity_never_falls_back(account_view, fields):
    create, views = account_view
    views.mkdir(parents=True)
    path = views / "codex.json"
    channel = dict(id="codex", detected=True, gauges=[dict(period="周", remaining_pct=75)],
                   credits=dict(remaining=7, total=452), **fields)
    for row in channel.get("accounts") or []:
        row.update(gauges=[dict(period="周", remaining_pct=24)], credits=channel["credits"])
    doc = json.dumps(dict(version=1, account_key="acc_0", updated_at=iso_at()))
    path.write_text(doc)
    card = create(channel).widget.channels[0]
    assert not card.gauges and not card.credits_text and not card.selected_key
    assert path.read_text() == doc


@pytest.mark.parametrize("legacy", [True, False])
def test_corrupt_view_cannot_auto_select_only_member(account_view, legacy):
    create, views = account_view
    views.mkdir(parents=True)
    path = views / "codex.json"
    path.write_text("{")
    channel = account_channel("codex", [75])
    if legacy:
        channel.pop("accounts")
        channel.pop("account_key")
    card = create(channel).widget.channels[0]
    assert not card.selected_key and not card.gauges and card.account_label == "选择文件损坏"
    assert path.read_text() == "{"


def _make_claim(suffix: str = "11111111") -> str:
    return f"v1:{suffix}-22222222-33333333-44444444"


def test_view_selection_separation_upgrade_rollback_reupgrade(account_view, tmp_path):
    create, local_views = account_view
    legacy_views = local_views.parent
    legacy_views.mkdir(parents=True, mode=0o700)
    legacy_codex = legacy_views / "codex.json"
    legacy_doc = json.dumps({"version": 1, "account_key": "acc_1", "updated_at": iso_at()})
    legacy_codex.write_text(legacy_doc, encoding="utf-8")
    legacy_codex.chmod(0o600)
    legacy_saved = (legacy_codex.read_bytes(), legacy_codex.stat().st_ino)

    # Independent multi-account mode does not inherit legacy view-selection/codex.json; default acc_0 wins initially.
    channel = account_channel("codex", (10, 50, 90))
    ctrl = create(channel)
    assert ctrl.widget.channels[0].selected_key == "acc_0"
    assert not local_views.exists()

    # Switching to acc_2 writes only view-selection/local/codex.json (0600).
    for key in ("a", "DOWN", "DOWN", "\r"):
        assert ctrl.handle_key(key)
    assert ctrl.widget.channels[0].selected_key == "acc_2"
    assert ctrl.widget.channels[0].gauges[0].remaining == 90

    local_codex = local_views / "codex.json"
    assert local_codex.stat().st_mode & 0o777 == 0o600
    assert local_views.stat().st_mode & 0o777 == 0o700
    local_doc = json.loads(local_codex.read_text(encoding="utf-8"))
    assert datetime.fromisoformat(local_doc.pop("updated_at")).utcoffset() == timedelta(0)
    assert local_doc == {"version": 1, "account_key": "acc_2"}

    # Legacy file untouched byte-for-byte and same inode (legacy rollback reads acc_1 cleanly).
    assert (legacy_codex.read_bytes(), legacy_codex.stat().st_ino) == legacy_saved
    rolled_back = json.loads(legacy_codex.read_text(encoding="utf-8"))
    assert rolled_back["account_key"] == "acc_1"

    # Re-upgrade to independent multi-account mode restores acc_2 losslessly.
    reupgraded = create(channel)
    assert reupgraded.widget.channels[0].selected_key == "acc_2"
    assert reupgraded.widget.channels[0].gauges[0].remaining == 90

    # No side-effect writes to global/AO/Codex files.
    for forbidden in (
        tmp_path / ".ao",
        tmp_path / ".codex" / "auth.json",
        tmp_path / "MODEL-POOLS.json",
        local_views.parent.parent / "daemon-config.json",
    ):
        assert not forbidden.exists()


def test_agy_anonymous_dual_bucket_unshadowed_by_legacy_views(account_view, tmp_path):
    create, local_views = account_view
    legacy_views = local_views.parent
    legacy_views.mkdir(parents=True, mode=0o700)
    legacy_gemini = legacy_views / "agy-gemini.json"
    legacy_claude = legacy_views / "agy-claude.json"
    legacy_gemini.write_text(json.dumps({"version": 1, "account_key": "acc_9", "updated_at": iso_at()}), encoding="utf-8")
    legacy_claude.write_text("{corrupt-legacy-json", encoding="utf-8")
    gemini_saved = (legacy_gemini.read_bytes(), legacy_gemini.stat().st_ino)
    claude_saved = (legacy_claude.read_bytes(), legacy_claude.stat().st_ino)

    legacy_reg_dir = local_views.parent.parent / "accounts" / "antigravity"
    legacy_reg_dir.mkdir(parents=True, mode=0o700)
    legacy_reg = legacy_reg_dir / "registry.json"
    legacy_reg.write_text(json.dumps({"version": 1, "members": []}), encoding="utf-8")
    reg_saved = (legacy_reg.read_bytes(), legacy_reg.stat().st_ino)

    payload = {
        "schema_version": 2,
        "generated_at": iso_at(),
        "provider_registry": [
            {
                "id": "antigravity",
                "display_name": "Antigravity",
                "channel_ids": ["agy-gemini", "agy-claude"],
                "default_lane": "slow",
                "default_timeout": 45,
                "default_retries": 1,
                "detected": True,
                "quota_scope": "single_only",
                "manage_mode": "local_registry",
                "isolation_verified": False,
                "supports_add_remove": False,
                "exec_scope": "inspect_only",
                "runtime_lock_basis": "none",
                "runtime_lock_verified": False,
                "exec_verified": False,
            }
        ],
        "channels": [
            {
                "id": "agy-gemini",
                "provider": "antigravity",
                "name": "Gemini",
                "detected": True,
                "status": "ok",
                "error_code": None,
                "updated_at": iso_at(),
                "gauges": [{"period": "周", "period_id": "week", "remaining_pct": 81}],
            },
            {
                "id": "agy-claude",
                "provider": "antigravity",
                "name": "Claude",
                "detected": True,
                "status": "ok",
                "error_code": None,
                "updated_at": iso_at(),
                "gauges": [{"period": "周", "period_id": "week", "remaining_pct": 34}],
            },
        ],
    }
    snap = tmp_path / "quota-snapshot.json"
    snap.write_text(json.dumps(payload), encoding="utf-8")
    ctrl = tui.TUIController(snap, "http://127.0.0.1:1", 2, False)

    gem, cla = ctrl.widget.channels
    for ch, expected_pct in ((gem, 81), (cla, 34)):
        assert ch.account_mode == "anonymous_single"
        assert ch.identity_verified is False
        assert ch.claim_digest is None
        assert ch.selected_key == ""
        assert ch.account_label == ""
        assert ch.accounts == ()
        assert ch.quota_scope == "single_only"
        assert ch.manage_mode == "local_registry"
        assert ch.isolation_verified is False
        assert ch.supports_add_remove is False
        assert ch.badge is None
        assert [(g.period, g.remaining) for g in ch.gauges] == [("周", expected_pct)]

    out = render_to_str(ctrl.snapshot_renderable(108), width=108)
    assert "81%" in out and "34%" in out
    assert "当前单号" not in out
    assert "选择文件损坏" not in out
    assert "隔离未证" not in out
    assert "5h" not in out

    # Legacy files remain intact.
    assert (legacy_gemini.read_bytes(), legacy_gemini.stat().st_ino) == gemini_saved
    assert (legacy_claude.read_bytes(), legacy_claude.stat().st_ino) == claude_saved
    assert (legacy_reg.read_bytes(), legacy_reg.stat().st_ino) == reg_saved
    assert not local_views.exists()


def test_provider_registry_claim_digest_modes_and_isolation_badge(account_view, tmp_path):
    create, _ = account_view
    valid_digest = _make_claim("abcdef12")
    payload = {
        "schema_version": 2,
        "generated_at": iso_at(),
        "provider_registry": [
            {
                "id": "codex",
                "display_name": "Codex",
                "channel_ids": ["codex"],
                "default_lane": "fast",
                "default_timeout": 15,
                "default_retries": 0,
                "detected": True,
                "quota_scope": "multi_isolated",
                "manage_mode": "local_registry",
                "isolation_verified": True,
                "supports_add_remove": True,
                "exec_scope": "inspect_only",
                "runtime_lock_basis": "none",
                "runtime_lock_verified": False,
                "exec_verified": False,
            },
            {
                "id": "antigravity",
                "display_name": "Antigravity",
                "channel_ids": ["agy-gemini", "agy-claude"],
                "default_lane": "slow",
                "default_timeout": 45,
                "default_retries": 1,
                "detected": True,
                "quota_scope": "single_only",
                "manage_mode": "ao_desktop_managed",
                "isolation_verified": True,
                "supports_add_remove": True,
            },
            {
                "id": "kimi",
                "display_name": "Kimi",
                "channel_ids": ["kimi"],
                "default_lane": "fast",
                "default_timeout": 15,
                "default_retries": 0,
                "detected": True,
            },
        ],
        "channels": [
            {
                "id": "codex",
                "provider": "codex",
                "name": "Codex",
                "detected": True,
                "status": "ok",
                "account_key": "acc_0",
                "gauges": [{"period": "周", "remaining_pct": 72}],
                "accounts": [
                    {
                        "account_key": "acc_0",
                        "alias": "同名",
                        "org_name": "团队",
                        "is_default": True,
                        "identity_verified": True,
                        "claim_digest": valid_digest,
                        "status": "ok",
                        "gauges": [{"period": "周", "remaining_pct": 72}],
                    },
                    {
                        "account_key": "acc_1",
                        "alias": "同名",
                        "org_name": "团队",
                        "is_default": False,
                        "identity_verified": False,
                        "claim_digest": valid_digest,
                        "status": "ok",
                        "gauges": [{"period": "周", "remaining_pct": 40}],
                        "credits": {"remaining": 135, "total": 452},
                    },
                    {
                        "account_key": "acc_2",
                        "alias": "坏摘要",
                        "is_default": False,
                        "identity_verified": True,
                        "claim_digest": "v1:0123456789abcdef0123456789abcdef",
                        "status": "ok",
                        "gauges": [{"period": "周", "remaining_pct": 20}],
                    },
                ],
            },
            {
                "id": "kimi",
                "provider": "kimi",
                "name": "Kimi",
                "detected": True,
                "status": "ok",
                "gauges": [{"period": "月", "remaining_pct": 55}],
            },
        ],
    }

    parsed_reg = {m.id: m for m in tui.parse_provider_registry(payload)}
    assert parsed_reg["codex"].quota_scope == "multi_isolated"
    assert parsed_reg["codex"].manage_mode == "local_registry"
    assert parsed_reg["codex"].isolation_verified is True
    assert parsed_reg["codex"].supports_add_remove is True

    # Untrusted ao_desktop_managed rejected and single_only clamps isolation/add_remove to False.
    assert parsed_reg["antigravity"].manage_mode != "ao_desktop_managed"
    assert parsed_reg["antigravity"].quota_scope == "single_only"
    assert parsed_reg["antigravity"].isolation_verified is False
    assert parsed_reg["antigravity"].supports_add_remove is False

    # Legacy entry without new fields stays backward compatible.
    assert parsed_reg["kimi"].quota_scope == "single_only"
    assert parsed_reg["kimi"].manage_mode == "local_registry"
    assert parsed_reg["kimi"].isolation_verified is False
    assert parsed_reg["kimi"].supports_add_remove is False

    snap = tmp_path / "quota-snapshot.json"
    snap.write_text(json.dumps(payload), encoding="utf-8")
    ctrl = tui.TUIController(snap, "http://127.0.0.1:1", 2, False)
    codex, kimi = ctrl.widget.channels

    assert codex.account_mode == "verified_multi"
    assert codex.identity_verified is True
    assert codex.claim_digest == valid_digest
    assert codex.accounts[0].claim_digest == valid_digest
    assert codex.accounts[1].claim_digest is None
    assert codex.accounts[1].gauges == []
    assert codex.accounts[1].credits is None
    assert codex.accounts[1].badge == "未证"
    assert codex.accounts[2].claim_digest is None
    assert kimi.account_mode == "anonymous_single"

    # Switching to unverified acc_1 must fail-closed on both dashboard card and AccountPanel.
    for key in ("a", "DOWN", "\r"):
        assert ctrl.handle_key(key)
    unver = ctrl.widget.channels[0]
    assert unver.selected_key == "acc_1"
    assert unver.account_mode == "unverified_multi"
    assert unver.identity_verified is False
    assert unver.claim_digest is None
    assert unver.gauges == []
    assert unver.credits_text is None
    assert unver.badge == "未证"
    unver_card = render_to_str(ctrl.snapshot_renderable(108), width=108)
    assert "未证" in unver_card and "40%" not in unver_card and "452" not in unver_card
    ctrl.handle_key("a")
    unver_panel = render_to_str(ctrl.snapshot_renderable(108), width=108)
    assert "未证" in unver_panel and "40%" not in unver_panel and "452" not in unver_panel
    ctrl.handle_key("ESC")
    # Reset local preference back to acc_0 for subsequent assertions.
    for key in ("a", "UP", "\r"):
        assert ctrl.handle_key(key)

    # The selected account and its position remain visible without a redundant mode label.
    out = render_to_str(ctrl.snapshot_renderable(108), width=108)
    assert "逐号已证" not in out and "当前单号" not in out
    assert "同名 (1/3)" in out
    assert "acc_0" not in out

    # One registered account still uses verified_multi internally.
    single_verified = account_channel("codex", [64])
    single_verified["accounts"][0]["claim_digest"] = valid_digest
    c_single = create(single_verified)
    assert c_single.widget.channels[0].account_mode == "verified_multi"
    assert c_single.widget.channels[0].claim_digest == valid_digest
    single_card = render_to_str(c_single.snapshot_renderable(108), width=108)
    assert "64%" in single_card and "逐号已证" not in single_card

    # Channel-level accounts_error=isolation_unverified fails closed with badge.
    iso_ch = account_channel("codex", (75, 40))
    iso_ch["accounts_error"] = "isolation_unverified"
    for row in iso_ch["accounts"]:
        row.update(identity_verified=False, error_code="isolation_unverified", gauges=[])
    c_iso = create(iso_ch)
    card_iso = c_iso.widget.channels[0]
    assert card_iso.badge == "隔离未证"
    assert card_iso.gauges == []
    assert card_iso.identity_verified is False
    assert card_iso.account_mode == "unverified_multi"
    assert "隔离未证" in render_to_str(c_iso.snapshot_renderable(108), width=108)
    assert "逐号已证" not in render_to_str(c_iso.snapshot_renderable(108), width=108)

    # Row-level isolation_unverified strips stale gauges/credits fail-closed and shows badge.
    row_iso = account_channel("codex", (75, 40))
    row_iso["accounts"][0].update(
        error_code="isolation_unverified",
        identity_verified=True,
        claim_digest=valid_digest,
        credits={"remaining": 50, "total": 100},
    )
    c_row_iso = create(row_iso)
    card_row_iso = c_row_iso.widget.channels[0]
    assert card_row_iso.badge == "隔离未证"
    assert card_row_iso.gauges == []
    assert card_row_iso.credits_text is None
    assert card_row_iso.identity_verified is False
    assert card_row_iso.claim_digest is None
    assert card_row_iso.account_mode == "unverified_multi"
    assert "隔离未证" in render_to_str(c_row_iso.snapshot_renderable(108), width=108)

    # Registry-level multi_isolated + isolation_verified=False marks unverified_multi with badge.
    reg_iso_payload = {
        "schema_version": 2,
        "generated_at": iso_at(),
        "provider_registry": [
            {
                "id": "codex",
                "display_name": "Codex",
                "channel_ids": ["codex"],
                "default_lane": "fast",
                "default_timeout": 15,
                "default_retries": 0,
                "detected": True,
                "quota_scope": "multi_isolated",
                "manage_mode": "local_registry",
                "isolation_verified": False,
                "supports_add_remove": True,
            }
        ],
        "channels": [account_channel("codex", (75, 40))],
    }
    snap.write_text(json.dumps(reg_iso_payload), encoding="utf-8")
    c_reg_iso = tui.TUIController(snap, "http://127.0.0.1:1", 2, False)
    card_reg_iso = c_reg_iso.widget.channels[0]
    assert card_reg_iso.badge == "隔离未证"
    assert card_reg_iso.account_mode == "unverified_multi"
    assert card_reg_iso.identity_verified is False
    assert card_reg_iso.claim_digest is None
    assert "隔离未证" in render_to_str(c_reg_iso.snapshot_renderable(108), width=108)
    assert "逐号已证" not in render_to_str(c_reg_iso.snapshot_renderable(108), width=108)
    c_reg_iso.handle_key("a")
    panel_out = render_to_str(c_reg_iso.snapshot_renderable(108), width=108)
    assert "隔离未证" in panel_out and "逐号已证" not in panel_out and "75%" not in panel_out
    assert "已就绪" not in panel_out


def test_isolation_failure_scope_row_vs_channel_and_provider(account_view, tmp_path):
    create, local_views = account_view

    # Direction 1: Only row acc_0 has isolation_unverified; healthy verified acc_1 must NOT be masked.
    row_only = account_channel("codex", (12, 36, 79))
    row_only["accounts"][0].update(
        error_code="isolation_unverified",
        identity_verified=False,
        credits={"remaining": 50, "total": 100},
    )
    row_only["accounts"][1]["credits"] = {"remaining": 135, "total": 452}
    c_row = create(row_only)
    card_row = c_row.widget.channels[0]
    assert card_row.channel_isolation_unverified is False
    assert card_row.badge == "隔离未证" and card_row.gauges == [] and card_row.credits_text is None
    c_row.handle_key("a")
    panel_row = render_to_str(c_row.snapshot_renderable(108), width=108)
    lines_row = panel_row.splitlines()
    line_0 = next(ln for ln in lines_row if "acc_0" in ln)
    line_1 = next(ln for ln in lines_row if "acc_1" in ln)
    line_2 = next(ln for ln in lines_row if "acc_2" in ln)
    assert "隔离未证" in line_0 and "12%" not in line_0 and "100" not in line_0
    assert "已就绪" in line_1 and "36%" in line_1 and "452" in line_1
    assert "已就绪" in line_2 and "79%" in line_2
    # Switching directly to healthy acc_1 restores its reading cleanly.
    for key in ("DOWN", "\r"):
        assert c_row.handle_key(key)
    assert c_row.widget.channels[0].selected_key == "acc_1"
    assert c_row.widget.channels[0].account_mode == "verified_multi"
    assert [g.remaining for g in c_row.widget.channels[0].gauges] == [36]

    # Direction 2a: Provider-level isolation_verified=False with selected acc_0 auth_blocked
    # must NOT let siblings display 已就绪 or leak stale quota/credits.
    (local_views / "codex.json").unlink()
    prov_ch = account_channel("codex", (12, 36, 79))
    prov_ch["accounts"][0].update(status="error", error_code="auth_blocked", identity_verified=False, gauges=[])
    prov_ch["accounts"][1]["credits"] = {"remaining": 135, "total": 452}
    prov_payload = {
        "schema_version": 2,
        "generated_at": iso_at(),
        "provider_registry": [
            {
                "id": "codex",
                "display_name": "Codex",
                "channel_ids": ["codex"],
                "default_lane": "fast",
                "default_timeout": 15,
                "default_retries": 0,
                "detected": True,
                "quota_scope": "multi_isolated",
                "manage_mode": "local_registry",
                "isolation_verified": False,
                "supports_add_remove": True,
            }
        ],
        "channels": [prov_ch],
    }
    snap = tmp_path / "quota-snapshot.json"
    snap.write_text(json.dumps(prov_payload), encoding="utf-8")
    c_prov = tui.TUIController(snap, "http://127.0.0.1:1", 2, False)
    card_prov = c_prov.widget.channels[0]
    assert card_prov.selected_key == "acc_0"
    assert card_prov.channel_isolation_unverified is True
    assert card_prov.badge == "认证异常"
    assert card_prov.gauges == [] and card_prov.credits_text is None
    assert card_prov.account_mode == "unverified_multi" and card_prov.identity_verified is False
    c_prov.handle_key("a")
    panel_prov = render_to_str(c_prov.snapshot_renderable(108), width=108)
    assert "逐号已证" not in panel_prov and "已就绪" not in panel_prov
    assert "36%" not in panel_prov and "79%" not in panel_prov and "452" not in panel_prov
    p_lines = panel_prov.splitlines()
    assert "认证异常" in next(ln for ln in p_lines if "acc_0" in ln)
    assert "隔离未证" in next(ln for ln in p_lines if "acc_1" in ln)
    assert "隔离未证" in next(ln for ln in p_lines if "acc_2" in ln)

    # Direction 2b: Channel accounts_error=isolation_unverified with selected acc_0 auth_blocked
    # also blocks every row from showing 已就绪 or stale quota/credits.
    ch_iso = account_channel("codex", (12, 36, 79))
    ch_iso["accounts_error"] = "isolation_unverified"
    ch_iso["accounts"][0].update(status="error", error_code="auth_blocked", identity_verified=False, gauges=[])
    ch_iso["accounts"][1]["credits"] = {"remaining": 135, "total": 452}
    c_ch_iso = create(ch_iso)
    card_ch_iso = c_ch_iso.widget.channels[0]
    assert card_ch_iso.channel_isolation_unverified is True
    assert card_ch_iso.gauges == [] and card_ch_iso.credits_text is None
    c_ch_iso.handle_key("a")
    panel_ch_iso = render_to_str(c_ch_iso.snapshot_renderable(108), width=108)
    assert "逐号已证" not in panel_ch_iso and "已就绪" not in panel_ch_iso
    assert "36%" not in panel_ch_iso and "79%" not in panel_ch_iso and "452" not in panel_ch_iso
    c_lines = panel_ch_iso.splitlines()
    assert "认证异常" in next(ln for ln in c_lines if "acc_0" in ln)
    assert "隔离未证" in next(ln for ln in c_lines if "acc_1" in ln)
    assert "隔离未证" in next(ln for ln in c_lines if "acc_2" in ln)


def test_removed_selection_in_local_store_and_zero_ao_account_copy(account_view):
    create, local_views = account_view
    local_views.mkdir(parents=True, mode=0o700)
    local_file = local_views / "codex.json"
    local_file.write_text(json.dumps({"version": 1, "account_key": "acc_1", "updated_at": iso_at()}), encoding="utf-8")

    # Legacy file pointing to acc_0 must NOT hijack or silently switch removed acc_1.
    legacy_file = local_views.parent / "codex.json"
    legacy_file.write_text(json.dumps({"version": 1, "account_key": "acc_0", "updated_at": iso_at()}), encoding="utf-8")
    legacy_saved = legacy_file.read_bytes()

    channel = account_channel("codex", (75, 18, 42))
    channel["accounts"][1].update(status="unknown", error_code="account_missing", identity_verified=False, gauges=[])
    ctrl = create(channel)
    card = ctrl.widget.channels[0]
    assert card.account_label == "所选账号已移除"
    assert card.selected_key == ""
    assert card.gauges == []
    assert card.credits_text is None
    assert "所选账号已移除" in render_to_str(ctrl.snapshot_renderable(108), width=108)
    assert legacy_file.read_bytes() == legacy_saved

    # Verify zero AO-managed account hard-binding wording or API refs in TUI source.
    src = (TUI_DIR / "ai_quota_tui.py").read_text(encoding="utf-8")
    for forbidden in (
        "ao_desktop_managed",
        "ao_managed",
        "由 Orchestrator",
        "桌面托管",
        "桌面端管理",
        "find_ao_api_base",
        "AO_API_BASE",
        "/api/v1/agents/",
    ):
        assert forbidden not in src, f"unexpected AO coupling text {forbidden!r} in ai_quota_tui.py"


def _make_test_jwt(payload: dict) -> str:
    import base64 as _b64

    hdr = _b64.urlsafe_b64encode(b'{"alg":"none","typ":"JWT"}').rstrip(b"=").decode("ascii")
    body = _b64.urlsafe_b64encode(json.dumps(payload).encode("utf-8")).rstrip(b"=").decode("ascii")
    return f"{hdr}.{body}.sig"


def _make_test_claim(provider: str, acct_id: str, org_id: str | None = None) -> str:
    import hashlib as _hashlib

    raw = "\0".join(("quota-claim:v1", provider, acct_id, org_id or "")).encode("utf-8")
    digest = _hashlib.sha256(raw).hexdigest()[:32]
    return f"v1:{digest[0:8]}-{digest[8:16]}-{digest[16:24]}-{digest[24:32]}"


def _seed_local_accounts_fixture(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    """Seed synthetic codex & antigravity local registries and credentials under tmp_path."""
    cfg_dir = tmp_path / "config"
    accounts_root = cfg_dir / "accounts"
    codex_dir_a = accounts_root / "codex" / "homes" / "slot-00000000000a"
    codex_dir_b = accounts_root / "codex" / "homes" / "slot-00000000000b"
    codex_dir_bad = accounts_root / "codex" / "homes" / "slot-00000000000c"
    agy_dir_a = accounts_root / "antigravity" / "homes" / "slot-00000000001a"
    agy_dir_b = accounts_root / "antigravity" / "homes" / "slot-00000000001b"
    for d in (codex_dir_a, codex_dir_b, codex_dir_bad, agy_dir_a / "antigravity-cli", agy_dir_b / "antigravity-cli"):
        d.mkdir(parents=True, exist_ok=True)

    alpha_email = "alpha.user99" + "@example.com"
    beta_email = "beta.dev88" + "@example.com"
    wrong_email = "wrong.leak77" + "@example.com"
    codex_a_email = "dev" + "@example.com"
    codex_b_email = "team.lead42" + "@example.com"
    domain_tok = "example.com"

    # Codex accounts (slot-a verified short email, slot-b verified long email, slot-c mismatched digest).
    (codex_dir_a / "auth.json").write_text(json.dumps({
        "tokens": {
            "account_id": "acct-cx-a",
            "id_token": _make_test_jwt({
                "email": codex_a_email,
                "https://api.openai.com/auth": {"chatgpt_account_id": "acct-cx-a"},
            }),
        }
    }), encoding="utf-8")
    (codex_dir_b / "auth.json").write_text(json.dumps({
        "tokens": {
            "account_id": "acct-cx-b",
            "id_token": _make_test_jwt({
                "email": codex_b_email,
                "https://api.openai.com/auth": {
                    "chatgpt_account_id": "acct-cx-b",
                    "organizations": [{"id": "org-b", "is_default": True, "title": "StudioB"}],
                },
            }),
        }
    }), encoding="utf-8")
    (codex_dir_bad / "auth.json").write_text(json.dumps({
        "tokens": {
            "account_id": "acct-cx-actual",
            "id_token": _make_test_jwt({
                "email": wrong_email,
                "https://api.openai.com/auth": {"chatgpt_account_id": "acct-cx-actual"},
            }),
        }
    }), encoding="utf-8")

    # Symlink escape and ~/.ao forbidden path must be skipped silently.
    outside_dir = tmp_path / "outside-codex"
    outside_dir.mkdir(parents=True, exist_ok=True)
    (outside_dir / "auth.json").write_text(json.dumps({
        "tokens": {
            "account_id": "acct-sym",
            "id_token": _make_test_jwt({
                "email": "symleak99" + "@" + domain_tok,
                "https://api.openai.com/auth": {"chatgpt_account_id": "acct-sym"},
            }),
        }
    }), encoding="utf-8")
    sym_slot = accounts_root / "codex" / "homes" / "slot-00000000000d"
    sym_slot.symlink_to(outside_dir)

    ao_slot = tmp_path / ".ao" / "data" / "codex"
    ao_slot.mkdir(parents=True, exist_ok=True)
    (ao_slot / "auth.json").write_text(json.dumps({
        "tokens": {
            "account_id": "acct-ao",
            "id_token": _make_test_jwt({
                "email": "aoleak99" + "@" + domain_tok,
                "https://api.openai.com/auth": {"chatgpt_account_id": "acct-ao"},
            }),
        }
    }), encoding="utf-8")

    keys = {
        "cx_a": "acc_0000000000a1",
        "cx_b": "acc_0000000000b2",
        "cx_bad": "acc_0000000000c3",
        "cx_sym": "acc_0000000000d4",
        "cx_ao": "acc_0000000000e5",
        "agy_a": "acc_000000000011",
        "agy_b": "acc_000000000022",
    }

    (accounts_root / "codex" / "local-registry.json").write_text(json.dumps({
        "version": 1,
        "members": [
            {
                "account_key": keys["cx_a"], "alias": "acc_0000000000a1", "org_name": "",
                "locator": {"kind": "codex_home", "path": str(codex_dir_a)},
                "claim_digest": _make_test_claim("codex", "acct-cx-a"),
                "is_default": True, "state": "active", "identity_verified": True,
            },
            {
                "account_key": keys["cx_b"], "alias": "", "org_name": "StudioB",
                "locator": {"kind": "codex_home", "path": str(codex_dir_b)},
                "claim_digest": _make_test_claim("codex", "acct-cx-b", "org-b"),
                "is_default": False, "state": "active", "identity_verified": True,
            },
            {
                "account_key": keys["cx_bad"], "alias": "", "org_name": "",
                "locator": {"kind": "codex_home", "path": str(codex_dir_bad)},
                "claim_digest": _make_test_claim("codex", "acct-cx-expected"),
                "is_default": False, "state": "active", "identity_verified": True,
            },
            {
                "account_key": keys["cx_sym"], "alias": "", "org_name": "",
                "locator": {"kind": "codex_home", "path": str(sym_slot)},
                "claim_digest": _make_test_claim("codex", "acct-sym"),
                "is_default": False, "state": "active", "identity_verified": True,
            },
            {
                "account_key": keys["cx_ao"], "alias": "", "org_name": "",
                "locator": {"kind": "codex_home", "path": str(ao_slot)},
                "claim_digest": _make_test_claim("codex", "acct-ao"),
                "is_default": False, "state": "active", "identity_verified": True,
            },
        ],
    }), encoding="utf-8")

    # Antigravity accounts with verified unified tokens.
    (agy_dir_a / "antigravity-cli" / "antigravity-oauth-token-unified").write_text(json.dumps({
        "id_token": _make_test_jwt({"sub": "sub-agy-a", "email": alpha_email}),
    }), encoding="utf-8")
    (agy_dir_b / "antigravity-cli" / "antigravity-oauth-token-unified").write_text(json.dumps({
        "id_token": _make_test_jwt({"sub": "sub-agy-b", "email": beta_email}),
    }), encoding="utf-8")
    (accounts_root / "antigravity" / "local-registry.json").write_text(json.dumps({
        "version": 1,
        "members": [
            {
                "account_key": keys["agy_a"], "alias": "aoa_fakealias1", "org_name": "",
                "locator": {"kind": "gemini_dir", "path": str(agy_dir_a)},
                "claim_digest": _make_test_claim("antigravity", "sub-agy-a", alpha_email.lower()),
                "is_default": True, "state": "active", "identity_verified": True,
            },
            {
                "account_key": keys["agy_b"], "alias": "", "org_name": "",
                "locator": {"kind": "gemini_dir", "path": str(agy_dir_b)},
                "claim_digest": _make_test_claim("antigravity", "sub-agy-b", beta_email.lower()),
                "is_default": False, "state": "active", "identity_verified": True,
            },
        ],
    }), encoding="utf-8")

    return cfg_dir, keys


def test_local_email_prefix_cards_and_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    cfg_dir, keys = _seed_local_accounts_fixture(tmp_path)
    monkeypatch.setenv("AI_QUOTA_HOME", str(cfg_dir))

    # Place a recording daemon shim to prove zero subprocess calls during load/refresh.
    daemon_shim = tmp_path / ".local" / "bin" / "ai-quota-daemon"
    daemon_shim.parent.mkdir(parents=True)
    daemon_shim.write_text('#!/bin/sh\necho "$*" >> "$HOME/daemon-calls"\nexit 0\n', encoding="utf-8")
    daemon_shim.chmod(0o755)

    snap_file = cfg_dir / "quota-snapshot.json"
    snap_file.write_text(json.dumps({
        "schema_version": 2,
        "generated_at": iso_at(),
        "channels": [
            {
                "id": "agy-gemini", "provider": "antigravity", "name": "Gemini", "detected": True,
                "account_key": keys["agy_a"],
                "accounts": [
                    {
                        "account_key": keys["agy_a"], "alias": "acc_000000000011", "is_default": True,
                        "identity_verified": True, "status": "ok",
                        "gauges": [{"period": "周", "period_id": "week", "remaining_pct": 81}],
                    },
                    {
                        "account_key": keys["agy_b"], "alias": "", "is_default": False,
                        "identity_verified": True, "status": "ok",
                        "gauges": [{"period": "周", "period_id": "week", "remaining_pct": 44}],
                    },
                ],
            },
            {
                "id": "codex", "provider": "codex", "name": "Codex", "detected": True,
                "account_key": keys["cx_a"],
                "accounts": [
                    {
                        "account_key": keys["cx_a"], "alias": "", "is_default": True,
                        "identity_verified": True, "status": "ok",
                        "gauges": [{"period": "周", "period_id": "week", "remaining_pct": 90}],
                    },
                    {
                        "account_key": keys["cx_b"], "alias": "", "is_default": False,
                        "identity_verified": True, "status": "ok",
                        "gauges": [{"period": "周", "period_id": "week", "remaining_pct": 52}],
                    },
                    {
                        "account_key": keys["cx_bad"], "alias": "", "is_default": False,
                        "identity_verified": True, "status": "ok",
                        "gauges": [{"period": "周", "period_id": "week", "remaining_pct": 33}],
                    },
                    {
                        "account_key": keys["cx_sym"], "alias": "", "is_default": False,
                        "identity_verified": True, "status": "ok",
                        "gauges": [{"period": "周", "period_id": "week", "remaining_pct": 21}],
                    },
                    {
                        "account_key": keys["cx_ao"], "alias": "", "is_default": False,
                        "identity_verified": True, "status": "ok",
                        "gauges": [{"period": "周", "period_id": "week", "remaining_pct": 11}],
                    },
                ],
            },
        ],
    }), encoding="utf-8")

    ctrl = tui.TUIController(snap_file, "http://127.0.0.1:1", 2.0, False)
    ctrl.refresh_data()
    assert not (tmp_path / "daemon-calls").exists()

    out = render_to_str(ctrl.snapshot_renderable(120), width=120)
    assert "alpha.us... (1/2)" in out
    assert "逐号已证" not in out
    assert "dev (1/5)" in out
    assert "@" not in out
    assert "example.com" not in out
    assert "acc_" not in out
    assert "aoa_" not in out

    # AccountPanel column 1 shows readable email prefixes (and slot fallback on bad/sym/ao).
    ctrl.handle_key("a")
    agy_panel = render_to_str(ctrl.snapshot_renderable(120), width=120)
    assert "alpha.us..." in agy_panel
    assert "beta.dev..." in agy_panel
    assert "@" not in agy_panel
    assert "example.com" not in agy_panel
    # Column 2 keeps row.key verbatim for existing row-locator tests.
    assert keys["agy_a"] in agy_panel

    # Codex AccountPanel must not adopt wrong/symlink/ao emails.
    ctrl.handle_key("]")
    cx_panel = render_to_str(ctrl.snapshot_renderable(120), width=120)
    assert "dev" in cx_panel
    assert "team.lea..." in cx_panel
    assert "wrong.le" not in cx_panel
    assert "symleak" not in cx_panel
    assert "aoleak" not in cx_panel
    assert "账号3" in cx_panel
    assert "账号4" in cx_panel
    assert "账号5" in cx_panel
    assert "@" not in cx_panel


def test_ao_queue_and_pool_panel_readable_labels_no_raw_keys(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    cfg_dir, keys = _seed_local_accounts_fixture(tmp_path)
    monkeypatch.setenv("AI_QUOTA_HOME", str(cfg_dir))
    snap_file = cfg_dir / "quota-snapshot.json"
    snap_file.write_text(json.dumps({"schema_version": 2, "channels": []}), encoding="utf-8")

    hints = tui.load_local_account_hints(snap_file)
    payload = make_full_ao_payload()
    payload["rotation"] = {
        "role": "worker",
        "state": "ok",
        "preview": [
            {
                "step": 1, "model": "gemini-helium-xhigh", "provider": "agy-gemini", "channel": "ao-agy",
                "candidate_key": "ao-agy|gemini-helium-xhigh|aoa_0000000000a4",
                "account": "default", "resolved_account": "aoa_0000000000a4",
                "quota_account_key": keys["agy_a"], "account_alias": "aoa_0000000000a4",
                "score": 4.0, "quota_pct": 18.0, "quota_state": "measured",
            },
            {
                "step": 2, "model": "gemini-helium-xhigh", "provider": "agy-gemini", "channel": "ao-agy",
                "candidate_key": "ao-agy|gemini-helium-xhigh|aoa_0000000000b5",
                "account": "default", "resolved_account": "aoa_0000000000b5",
                "quota_account_key": keys["agy_b"], "account_alias": "AOA_0000000000b5",
                "score": 3.5, "quota_pct": 64.0, "quota_state": "measured",
            },
            {
                "step": 3, "model": "gpt-6.3-astra", "provider": "codex", "channel": "ao-codex",
                "candidate_key": "ao-codex|gpt-6.3-astra|aoa_0000000000c6",
                "account": "default", "resolved_account": "aoa_0000000000c6",
                "account_alias": "aoa_0000000000c6",
                "score": 3.0, "quota_pct": 70.0, "quota_state": "measured",
            },
            {
                "step": 4, "model": "bailian/qwen4-max", "provider": "bailian", "channel": "ao-bailian",
                "candidate_key": "ao-bailian|bailian/qwen4-max|default",
                "account": "default", "resolved_account": "default",
                "score": 2.0, "quota_pct": 80.0, "quota_state": "measured",
            },
        ],
        "candidates": [
            {
                "model": "gemini-helium-xhigh", "provider": "agy-gemini", "channel": "ao-agy",
                "candidate_key": "ao-agy|gemini-helium-xhigh|aoa_0000000000a4",
                "account": "default", "resolved_account": "aoa_0000000000a4",
                "quota_account_key": keys["agy_a"], "account_alias": "aoa_0000000000a4",
                "weight": 3.0, "used": 0, "active": 0, "score": 4.0, "quota_pct": 18.0,
                "quota_state": "measured", "eligible": True, "routing_effect": "normal", "skip_reason": None,
            },
            {
                "model": "gemini-helium-xhigh", "provider": "agy-gemini", "channel": "ao-agy",
                "candidate_key": "ao-agy|gemini-helium-xhigh|aoa_0000000000b5",
                "account": "default", "resolved_account": "aoa_0000000000b5",
                "quota_account_key": keys["agy_b"], "account_alias": "AOA_0000000000b5",
                "weight": 3.0, "used": 0, "active": 0, "score": 3.5, "quota_pct": 64.0,
                "quota_state": "measured", "eligible": True, "routing_effect": "normal", "skip_reason": None,
            },
            {
                "model": "gpt-6.3-astra", "provider": "codex", "channel": "ao-codex",
                "candidate_key": "ao-codex|gpt-6.3-astra|aoa_0000000000c6",
                "account": "default", "resolved_account": "aoa_0000000000c6",
                "account_alias": "aoa_0000000000c6",
                "weight": 2.0, "used": 0, "active": 0, "score": 3.0, "quota_pct": 70.0,
                "quota_state": "measured", "eligible": True, "routing_effect": "normal", "skip_reason": None,
            },
            {
                "model": "deepseek-v4.1-flash", "provider": "codebuddy", "channel": "ao-codebuddy",
                "candidate_key": "ao-codebuddy|deepseek-v4.1-flash|default",
                "account": "default", "resolved_account": "default",
                "weight": 1.0, "used": 0, "active": 0, "score": 1.0, "quota_pct": 50.0,
                "quota_state": "measured", "eligible": True, "routing_effect": "normal", "skip_reason": None,
            },
            {
                "model": "bailian/qwen4-max", "provider": "bailian", "channel": "ao-bailian",
                "candidate_key": "ao-bailian|bailian/qwen4-max|default",
                "account": "default", "resolved_account": "default",
                "weight": 1.0, "used": 0, "active": 0, "score": 2.0, "quota_pct": 80.0,
                "quota_state": "measured", "eligible": True, "routing_effect": "normal", "skip_reason": None,
            },
        ],
    }

    ao = tui.parse_ao_snapshot(payload, make_health_payload(), account_hints=hints)
    rendered = render_to_str(
        tui.build_renderable(tui.WidgetSnapshot(None, []), ao, compact=False, active_tab=1, term_width=180),
        width=180,
    )
    assert "gemini-helium-xhigh · alpha.us... (18%)" in rendered
    assert "gemini-helium-xhigh · beta.dev... (64%)" in rendered
    assert "gpt-6.3-astra · 账号1 (70%)" in rendered
    assert "qwen4-max (80%)" in rendered
    assert "gemini-helium-xhigh · alpha.us..." in rendered
    assert "gemini-helium-xhigh · beta.dev..." in rendered
    assert "gpt-6.3-astra · 账号1" in rendered
    assert "deepseek-v4.1-flash" in rendered
    assert "bailian/qwen4-max" in rendered
    assert "default ·" not in rendered
    assert "aoa_" not in rendered
    assert "acc_" not in rendered
    assert "@" not in rendered

    # PoolPanel maps quota_account_key to local email prefix and suppresses aoa_/acc_.
    pool_data = {
        "ok": True,
        "revision": "rev1",
        "pools_path": "pool-a",
        "roles": {
            "worker": [
                {
                    "index": 0, "channel": "ao-agy", "model": "gemini-helium-xhigh",
                    "account": "default", "resolved_account": "aoa_0000000000a4",
                    "quota_account_key": keys["agy_a"], "weight": 1, "enabled": True,
                    "effort": "xhigh", "fast": False, "supports_fast": False,
                    "effort_mode": "none", "allowed_efforts": [], "effort_hint": "",
                },
                {
                    "index": 1, "channel": "ao-codex", "model": "gpt-6.3-astra",
                    "account": "aoa_0000000000c6", "account_alias": "aoa_0000000000c6",
                    "weight": 1, "enabled": True,
                    "effort": "high", "fast": False, "supports_fast": False,
                    "effort_mode": "none", "allowed_efforts": [], "effort_hint": "",
                },
            ],
            "planner": [],
            "reviewer": [],
        },
        "channels": [
            {"channel": "ao-agy", "models": ["gemini-helium-xhigh"]},
            {"channel": "ao-codex", "models": ["gpt-6.3-astra"]},
        ],
        "channel_accounts": {
            "ao-agy": [
                {
                    "account_key": "aoa_0000000000a4", "quota_account_key": keys["agy_a"],
                    "alias": "aoa_0000000000a4", "is_default": True,
                    "buckets": {"agy-gemini": {"remaining_pct": 18, "paired": True}},
                },
                {
                    "account_key": "aoa_0000000000b5", "quota_account_key": keys["agy_b"],
                    "alias": "", "is_default": False,
                    "buckets": {"agy-gemini": {"remaining_pct": 64, "paired": True}},
                },
            ],
            "ao-codex": [
                {
                    "account_key": "aoa_0000000000c6", "alias": "aoa_0000000000c6",
                    "is_default": True, "buckets": {"codex": {"remaining_pct": 70}},
                },
            ],
        },
        "model_capabilities": {
            "ao-agy": {"gemini-helium-xhigh": {"quota_provider": "agy-gemini"}},
            "ao-codex": {"gpt-6.3-astra": {"quota_provider": "codex"}},
        },
    }
    pool_out = render_to_str(tui.PoolPanel(pool_data, account_hints=hints).render(), width=140)
    assert "自动→alpha.us..." in pool_out
    assert "账号1" in pool_out
    assert "aoa_" not in pool_out
    assert "acc_" not in pool_out
    assert "@" not in pool_out


def test_superseded_action_state_no_false_alert():
    payload = make_full_ao_payload()
    payload["channels"] = [
        {
            "identity_id": "workbuddy_billing", "kind": "routing", "fp8": "abcd1234",
            "fp_status": "ok", "last_change_age_s": 12.0,
            "last_action": "workbuddy_billing_refresh", "last_action_state": "superseded",
        },
    ]
    ao = tui.parse_ao_snapshot(payload, make_health_payload())
    assert ao.alerts == []
    status_label, _ = tui._translate_channel_status(ao.channels[0])
    assert status_label == "正常"
    out = render_to_str(
        tui.build_renderable(tui.WidgetSnapshot(None, []), ao, compact=False, active_tab=1, term_width=120),
        width=120,
    )
    assert "告警:" not in out
    assert "superseded" not in out


def test_main_panel_quick_account_cycling_agy_linkage_and_slash_role_cycle(account_view):
    create, views = account_view
    ctrl = create(
        account_channel("agy-gemini", (31, 62)),
        account_channel("agy-claude", (70, 4)),
    )
    # Attach multi-role AO snapshot to verify "/" cycles role pools just like "[ / ]".
    ao_payload = make_full_ao_payload()
    ao_payload["rotation_roles"] = {
        "worker": {"role": "worker", "state": "ok", "preview": [], "candidates": []},
        "planner": {"role": "planner", "state": "ok", "preview": [], "candidates": []},
        "reviewer": {"role": "reviewer", "state": "ok", "preview": [], "candidates": []},
    }
    ctrl.ao = tui.parse_ao_snapshot(ao_payload, make_health_payload())
    assert ctrl.selected_role == "worker"
    assert ctrl.handle_key("/") is True
    assert ctrl.selected_role == "planner"
    assert ctrl.handle_key("/") is True
    assert ctrl.selected_role == "reviewer"
    assert ctrl.handle_key("/") is True
    assert ctrl.selected_role == "worker"

    # Both AGY channels start on acc_0 -> "." cycles both together to acc_1.
    assert ctrl.handle_key(".") is True
    assert [ch.selected_key for ch in ctrl.widget.channels] == ["acc_1", "acc_1"]
    assert ctrl.current_status() == "已切换账号 -> 团队1 (2/2)"
    assert {p.name for p in views.iterdir()} == {"agy-gemini.json", "agy-claude.json"}

    # ">" wraps both back to acc_0; "<" wraps both to acc_1; "," returns both to acc_0.
    assert ctrl.handle_key(">") is True
    assert [ch.selected_key for ch in ctrl.widget.channels] == ["acc_0", "acc_0"]
    assert ctrl.handle_key("<") is True
    assert [ch.selected_key for ch in ctrl.widget.channels] == ["acc_1", "acc_1"]
    assert ctrl.handle_key(",") is True
    assert [ch.selected_key for ch in ctrl.widget.channels] == ["acc_0", "acc_0"]
    assert ctrl.current_status() == "已切换账号 -> 团队0 (1/2)"

    # When agy-claude is on a different account (3-account pool), cycling agy-gemini must not overwrite agy-claude.
    ctrl_3 = create(
        account_channel("agy-gemini", (10, 50, 90)),
        account_channel("agy-claude", (20, 60, 80)),
    )
    (views / "agy-gemini.json").write_text(
        json.dumps({"version": 1, "account_key": "acc_0", "updated_at": iso_at()}),
        encoding="utf-8",
    )
    (views / "agy-claude.json").write_text(
        json.dumps({"version": 1, "account_key": "acc_2", "updated_at": iso_at()}),
        encoding="utf-8",
    )
    ctrl_3.refresh_data()
    assert [ch.selected_key for ch in ctrl_3.widget.channels] == ["acc_0", "acc_2"]
    assert ctrl_3.handle_key(".") is True
    assert [ch.selected_key for ch in ctrl_3.widget.channels] == ["acc_1", "acc_2"]


def test_duplicate_label_disambiguation_email_org_and_slot():
    entries = [
        {"key": "acc_a", "alias": "同名", "email_prefix": "alpha.us...", "org_name": "OrgX", "is_default": True},
        {"key": "acc_b", "alias": "同名", "email_prefix": "beta.dev...", "org_name": "OrgX", "is_default": False},
    ]
    assert tui._resolve_account_display_labels(entries) == {
        "acc_a": "同名 · alpha.us...",
        "acc_b": "同名 · beta.dev...",
    }
    org_entries = [
        {"key": "acc_a", "alias": "同名", "email_prefix": "", "org_name": "OrgAlpha", "is_default": True},
        {"key": "acc_b", "alias": "同名", "email_prefix": "", "org_name": "OrgBeta", "is_default": False},
    ]
    assert tui._resolve_account_display_labels(org_entries) == {
        "acc_a": "同名 · OrgAlpha",
        "acc_b": "同名 · OrgBeta",
    }
    tie_entries = [
        {"key": "acc_a", "alias": "同名", "email_prefix": "", "org_name": "SameOrg", "is_default": True},
        {"key": "acc_b", "alias": "同名", "email_prefix": "", "org_name": "SameOrg", "is_default": False},
    ]
    assert tui._resolve_account_display_labels(tie_entries) == {
        "acc_a": "同名 (1/2)",
        "acc_b": "同名 (2/2)",
    }


def _write_codex_auth(slot_dir: Path, acct_id: str, email: str) -> None:
    slot_dir.mkdir(parents=True, exist_ok=True)
    (slot_dir / "auth.json").write_text(json.dumps({
        "tokens": {
            "account_id": acct_id,
            "id_token": _make_test_jwt({
                "email": email,
                "https://api.openai.com/auth": {"chatgpt_account_id": acct_id},
            }),
        }
    }), encoding="utf-8")


def test_r1_p1_1_ao_case_alias_and_parent_symlink_zero_opens(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    cfg_dir = tmp_path / "config"
    monkeypatch.setenv("AI_QUOTA_HOME", str(cfg_dir))
    accounts = cfg_dir / "accounts" / "codex"
    (accounts / "homes").mkdir(parents=True, exist_ok=True)
    domain = "example.com"

    # Case-variant ~/.AO alias (samefile on macOS case-insensitive FS).
    (tmp_path / ".ao").mkdir(parents=True, exist_ok=True)
    ao_upper_slot = tmp_path / ".AO" / "data" / "slot"
    _write_codex_auth(ao_upper_slot, "acct-ao-upper", "aoup99@" + domain)

    # Parent directory symlink escaping accounts/codex/homes/.
    outside_real = tmp_path / "outside-parent"
    _write_codex_auth(outside_real / "slot", "acct-parent-sym", "parsym99@" + domain)
    parent_link = accounts / "homes" / "parent"
    parent_link.symlink_to(outside_real)

    # Parent directory symlink inside AGY slot dir.
    agy_accounts = cfg_dir / "accounts" / "antigravity"
    agy_slot = agy_accounts / "homes" / "slot-00000000009a"
    agy_slot.mkdir(parents=True, exist_ok=True)
    agy_outside = tmp_path / "outside-agy-sub"
    agy_outside.mkdir(parents=True, exist_ok=True)
    (agy_outside / "antigravity-oauth-token-unified").write_text(json.dumps({
        "id_token": _make_test_jwt({"sub": "sub-agy-sym", "email": "agysym99@" + domain}),
    }), encoding="utf-8")
    (agy_slot / "antigravity-cli").symlink_to(agy_outside)

    # Legitimate external absolute directory (no symlink) must still work.
    ext_dir = tmp_path / "external-valid"
    _write_codex_auth(ext_dir, "acct-ext-ok", "extok@" + domain)

    (accounts / "local-registry.json").write_text(json.dumps({
        "version": 1,
        "members": [
            {
                "account_key": "acc_0000000000f1", "alias": "", "org_name": "",
                "locator": {"kind": "codex_home", "path": str(ao_upper_slot)},
                "claim_digest": _make_test_claim("codex", "acct-ao-upper"),
                "is_default": True, "state": "active", "identity_verified": True,
            },
            {
                "account_key": "acc_0000000000f2", "alias": "", "org_name": "",
                "locator": {"kind": "codex_home", "path": str(parent_link / "slot")},
                "claim_digest": _make_test_claim("codex", "acct-parent-sym"),
                "is_default": False, "state": "active", "identity_verified": True,
            },
            {
                "account_key": "acc_0000000000f3", "alias": "", "org_name": "",
                "locator": {"kind": "codex_home", "path": str(ext_dir)},
                "claim_digest": _make_test_claim("codex", "acct-ext-ok"),
                "is_default": False, "state": "active", "identity_verified": True,
            },
        ],
    }), encoding="utf-8")
    (agy_accounts / "local-registry.json").write_text(json.dumps({
        "version": 1,
        "members": [
            {
                "account_key": "acc_0000000000f4", "alias": "", "org_name": "",
                "locator": {"kind": "gemini_dir", "path": str(agy_slot)},
                "claim_digest": _make_test_claim("antigravity", "sub-agy-sym", "agysym99@" + domain),
                "is_default": True, "state": "active", "identity_verified": True,
            },
        ],
    }), encoding="utf-8")

    forbidden_opens: list[str] = []
    markers = ("aoup99", ".ao/", ".ao\\", "outside-parent", "outside-agy-sub", "parent/slot")

    def _audit(event: str, args: tuple) -> None:
        if event == "open" and args:
            p_str = str(args[0]).casefold()
            if any(m in p_str for m in markers):
                forbidden_opens.append(str(args[0]))

    sys.addaudithook(_audit)
    hints = tui.load_local_account_hints(cfg_dir / "quota-snapshot.json")
    assert forbidden_opens == []
    assert hints["codex"]["acc_0000000000f1"].email_prefix == ""
    assert hints["codex"]["acc_0000000000f2"].email_prefix == ""
    assert hints["codex"]["acc_0000000000f3"].email_prefix == "extok"
    assert hints["antigravity"]["acc_0000000000f4"].email_prefix == ""


def test_r1_p1_2_corrupt_registry_tilde_and_duplicate_keys(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    cfg_dir = tmp_path / "config"
    monkeypatch.setenv("AI_QUOTA_HOME", str(cfg_dir))
    accounts = cfg_dir / "accounts" / "codex"
    accounts.mkdir(parents=True, exist_ok=True)
    snap = cfg_dir / "quota-snapshot.json"
    snap.write_text(json.dumps({
        "schema_version": 2,
        "generated_at": iso_at(),
        "channels": [{
            "id": "codex", "provider": "codex", "name": "Codex", "detected": True,
            "account_key": "acc_0000000000a1",
            "accounts": [
                {"account_key": "acc_0000000000a1", "alias": "", "is_default": True,
                 "identity_verified": True, "status": "ok",
                 "gauges": [{"period": "周", "period_id": "week", "remaining_pct": 50}]},
                {"account_key": "acc_0000000000b2", "alias": "", "is_default": False,
                 "identity_verified": True, "status": "ok",
                 "gauges": [{"period": "周", "period_id": "week", "remaining_pct": 30}]},
            ],
        }],
    }), encoding="utf-8")

    # Nonexistent ~user path must never raise RuntimeError during hints load or TUIController init.
    (accounts / "local-registry.json").write_text(json.dumps({
        "version": 1,
        "members": [{
            "account_key": "acc_0000000000a1", "alias": "", "org_name": "",
            "locator": {"kind": "codex_home", "path": "~no_such_user_xyz999/config"},
            "claim_digest": _make_test_claim("codex", "acct-none"),
            "is_default": True, "state": "active", "identity_verified": True,
        }, {
            "account_key": "acc_0000000000b2", "alias": "KeepMe", "org_name": "",
            "locator": {"kind": "codex_home", "path": "relative/path"},
            "claim_digest": _make_test_claim("codex", "acct-rel"),
            "is_default": False, "state": "active", "identity_verified": True,
        }],
    }), encoding="utf-8")
    hints = tui.load_local_account_hints(snap)
    assert hints["codex"]["acc_0000000000a1"].email_prefix == ""
    assert hints["codex"]["acc_0000000000b2"].alias == "KeepMe"
    ctrl = tui.TUIController(snap, "http://127.0.0.1:1", 2.0, False)
    assert ctrl.widget.channels[0].account_label == "账号1 (1/2)"

    # Duplicate account_key in either order must invalidate the entire provider registry.
    d1, d2 = tmp_path / "dup1", tmp_path / "dup2"
    _write_codex_auth(d1, "acct-1", "primary" + "@" + "example.com")
    _write_codex_auth(d2, "acct-2", "second" + "@" + "example.com")
    m1 = {
        "account_key": "acc_0000000000a1", "alias": "", "org_name": "",
        "locator": {"kind": "codex_home", "path": str(d1)},
        "claim_digest": _make_test_claim("codex", "acct-1"),
        "is_default": True, "state": "active", "identity_verified": True,
    }
    m2 = {
        "account_key": "acc_0000000000a1", "alias": "", "org_name": "",
        "locator": {"kind": "codex_home", "path": str(d2)},
        "claim_digest": _make_test_claim("codex", "acct-2"),
        "is_default": False, "state": "active", "identity_verified": True,
    }
    for members in ([m1, m2], [m2, m1]):
        (accounts / "local-registry.json").write_text(
            json.dumps({"version": 1, "members": members}), encoding="utf-8"
        )
        assert "codex" not in tui.load_local_account_hints(snap)
        card = render_to_str(tui.TUIController(snap, "http://127.0.0.1:1", 2.0, False).snapshot_renderable(120), width=120)
        assert "primary" not in card and "second" not in card

    # Invalid account_key format must also invalidate the provider bucket.
    (accounts / "local-registry.json").write_text(json.dumps({
        "version": 1,
        "members": [
            {**m1, "account_key": " acc_0000000000a1"},
            {**m2, "account_key": "acc_0000000000b2"},
        ],
    }), encoding="utf-8")
    assert "codex" not in tui.load_local_account_hints(snap)


def test_r1_p1_3_internal_key_pre_truncation_jwt_header_and_domain_echo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    cfg_dir = tmp_path / "config"
    monkeypatch.setenv("AI_QUOTA_HOME", str(cfg_dir))
    domain = "acme-corp.test"
    assert tui._email_to_local_prefix("ACC_333333333333@" + domain) == ""
    assert tui._email_to_local_prefix("AOA_444444444444@" + domain) == ""
    assert tui._email_to_local_prefix("a.b@" + domain) == "a.b"
    assert tui._clean_readable_label("eyJ" + "hbGciOiJIUzI1NiJ9", max_len=12) == ""
    assert tui._clean_readable_label("eyJ" + "abcd.efg", max_len=12) == ""
    assert tui._clean_readable_label("sk-" + "1234567890", max_len=12) == ""
    assert tui._clean_readable_label("团队0", max_len=12) == "团队0"

    accounts = cfg_dir / "accounts" / "codex"
    d1, d2 = tmp_path / "cx1", tmp_path / "cx2"
    _write_codex_auth(d1, "acct-k1", "ACC_333333333333" + "@" + domain)
    _write_codex_auth(d2, "acct-k2", "AOA_444444444444" + "@" + domain)
    (accounts / "local-registry.json").parent.mkdir(parents=True, exist_ok=True)
    (accounts / "local-registry.json").write_text(json.dumps({
        "version": 1,
        "members": [
            {
                "account_key": "acc_0000000000a1", "alias": "eyJ" + "hbGciOiJIUzI1NiJ9", "org_name": domain,
                "locator": {"kind": "codex_home", "path": str(d1)},
                "claim_digest": _make_test_claim("codex", "acct-k1"),
                "is_default": True, "state": "active", "identity_verified": True,
            },
            {
                "account_key": "acc_0000000000b2", "alias": domain.upper(), "org_name": "eyJ" + "header.part",
                "locator": {"kind": "codex_home", "path": str(d2)},
                "claim_digest": _make_test_claim("codex", "acct-k2"),
                "is_default": False, "state": "active", "identity_verified": True,
            },
        ],
    }), encoding="utf-8")
    snap = cfg_dir / "quota-snapshot.json"
    snap.write_text(json.dumps({
        "schema_version": 2, "generated_at": iso_at(),
        "channels": [{
            "id": "codex", "provider": "codex", "name": "Codex", "detected": True,
            "account_key": "acc_0000000000a1",
            "accounts": [
                {"account_key": "acc_0000000000a1", "alias": domain, "org_name": "eyJ" + "hbGciOiJIUzI1NiJ9",
                 "is_default": True, "identity_verified": True, "status": "ok",
                 "gauges": [{"period": "周", "period_id": "week", "remaining_pct": 80}]},
                {"account_key": "acc_0000000000b2", "alias": "", "is_default": False,
                 "identity_verified": True, "status": "ok",
                 "gauges": [{"period": "周", "period_id": "week", "remaining_pct": 40}]},
            ],
        }],
    }), encoding="utf-8")
    hints = tui.load_local_account_hints(snap)
    for k in ("acc_0000000000a1", "acc_0000000000b2"):
        h = hints["codex"][k]
        assert h.email_prefix == "" and h.alias == "" and h.org_name == ""
    out = render_to_str(tui.TUIController(snap, "http://127.0.0.1:1", 2.0, False).snapshot_renderable(120), width=120)
    assert "ACC_3333" not in out and "AOA_4444" not in out
    assert "eyJ" not in out and domain not in out.casefold()
    assert "账号1 (1/2)" in out


def test_r1_p1_4_no_cross_row_pairing_borrow_and_strict_qkey(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    cfg_dir, keys = _seed_local_accounts_fixture(tmp_path)
    monkeypatch.setenv("AI_QUOTA_HOME", str(cfg_dir))
    hints = tui.load_local_account_hints(cfg_dir / "quota-snapshot.json")

    assert tui._clean_quota_account_key(" " + keys["agy_a"]) == ""
    assert tui._clean_quota_account_key(keys["agy_a"] + " ") == ""
    assert tui._clean_quota_account_key(keys["agy_a"]) == keys["agy_a"]

    payload = make_full_ao_payload()
    payload["rotation"] = {
        "role": "worker", "state": "ok",
        "candidates": [
            {
                "model": "gemini-helium-xhigh", "provider": "agy-gemini", "channel": "ao-agy",
                "candidate_key": "ao-agy|gemini-helium-xhigh|aoa_0000000000a4",
                "account": "default", "resolved_account": "aoa_0000000000a4",
                "quota_account_key": keys["agy_a"], "weight": 1, "used": 0, "active": 0,
                "score": 4.0, "quota_pct": 80.0, "quota_state": "measured", "eligible": True,
                "routing_effect": "normal", "skip_reason": None,
            },
            {
                "model": "claude-sonnet-5", "provider": "agy-claude", "channel": "ao-agy",
                "candidate_key": "ao-agy|claude-sonnet-5|aoa_0000000000a4",
                "account": "default", "resolved_account": "aoa_0000000000a4",
                "quota_account_key": " " + keys["agy_a"], "weight": 1, "used": 0, "active": 0,
                "score": 3.0, "quota_pct": None, "quota_state": "unknown", "eligible": True,
                "routing_effect": "normal", "skip_reason": None,
            },
        ],
        "preview": [
            {
                "step": 1, "model": "gemini-helium-xhigh", "provider": "agy-gemini", "channel": "ao-agy",
                "candidate_key": "ao-agy|gemini-helium-xhigh|aoa_0000000000a4",
                "account": "default", "resolved_account": "aoa_0000000000a4",
                "quota_account_key": keys["agy_a"], "score": 4.0, "quota_pct": 80.0, "quota_state": "measured",
            },
            {
                "step": 2, "model": "gemini-helium-xhigh", "provider": "agy-gemini", "channel": "ao-agy",
                "candidate_key": "ao-agy|gemini-helium-xhigh|aoa_0000000000a4",
                "account": "default", "resolved_account": "aoa_0000000000a4",
                "score": 3.0, "quota_pct": None, "quota_state": "unknown",
            },
        ],
    }
    ao = tui.parse_ao_snapshot(payload, make_health_payload(), account_hints=hints)
    assert ao.candidates[0].account == "alpha.us..."
    assert ao.candidates[1].account == "账号1"
    assert ao.preview[0].account == "alpha.us..."
    assert ao.preview[1].account == "账号1"
    tab1 = render_to_str(tui.build_details_panel(ao, 1, "worker"), width=180)
    assert "gemini-helium-xhigh · alpha.us... (80%)  →  gemini-helium-xhigh · 账号1 (--)" in tab1

    # PoolPanel must check current model bucket paired state and reject explicit blank/padded row qkey.
    pool_data = {
        "ok": True, "revision": "rev1", "pools_path": "pool-a",
        "roles": {
            "worker": [
                {"index": 0, "channel": "ao-agy", "model": "gemini-helium-xhigh",
                 "account": "default", "resolved_account": "aoa_0000000000a4",
                 "quota_account_key": keys["agy_a"], "weight": 1, "enabled": True,
                 "effort": "xhigh", "fast": False, "supports_fast": False,
                 "effort_mode": "none", "allowed_efforts": [], "effort_hint": ""},
                {"index": 1, "channel": "ao-agy", "model": "claude-sonnet-5",
                 "account": "default", "resolved_account": "aoa_0000000000a4",
                 "weight": 1, "enabled": True, "effort": "high", "fast": False,
                 "supports_fast": False, "effort_mode": "none", "allowed_efforts": [], "effort_hint": ""},
                {"index": 2, "channel": "ao-agy", "model": "gemini-helium-xhigh",
                 "account": "default", "resolved_account": "aoa_0000000000a4",
                 "quota_account_key": " " + keys["agy_a"], "weight": 1, "enabled": False,
                 "effort": "high", "fast": False, "supports_fast": False,
                 "effort_mode": "none", "allowed_efforts": [], "effort_hint": ""},
            ],
            "planner": [], "reviewer": [],
        },
        "channels": [{"channel": "ao-agy", "models": ["gemini-helium-xhigh", "claude-sonnet-5"]}],
        "channel_accounts": {
            "ao-agy": [{
                "account_key": "aoa_0000000000a4", "quota_account_key": keys["agy_a"],
                "alias": "", "is_default": True,
                "buckets": {
                    "agy-gemini": {"remaining_pct": 80, "paired": True},
                    "agy-claude": {"remaining_pct": None, "paired": False},
                },
            }],
        },
        "model_capabilities": {
            "ao-agy": {
                "gemini-helium-xhigh": {"quota_provider": "agy-gemini"},
                "claude-sonnet-5": {"quota_provider": "agy-claude"},
            },
        },
    }
    panel = tui.PoolPanel(pool_data, account_hints=hints)
    assert panel.account_display(pool_data["roles"]["worker"][0])[0] == "自动→alpha.us..."
    assert panel.account_display(pool_data["roles"]["worker"][1])[0] == "自动→账号1"
    assert panel.account_display(pool_data["roles"]["worker"][2])[0] == "自动→账号1"


def test_r1_p1_5_pool_panel_missing_directory_and_fallback_collision():
    def _mk_row(idx: int, account: str, alias: str = "") -> dict:
        return {
            "index": idx, "channel": "ao-codex", "model": "gpt-6.3-astra",
            "account": account, "account_alias": alias, "weight": 1, "enabled": True,
            "effort": "high", "fast": False, "supports_fast": False,
            "effort_mode": "none", "allowed_efforts": [], "effort_hint": "",
        }

    base = {
        "ok": True, "revision": "r1", "pools_path": "p",
        "channels": [{"channel": "ao-codex", "models": ["gpt-6.3-astra"]}],
        "model_capabilities": {"ao-codex": {"gpt-6.3-astra": {"quota_provider": "codex"}}},
    }

    # Empty channel_accounts: two distinct bindings get 账号1 / 账号2 (or disambiguated duplicate alias).
    rows = [_mk_row(0, "aoa_111111111111"), _mk_row(1, "aoa_222222222222")]
    p_empty = tui.PoolPanel({**base, "roles": {"worker": rows, "planner": [], "reviewer": []}, "channel_accounts": {}})
    assert [p_empty.account_display(r)[0] for r in rows] == ["账号1", "账号2"]

    dup_rows = [_mk_row(0, "aoa_111111111111", "同名"), _mk_row(1, "aoa_222222222222", "同名")]
    p_dup = tui.PoolPanel({**base, "roles": {"worker": dup_rows, "planner": [], "reviewer": []}, "channel_accounts": {}})
    assert [p_dup.account_display(r)[0] for r in dup_rows] == ["同名 (1/2)", "同名 (2/2)"]

    # Directory holds only a third account -> missing bindings become 账号2 and 账号3.
    p_partial = tui.PoolPanel({
        **base, "roles": {"worker": rows, "planner": [], "reviewer": []},
        "channel_accounts": {"ao-codex": [{"account_key": "aoa_333333333333", "is_default": True, "buckets": {}}]},
    })
    assert [p_partial.account_display(r)[0] for r in rows] == ["账号2", "账号3"]

    # Explicit alias "账号2" collides with slot-2 fallback "账号2" -> disambiguated!
    assert tui._resolve_account_display_labels([
        {"key": "aoa_1", "alias": "账号2", "email_prefix": "", "org_name": "", "is_default": True},
        {"key": "aoa_2", "alias": "", "email_prefix": "", "org_name": "", "is_default": False},
    ]) == {"aoa_1": "账号2 (1/2)", "aoa_2": "账号2 (2/2)"}


def test_r1_p1_6_quick_cycle_empty_selected_stale_disk_and_partial_write(account_view, monkeypatch: pytest.MonkeyPatch):
    create, views = account_view

    # Isolation unverified on both AGY channels (empty selected_key): must not link or overwrite disk.
    views.mkdir(parents=True, exist_ok=True)
    iso_g = account_channel("agy-gemini", (10, 50, 90))
    iso_c = account_channel("agy-claude", (20, 60, 80))
    for ch in (iso_g, iso_c):
        ch["accounts_error"] = "isolation_unverified"
        for row in ch["accounts"]:
            row.update(identity_verified=False, error_code="isolation_unverified", gauges=[])
    (views / "agy-gemini.json").write_text(json.dumps({"version": 1, "account_key": "acc_0", "updated_at": iso_at()}), encoding="utf-8")
    (views / "agy-claude.json").write_text(json.dumps({"version": 1, "account_key": "acc_2", "updated_at": iso_at()}), encoding="utf-8")
    ctrl_iso = create(iso_g, iso_c)
    assert ctrl_iso.handle_key(".") is True
    assert json.loads((views / "agy-gemini.json").read_text())["account_key"] == "acc_0"
    assert json.loads((views / "agy-claude.json").read_text())["account_key"] == "acc_2"
    assert not (ctrl_iso.current_status() or "").startswith("已切换账号")

    # Removed selections (empty selected_key): must not link or overwrite disk.
    (views / "agy-gemini.json").write_text(json.dumps({"version": 1, "account_key": "acc_9", "updated_at": iso_at()}), encoding="utf-8")
    (views / "agy-claude.json").write_text(json.dumps({"version": 1, "account_key": "acc_8", "updated_at": iso_at()}), encoding="utf-8")
    ctrl_rm = create(account_channel("agy-gemini", (10, 50, 90)), account_channel("agy-claude", (20, 60, 80)))
    assert ctrl_rm.handle_key(".") is True
    assert json.loads((views / "agy-gemini.json").read_text())["account_key"] == "acc_9"
    assert json.loads((views / "agy-claude.json").read_text())["account_key"] == "acc_8"
    assert not (ctrl_rm.current_status() or "").startswith("已切换账号")

    # Stale memory: both on acc_0 at render, then agy-claude changed externally on disk to acc_2.
    (views / "agy-gemini.json").write_text(json.dumps({"version": 1, "account_key": "acc_0", "updated_at": iso_at()}), encoding="utf-8")
    (views / "agy-claude.json").write_text(json.dumps({"version": 1, "account_key": "acc_0", "updated_at": iso_at()}), encoding="utf-8")
    ctrl_stale = create(account_channel("agy-gemini", (10, 50, 90)), account_channel("agy-claude", (20, 60, 80)))
    (views / "agy-claude.json").write_text(json.dumps({"version": 1, "account_key": "acc_2", "updated_at": iso_at()}), encoding="utf-8")
    assert ctrl_stale.handle_key(".") is True
    assert json.loads((views / "agy-gemini.json").read_text())["account_key"] == "acc_1"
    assert json.loads((views / "agy-claude.json").read_text())["account_key"] == "acc_2"

    # F2: second file write fails -> reloads disk state into memory and reports partial save failure.
    (views / "agy-gemini.json").write_text(json.dumps({"version": 1, "account_key": "acc_0", "updated_at": iso_at()}), encoding="utf-8")
    (views / "agy-claude.json").write_text(json.dumps({"version": 1, "account_key": "acc_0", "updated_at": iso_at()}), encoding="utf-8")
    ctrl_f2 = create(account_channel("agy-gemini", (10, 50, 90)), account_channel("agy-claude", (20, 60, 80)))
    real_write = tui._atomic_write_json
    calls = 0

    def _fail_second(path: Path, payload: dict) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("disk full")
        real_write(path, payload)

    monkeypatch.setattr(tui, "_atomic_write_json", _fail_second)
    assert ctrl_f2.handle_key(".") is True
    assert [ch.selected_key for ch in ctrl_f2.widget.channels] == ["acc_1", "acc_0"]
    assert "部分保存" in (ctrl_f2.current_status() or "")


def test_r2_p1_1_case_variant_home_with_parent_symlink_zero_opens(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import os
    home = tmp_path / "homeCase"
    home.mkdir()
    alt_home = tmp_path / "HOMECASE"
    if not (alt_home.exists() and os.path.samefile(home, alt_home)):
        pytest.skip("requires case-insensitive filesystem")
    monkeypatch.setenv("HOME", str(home))
    cfg_dir = home / "config"
    monkeypatch.setenv("AI_QUOTA_HOME", str(cfg_dir))
    accounts = cfg_dir / "accounts" / "codex"
    (accounts / "homes").mkdir(parents=True, exist_ok=True)
    outside = tmp_path / "outside-case-sym"
    _write_codex_auth(outside / "slot", "acct-case-sym", "external" + "@" + "example.com")
    parent_link = accounts / "homes" / "parent"
    parent_link.symlink_to(outside)
    ext_dir = tmp_path / "external-case-ok"
    _write_codex_auth(ext_dir, "acct-ext-ok", "extok" + "@" + "example.com")
    variant_slot = alt_home / "config" / "accounts" / "codex" / "homes" / "parent" / "slot"
    (accounts / "local-registry.json").write_text(json.dumps({
        "version": 1,
        "members": [
            {
                "account_key": "acc_0000000000f1", "alias": "", "org_name": "",
                "locator": {"kind": "codex_home", "path": str(variant_slot)},
                "claim_digest": _make_test_claim("codex", "acct-case-sym"),
                "is_default": True, "state": "active", "identity_verified": True,
            },
            {
                "account_key": "acc_0000000000f2", "alias": "", "org_name": "",
                "locator": {"kind": "codex_home", "path": str(ext_dir)},
                "claim_digest": _make_test_claim("codex", "acct-ext-ok"),
                "is_default": False, "state": "active", "identity_verified": True,
            },
        ],
    }), encoding="utf-8")
    target_auth = outside / "slot" / "auth.json"
    opens: list[str] = []

    def _audit(event: str, args: tuple) -> None:
        if event == "open" and args:
            cand = str(args[0])
            if "outside-case-sym" in cand.casefold() or "parent/slot" in cand.casefold():
                opens.append(cand)
            else:
                try:
                    if os.path.exists(cand) and os.path.samefile(cand, target_auth):
                        opens.append(cand)
                except OSError:
                    pass

    sys.addaudithook(_audit)
    hints = tui.load_local_account_hints(cfg_dir / "quota-snapshot.json")
    assert opens == []
    assert hints["codex"]["acc_0000000000f1"].email_prefix == ""
    assert hints["codex"]["acc_0000000000f2"].email_prefix == "extok"


def test_r2_p1_3_hyphenated_domain_and_parsed_object_scrub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    cfg_dir = tmp_path / "config"
    monkeypatch.setenv("AI_QUOTA_HOME", str(cfg_dir))
    accounts = cfg_dir / "accounts" / "codex"
    d_long, d_short = tmp_path / "cx-long", tmp_path / "cx-short"
    long_dom, short_dom = "long-company.test", "corp.test"
    _write_codex_auth(d_long, "acct-long", "alpha.user99" + "@" + long_dom)
    _write_codex_auth(d_short, "acct-short", "first.last" + "@" + short_dom)
    accounts.mkdir(parents=True, exist_ok=True)
    (accounts / "local-registry.json").write_text(json.dumps({
        "version": 1,
        "members": [
            {
                "account_key": "acc_0000000000a1", "alias": "", "org_name": "",
                "locator": {"kind": "codex_home", "path": str(d_long)},
                "claim_digest": _make_test_claim("codex", "acct-long"),
                "is_default": True, "state": "active", "identity_verified": True,
            },
            {
                "account_key": "acc_0000000000b2", "alias": short_dom + "-1", "org_name": short_dom + "-1",
                "locator": {"kind": "codex_home", "path": str(d_short)},
                "claim_digest": _make_test_claim("codex", "acct-short"),
                "is_default": False, "state": "active", "identity_verified": True,
            },
        ],
    }), encoding="utf-8")
    snap = cfg_dir / "quota-snapshot.json"
    snap.write_text(json.dumps({
        "schema_version": 2, "generated_at": iso_at(),
        "channels": [{
            "id": "codex", "provider": "codex", "name": "Codex", "detected": True,
            "account_key": "acc_0000000000b2",
            "accounts": [
                {"account_key": "acc_0000000000a1", "alias": long_dom, "org_name": long_dom,
                 "is_default": True, "identity_verified": True, "status": "ok",
                 "gauges": [{"period": "周", "period_id": "week", "remaining_pct": 80}]},
                {"account_key": "acc_0000000000b2", "alias": short_dom + "-1", "org_name": short_dom + "-1",
                 "is_default": False, "identity_verified": True, "status": "ok",
                 "gauges": [{"period": "周", "period_id": "week", "remaining_pct": 40}]},
            ],
        }],
    }), encoding="utf-8")
    hints = tui.load_local_account_hints(snap)
    assert hints["codex"]["acc_0000000000b2"].alias == ""
    assert hints["codex"]["acc_0000000000b2"].email_prefix == "first.la..."
    card_out = render_to_str(tui.TUIController(snap, "http://127.0.0.1:1", 2.0, False).snapshot_renderable(120), width=120)
    assert long_dom not in card_out.casefold() and short_dom not in card_out.casefold()
    assert "first.la... (2/2)" in card_out

    payload = make_full_ao_payload()
    payload["rotation"] = {
        "role": "worker", "state": "ok",
        "candidates": [
            {"model": "gpt-6.3-astra", "provider": "codex", "channel": "ao-codex",
             "candidate_key": "ao-codex|gpt-6.3-astra|aoa_111111111111", "account": "default",
             "resolved_account": "aoa_111111111111", "quota_account_key": "acc_0000000000a1",
             "account_alias": long_dom, "org_name": long_dom, "weight": 1, "used": 0, "active": 0,
             "score": 4.0, "quota_pct": 80.0, "quota_state": "measured", "eligible": True,
             "routing_effect": "normal", "skip_reason": None},
            {"model": "gpt-6.3-astra", "provider": "codex", "channel": "ao-codex",
             "candidate_key": "ao-codex|gpt-6.3-astra|aoa_222222222222", "account": "default",
             "resolved_account": "aoa_222222222222", "quota_account_key": "acc_0000000000b2",
             "account_alias": short_dom + "-1", "org_name": short_dom + "-1", "weight": 1, "used": 0, "active": 0,
             "score": 3.0, "quota_pct": 40.0, "quota_state": "measured", "eligible": True,
             "routing_effect": "normal", "skip_reason": None},
        ],
        "preview": [
            {"step": 1, "model": "gpt-6.3-astra", "provider": "codex", "channel": "ao-codex",
             "candidate_key": "ao-codex|gpt-6.3-astra|aoa_111111111111", "account": "default",
             "resolved_account": "aoa_111111111111", "quota_account_key": "acc_0000000000a1",
             "account_alias": long_dom, "org_name": long_dom, "score": 4.0, "quota_pct": 80.0, "quota_state": "measured"},
            {"step": 2, "model": "gpt-6.3-astra", "provider": "codex", "channel": "ao-codex",
             "candidate_key": "ao-codex|gpt-6.3-astra|aoa_222222222222", "account": "default",
             "resolved_account": "aoa_222222222222", "quota_account_key": "acc_0000000000b2",
             "account_alias": short_dom + "-1", "org_name": short_dom + "-1", "score": 3.0, "quota_pct": 40.0, "quota_state": "measured"},
        ],
    }
    ao = tui.parse_ao_snapshot(payload, make_health_payload(), account_hints=hints)
    for item in (*ao.candidates, *ao.preview):
        assert item.account_alias == "" and item.org_name == ""
    assert ao.candidates[0].account == "alpha.us..." and ao.candidates[1].account == "first.la..."
    tab1 = render_to_str(tui.build_details_panel(ao, 1, "worker"), width=180)
    assert long_dom not in tab1.casefold() and short_dom not in tab1.casefold()


def test_r2_p1_6_deleted_sibling_view_file_falls_back_to_default(account_view):
    create, views = account_view
    views.mkdir(parents=True, exist_ok=True)
    # Both saved at acc_1 (default acc_0), then sibling view file is deleted externally.
    (views / "agy-gemini.json").write_text(json.dumps({"version": 1, "account_key": "acc_1", "updated_at": iso_at()}), encoding="utf-8")
    (views / "agy-claude.json").write_text(json.dumps({"version": 1, "account_key": "acc_1", "updated_at": iso_at()}), encoding="utf-8")
    ctrl = create(account_channel("agy-gemini", (10, 50, 90)), account_channel("agy-claude", (20, 60, 80)))
    (views / "agy-claude.json").unlink()
    assert ctrl.handle_key(".") is True
    assert json.loads((views / "agy-gemini.json").read_text())["account_key"] == "acc_2"
    assert not (views / "agy-claude.json").exists()

    # When neither file exists and both default to acc_0, "." still links both to acc_1.
    (views / "agy-gemini.json").unlink()
    ctrl_init = create(account_channel("agy-gemini", (10, 50, 90)), account_channel("agy-claude", (20, 60, 80)))
    assert ctrl_init.handle_key(".") is True
    assert json.loads((views / "agy-gemini.json").read_text())["account_key"] == "acc_1"
    assert json.loads((views / "agy-claude.json").read_text())["account_key"] == "acc_1"


@pytest.mark.parametrize("index", range(24))
def test_locale_shared_cases(index, locale_fixtures, monkeypatch):
    cases = json.loads((locale_fixtures / "cases.json").read_text())
    assert len(cases) == 24
    case = cases[index]
    catalog = tui.LocaleCatalog(locale_fixtures / "builtin", locale_fixtures / "user")
    monkeypatch.setattr(tui, "i18n", catalog)
    catalog.code = catalog.resolve(case["env"], case["preference"], case["preferred"])
    assert catalog.code == case["expected_code"]
    assert tui._tf(case["key"], *case["args"]) == case["expected"]


def test_locale_merge_and_templates(locale_fixtures, tmp_path, monkeypatch):
    import shutil

    builtin = shutil.copytree(locale_fixtures / "builtin", tmp_path / "base")
    user = shutil.copytree(locale_fixtures / "bad", tmp_path / "locales")
    catalog = tui.LocaleCatalog(builtin, user)
    monkeypatch.setattr(tui, "i18n", catalog)
    monkeypatch.setenv("AI_QUOTA_LANG", "en")
    catalog.rescan()
    assert set(catalog.packs) == {"en", "fr", "zh-hans"}
    assert catalog.resolve("SYSTEM", "fr", ["en"]) == "fr"
    assert tui._t("覆盖") == "Core"
    (user / "en.d").mkdir()
    (user / "en.d/a.json").write_text(json.dumps(dict(version=1, code="EN", messages={"覆盖": "a"})))
    (user / "en.d/b.json").write_text(json.dumps(dict(version=1, code="en", messages={"覆盖": "b"})))
    (user / "en.json").write_text('{"version":1,"code":"en","display_name":"bad"}')
    catalog.rescan()
    assert tui._t("覆盖") == "b"
    main = dict(version=1, code="EN", display_name="Custom", fallback=None, messages={"覆盖": "main"})
    (user / "en.json").write_text(json.dumps(main))
    catalog.rescan()
    assert ("EN", "Custom") in catalog.available_languages
    assert tui._t("覆盖") == "main" and tui._t("回退") == "Fallback"
    for invalid in ("", "{0:.1f}", "{01}", "{a}", "{-1}", "{", "}", "{0}{1}", "{0} {"):
        main["messages"] = {"参数 {0}": invalid, "覆盖": "ok"}
        (user / "en.json").write_text(json.dumps(main))
        catalog.rescan()
        assert tui._tf("参数 {0}", "%@") == "Arg %@"
        assert tui._t("覆盖") == "ok"


def test_locale_security_and_limits(locale_fixtures, tmp_path, monkeypatch):
    import os

    monkeypatch.setenv("AI_QUOTA_LANG", "ab")
    builtin = tmp_path / "base"
    user = tmp_path / "home/locales"
    user.mkdir(parents=True)
    builtin.mkdir()
    catalog = tui.LocaleCatalog(builtin, user)
    monkeypatch.setattr(tui, "i18n", catalog)
    limits = json.loads((locale_fixtures / "bad/boundaries.json").read_text())
    main = user / limits["main"]
    data = b'{"version":1,"code":"ab","display_name":"AB","messages":{"sample":"main"}}'
    for size, valid in zip(limits["file_bytes"], (True, False), strict=True):
        main.write_bytes(data.ljust(size))
        catalog.rescan()
        assert ("ab" in catalog.packs) == valid
    main.write_bytes(data)
    (builtin / main.name).write_bytes(data)
    shards = user / "ab.d"
    shards.mkdir()
    for index in range(limits["indices"][0], limits["indices"][1] + 1):
        part = user / limits["fragment_pattern"].format(index=index)
        part.write_text(json.dumps(dict(version=1, code="ab", messages={"sample": str(index)})))
    catalog.rescan()
    assert tui._t("sample") == str(limits["last_included"])
    part.unlink()
    catalog.rescan()
    assert tui._t("sample") == "main"
    (builtin / main.name).unlink()
    main.rename(tmp_path / main.name)
    main.symlink_to(tmp_path / main.name)
    os.mkfifo(user / "cd.json")
    catalog.rescan()
    assert not catalog.packs
    main.unlink()
    main.write_bytes(data)
    shards.rename(tmp_path / "outside")
    shards.symlink_to(tmp_path / "outside")
    (builtin / "ab.json").write_bytes(data)
    (builtin / "ab.d").symlink_to(tmp_path / "outside")
    main.unlink()
    catalog.rescan()
    assert tui._t("sample") == "main"
    shards.unlink()
    shards.mkdir()
    (shards / "part.json").symlink_to(tmp_path / "outside/10.json")
    catalog.rescan()
    assert tui._t("sample") == "main"
    main.write_bytes(data)
    alias = tmp_path / "link"
    alias.symlink_to(user.parent)
    assert not tui.LocaleCatalog(alias, alias / "locales").packs
    user.rename(tmp_path / "linked")
    user.symlink_to(tmp_path / "linked")
    assert not tui.LocaleCatalog(user, user).packs


@pytest.fixture(params=["zh-Hans", "en"])
def dashboard_en(request, tmp_path, monkeypatch):
    monkeypatch.setenv("AI_QUOTA_LANG", request.param)
    monkeypatch.setenv("AI_QUOTA_HOME", str(tmp_path))
    monkeypatch.setattr(tui, "i18n", tui.LocaleCatalog())
    return request.param == "en"


def test_account_cards_and_panel_at_108_columns(dashboard_en):
    gauge = tui.GaugeDatum("周", 63, "—", "muted")
    ready = tui.AccountReading("one", "Team A", [gauge], None, None, False, True, identity_verified=True)
    pending = replace(ready, key="two", label="Team B", gauges=[replace(gauge, remaining=17)],
                      credits="456", default=False, identity_verified=False)
    blocked = replace(pending, key="three", label="Team C", error_code="isolation_unverified",
                      identity_verified=True, gauges=[replace(gauge, remaining=29)], credits="789")
    single = tui.ChannelQuota("kimi", "Kimi", [replace(gauge, remaining=81)], account_mode="anonymous_single")
    multi = tui.ChannelQuota("codex", "Codex", [gauge], accounts=(ready, pending, blocked),
                             selected_key="one", account_label="Team A (1/3)", account_mode="verified_multi")
    check = tui.ChannelQuota("test", "Test", [], account_mode="unverified_multi")
    warning = replace(check, id="other", name="Other", badge="需重登", account_label="Team D", selected_key="four")
    widget = tui.WidgetSnapshot(None, [single, multi, check, warning])
    cards = render_to_str(tui.build_cards_grid(widget, tui.AOSnapshot(False), 108))
    assert "81%" in cards and "Team A (1/3)" in cards and "63%" in cards
    assert not any(label in cards for label in ("当前单号", "逐号已证", "未证多号", "Single (unverified)", "Verified", "Multi (unverified)"))
    assert cards.count("Account check needed" if dashboard_en else "账号待校验") == 1
    assert ("Relogin" if dashboard_en else "需重登") in cards
    panel = render_to_str(tui.AccountPanel(multi).render(widget, None))
    states = ("Ready", "Check needed", "Unverified") if dashboard_en else ("已就绪", "待校验", "隔离未证")
    for row, state in zip(multi.accounts, states):
        assert state in next(line for line in panel.splitlines() if row.label in line)
    assert "63%" in panel and not any(value in panel for value in ("17%", "29%", "456", "789"))
    assert "…" not in cards + panel


def test_watchdog_and_service_labels_at_108_columns(dashboard_en):
    widget = tui.parse_widget_snapshot(make_full_widget_payload(), now=FIXED_NOW)
    for state, alignment, zh_header, en_header, zh_card, en_card in (
        ("healthy", "aligned", "守护正常", "Watchdog OK", "运行正常", "Healthy"),
        ("healthy", "mismatch", "守护正常", "Watchdog OK", "守护正常 · 账号未同步", "Watchdog OK · Unsynced"),
        ("degraded", "aligned", "守护降级", "Watchdog degraded", "守护异常 (degraded)", "Watchdog: degraded"),
        ("warning", "aligned", "守护告警", "Watchdog warning", "守护异常 (warning)", "Watchdog: warning"),
        ("busy", "aligned", "守护忙碌", "Watchdog busy", "守护异常 (busy)", "Watchdog: busy"),
        (None, None, "守护 未知", "Watchdog Unknown", "守护异常 (--)", "Watchdog: --"),
    ):
        payload = make_full_ao_payload()
        payload["watchdog"]["state"] = state
        payload["codex"]["alignment"] = alignment
        ao = tui.parse_ao_snapshot(payload, make_health_payload())
        header = render_to_str(tui.build_header_panel(widget, ao))
        cards = render_to_str(tui.build_cards_grid(widget, ao, 108))
        assert (en_header if dashboard_en else zh_header) in header
        assert ("Services 7/7 online" if dashboard_en else "服务 7/7 在线") in header
        assert (en_card if dashboard_en else zh_card) in cards
        assert "…" not in header + cards and "WD" not in header + cards
        if alignment == "mismatch":
            assert ("Alerts: Codex mismatch" if dashboard_en else "告警: Codex mismatch") in header
    header = render_to_str(tui.build_header_panel(widget, tui.AOSnapshot(True)))
    assert ("Service online" if dashboard_en else "服务在线") in header


def test_preview_groups_only_adjacent_matching_steps(dashboard_en):
    first = tui.PreviewEntry(1, "demo/a", "demo", None, 80, "measured", account="A")
    other = replace(first, account="B")
    prefix = "Next up: " if dashboard_en else "顺序预览: "
    for steps, expected in (
        ([first, first, first, other, other, other], "a · A (80%) ×3  →  a · B (80%) ×2"),
        ([first, replace(first, model="demo/b", quota_pct=None), first], "a · A (80%)  →  b · A (--)  →  a · A (80%)"),
        ([replace(first, quota_pct=49.9), replace(first, quota_pct=50), first],
         "a · A (50%)  →  a · A (50%)  →  a · A (80%)"),
    ):
        preview = [replace(item, step=i) for i, item in enumerate(steps, 1)]
        out = render_to_str(tui.build_details_panel(tui.AOSnapshot(True, preview=preview), 1))
        assert prefix + expected in out and "Next 5" not in out
        assert out.count("→") == expected.count("→") and "…" not in out


def test_details_tabs_sync_and_offline_copy(dashboard_en):
    ao = tui.parse_ao_snapshot(make_full_ao_payload())
    first = render_to_str(tui.build_details_panel(ao, 1))
    second = render_to_str(tui.build_details_panel(ao, 2))
    routing = "AO Routing" if dashboard_en else "AO 模型轮转"
    identity = "Connections & Identity" if dashboard_en else "连接与身份状态"
    assert f"[1. {routing} · Worker]" in first and f"2. {identity}" in first
    assert f"1. {routing}" in second and f"[2. {identity}]" in second
    assert ("Account sync: Synced" if dashboard_en else "账号同步: 已同步") in second
    assert "active=da446d82  device=a1d6801f  plan=pro" in second
    unsynced = render_to_str(tui.build_details_panel(replace(ao, codex_alignment="mismatch"), 2))
    assert ("Account sync: mismatch" if dashboard_en else "账号同步: mismatch") in unsynced
    offline = tui.AOSnapshot(False)
    for tab, msg in enumerate((
        "AO service offline (http://127.0.0.1:17786 unreachable). Showing local quotas." if dashboard_en
        else "AO 服务离线 (http://127.0.0.1:17786 不可达)，仅显示本地余量。",
        "AO service offline. Connection status unavailable." if dashboard_en else "AO 服务离线，无法读取连接与身份状态。",
    ), 1):
        assert msg in render_to_str(tui.build_details_panel(offline, tab))


def test_tab2_all_10_channels_style_width_and_plan_other(dashboard_en):
    from rich.cells import cell_len

    payload = make_full_ao_payload()
    payload["codex"]["plan"] = "other"
    payload["channels"] = [
        {"identity_id": "codex", "kind": "routing", "fp8": "da446d82", "fp_status": "ok", "last_change_age_s": 120.0, "last_action": "ao_pool_refresh", "last_action_state": "done"},
        {"identity_id": "antigravity", "kind": "routing", "fp8": "deadbeef", "fp_status": "unsupported", "last_change_age_s": 86400.0, "last_action": "ao_pool_refresh", "last_action_state": "superseded"},
        {"identity_id": "kimi", "kind": "routing", "fp8": "11223344", "fp_status": "ok", "last_change_age_s": 3600.0, "last_action": "ao_pool_refresh", "last_action_state": "skipped"},
        {"identity_id": "bailian", "kind": "routing", "fp8": "5b54a326", "fp_status": "ok", "last_change_age_s": 300.0, "last_action": "ao_pool_refresh", "last_action_state": "done"},
        {"identity_id": "minimax", "kind": "routing", "fp8": "66778899", "fp_status": "ok", "last_change_age_s": 45.0, "last_action": "codex_switch", "last_action_state": "pending"},
        {"identity_id": "workbuddy_billing", "kind": "routing", "fp8": None, "fp_status": "missing", "last_change_age_s": 720.0, "last_action": "workbuddy_billing_refresh", "last_action_state": "superseded"},
        {"identity_id": "minimax_exec", "kind": "exec", "fp8": "aabbccdd", "fp_status": "ok", "last_change_age_s": 180.0, "last_action": "switch", "last_action_state": "failed"},
        {"identity_id": "codex_device", "kind": "monitor", "fp8": "a1d6801f", "fp_status": "ok", "last_change_age_s": 60.0, "last_action": None, "last_action_state": None},
        {"identity_id": "minimax_harness", "kind": "monitor", "fp8": None, "fp_status": "unsupported", "last_change_age_s": None, "last_action": None, "last_action_state": None},
        {"identity_id": "workbuddy_chrome", "kind": "monitor", "fp8": "7345fb17", "fp_status": "unreachable", "last_change_age_s": 900.0, "needs_app_refresh": True},
    ]
    ao = tui.parse_ao_snapshot(payload, make_health_payload())
    panel = tui.build_details_panel(ao, 2)
    out = render_to_str(panel, width=108)

    assert "plan=other" not in out
    assert "active=da446d82  device=a1d6801f" in out
    assert "plan=Other" not in render_to_str(tui.build_details_panel(replace(ao, codex_plan="Other"), 2), width=108)
    assert "plan=pro" in render_to_str(tui.build_details_panel(replace(ao, codex_plan="pro"), 2), width=108)

    assert "…" not in out and "..." not in out
    assert max(map(cell_len, out.splitlines())) <= 108
    if dashboard_en:
        assert not re.search("[一-龥]", out)

    for raw_token in (
        "workbuddy_billing",
        "minimax_exec",
        "codex_device",
        "minimax_harness",
        "workbuddy_chrome",
        "ao_pool_refresh",
        "workbuddy_billing_refresh",
        "codex_switch",
        "superseded",
        "unsupported",
        "routing",
        "monitor",
        "deadbeef",
        "预期无计费凭据",
    ):
        assert raw_token not in out, raw_token

    headers = ("Channel", "Type", "Identity", "Last Sync", "Status") if dashboard_en else ("渠道", "类型", "身份识别", "最近同步", "状态")
    for h in headers:
        assert h in out

    expected_rows = (
        ("Codex", "Route", "Verified (da446d82)", "Pool refresh · Done (2m ago)", "OK") if dashboard_en
        else ("Codex", "路由", "已验证 (da446d82)", "池刷新 · 完成 (2m前)", "正常"),
        ("Antigravity", "Route", "Not needed", "Pool refresh · Replaced (1d ago)", "OK") if dashboard_en
        else ("Antigravity", "路由", "无需指纹", "池刷新 · 已覆盖 (1d前)", "正常"),
        ("Kimi", "Route", "Verified (11223344)", "Pool refresh · Skipped (1h ago)", "skipped") if dashboard_en
        else ("Kimi", "路由", "已验证 (11223344)", "池刷新 · 已跳过 (1h前)", "skipped"),
        ("Bailian", "Route", "Verified (5b54a326)", "Pool refresh · Done (5m ago)", "OK") if dashboard_en
        else ("百炼", "路由", "已验证 (5b54a326)", "池刷新 · 完成 (5m前)", "正常"),
        ("MiniMax", "Route", "Verified (66778899)", "Switch · Pending (45s ago)", "pending") if dashboard_en
        else ("MiniMax", "路由", "已验证 (66778899)", "切号 · 待确认 (45s前)", "pending"),
        ("WorkBuddy Billing", "Route", "Not set", "Billing refresh · Replaced (12m ago)", "No key needed") if dashboard_en
        else ("WorkBuddy 计费", "路由", "未启用", "账单刷新 · 已覆盖 (12m前)", "无需凭据"),
        ("MiniMax Exec", "Exec", "Verified (aabbccdd)", "Switch · Failed (3m ago)", "failed") if dashboard_en
        else ("MiniMax 执行", "运行", "已验证 (aabbccdd)", "切号 · 失败 (3m前)", "failed"),
        ("Codex Device", "Watch", "Verified (a1d6801f)", "— (1m ago)", "OK") if dashboard_en
        else ("Codex 设备", "监控", "已验证 (a1d6801f)", "— (1m前)", "正常"),
        ("MiniMax Client", "Watch", "Not needed", "—", "OK") if dashboard_en
        else ("MiniMax 客户端", "监控", "无需指纹", "—", "正常"),
        ("WorkBuddy Browser", "Watch", "Unreachable", "— (15m ago)", "Unreachable") if dashboard_en
        else ("WorkBuddy 浏览器", "监控", "不可达", "— (15m前)", "不可达"),
    )
    lines = out.splitlines()
    for tokens in expected_rows:
        row_line = next(line for line in lines if tokens[0] in line and (tokens[0] != "Codex" or "Device" not in line and "设备" not in line) and (tokens[0] != "MiniMax" or all(s not in line for s in ("Exec", "Client", "执行", "客户端"))))
        for token in tokens:
            assert token in row_line, (token, row_line)

    # Verify antigravity unsupported uses grey62 instead of alert red #F56157.
    console = Console(width=108, force_terminal=True, color_system="truecolor")
    agy_label = "Not needed" if dashboard_en else "无需指纹"
    segments = list(console.render(panel, console.options))
    line_segs: list = []
    agy_fp_styles = []
    for seg in segments:
        line_segs.append(seg)
        if "\n" in seg.text:
            joined = "".join(s.text for s in line_segs)
            if "Antigravity" in joined:
                for s in line_segs:
                    if agy_label in s.text:
                        agy_fp_styles.append(s.style)
            line_segs = []
    assert agy_fp_styles, "Antigravity fingerprint segment not found"
    for style in agy_fp_styles:
        assert style is not None and style.color is not None
        assert style.color.name.lower() == "grey62", style
        assert style.color.name.lower() != "#f56157", style

    # Direct helper checks for remaining edge cases.
    def _ch(ident, kind="routing", fp_status="ok", fp8=None, act=None, st=None, age=None):
        return tui.BridgeChannel(ident, kind, fp8, fp_status, age, act, st, False)

    assert tui._display_fp_status(_ch("codex", fp_status="ok", fp8=None)) == ("Verified" if dashboard_en else "已验证", "#33CC73")
    assert tui._display_fp_status(_ch("antigravity", fp_status="unsupported")) == (agy_label, "grey62")
    assert tui._display_fp_status(_ch("codex", fp_status="missing")) == ("Missing" if dashboard_en else "缺失", "#F56157")
    assert tui._display_fp_status(_ch("codex", fp_status="unreachable")) == ("Unreachable" if dashboard_en else "不可达", "#F56157")
    assert tui._display_fp_status(_ch("codex", fp_status="mystery")) == ("mystery", "#F2A626")
    assert tui._display_fp_status(_ch("codex_device", kind="monitor", fp_status="mystery")) == ("mystery", "grey62")
    assert tui._display_bridge_channel("custom_chan") == "custom_chan"
    assert tui._display_bridge_kind("custom_kind") == "custom_kind"
    assert tui._display_bridge_action(_ch("codex", act="ao_pool_refresh", st="needs_confirm")) == ("Pool refresh · Pending" if dashboard_en else "池刷新 · 待确认")
    assert tui._display_bridge_action(_ch("codex", act="switch", st="error")) == ("Switch · Failed" if dashboard_en else "切号 · 失败")
    assert tui._display_bridge_action(_ch("codex", act="custom_act", st="app_unobserved")) == ("custom_act · Pending" if dashboard_en else "custom_act · 待确认")
    assert tui._display_bridge_action(_ch("codex", act="ao_pool_refresh", st=None)) == ("Pool refresh" if dashboard_en else "池刷新")


def test_tab2_sensitive_unknown_fields_not_echoed(dashboard_en):
    sensitive_samples = (
        "user" + "@" + "example.com",
        "f" * 16,
        "external_ref_abc",
        "sk-" + "1234567890",
        "bearer " + "secret123",
        "token=abc123",
        "cookie:xyz",
        "key=secret",
    )
    unknown_label = "Unknown" if dashboard_en else "未知"
    for field in ("identity_id", "kind", "fp_status", "last_action"):
        for sample in sensitive_samples:
            assert tui.public_text(sample) == "", (field, sample)
            ch = {
                "identity_id": "codex",
                "kind": "routing",
                "fp8": "da446d82",
                "fp_status": "ok",
                "last_change_age_s": 60.0,
                "last_action": "ao_pool_refresh",
                "last_action_state": "done",
            }
            ch[field] = sample
            ao = tui.parse_ao_snapshot({"codex": {"alignment": "aligned"}, "channels": [ch]})
            out = render_to_str(tui.build_details_panel(ao, 2), width=108)
            assert sample not in out, (field, sample, out)
            assert unknown_label in out, (field, sample, out)

    safe_ch = {
        "identity_id": "custom_chan",
        "kind": "custom_kind",
        "fp8": "da446d82",
        "fp_status": "mystery",
        "last_change_age_s": 60.0,
        "last_action": "custom_act",
        "last_action_state": "done",
    }
    ao_safe = tui.parse_ao_snapshot({"codex": {"alignment": "aligned"}, "channels": [safe_ch]})
    out_safe = render_to_str(tui.build_details_panel(ao_safe, 2), width=108)
    for token in ("custom_chan", "custom_kind", "mystery", "custom_act"):
        assert token in out_safe


@pytest.mark.parametrize("state,zh_state,en_state,zh_status,en_status,expect_alert,expect_style", [
    ("app_user_confirmed", "已确认", "Confirmed", "正常", "OK", False, "#33CC73"),
    ("verify_unsupported", "不支持校验", "No verify", "不支持校验", "No verify", True, "#F2A626"),
])
def test_tab2_minimax_sync_states_at_108_columns(
    dashboard_en, state, zh_state, en_state, zh_status, en_status, expect_alert, expect_style
):
    from rich.cells import cell_len

    payload = make_full_ao_payload()
    payload["codex"]["plan"] = "other"
    payload["channels"] = [
        {"identity_id": "codex", "kind": "routing", "fp8": "da446d82", "fp_status": "ok", "last_change_age_s": 120.0, "last_action": "ao_pool_refresh", "last_action_state": "done"},
        {"identity_id": "antigravity", "kind": "routing", "fp8": "deadbeef", "fp_status": "unsupported", "last_change_age_s": 86400.0, "last_action": "ao_pool_refresh", "last_action_state": "superseded"},
        {"identity_id": "kimi", "kind": "routing", "fp8": "11223344", "fp_status": "ok", "last_change_age_s": 3600.0, "last_action": "ao_pool_refresh", "last_action_state": "skipped"},
        {"identity_id": "bailian", "kind": "routing", "fp8": "5b54a326", "fp_status": "ok", "last_change_age_s": 300.0, "last_action": "ao_pool_refresh", "last_action_state": "done"},
        {"identity_id": "minimax", "kind": "routing", "fp8": "66778899", "fp_status": "ok", "last_change_age_s": 45.0, "last_action": "codex_switch", "last_action_state": "pending"},
        {"identity_id": "workbuddy_billing", "kind": "routing", "fp8": None, "fp_status": "missing", "last_change_age_s": 720.0, "last_action": "workbuddy_billing_refresh", "last_action_state": "superseded"},
        {"identity_id": "minimax_exec", "kind": "exec", "fp8": "aabbccdd", "fp_status": "ok", "last_change_age_s": 180.0, "last_action": "minimax_sync", "last_action_state": state},
        {"identity_id": "codex_device", "kind": "monitor", "fp8": "a1d6801f", "fp_status": "ok", "last_change_age_s": 60.0, "last_action": None, "last_action_state": None},
        {"identity_id": "minimax_harness", "kind": "monitor", "fp8": None, "fp_status": "unsupported", "last_change_age_s": None, "last_action": None, "last_action_state": None},
        {"identity_id": "workbuddy_chrome", "kind": "monitor", "fp8": "7345fb17", "fp_status": "unreachable", "last_change_age_s": 900.0, "needs_app_refresh": True},
    ]
    ao = tui.parse_ao_snapshot(payload, make_health_payload())
    exec_ch = next(c for c in ao.channels if c.identity_id == "minimax_exec")
    assert any("minimax_exec" in a for a in ao.alerts) is expect_alert
    assert tui._translate_channel_status(exec_ch) == (en_status if dashboard_en else zh_status, expect_style)

    out = render_to_str(tui.build_details_panel(ao, 2), width=108)
    assert "…" not in out and "..." not in out
    assert max(map(cell_len, out.splitlines())) <= 108
    if dashboard_en:
        assert not re.search("[一-龥]", out)
    for raw in ("minimax_sync", "app_user_confirmed", "verify_unsupported"):
        assert raw not in out
    for fp8 in ("da446d82", "11223344", "5b54a326", "66778899", "aabbccdd", "a1d6801f"):
        assert fp8 in out

    exec_label = "MiniMax Exec" if dashboard_en else "MiniMax 执行"
    row_line = next(line for line in out.splitlines() if exec_label in line)
    expected_action = f"Key sync · {en_state} (3m ago)" if dashboard_en else f"密钥同步 · {zh_state} (3m前)"
    expected_status = en_status if dashboard_en else zh_status
    assert expected_action in row_line
    assert expected_status in row_line
    assert "aabbccdd" in row_line


def test_candidate_pacing_and_status_at_108_columns(dashboard_en):
    cases = [
        ("exhausted", "已耗尽", "Exhausted", dict(state="deficit", rho=0.79), "保护中", "Protected"),
        ("low_quota", "低余量", "Low Quota", dict(state="deficit_severe", rho=0), "保护中", "Protected"),
        ("cooldown", "冷却中", "Cooldown", dict(state="neutral", rho=1), "均衡", "Balanced"),
        ("auth_blocked", "需重登", "Relogin", dict(state="surplus", rho=1.1), "盈余", "Surplus"),
        ("unpaired", "未配对", "Unpaired", dict(state="surplus", rho=1.2, boost_preview="high"), "↑high", "↑high"),
        ("disabled", "已停用", "Disabled", dict(state="neutral", rho=0.7, deficit_guard_disabled=True), "免保护", "Exempt"),
        ("rebind_required", "需重绑", "Rebind needed", dict(state="deficit", surplus_pct=-5), "-5% 保护中", "-5% Protected"),
        ("account_rebind_required", "需重绑", "Rebind needed", None, "--", "--"),
        ("paused", "不可用(paused)", "Unavailable (paused)", None, "--", "--"),
        ("", "不可用", "Unavailable", None, "--", "--"),
        ("external_ref", "不可用", "Unavailable", None, "--", "--"),
    ]
    rows = [dict(model=f"model-{i:02}", provider="demo", eligible=False, skip_reason=reason, pacing=pace)
            for i, (reason, _, _, pace, _, _) in enumerate(cases)]
    rows.extend(dict(model=state, provider="demo", eligible=True, quota_state=state)
                for state in ("measured", "stale", "unknown"))
    rows.append(dict(model="uncertain", provider="demo", eligible=True, quota_state="measured", routing_effect="unknown"))
    ao = tui.parse_ao_snapshot({"rotation": {"candidates": rows}})
    out = render_to_str(tui.build_details_panel(ao, 1))
    assert not any(s in out for s in ("ρ=", "跳过:", "exhausted", "external_ref", "…"))
    if dashboard_en:
        assert not re.search("[一-龥]", out)
    for i, (_, zh, en, _, zh_pace, en_pace) in enumerate(cases):
        line = next(line for line in out.splitlines() if f"model-{i:02}" in line)
        assert (en_pace if dashboard_en else zh_pace) in line
        assert (en if dashboard_en else zh) in line
    for model, zh, en in (("measured", "就绪", "Ready"), ("stale", "缓存", "Cached"),
                          ("unknown", "未知", "Unknown"), ("uncertain", "未知", "Unknown")):
        line = next(line for line in out.splitlines() if model in line)
        assert (en if dashboard_en else zh) in line


def test_locale_period_and_isolation(english):
    channel = account_channel("codex", (17, 43))
    for i, row in enumerate(channel["accounts"]):
        row["alias"] = f"Team{i}"
        row["gauges"][0]["period_id"] = "week"
    channel["accounts"][0]["error_code"] = "isolation_unverified"
    snapshot = tui.parse_widget_snapshot(dict(schema_version=2, channels=[channel]))
    card = snapshot.channels[0]
    assert not card.identity_verified and not card.gauges
    gauge = card.accounts[1].gauges[0]
    assert (gauge.period, gauge.period_id) == ("周", "week")
    assert tui._period(gauge.period, gauge.period_id, False) == "Weekly"
    assert tui._period("周", "custom", True) == "周"
    out = render_to_str(tui.AccountPanel(card).render(snapshot, None))
    assert "Unverified" in out and "17%" not in out and "W 43%" in out
    assert "Showing  Team0" in out and "Enter show" in out and not re.search("[一-龥]", out)


def test_locale_english_coverage(english):
    import ast

    folder = TUI_DIR.parent / "locales/en.d"
    messages = json.loads((folder / "tui.json").read_bytes())["messages"]
    for file in folder.glob("*.json"):
        other = json.loads(file.read_bytes())["messages"]
        for key in messages.keys() & other.keys():
            assert messages[key] == other[key]
    source = ast.parse((TUI_DIR / "ai_quota_tui.py").read_bytes())
    keys = set()
    for call in ast.walk(source):
        if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name) or call.func.id not in ("_t", "_tf"):
            continue
        if not isinstance(call.args[0], ast.Constant):
            continue
        key = call.args[0].value
        keys.add(key)
        assert tui._slots(key) == {str(i) for i in range(len(call.args) - 1)}, key
    assert "当前显示  {0}" in keys and "Enter 设为显示" in keys
    assert not keys - messages.keys()
    # Include raw status keys, pool messages and headings translated at render time.
    parents = {node: parent for parent in ast.walk(source) for node in ast.iter_child_nodes(parent)}
    literals = {node.value for node in parents if isinstance(node, ast.Constant)
                and isinstance(node.value, str) and re.search("[一-龥]", node.value)
                and not isinstance(parents[node], (ast.JoinedStr, ast.Expr))}
    wire_labels = {"月", "周", "日", "余", "剩"}
    credit_pattern = r"余 ([0-9,]+) / ([0-9,]+) 积分"
    assert not literals - wire_labels - {credit_pattern} - messages.keys()
    for key, value in messages.items():
        assert value and tui._slots(key) is not None and tui._slots(key) == tui._slots(value), key
        assert tui.i18n.packs["en"].messages[key] == value


@pytest.mark.parametrize("compact", [False, True])
def test_locale_english_width(english, compact, tmp_path):
    import os
    from rich.cells import cell_len

    snapshot = tmp_path / "quota.json"
    snapshot.write_text(json.dumps(make_full_widget_payload()))
    env = dict(os.environ, COLUMNS="108", HOME=str(tmp_path))
    cmd = [sys.executable, str(TUI_DIR / "ai_quota_tui.py"), "--once", "--snapshot", str(snapshot),
           "--ao-url", "http://127.0.0.1:1"]
    cli = subprocess.check_output(cmd + (["--compact"] if compact else []), env=env, text=True, timeout=10)
    widget = tui.parse_widget_snapshot(make_full_widget_payload(), now=FIXED_NOW)
    ao = tui.parse_ao_snapshot(make_full_ao_payload(), make_health_payload())
    for tab in (1, 2):
        screen = render_to_str(tui.build_renderable(widget, ao, compact=compact, active_tab=tab, term_width=108))
        for text in (screen, cli):
            assert not re.search("[一-龥…]", text), text
            assert max(map(cell_len, text.splitlines())) <= 108
            for channel in widget.channels:
                for gauge in channel.gauges:
                    assert tui.format_percent(gauge.remaining).strip() in text
        assert "AO Routing" in screen and "Bailian" in screen
    settings = render_to_str(tui.build_settings_renderable(tui.DaemonSettings(), 0))
    assert not re.search("[一-龥…]", settings), settings
    assert "Polling Settings" in settings and "[g] Language: English" in settings


def test_locale_dense_row_and_literal_alias(english):
    channel = account_channel("codex")
    one, two = channel["accounts"]
    one.update(alias="账号7", credits={"remaining": 12345, "total": 67891},
               gauges=[dict(period=period, remaining_pct=pct)
                       for period, pct in (("月", 100), ("周", 0.2), ("日", 2.5), ("5h", 42))])
    two.pop("alias")
    widget = tui.parse_widget_snapshot(dict(schema_version=2, channels=[channel]))
    panel = render_to_str(tui.AccountPanel(widget.channels[0]).render(widget, None))
    for label in ("Showing  账号7 (1/2)", "Account 2", "100%", "0.2%", "2.5%", "42%", "67,891"):
        assert label in panel, panel
    assert "…" not in panel


def test_locale_directory_replacement_and_invalid_input(tmp_path, monkeypatch):
    home = tmp_path / "home"
    root = home / "locales"
    root.mkdir(parents=True)
    monkeypatch.setenv("AI_QUOTA_HOME", str(home))
    monkeypatch.setenv("AI_QUOTA_LANG", "en")
    catalog = tui.LocaleCatalog()
    monkeypatch.setattr(tui, "i18n", catalog)
    shard = root / "en.d"
    shard.mkdir()
    part = shard / "a.json"
    part.write_text('{"version":1,"code":"en","messages":{"状态":"X"}}')
    catalog.check_for_changes()
    assert tui._t("状态") == "X"
    shard.rename(root / "saved")
    shard.mkdir()
    part.write_text('{"version":1,"code":"en","messages":{"状态":"Y"}}')
    catalog.check_for_changes()
    assert tui._t("状态") == "Y"
    part.write_text('{"version":1,"code":"en","messages":{"状态":"Z"},"x":NaN}')
    catalog.check_for_changes()
    assert tui._t("状态") == "Status"
    bad = home / "ui-preferences.json"
    bad.write_bytes(b'{"version":1,"language":"en","x":NaN}')
    with pytest.raises(ValueError, match="Cannot parse"):
        catalog.select("zh-Hans")
    assert bad.read_bytes().endswith(b"NaN}")


def test_locale_legacy_missing_reset(english):
    widget = tui.parse_widget_snapshot({"entries": []}, now=FIXED_NOW)
    assert widget.channels[-1].gauges[0].period == "余"
    text = render_to_str(tui.build_renderable(widget, tui.AOSnapshot(online=False), compact=True))
    assert "Left" in text and not re.search("[一-龥…]", text)


def test_locale_rejects_unpaired_surrogate(english, tmp_path):
    shard = tmp_path / "locales/en.d"
    shard.mkdir(parents=True)
    part = shard / "bad.json"
    part.write_text(json.dumps(dict(version=1, code="en", messages={"状态": "\ud800"})))
    tui.i18n.check_for_changes()
    assert tui._t("状态") == "Status"
    prefs = tmp_path / "ui-preferences.json"
    original = json.dumps(dict(version=1, language="en", extra="\udc00")).encode()
    prefs.write_bytes(original)
    with pytest.raises(ValueError, match="Cannot parse"):
        tui.i18n.select("zh-Hans")
    assert prefs.read_bytes() == original


@pytest.mark.parametrize("language", ["en", "zh-Hans"])
def test_four_role_routing_at_108_columns(tmp_path, monkeypatch, language):
    from rich.cells import cell_len

    monkeypatch.setenv("AI_QUOTA_LANG", language)
    monkeypatch.setenv("COLUMNS", "108")
    monkeypatch.setattr(tui, "i18n", tui.LocaleCatalog())
    payload = make_full_ao_payload()
    roles = ("worker", "researcher", "planner", "reviewer")
    pools = {r: dict(role=r, state="ok", candidates=[], preview=[]) for r in reversed(roles)}
    pools["researcher"]["candidates"] = [dict(model="research-pro", provider="codex", eligible=True, weight=2)]
    payload["rotation_roles"] = pools
    ctrl = tui.TUIController(tmp_path / "stub", "http://127.0.0.1:1", 1, False)
    ctrl.ao = tui.parse_ao_snapshot(payload)
    ctrl.handle_key("/")
    assert ctrl.selected_role == "researcher"
    out = render_to_str(ctrl.snapshot_renderable(108), width=108)
    line = next(line for line in out.splitlines() if "Worker (0)" in line)
    assert "Worker (0)  [Researcher (1)]  Planner (0)  Reviewer (0)" in line
    assert ("Flagship pool" if language == "en" else "旗舰模型池") in line
    assert cell_len(line) <= 108 and "…" not in line
    assert "research-pro" in out
    for role in ("planner", "reviewer", "worker"):
        ctrl.handle_key("]")
        assert ctrl.selected_role == role


@pytest.mark.parametrize("language,hint,opened,failed", [
    ("en", "★ Star on GitHub", "Opened GitHub", "Could not open GitHub"),
    ("zh-Hans", "★ 在 GitHub 点 Star", "已打开 GitHub", "无法打开 GitHub"),
])
def test_settings_github_shortcut(tmp_path, monkeypatch, language, hint, opened, failed):
    import webbrowser
    from rich.cells import cell_len

    monkeypatch.setenv("AI_QUOTA_LANG", language)
    monkeypatch.setenv("AI_QUOTA_HOME", str(tmp_path))
    monkeypatch.setenv("COLUMNS", "108")
    monkeypatch.setattr(tui, "i18n", tui.LocaleCatalog())
    urls = []
    monkeypatch.setattr(webbrowser, "open", lambda url: urls.append(url) is None)
    ctrl = tui.TUIController(tmp_path / "stub", "http://127.0.0.1:1", 1, False)
    ctrl.handle_key("s")
    ctrl.handle_key("DOWN")
    out = render_to_str(ctrl.snapshot_renderable(108))
    assert f"[G] {hint}" in out and "[g]" in out and "…" not in out and not urls
    assert ctrl.handle_key("G") and ctrl.settings_open and ctrl.settings_row == 1
    assert urls == ["https://github.com/leo-good-staff/FuelBar"]
    assert opened in render_to_str(ctrl.snapshot_renderable(108))
    monkeypatch.setattr(webbrowser, "open", lambda url: False)
    assert ctrl.handle_key("G")
    out = render_to_str(ctrl.snapshot_renderable(108))
    assert failed in out and hint in out
    assert all(cell_len(line) <= 108 for line in out.splitlines())


# ---------------------------------------------------------------------------
# Reset radar countdown, expired surge masking, 108-col Tab 1
# ---------------------------------------------------------------------------

def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _radar_root(now: datetime = FIXED_NOW) -> dict:
    week = _iso(now + timedelta(hours=20))
    notice = _iso(now + timedelta(hours=12))
    return {
        "schema_version": 1,
        "generated_at": _iso(now - timedelta(minutes=1)),
        "expires_at": _iso(now + timedelta(minutes=10)),
        "external_status": "ok",
        "channels": {
            "codex": {
                "official_event": {"event_id": "openai:advance_notice:2026-12-07", "kind": "advance_notice",
                                   "target_at": notice, "occurred_at": None},
                "accounts": {
                    "acc_0123456789ab": {"gauges": {"week": week, "day": _iso(now + timedelta(hours=6))},
                                         "just_reset_until": None, "idle_5h_ready": False},
                    "default": {"gauges": {"week": _iso(now + timedelta(days=10))}},
                },
            },
            "agy-claude": {
                "official_event": {"event_id": "google:banked:2026-12-07", "kind": "banked_deadline",
                                   "target_at": _iso(now + timedelta(hours=14)), "occurred_at": None},
                "accounts": {"default": {"gauges": {"week": _iso(now + timedelta(days=4, hours=18))},
                                         "just_reset_until": None, "idle_5h_ready": True}},
            },
            "alibabatokenplan": {
                "official_event": None,
                "accounts": {"default": {"gauges": {"month": _iso(now + timedelta(hours=10))},
                                         "just_reset_until": None, "idle_5h_ready": False}},
            },
        },
        "ao_surge": {
            "providers": {"codex": {"target_at": notice, "kind": "advance_notice"}},
            "quota_buckets": {"codex::acc_0123456789ab": {"weekly": week, "monthly": None}},
        },
    }


def _radar_widget_payload(now: datetime = FIXED_NOW) -> dict:
    def gauge(period, period_id, pct, hours=None, days=0):
        row = dict(period=period, period_id=period_id, remaining_pct=pct)
        if hours is not None or days:
            row["resets_at"] = _iso(now + timedelta(hours=hours or 0, days=days))
        return row

    codex_accounts = [
        dict(account_key="acc_0123456789ab", alias="Primary", is_default=True, identity_verified=True, status="ok",
             gauges=[gauge("周", "week", 80, days=5), gauge("日", "day", 60, hours=30)]),
        dict(account_key="acc_fedcba987654", alias="Team", is_default=False, identity_verified=True, status="ok",
             gauges=[gauge("周", "week", 85, days=5)]),
    ]
    return {
        "schema_version": 2,
        "generated_at": _iso(now),
        "channels": [
            dict(id="codex", name="Codex", detected=True, provider="codex", accounts=codex_accounts,
                 account_key="acc_0123456789ab", gauges=codex_accounts[0]["gauges"]),
            dict(id="agy-claude", name="Claude", detected=True,
                 gauges=[gauge("周", "week", 70, days=4, hours=18), gauge("5h", "5h", 100)]),
            dict(id="alibabatokenplan", name="百炼", detected=True, credits={"remaining": 1, "total": 2},
                 gauges=[gauge("月", "month", 75, hours=9)]),
        ],
        "auto_refresh": {"enabled": True},
    }


def _surge_ao_payload(now: datetime = FIXED_NOW) -> dict:
    candidates = [
        dict(model="bailian/deepseek-v4.1-flash", provider="bailian", weight=1.0, used=0, active=0, score=3.0,
             quota_pct=75.0, quota_state="measured", eligible=True, routing_effect="normal", skip_reason=None,
             candidate_key="ao-kimi|bailian/deepseek-v4.1-flash|default", resolved_account="default",
             quota_account_key="default", channel="ao-kimi",
             pacing=dict(state="surplus", score_delta=0.5, boost_preview="bailian/glm-5.4",
                         surge_24h=True, surge_eta_sec=36000)),
        dict(model="kimi-code/k3.1-pro", provider="kimi-code", weight=2.0, used=0, active=0, score=2.0,
             quota_pct=60.0, quota_state="measured", eligible=True, routing_effect="normal", skip_reason=None,
             candidate_key="ao-kimi|kimi-code/k3.1-pro|default", resolved_account="default",
             quota_account_key="default", channel="ao-kimi",
             pacing=dict(state="surplus", boost_preview="MAX", surge_24h=True, surge_eta_sec=86400)),
        dict(model="gemini-helium-xhigh", provider="agy-gemini", weight=3.0, used=1, active=0, score=1.0,
             quota_pct=83.5, quota_state="measured", eligible=True, routing_effect="normal", skip_reason=None,
             candidate_key="ao-agy|gemini-helium-xhigh|default", channel="ao-agy",
             pacing=dict(state="surplus_urgent", surplus_pct=10.0, boost_preview="xhigh")),
        dict(model="gpt-6.3-astra", provider="codex", weight=3.0, used=1, active=0, score=1.0,
             quota_pct=50.0, quota_state="measured", eligible=True, routing_effect="normal", skip_reason=None,
             candidate_key="ao-codex|gpt-6.3-astra|default", channel="ao-codex", pacing=None),
    ]
    preview = [
        dict(step=1, model="bailian/glm-5.4", provider="bailian", quota_pct=75.0, quota_state="measured",
             candidate_key="ao-kimi|bailian/deepseek-v4.1-flash|default", resolved_account="default"),
        dict(step=2, model="gemini-helium-xhigh", provider="agy-gemini", quota_pct=83.5, quota_state="measured",
             candidate_key="ao-agy|gemini-helium-xhigh|default"),
        dict(step=3, model="kimi-code/k3.1-pro", provider="kimi-code", quota_pct=60.0, quota_state="measured",
             candidate_key="ao-kimi|kimi-code/k3.1-pro|default"),
    ]
    return {
        "generated_at": _iso(now),
        "radar_next_boundary_ts": _iso(now + timedelta(hours=1)),
        "watchdog": {"state": "healthy"},
        "rotation": {"role": "worker", "state": "ok", "candidates": candidates, "preview": preview},
        "rotation_roles": {
            "worker": {"role": "worker", "state": "ok", "candidates": candidates, "preview": preview},
            "reviewer": {"role": "reviewer", "state": "ok", "candidates": [candidates[0]], "preview": preview[:1]},
        },
        "auto_refresh": {"enabled": True},
    }


def test_cr013_format_countdown_matches_hud():
    assert tui.format_countdown(0) is None and tui.format_countdown(-3) is None
    assert tui.format_countdown(float("nan")) is None
    assert tui.format_countdown(0.5) == "<1m" and tui.format_countdown(59.9) == "<1m"
    assert (tui.format_countdown(60), tui.format_countdown(2520), tui.format_countdown(3599)) == ("1m", "42m", "59m")
    assert (tui.format_countdown(3600), tui.format_countdown(51720), tui.format_countdown(86399)) == ("1h00m", "14h22m", "23h59m")
    assert (tui.format_countdown(86400), tui.format_countdown(225360)) == ("1d00h", "2d14h")
    assert tui.format_countdown(86400 * 100) is None
    for seconds in (0.5, 59, 60, 3599, 3600, 86399, 86400, 225360):
        text = tui.format_countdown(seconds)
        assert text is not None and len(text) <= 6 and text.isascii(), text


def test_cr013_radar_sidecar_contract(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = _radar_root()
    radar = tui.parse_reset_radar(root, now=FIXED_NOW)
    assert radar is not None and radar.valid_at(FIXED_NOW) and not radar.valid_at(FIXED_NOW + timedelta(minutes=10))
    assert radar.target("codex", "week", "acc_0123456789ab") == FIXED_NOW + timedelta(hours=20)
    assert radar.target("codex", "week", None) == FIXED_NOW + timedelta(days=10)
    assert radar.targets("codex", "acc_0123456789ab") == sorted([
        FIXED_NOW + timedelta(hours=12), FIXED_NOW + timedelta(hours=20)])
    assert radar.targets("codex", None) == [FIXED_NOW + timedelta(hours=12)]
    assert radar.targets("kimi-code", "default") == []
    assert radar.channels["agy-claude"].accounts["default"].idle_5h_ready
    assert radar.channels["codex"].official_event.kind == "advance_notice"
    for mutate in (
        lambda r: r.update(schema_version=2),
        lambda r: r.update(generated_at=_iso(FIXED_NOW + timedelta(seconds=1))),
        lambda r: r.update(expires_at=_iso(FIXED_NOW + timedelta(seconds=7200))),
        lambda r: r.update(expires_at=_iso(FIXED_NOW - timedelta(seconds=1))),
    ):
        broken = _radar_root()
        mutate(broken)
        assert tui.parse_reset_radar(broken, now=FIXED_NOW) is None

    path = tmp_path / "reset-radar.json"
    payload = json.dumps(root).encode()
    path.write_bytes(payload)
    assert tui.read_reset_radar(path, now=FIXED_NOW) is not None
    path.write_bytes(payload + b" " * (tui.RADAR_BYTE_LIMIT - len(payload)))
    assert tui.read_reset_radar(path, now=FIXED_NOW) is not None
    path.write_bytes(payload + b" " * (tui.RADAR_BYTE_LIMIT - len(payload) + 1))
    assert tui.read_reset_radar(path, now=FIXED_NOW) is None
    link = tmp_path / "link.json"
    link.symlink_to(path)
    assert tui.read_reset_radar(link, now=FIXED_NOW) is None
    assert tui.read_reset_radar(tmp_path / "absent.json", now=FIXED_NOW) is None
    monkeypatch.setattr(tui, "i18n", tui.LocaleCatalog())
    monkeypatch.setenv("AI_QUOTA_RESET_RADAR_FILE", str(tmp_path / "absent.json"))
    assert tui.reset_radar_path() == tmp_path / "absent.json"
    monkeypatch.delenv("AI_QUOTA_RESET_RADAR_FILE")
    monkeypatch.setenv("AI_QUOTA_HOME", str(tmp_path))
    assert tui.reset_radar_path() == tmp_path / "reset-radar.json"
    assert tui.reset_radar_signature(tmp_path / "absent.json") is None
    assert tui.reset_radar_signature(path) is not None


def test_cr013_live_countdown_overlay_and_fallback(dashboard_en):
    from rich.cells import cell_len

    widget = tui.parse_v2(_radar_widget_payload(), FIXED_NOW)
    radar = tui.parse_reset_radar(_radar_root(), now=FIXED_NOW)
    live = tui.apply_reset_radar(widget, radar, FIXED_NOW)
    by_id = {c.id: c for c in live.channels}
    codex_week, codex_day = by_id["codex"].gauges
    assert (codex_week.reset_text, codex_week.reset_style) == (
        tui.local_dt(FIXED_NOW + timedelta(days=5)).strftime("%m-%d"), "normal")
    assert codex_week.reset_at == FIXED_NOW + timedelta(days=5)
    assert tui.effective_reset(codex_week, FIXED_NOW) == ("20h00m", "hourly")
    assert tui.effective_reset(codex_day, FIXED_NOW) == ("6h00m", "normal")
    agy_week, agy_5h = by_id["agy-claude"].gauges
    assert tui.effective_reset(agy_week, FIXED_NOW) == ("4d18h", "normal")
    assert tui.effective_reset(agy_5h, FIXED_NOW) == ("Ready" if dashboard_en else "待激活", "muted")
    assert tui.effective_reset(by_id["alibabatokenplan"].gauges[0], FIXED_NOW) == ("10h00m", "hourly")
    assert tui.effective_reset(agy_5h, FIXED_NOW + timedelta(minutes=10)) == (agy_5h.reset_text, "muted")
    assert tui.effective_reset(codex_week, FIXED_NOW + timedelta(hours=21)) == (codex_week.reset_text, "normal")
    plain = tui.apply_reset_radar(widget, None, FIXED_NOW)
    assert all(tui.effective_reset(g, FIXED_NOW) == (g.reset_text, g.reset_style)
               for c in plain.channels for g in c.gauges)
    assert all(g.radar_target_at is None for c in plain.channels for g in c.gauges)
    assert tui.channel_radar_sign(by_id["codex"], FIXED_NOW, narrow=False) == (
        "⚡ 12h00m", tui._tf("官方重置预告：{0}", "12h00m"))
    assert tui.channel_radar_sign(by_id["codex"], FIXED_NOW, narrow=True)[0] == "⚡"
    assert tui.channel_radar_sign(by_id["agy-claude"], FIXED_NOW, narrow=False) == (
        "⚡ 14h00m", tui._tf("重置卡截止：{0}", "14h00m"))
    assert tui.channel_radar_sign(by_id["alibabatokenplan"], FIXED_NOW, narrow=False) is None
    assert tui.channel_radar_sign(by_id["codex"], FIXED_NOW + timedelta(minutes=11), narrow=False) is None
    member = next(a for a in by_id["codex"].accounts if a.key == "acc_fedcba987654")
    assert all(g.radar_target_at is None for g in member.gauges)

    cards = render_to_str(tui.build_cards_grid(live, tui.AOSnapshot(False), 108, now=FIXED_NOW), width=108)
    for text in ("20h00m", "6h00m", "4d18h", "10h00m", "⚡ 12h00m"):
        assert text in cards, cards
    assert "…" not in cards and max(map(cell_len, cards.splitlines())) <= 108
    baseline = render_to_str(tui.build_cards_grid(plain, tui.AOSnapshot(False), 108, now=FIXED_NOW), width=108)
    assert "20h00m" not in baseline and "⚡" not in baseline


@pytest.mark.parametrize("language", ["zh-Hans", "en"])
@pytest.mark.parametrize("with_account", [False, True])
def test_cr013_tab1_surge_compact_table_108_columns(tmp_path, monkeypatch, language, with_account):
    from rich.cells import cell_len

    monkeypatch.setenv("AI_QUOTA_LANG", language)
    monkeypatch.setenv("AI_QUOTA_HOME", str(tmp_path))
    monkeypatch.setattr(tui, "i18n", tui.LocaleCatalog())
    english = language == "en"
    payload = _surge_ao_payload()
    if with_account:
        for row in payload["rotation"]["candidates"]:
            row.update(account_alias="Studio", resolved_account="acc_1", binding_mode="strict")
        payload["rotation_roles"]["worker"]["candidates"] = payload["rotation"]["candidates"]
    ao = tui.parse_ao_snapshot(payload)
    assert ao.candidates[0].pacing.surge_24h and ao.candidates[0].pacing.surge_eta_sec == 36000
    assert ao.candidates[2].pacing.surge_24h is False and ao.candidates[3].pacing is None
    assert ao.radar_next_boundary_ts == FIXED_NOW + timedelta(hours=1)
    assert ao.ao_fetched_at is not None
    assert ao.preview[0].surge_24h and not ao.preview[1].surge_24h and ao.preview[2].surge_24h
    pace = [tui._translate_candidate_pacing(c.pacing) for c in ao.candidates]
    assert pace[0][0] == ("🔥24h ↑Max" if english else "🔥24h ↑升档")
    assert pace[1][0] == ("🔥24h Max" if english else "🔥24h 满配")
    assert "24h" not in pace[2][0] and "xhigh" in pace[2][0]
    for label, style in pace[:2]:
        assert cell_len(label) <= 11 and style != "bright_black"
    assert tui._preview_label(ao.preview[0])[0].startswith("bailian/glm-5.4")
    assert tui._preview_label(ao.preview[1])[0].startswith("gemini-helium-xhigh")

    tab1 = tui._build_tab1_content(ao, "worker")
    assert tab1.renderables[2].padding[1] == 0
    out = render_to_str(tab1, width=108)
    for name in ("gpt-6.3-astra", "bailian/deepseek-v4.1-flash", "gemini-helium-xhigh"):
        line = next(line for line in out.splitlines() if name in line)
        assert "…" not in line and cell_len(line) <= 108, line
    assert ("Next up:" if english else "顺序预览:") in out and "bailian/glm-5.4" in out
    if english:
        assert not re.search("[一-龥…]", out)
    assert ("🔥24h ↑Max" if english else "🔥24h ↑升档") in out
    assert ("🔥24h Max" if english else "🔥24h 满配") in out
    quiet = tui.parse_ao_snapshot({"rotation": {"candidates": [dict(model="plain", provider="codex", eligible=True)],
                                                  "preview": []}})
    assert tui._build_tab1_content(quiet).renderables[2].padding[1] == 1
    accounts = tui.parse_ao_snapshot({"rotation": {"candidates": [
        dict(model="plain", provider="codex", eligible=True, account_alias="Studio", resolved_account="acc_1")]}})
    assert tui._build_tab1_content(accounts).renderables[2].padding[1] == 0


def test_cr013_mask_expired_ao_surge_and_refreshing_preview(dashboard_en):
    ao = replace(tui.parse_ao_snapshot(_surge_ao_payload()), ao_fetched_at=FIXED_NOW)
    radar = tui.parse_reset_radar(_surge_radar_root(), now=FIXED_NOW)
    assert tui.mask_expired_ao_surge(ao, FIXED_NOW, radar=radar) == ao
    late_now = FIXED_NOW + timedelta(seconds=36001)
    late_radar = tui.parse_reset_radar(_surge_radar_root(late_now), now=late_now)
    assert late_radar is not None
    masked = tui.mask_expired_ao_surge(ao, late_now, radar=late_radar)
    first, second, third = masked.candidates[:3]
    assert first.pacing.surge_24h is False and first.pacing.boost_preview is None and first.pacing.surge_eta_sec is None
    assert second.pacing.surge_24h is True and third.pacing == ao.candidates[2].pacing
    refreshing = "Refreshing…" if dashboard_en else "刷新中…"
    assert masked.preview[0].masked and tui._preview_label(masked.preview[0])[0] == refreshing
    assert not masked.preview[1].masked and tui._preview_label(masked.preview[1])[0] == "gemini-helium-xhigh"
    assert masked.next_model == refreshing and masked.next_model_remaining == 75.0
    worker = masked.rotation_roles["worker"]
    assert worker.candidates[0].pacing.surge_24h is False and worker.preview[0].masked
    reviewer = masked.rotation_roles["reviewer"]
    assert reviewer.candidates[0].pacing.surge_24h is False and reviewer.preview[0].masked
    assert "24h" not in tui._translate_candidate_pacing(first.pacing)[0]
    gone = tui.mask_expired_ao_surge(ao, FIXED_NOW, radar=None)
    assert all(c.pacing.surge_24h is False for c in gone.candidates if c.pacing)
    assert [p.masked for p in gone.preview] == [True, False, True]
    passed_root = _surge_radar_root()
    passed_root["ao_surge"]["providers"]["kimi-code"] = {"target_at": _iso(FIXED_NOW - timedelta(seconds=1))}
    passed = tui.mask_expired_ao_surge(ao, FIXED_NOW, radar=tui.parse_reset_radar(passed_root, now=FIXED_NOW))
    assert passed.candidates[0].pacing.surge_24h is True and passed.candidates[1].pacing.surge_24h is False
    expired_radar = tui.mask_expired_ao_surge(ao, FIXED_NOW + timedelta(minutes=11), radar=radar)
    assert all(c.pacing.surge_24h is False for c in expired_radar.candidates if c.pacing)
    fresh = render_to_str(tui._build_tab1_content(ao, "worker"), width=108)
    assert "🔥24h" in fresh and refreshing not in fresh
    stale = render_to_str(tui._build_tab1_content(masked, "worker"), width=108)
    assert "🔥24h ↑" not in stale and refreshing in stale
    assert tui.mask_expired_ao_surge(ao, FIXED_NOW, radar=radar).preview[0].masked is False


def test_cr013_controller_radar_tick_masks_and_bypasses_interval(tmp_path, monkeypatch):
    monkeypatch.setenv("AI_QUOTA_HOME", str(tmp_path))
    monkeypatch.setattr(tui, "i18n", tui.LocaleCatalog())
    monkeypatch.setattr(tui, "datetime", _Clock)  # surge (eta 5s) is still live when the controller starts
    start = datetime.now(timezone.utc)
    payload = _surge_ao_payload(start)
    for pool in payload["rotation_roles"].values():  # shares row dicts with rotation.candidates
        for row in pool["candidates"]:
            if row.get("pacing"):
                row["pacing"]["surge_eta_sec"] = 5
    surge_ao = replace(tui.parse_ao_snapshot(payload), ao_fetched_at=start,
                       radar_next_boundary_ts=start + timedelta(hours=1))
    calls = []

    def fake_load(*args, **kwargs):
        calls.append(1)
        return tui.parse_v2(_radar_widget_payload(start), start), surge_ao

    monkeypatch.setattr(tui, "load_all_data", fake_load)
    _Clock.current = start
    radar_file = tmp_path / "reset-radar.json"
    radar_file.write_text(json.dumps(_surge_radar_root(start)))  # sidecar with live targets at startup
    ctrl = tui.TUIController(tmp_path / "stub", "http://127.0.0.1:1", 30, False)
    ctrl.auto_refresh_enabled = False
    assert ctrl.ao.candidates[0].pacing.surge_24h
    _Clock.current = start + timedelta(seconds=6)  # the cached surge (eta 5s) is now past its eta
    radar_file.write_text(json.dumps(_radar_root(datetime.now(timezone.utc))))
    ctrl.radar_tick()
    assert ctrl.radar is not None and ctrl.take_ao_refresh_request() is True
    assert ctrl.take_ao_refresh_request() is False
    out = render_to_str(ctrl.snapshot_renderable(108), width=108)
    assert "待激活" in out
    assert "🔥24h ↑" not in out and "刷新中…" in out
    # The cached surge (eta 5s) was masked in memory by the tick, without waiting for the 30s interval.
    assert ctrl.ao.candidates[0].pacing.surge_24h is False
    ctrl.radar_tick()
    assert ctrl.take_ao_refresh_request() is False
    radar_file.unlink()
    ctrl.radar_tick()
    assert ctrl.radar is None and ctrl.take_ao_refresh_request() is True
    assert "待激活" not in render_to_str(ctrl.snapshot_renderable(108), width=108)
    ctrl.ao = replace(ctrl.ao, radar_next_boundary_ts=datetime.now(timezone.utc) - timedelta(seconds=1))
    ctrl.radar_tick()
    assert ctrl.take_ao_refresh_request() is True
    ctrl.radar_tick()
    assert ctrl.take_ao_refresh_request() is False
    assert len(calls) == 1  # radar ticks never re-fetch locally; the poller owns the bridge call
    _Clock.current = None


# ---------------------------------------------------------------------------
# Reset radar boundary & re-pull tests
# ---------------------------------------------------------------------------

def _surge_radar_root(now: datetime = FIXED_NOW) -> dict:
    """Radar that carries surge targets for every surging candidate in _surge_ao_payload."""
    root = _radar_root(now)
    root["ao_surge"]["quota_buckets"]["bailian::default"] = {"weekly": _iso(now + timedelta(hours=20)), "monthly": None}
    root["ao_surge"]["providers"]["kimi-code"] = {"target_at": _iso(now + timedelta(hours=20)), "kind": "advance_notice"}
    return root


@pytest.mark.parametrize("eta,accepted", [(None, True), (1, True), (86400, True), (1.0, False),
                                          (True, False), ("1", False), (0, False), (86401, False)])
def test_notice_surge_eta_types(eta, accepted):
    payload = _surge_ao_payload()
    payload["rotation"]["candidates"][0]["pacing"]["surge_eta_sec"] = eta
    pacing = tui.parse_ao_snapshot(payload).candidates[0].pacing
    assert pacing.surge_24h is accepted
    assert pacing.surge_eta_sec == (eta if accepted else None)


def test_untimed_notice_cards_and_preview_at_108_columns(dashboard_en):
    from rich.cells import cell_len

    now = FIXED_NOW
    later = now + timedelta(seconds=3)
    widget = tui.parse_v2(_radar_widget_payload(), now)
    payload = _surge_ao_payload()
    timed = replace(tui.parse_ao_snapshot(payload), ao_fetched_at=later)
    payload["rotation"]["candidates"][0]["pacing"]["surge_eta_sec"] = None
    old = replace(tui.parse_ao_snapshot(payload), ao_fetched_at=now)

    def radar(seconds, weekly=False):
        root = _surge_radar_root()
        if not weekly:
            root["ao_surge"]["quota_buckets"].pop("bailian::default")
        notice = dict(kind="advance_notice_tbd", target_at=None, until_at=_iso(now + timedelta(seconds=seconds)))
        root["ao_surge"]["providers"]["bailian"] = notice
        root["channels"]["codex"]["official_event"] = notice
        return tui.parse_reset_radar(root, now=now)

    long = radar(32 * 3600)
    live = tui.apply_reset_radar(widget, long, now)
    codex = next(c for c in live.channels if c.id == "codex")
    text = "⚡ Soon" if dashboard_en else "⚡ 即将重置"
    detail = "Official reset announced (time TBD)" if dashboard_en else "官方已预告重置（时间待定）"
    assert tui.channel_radar_sign(codex, now) == (text, detail)
    assert tui.channel_radar_sign(codex, now, narrow=True) == ("⚡", detail)
    assert tui.channel_radar_sign(replace(codex, just_reset_until=later), now)[0] == ("Reset" if dashboard_en else "已重置")
    active = tui.mask_expired_ao_surge(old, now, radar=long)
    assert active == old and active.preview[0].surge_24h
    cards = render_to_str(tui.build_cards_grid(live, active, 108, now=now), width=108)
    assert text in cards and "⚡ 32h" not in cards
    out = render_to_str(tui._build_tab1_content(active, "worker"), width=108)
    assert ("Next up:" if dashboard_en else "顺序预览:") in out and "bailian/glm-5.4" in out
    assert max(map(cell_len, (cards + "\n" + out).splitlines())) <= 108
    assert radar(86401).next_boundary(now) == long.expires_at
    short = radar(3, weekly=True)
    assert short.next_boundary(now) == later
    withdrawn = tui.parse_reset_radar(_surge_radar_root(), now=now)
    other = replace(withdrawn, surge_untils={"codex": now + timedelta(hours=20)})
    for sidecar in (short, withdrawn, other, radar(129604, weekly=True)):
        masked = tui.mask_expired_ao_surge(old, later, radar=sidecar)
        assert not masked.candidates[0].pacing.surge_24h and masked.candidates[0].pacing.boost_preview is None
        assert masked.preview[0].masked and all(pool.preview[0].masked for pool in masked.rotation_roles.values())
    payload["rotation"]["candidates"][0]["pacing"].pop("surge_eta_sec")
    assert tui.parse_ao_snapshot(payload).candidates[0].pacing.surge_24h
    assert tui.mask_expired_ao_surge(timed, later, radar=short) == timed
    assert not tui.mask_expired_ao_surge(timed, later, radar=long).candidates[0].pacing.surge_24h


def _keyless_surge_payload() -> dict:
    payload = _surge_ao_payload()
    for row in payload["rotation"]["candidates"]:
        row.pop("candidate_key", None)
    for entry in payload["rotation"]["preview"]:
        entry.pop("candidate_key", None)
    payload["rotation_roles"]["worker"] = dict(payload["rotation"])
    payload["rotation_roles"]["reviewer"]["preview"] = payload["rotation_roles"]["reviewer"]["preview"]
    for entry in payload["rotation_roles"]["reviewer"]["preview"]:
        entry.pop("candidate_key", None)
    return payload


def test_cr013_r1_p0_2_local_radar_boundary_drives_silent_entry_window(tmp_path, monkeypatch):
    monkeypatch.setenv("AI_QUOTA_HOME", str(tmp_path))
    monkeypatch.setattr(tui, "i18n", tui.LocaleCatalog())
    start = datetime.now(timezone.utc).replace(microsecond=0)  # sidecar instants are whole seconds
    root = _radar_root(start)
    root["ao_surge"]["quota_buckets"]["bailian::default"] = {
        "weekly": _iso(start + timedelta(seconds=86401)), "monthly": None}
    payload = _surge_ao_payload(start)
    payload.pop("radar_next_boundary_ts")  # real 13B bridge responses carry no top-level boundary field
    for row in payload["rotation"]["candidates"]:
        if row.get("pacing"):
            row["pacing"].pop("surge_24h", None)
            row["pacing"].pop("surge_eta_sec", None)
    calls = []

    def fake_load(*args, **kwargs):
        calls.append(1)
        return tui.parse_v2(_radar_widget_payload(start), start), tui.parse_ao_snapshot(payload)

    monkeypatch.setattr(tui, "load_all_data", fake_load)
    ctrl = tui.TUIController(tmp_path / "stub", "http://127.0.0.1:1", 30, False)
    ctrl.auto_refresh_enabled = False
    assert ctrl.ao.radar_next_boundary_ts is None
    (tmp_path / "reset-radar.json").write_text(json.dumps(root))
    ctrl.radar_tick(now=start + timedelta(seconds=0.9))
    assert ctrl.take_ao_refresh_request() is True  # sidecar added
    boundary = ctrl.radar.next_boundary(ctrl.radar_mark)
    assert boundary == start + timedelta(seconds=1), boundary  # target enters the 24h window at +1s
    ctrl.radar_tick(now=start + timedelta(seconds=0.95))
    assert ctrl.take_ao_refresh_request() is False
    ctrl.radar_tick(now=start + timedelta(seconds=1.0))
    assert ctrl.take_ao_refresh_request() is True  # 86401s -> 86400s without any file change
    ctrl.radar_tick(now=start + timedelta(seconds=2.0))
    assert ctrl.take_ao_refresh_request() is False
    assert ctrl.radar_mark == start + timedelta(seconds=1.0)
    assert len(calls) == 1
    assert ctrl.radar.next_boundary(start) == start + timedelta(seconds=1)
    assert ctrl.radar.next_boundary(start + timedelta(seconds=1)) == start + timedelta(seconds=600)


def test_cr013_r1_p0_3_early_window_expiry_vs_late_window_response():
    radar_root = _radar_root()
    radar_root["ao_surge"]["quota_buckets"]["bailian::default"] = {
        "weekly": _iso(FIXED_NOW + timedelta(seconds=3)), "monthly": _iso(FIXED_NOW + timedelta(seconds=8))}
    base = tui.parse_ao_snapshot(_surge_ao_payload())
    early = replace(base, ao_fetched_at=FIXED_NOW, candidates=[
        replace(base.candidates[0], pacing=replace(base.candidates[0].pacing, surge_eta_sec=3)),
        *base.candidates[1:]])
    live = lambda now: tui.parse_reset_radar(radar_root, now=now)
    before = tui.mask_expired_ao_surge(early, FIXED_NOW + timedelta(seconds=2.9), radar=live(FIXED_NOW + timedelta(seconds=2.9)))
    assert before.candidates[0].pacing.surge_24h is True and not before.preview[0].masked
    masked = tui.mask_expired_ao_surge(early, FIXED_NOW + timedelta(seconds=3.1), radar=live(FIXED_NOW + timedelta(seconds=3.1)))
    assert masked.candidates[0].pacing.surge_24h is False and masked.preview[0].masked
    late = replace(early, ao_fetched_at=FIXED_NOW + timedelta(seconds=3.5), candidates=[
        replace(base.candidates[0], pacing=replace(base.candidates[0].pacing, surge_eta_sec=5)),
        *base.candidates[1:]])
    fresh = tui.mask_expired_ao_surge(late, FIXED_NOW + timedelta(seconds=3.5), radar=live(FIXED_NOW + timedelta(seconds=3.5)))
    assert fresh.candidates[0].pacing.surge_24h is True and not fresh.preview[0].masked
    assert tui._translate_candidate_pacing(fresh.candidates[0].pacing)[0].endswith("升档")
    again = tui.mask_expired_ao_surge(late, FIXED_NOW + timedelta(seconds=8.1), radar=live(FIXED_NOW + timedelta(seconds=8.1)))
    assert again.candidates[0].pacing.surge_24h is False and again.preview[0].masked
    stale_reply = tui.mask_expired_ao_surge(early, FIXED_NOW + timedelta(seconds=3.6), radar=live(FIXED_NOW + timedelta(seconds=3.6)))
    assert stale_reply.candidates[0].pacing.surge_24h is False  # the old early-window reply never revives


def test_cr013_r1_p1_1_keyless_preview_matches_within_provider_only():
    ao = tui.parse_ao_snapshot(_keyless_surge_payload())
    assert ao.preview[0].surge_24h and ao.preview[2].surge_24h and not ao.preview[1].surge_24h
    assert tui._preview_label(ao.preview[0])[0] == "bailian/glm-5.4"
    gone = tui.mask_expired_ao_surge(ao, FIXED_NOW, radar=None)
    assert gone.preview[0].masked and gone.preview[2].masked and not gone.preview[1].masked
    assert gone.next_model == "刷新中…" and gone.next_model_remaining == 75.0
    assert gone.rotation_roles["worker"].preview[0].masked and gone.rotation_roles["reviewer"].preview[0].masked
    assert gone.candidates[0].pacing.surge_24h is False and gone.candidates[1].pacing.surge_24h is False
    fresh = tui.mask_expired_ao_surge(ao, FIXED_NOW, radar=tui.parse_reset_radar(_surge_radar_root(), now=FIXED_NOW))
    assert not fresh.preview[0].masked and fresh.candidates[0].pacing.surge_24h is True
    # Same bare model name on two providers: only the surging provider's preview is affected.
    rows = [dict(model="dup", provider="alpha", eligible=True, quota_state="measured", quota_pct=50,
                 pacing=dict(state="surplus", boost_preview="dup-max", surge_24h=True, surge_eta_sec=3600)),
            dict(model="dup", provider="beta", eligible=True, quota_state="measured", quota_pct=50)]
    preview = [{"model": "dup", "provider": "beta", "quota_pct": 50}, {"model": "dup-max", "provider": "alpha", "quota_pct": 50}]
    cross = tui.parse_ao_snapshot({"rotation": {"candidates": rows, "preview": preview}})
    assert [e.surge_24h for e in cross.preview] == [False, True]
    masked = tui.mask_expired_ao_surge(cross, FIXED_NOW, radar=None)
    assert [e.masked for e in masked.preview] == [False, True]
    assert masked.candidates[1] is cross.candidates[1]  # the other provider's plain row is untouched
    ambiguous = tui.parse_ao_snapshot({"rotation": {"candidates": rows + [dict(rows[0])], "preview": preview}})
    assert not ambiguous.preview[1].surge_24h  # two identical keyless candidates: no borrowing


def test_cr013_r1_p1_2_recent_reset_event_sign(dashboard_en):
    root = _radar_root()
    root["channels"]["codex"]["official_event"] = {"event_id": "openai:global:2026-12-07", "kind": "recent_reset",
                                                   "target_at": None, "occurred_at": _iso(FIXED_NOW - timedelta(minutes=5))}
    root["channels"]["codex"]["accounts"]["default"]["just_reset_until"] = None
    widget = tui.parse_v2(_radar_widget_payload(), FIXED_NOW)
    channel = tui.apply_reset_radar(widget, tui.parse_reset_radar(root, now=FIXED_NOW), FIXED_NOW).channels[0]
    label = "Reset" if dashboard_en else "已重置"
    assert tui.channel_radar_sign(channel, FIXED_NOW, narrow=False) == (label, label)
    assert tui.channel_radar_sign(channel, FIXED_NOW, narrow=True) == ("⚡", label)
    edge_now = FIXED_NOW + timedelta(hours=6)
    edge = _radar_root(edge_now)
    edge["channels"]["codex"]["official_event"] = dict(root["channels"]["codex"]["official_event"],
                                                       occurred_at=_iso(edge_now - timedelta(hours=6)))
    at_edge = tui.apply_reset_radar(widget, tui.parse_reset_radar(edge, now=edge_now), edge_now).channels[0]
    assert tui.channel_radar_sign(at_edge, edge_now, narrow=False) == (label, label)
    edge["channels"]["codex"]["official_event"]["occurred_at"] = _iso(edge_now - timedelta(hours=6, seconds=1))
    too_old = tui.apply_reset_radar(widget, tui.parse_reset_radar(edge, now=edge_now), edge_now).channels[0]
    assert tui.channel_radar_sign(too_old, edge_now, narrow=False) is None
    future = _radar_root()
    future["channels"]["codex"]["official_event"]["occurred_at"] = _iso(FIXED_NOW + timedelta(minutes=5))
    future["channels"]["codex"]["official_event"]["target_at"] = None
    pending = tui.apply_reset_radar(widget, tui.parse_reset_radar(future, now=FIXED_NOW), FIXED_NOW).channels[0]
    assert tui.channel_radar_sign(pending, FIXED_NOW, narrow=False) is None


def test_cr013_r1_p1_3_fifo_sidecar_is_rejected_without_blocking(tmp_path: Path):
    import os
    import time as _time

    fifo = tmp_path / "reset-radar.json"
    os.mkfifo(fifo, 0o600)
    started = _time.monotonic()
    assert tui.read_reset_radar(fifo, now=FIXED_NOW) is None
    assert _time.monotonic() - started < 1.0
    assert tui.parse_reset_radar({"schema_version": True, "generated_at": _iso(FIXED_NOW), "expires_at": _iso(FIXED_NOW + timedelta(minutes=5))},
                                 now=FIXED_NOW) is None
    valid = _radar_root()
    assert tui.parse_reset_radar(valid, now=FIXED_NOW) is not None
    valid["schema_version"] = True
    assert tui.parse_reset_radar(valid, now=FIXED_NOW) is None
    valid["schema_version"] = 1.0
    assert tui.parse_reset_radar(valid, now=FIXED_NOW) is None


def test_cr013_r1_p1_5_once_applies_radar_projection_and_masking(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AI_QUOTA_HOME", str(tmp_path))
    monkeypatch.setenv("COLUMNS", "108")
    monkeypatch.setattr(tui, "i18n", tui.LocaleCatalog())
    start = datetime.now(timezone.utc)
    root = _surge_radar_root(start)
    root["channels"]["alibabatokenplan"]["accounts"]["default"]["gauges"]["month"] = _iso(start + timedelta(minutes=41, seconds=30))
    snapshot = tmp_path / "quota-snapshot.json"
    snapshot.write_text(json.dumps(_radar_widget_payload(start)))
    surge_ao = replace(tui.parse_ao_snapshot(_surge_ao_payload(start)), ao_fetched_at=start)
    monkeypatch.setattr(tui, "load_pools", lambda *_: None)

    def fake_load(*args, **kwargs):
        return tui.parse_v2(_radar_widget_payload(start), start), surge_ao

    monkeypatch.setattr(tui, "load_all_data", fake_load)
    (tmp_path / "reset-radar.json").write_text(json.dumps(root))
    assert tui.main(["--once", "--compact", "--snapshot", str(snapshot), "--ao-url", "http://127.0.0.1:1"]) == 0
    compact = capsys.readouterr().out
    assert "41m" in compact and "待激活" in compact
    assert tui.main(["--once", "--snapshot", str(snapshot), "--ao-url", "http://127.0.0.1:1"]) == 0
    full = capsys.readouterr().out
    assert "41m" in full and "🔥24h" in full and "bailian/glm-5.4" in full
    (tmp_path / "reset-radar.json").unlink()
    assert tui.main(["--once", "--compact", "--snapshot", str(snapshot), "--ao-url", "http://127.0.0.1:1"]) == 0
    compact = capsys.readouterr().out
    assert "41m" not in compact and "待激活" not in compact
    assert tui.main(["--once", "--snapshot", str(snapshot), "--ao-url", "http://127.0.0.1:1"]) == 0
    full = capsys.readouterr().out
    assert "🔥24h" not in full and "bailian/glm-5.4" not in full and "41m" not in full
    assert "刷新中…" in full


@pytest.mark.parametrize("language", ["zh-Hans", "en"])
@pytest.mark.parametrize("with_account", [False, True])
def test_cr013_r1_followup_full_panel_border_108_columns(tmp_path, monkeypatch, language, with_account):
    from rich.cells import cell_len

    monkeypatch.setenv("AI_QUOTA_LANG", language)
    monkeypatch.setenv("AI_QUOTA_HOME", str(tmp_path))
    monkeypatch.setattr(tui, "i18n", tui.LocaleCatalog())
    english = language == "en"

    def row(model, provider, weight, used, active, score, quota, pacing, **extra):
        base = dict(model=model, provider=provider, weight=weight, used=used, active=active, score=score, quota_pct=quota,
                    quota_state="measured", eligible=True, routing_effect="normal", skip_reason=None,
                    candidate_key=f"ao-{provider}|{model}|default", resolved_account="default", channel=f"ao-{provider}",
                    pacing=pacing)
        base.update(extra)
        if with_account:
            base.update(account_alias="A", binding_mode="strict")
        return base

    max_surge = dict(state="surplus", boost_preview="MAX", surge_24h=True, surge_eta_sec=36000)
    up_surge = dict(state="surplus", boost_preview="bailian/glm-5.4", surge_24h=True, surge_eta_sec=36000)
    rows = [
        row("gpt-6.3-astra", "codex", 3.0, 12, 2, 0.125, 85.0, max_surge, effort="ultra", fast=True),
        row("bailian/deepseek-v4.1-flash", "bailian", 3.0, 12, 2, 0.125, 75.0, up_surge),
        row("gemini-helium-xhigh", "agy-gemini", 1.0, 1, 0, 0.5, 80.0, dict(state="neutral")),
    ]
    preview = [
        dict(step=1, model="gpt-6.3-astra", provider="codex", quota_pct=85.0, quota_state="measured",
             candidate_key="ao-codex|gpt-6.3-astra|default"),
        dict(step=2, model="bailian/glm-5.4", provider="bailian", quota_pct=75.0, quota_state="measured",
             candidate_key="ao-bailian|bailian/deepseek-v4.1-flash|default"),
    ]
    ao = tui.parse_ao_snapshot({"generated_at": _iso(FIXED_NOW), "rotation": {"candidates": rows, "preview": preview},
                                "watchdog": {"state": "healthy"}})
    panel = render_to_str(tui.build_details_panel(ao, 1), width=108)
    lines = panel.splitlines()
    assert all(cell_len(line) <= 108 for line in lines) and "…" not in panel
    table_rows = [line for line in lines if line.startswith("│") and "顺序预览" not in line and "Next up" not in line]
    by_model = {name: next(line for line in table_rows if name in line) for name in
                ("gpt-6.3-astra", "bailian/deepseek-v4.1-flash", "gemini-helium-xhigh")}
    assert "ultra·fast" in by_model["gpt-6.3-astra"]
    assert ("🔥24h Max" if english else "🔥24h 满配") in by_model["gpt-6.3-astra"]
    assert ("🔥24h ↑Max" if english else "🔥24h ↑升档") in by_model["bailian/deepseek-v4.1-flash"]
    assert "24h" not in by_model["gemini-helium-xhigh"]
    preview_line = next(line for line in lines if ("Next up:" if english else "顺序预览:") in line)
    assert "bailian/glm-5.4" in preview_line
    assert sum("bailian/glm-5.4" in line for line in lines) == 1  # full name only in the preview row
    for name in by_model:
        assert sum(name in line for line in table_rows) == 1
    assert tui._build_tab1_content(ao, "worker").renderables[2].padding[1] == 0


# ---------------------------------------------------------------------------
# Reset radar additional edge-case tests
# ---------------------------------------------------------------------------

class _Clock(datetime):
    """Wall clock stand-in for ai_quota_tui: tests move it while a fake bridge request is in flight."""
    current: "datetime | None" = None

    @classmethod
    def now(cls, tz=None):
        moved = cls.current or datetime.now(timezone.utc)
        return moved if tz is None else moved.astimezone(tz)


def _enter_window_payload(now: datetime) -> dict:
    payload = _surge_ao_payload(now)
    payload.pop("radar_next_boundary_ts", None)
    return payload


def test_cr013_r2_p0_2_first_request_crossing_entry_window_refreshes_immediately(tmp_path, monkeypatch):
    monkeypatch.setenv("AI_QUOTA_HOME", str(tmp_path))
    monkeypatch.setattr(tui, "i18n", tui.LocaleCatalog())
    monkeypatch.setattr(tui, "datetime", _Clock)
    t0 = datetime.now(timezone.utc).replace(microsecond=0)
    root = _radar_root(t0)
    root["ao_surge"]["quota_buckets"]["bailian::default"] = {"weekly": _iso(t0 + timedelta(seconds=86401)), "monthly": None}
    (tmp_path / "reset-radar.json").write_text(json.dumps(root))
    outside = _enter_window_payload(t0)
    for row in outside["rotation"]["candidates"]:
        if row.get("pacing"):
            row["pacing"].pop("surge_24h", None)
            row["pacing"].pop("surge_eta_sec", None)
    inside = _surge_ao_payload(t0)  # the bridge recomputed once the target entered its 24h window
    calls = []

    def fake_load(*args, **kwargs):
        calls.append(1)
        started = tui.datetime.now(timezone.utc)
        if len(calls) == 1:
            reply = outside
            _Clock.current = started + timedelta(seconds=1.2)  # response lands past the T0+1s entry point
        else:
            reply = inside
        return tui.parse_v2(_radar_widget_payload(t0), t0), tui.parse_ao_snapshot(reply, fetched_at=started)

    monkeypatch.setattr(tui, "load_all_data", fake_load)
    _Clock.current = t0 + timedelta(seconds=0.05)
    ctrl = tui.TUIController(tmp_path / "stub", "http://127.0.0.1:1", 30.0, False)
    ctrl.auto_refresh_enabled = False
    assert ctrl.ao.radar_next_boundary_ts is None and not ctrl.ao.candidates[0].pacing.surge_24h
    assert ctrl.radar_mark >= t0 + timedelta(seconds=1)  # init advanced the mark past the entry point
    assert ctrl.take_ao_refresh_request() is True  # init already saw the boundary crossed in flight
    ctrl.radar_tick()  # first poll tick: nothing else to request, the bypass above is the one re-pull
    assert ctrl.take_ao_refresh_request() is False
    ctrl.refresh_data()  # auto_poller honours the forced flag without waiting for --interval 30
    assert len(calls) == 2
    out = render_to_str(ctrl.snapshot_renderable(108), width=108)
    assert "🔥24h" in out and "bailian/glm-5.4" in out
    _Clock.current = None


def test_cr013_r2_p0_3_late_early_window_success_never_rewrites_masked_surge(tmp_path, monkeypatch):
    monkeypatch.setenv("AI_QUOTA_HOME", str(tmp_path))
    monkeypatch.setattr(tui, "i18n", tui.LocaleCatalog())
    monkeypatch.setattr(tui, "datetime", _Clock)
    t0 = datetime.now(timezone.utc).replace(microsecond=0)
    root = _radar_root(t0)
    root["ao_surge"]["quota_buckets"]["bailian::default"] = {
        "weekly": _iso(t0 + timedelta(seconds=3)), "monthly": _iso(t0 + timedelta(seconds=8))}
    (tmp_path / "reset-radar.json").write_text(json.dumps(root))
    early_reply = _surge_ao_payload(t0)  # computed by the bridge while the early window was still open
    late_reply = _surge_ao_payload(t0)
    late_reply["rotation"]["candidates"][0]["pacing"]["surge_eta_sec"] = 5
    calls = []

    def fake_load(*args, **kwargs):
        calls.append(1)
        started = tui.datetime.now(timezone.utc)
        if len(calls) == 1:
            reply = early_reply
            _Clock.current = started + timedelta(seconds=1.5)  # late 200 arrives after the early target passed
        elif len(calls) == 2:
            reply = None
        else:
            reply = late_reply
        ao = tui.parse_ao_snapshot(reply, fetched_at=started) if reply else tui.AOSnapshot(online=False)
        return tui.parse_v2(_radar_widget_payload(t0), t0), ao

    monkeypatch.setattr(tui, "load_all_data", fake_load)
    _Clock.current = t0 + timedelta(seconds=2.5)
    ctrl = tui.TUIController(tmp_path / "stub", "http://127.0.0.1:1", 30.0, False)
    ctrl.auto_refresh_enabled = False
    assert len(calls) == 1 and ctrl.ao.ao_fetched_at == t0 + timedelta(seconds=2.5)
    # Response landed at T0+4.0: the early window (T0+3) had already passed; nothing may flash back.
    assert ctrl.ao.candidates[0].pacing.surge_24h is False and ctrl.ao.next_model == "刷新中…"
    assert ctrl.take_ao_refresh_request() is True
    assert "🔥24h" not in render_to_str(ctrl.snapshot_renderable(108), width=108)
    assert "bailian/glm-5.4" not in render_to_str(ctrl.snapshot_renderable(108), width=108)
    ctrl.refresh_data()  # follow-up re-pull fails (503): still nothing to show
    assert len(calls) == 2 and ctrl.ao.online is False
    assert "🔥24h" not in render_to_str(ctrl.snapshot_renderable(108), width=108)
    _Clock.current = t0 + timedelta(seconds=4.5)
    ctrl.refresh_data()  # contrast: a real late-window 200 requested after the boundary continues normally
    assert len(calls) == 3
    assert ctrl.ao.candidates[0].pacing.surge_24h is True and ctrl.ao.ao_fetched_at == t0 + timedelta(seconds=4.5)
    assert "🔥24h" in render_to_str(ctrl.snapshot_renderable(108), width=108)
    _Clock.current = None
    # Decoupled rule: a candidate without eta is still masked when a target passed after the fetch.
    no_eta = replace(tui.parse_ao_snapshot(_surge_ao_payload(t0), fetched_at=t0 + timedelta(seconds=2.9)),
                     candidates=[replace(c, pacing=replace(c.pacing, surge_eta_sec=None) if c.pacing else None)
                                 for c in tui.parse_ao_snapshot(_surge_ao_payload(t0)).candidates])
    radar = tui.parse_reset_radar(root, now=t0 + timedelta(seconds=3.1))
    assert no_eta.candidates[0].pacing.surge_24h is True
    assert tui.mask_expired_ao_surge(no_eta, t0 + timedelta(seconds=3.1), radar=radar).candidates[0].pacing.surge_24h is False


def test_cr013_r2_p0_3_load_all_data_stamps_request_start(tmp_path, monkeypatch):
    monkeypatch.setenv("AI_QUOTA_HOME", str(tmp_path))
    monkeypatch.setattr(tui, "datetime", _Clock)
    t0 = datetime.now(timezone.utc).replace(microsecond=0)
    seen = {}

    def fake_fetch(url, timeout=2.0):
        seen[url] = seen.get(url, 0) + 1
        if url.endswith("/v1/snapshot"):
            _Clock.current = t0 + timedelta(seconds=1.5)  # slow reply
            return _surge_ao_payload(t0)
        return {"ok": True}

    monkeypatch.setattr(tui, "fetch_json_no_proxy", fake_fetch)
    _Clock.current = t0
    _, ao = tui.load_all_data(tmp_path / "stub", "http://127.0.0.1:1")
    assert ao.ao_fetched_at == t0, ao.ao_fetched_at  # request start, not the T0+1.5s arrival
    _Clock.current = None


def test_cr013_r3_p1_1_missing_sidecar_bounds_real_poller(tmp_path, monkeypatch):
    import os
    import pty
    import threading
    import time

    monkeypatch.setenv("AI_QUOTA_HOME", str(tmp_path))
    monkeypatch.setattr(tui, "i18n", tui.LocaleCatalog())
    start = datetime.now(timezone.utc).replace(microsecond=0)
    widget_root = _radar_widget_payload(start)
    widget_root["auto_refresh"]["enabled"] = False
    snapshot = tmp_path / "quota-snapshot.json"
    snapshot.write_text(json.dumps(widget_root))
    payload = _surge_ao_payload(start)
    payload["auto_refresh"]["enabled"] = False
    payload.pop("radar_next_boundary_ts")
    snapshot_calls = []

    def fake_fetch(url, timeout=2.0):
        if url.endswith("/health"):
            return {"ok": True}
        if url.endswith("/v1/snapshot"):
            snapshot_calls.append(url)
            time.sleep(0.025)
            return payload
        return None

    monkeypatch.setattr(tui, "fetch_json_no_proxy", fake_fetch)
    ctrl = tui.TUIController(snapshot, "http://127.0.0.1:1", 30.0, False)
    assert ctrl.auto_refresh_enabled is False and ctrl.widget.auto_refresh_enabled is False
    assert ctrl.ao.candidates[0].pacing.surge_24h is False
    master, slave = pty.openpty()
    stdin = os.fdopen(slave, "rb", buffering=0)
    monkeypatch.setattr(sys, "stdin", stdin)
    timer = threading.Timer(1.5, lambda: os.write(master, b"q"))
    timer.start()
    try:
        result = tui.run_interactive(ctrl, Console(file=StringIO(), width=108))
    finally:
        ctrl.stop_event.set()
        ctrl.wake_event.set()
        timer.cancel()
        timer.join(timeout=1)
        stdin.close()
        os.close(master)
    assert result == 0
    assert 2 <= len(snapshot_calls) <= 4, len(snapshot_calls)
    assert ctrl.ao.candidates[0].pacing.surge_24h is False


def test_cr013_r3_f1_radar_tick_preserves_newer_ao(tmp_path, monkeypatch):
    import threading

    monkeypatch.setenv("AI_QUOTA_HOME", str(tmp_path))
    monkeypatch.setattr(tui, "i18n", tui.LocaleCatalog())
    monkeypatch.setattr(tui, "load_pools", lambda *_: None)
    start = datetime.now(timezone.utc).replace(microsecond=0)
    root = _surge_radar_root(start)
    root["ao_surge"]["quota_buckets"]["bailian::default"] = {
        "weekly": _iso(start + timedelta(seconds=3)), "monthly": _iso(start + timedelta(seconds=8))}
    (tmp_path / "reset-radar.json").write_text(json.dumps(root))
    payload = _surge_ao_payload(start)
    payload["rotation"]["candidates"][0]["pacing"]["surge_eta_sec"] = 3
    old = tui.parse_ao_snapshot(payload, fetched_at=start)

    def fake_load(*args, **kwargs):
        return tui.parse_v2(_radar_widget_payload(start), start), old

    monkeypatch.setattr(tui, "load_all_data", fake_load)
    ctrl = tui.TUIController(tmp_path / "stub", "http://127.0.0.1:1", 30.0, False)
    assert ctrl.ao is old and old.candidates[0].pacing.surge_24h is True
    late = replace(old, ao_fetched_at=start + timedelta(seconds=3.5), next_model="late-window")
    original_mask = tui.mask_expired_ao_surge
    entered = threading.Event()
    release = threading.Event()

    def controlled_mask(ao, now, *, radar=None):
        if ao is old:
            entered.set()
            assert release.wait(timeout=2)
        return original_mask(ao, now, radar=radar)

    monkeypatch.setattr(tui, "mask_expired_ao_surge", controlled_mask)
    errors = []

    def tick():
        try:
            ctrl.radar_tick(now=start + timedelta(seconds=4))
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=tick)
    thread.start()
    assert entered.wait(timeout=2)
    with ctrl.lock:
        ctrl.ao = late
    release.set()
    thread.join(timeout=3)
    assert not thread.is_alive() and not errors
    assert ctrl.ao is late and ctrl.ao.next_model == "late-window"


@pytest.mark.parametrize("reply_order", ["old_bucket", "deleted", "new_bucket"])
def test_cr013_r4_p1_1_sidecar_change_during_request_repairs_reply_order(tmp_path, monkeypatch, reply_order):
    import os
    import pty
    import threading
    import time

    monkeypatch.setenv("AI_QUOTA_HOME", str(tmp_path))
    monkeypatch.setattr(tui, "i18n", tui.LocaleCatalog())
    t0 = datetime.now(timezone.utc).replace(microsecond=0)
    widget_root = _radar_widget_payload(t0)
    widget_root["auto_refresh"]["enabled"] = False
    snapshot = tmp_path / "quota-snapshot.json"
    snapshot.write_text(json.dumps(widget_root))
    radar_file = tmp_path / "reset-radar.json"

    def radar_root(provider: str | None, eta: int) -> dict:
        buckets = {} if provider is None else {
            f"{provider}::default": {"weekly": _iso(t0 + timedelta(seconds=eta)), "monthly": None}}
        return {"schema_version": 1, "generated_at": _iso(t0),
                "expires_at": _iso(t0 + timedelta(minutes=10)), "channels": {},
                "ao_surge": {"providers": {}, "quota_buckets": buckets}}

    def replace_sidecar(root):
        temporary = radar_file.with_suffix(".tmp")
        temporary.write_text(json.dumps(root))
        os.chmod(temporary, 0o600)
        os.replace(temporary, radar_file)

    def ao_payload(provider: str, surge: bool) -> dict:
        if provider == "codex":
            model, upgrade = "gpt-6.3-astra", "astra/ultra+fast"
        else:
            model, upgrade = "bailian/deepseek-v4.1-flash", "bailian/glm-5.4"
        pacing = dict(state="surplus" if surge else "neutral")
        if surge:
            pacing.update(surge_24h=True, surge_eta_sec=36000, boost_preview=upgrade)
        return {"generated_at": _iso(t0), "watchdog": {"state": "healthy"},
                "rotation": {"candidates": [dict(
                    model=model, provider=provider, quota_pct=75.0, quota_state="measured", eligible=True,
                    candidate_key=f"ao-{provider}|{model}|default", resolved_account="default",
                    quota_account_key="default", pacing=pacing)],
                    "preview": [dict(step=1, model=upgrade if surge else model, provider=provider,
                                     quota_pct=75.0, candidate_key=f"ao-{provider}|{model}|default")]},
                "auto_refresh": {"enabled": False}}

    replace_sidecar(radar_root("codex", 86401))
    plain = ao_payload("codex", False)
    old_codex = ao_payload("codex", True)
    new_bailian = ao_payload("bailian", True)
    snapshot_calls = []

    def fake_fetch(url, timeout=2.0):
        if url.endswith("/health"):
            return {"ok": True}
        if not url.endswith("/v1/snapshot"):
            return None
        snapshot_calls.append(time.monotonic())
        call = len(snapshot_calls)
        if call == 1:
            return plain
        if call == 2:
            reply = new_bailian if reply_order == "new_bucket" else old_codex
            time.sleep(0.025)
            if reply_order == "deleted":
                radar_file.unlink()
            else:
                replace_sidecar(radar_root("bailian", 72000))
            return reply
        return plain if reply_order == "deleted" else new_bailian

    monkeypatch.setattr(tui, "fetch_json_no_proxy", fake_fetch)
    ctrl = tui.TUIController(snapshot, "http://127.0.0.1:1", 30.0, False)
    assert len(snapshot_calls) == 1 and ctrl.auto_refresh_enabled is False
    assert ctrl.ao.radar_next_boundary_ts is None
    master, slave = pty.openpty()
    stdin = os.fdopen(slave, "rb", buffering=0)
    monkeypatch.setattr(sys, "stdin", stdin)
    ready = []
    errors = []

    def observe():
        deadline = time.monotonic() + 2.5
        try:
            while time.monotonic() < deadline:
                out = render_to_str(ctrl.snapshot_renderable(108), width=108)
                if reply_order == "deleted":
                    arrived = len(snapshot_calls) >= 3 and "gpt-6.3-astra" in out and "刷新中…" not in out and "🔥24h" not in out
                else:
                    arrived = "bailian/glm-5.4" in out and "🔥24h" in out
                if arrived:
                    ready.append(time.monotonic())
                    return
                time.sleep(0.025)
        except BaseException as exc:
            errors.append(exc)

    observer = threading.Thread(target=observe)
    observer.start()
    timer = threading.Timer(3.5, lambda: os.write(master, b"q"))
    timer.start()
    try:
        result = tui.run_interactive(ctrl, Console(file=StringIO(), width=108))
    finally:
        ctrl.stop_event.set()
        ctrl.wake_event.set()
        timer.cancel()
        timer.join(timeout=1)
        observer.join(timeout=3)
        stdin.close()
        os.close(master)
    assert result == 0 and not errors and not observer.is_alive()
    assert ready, f"new state did not arrive within 2.5s for {reply_order}"
    assert len(snapshot_calls) <= 4, len(snapshot_calls)
    if reply_order != "new_bucket":
        assert len(snapshot_calls) >= 3, "the changed sidecar must trigger one immediate repair pull"
