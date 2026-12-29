from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import sys

import pytest
from rich.console import Console

TUI_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TUI_DIR))

import ai_quota_tui as tui  # noqa: E402


def render_to_str(renderable, width: int = 108) -> str:
    console = Console(width=width, record=True, force_terminal=False)
    console.print(renderable)
    return console.export_text()


@pytest.fixture()
def hud_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    hud = tmp_path / "hud"
    monkeypatch.setenv("AI_QUOTA_HOME", str(hud))
    monkeypatch.setattr(tui.Path, "home", lambda: tmp_path)
    return hud


def test_defaults_and_rows() -> None:
    settings = tui.DaemonSettings()
    assert settings.polling_lanes["fast"]["interval_sec"] == 300.0
    assert settings.polling_lanes["slow"]["interval_sec"] == 600.0
    assert settings.timeouts["antigravity"] == 45.0
    assert settings.retries["antigravity"] == 1
    assert settings.retries["codex"] == 0

    rows = tui.settings_rows()
    assert len(rows) == 23
    assert [r.lane_id for r in rows[:2]] == ["fast", "slow"]
    assert [r.kind for r in rows[2:]] == ["timeout"] * 7 + ["retry"] * 7 + ["proxy"] * 7
    assert rows[16].provider == "codex" and rows[22].provider == "claude-code"
    assert rows[22].range_text == "127.0.0.1:1–65535"
    assert "127.0.0.1:7890" in tui.settings_row_value(settings, rows[22])


def test_render_shows_all_values(hud_home: Path) -> None:
    settings = tui.DaemonSettings()
    settings.polling_lanes["fast"]["interval_sec"] = 240.0
    out = render_to_str(tui.build_settings_renderable(settings, selected=0, status_msg="已保存"))
    for name in ("Codex", "Antigravity", "Kimi", "百炼", "MiniMax", "WorkBuddy"):
        assert name in out
    assert "快通道周期" in out
    assert "慢通道周期" in out
    assert "当前: Antigravity" in out
    assert "通道" in out
    assert "[l/空格]" in out
    assert "4 分钟（240s）" in out
    assert "45s" in out
    assert "1 次" in out
    assert "已保存" in out
    assert "恢复默认" in out


def test_footer_lists_settings_shortcut() -> None:
    widget = tui.WidgetSnapshot(
        generated_at=None,
        channels=[],
        auto_refresh_enabled=None,
    )
    ao = tui.AOSnapshot(online=False)
    out = render_to_str(tui.build_renderable(widget, ao, compact=True, term_width=108))
    assert "[s]" in out
    assert "采集设置" in out


def test_step_values_and_clamping() -> None:
    settings = tui.DaemonSettings()
    rows = tui.settings_rows()
    by_key = {(r.lane_id or r.kind, r.provider): r for r in rows}

    assert tui.step_settings_value(settings, by_key[("fast", None)], 1) is True
    assert settings.polling_lanes["fast"]["interval_sec"] == 360.0
    assert tui.step_settings_value(settings, by_key[("slow", None)], -1) is True
    assert settings.polling_lanes["slow"]["interval_sec"] == 540.0
    assert tui.step_settings_value(settings, by_key[("timeout", "antigravity")], 1) is True
    assert settings.timeouts["antigravity"] == 50.0
    assert tui.step_settings_value(settings, by_key[("retry", "antigravity")], -1) is True
    assert settings.retries["antigravity"] == 0

    for _ in range(100):
        tui.step_settings_value(settings, by_key[("fast", None)], -1)
    assert settings.polling_lanes["fast"]["interval_sec"] == 60.0
    for _ in range(200):
        tui.step_settings_value(settings, by_key[("slow", None)], 1)
    assert settings.polling_lanes["slow"]["interval_sec"] == 7200.0
    for _ in range(100):
        tui.step_settings_value(settings, by_key[("timeout", "codex")], 1)
    assert settings.timeouts["codex"] == 180.0
    for _ in range(100):
        tui.step_settings_value(settings, by_key[("timeout", "codex")], -1)
    assert settings.timeouts["codex"] == 5.0
    for _ in range(10):
        tui.step_settings_value(settings, by_key[("retry", "kimi")], 1)
    assert settings.retries["kimi"] == 3

    # A clamped step reports "unchanged" so the UI does not rewrite the file.
    assert tui.step_settings_value(settings, by_key[("retry", "kimi")], 1) is False


def test_save_is_atomic_private_and_preserves_unknown_keys(hud_home: Path) -> None:
    path = tui.daemon_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "future_flag": {"keep": True},
                "provider_timeouts": {"codex": 20.0, "future-provider": 12.0},
                "provider_retries": {"codex": 2, "future-provider": 1},
            }
        ),
        encoding="utf-8",
    )

    settings = tui.load_daemon_settings()
    assert settings.timeouts["codex"] == 20.0
    assert settings.retries["codex"] == 2

    settings.polling_lanes["fast"]["interval_sec"] = 240.0
    tui.save_daemon_settings(settings)

    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    lock = path.with_name(tui.DAEMON_CONFIG_LOCK_FILENAME)
    assert stat.S_IMODE(lock.stat().st_mode) == 0o600
    assert not list(path.parent.glob(".*.tmp"))

    doc = json.loads(path.read_text(encoding="utf-8"))
    assert doc["future_flag"] == {"keep": True}
    assert doc["provider_timeouts"]["future-provider"] == 12.0
    assert doc["provider_retries"]["future-provider"] == 1
    assert doc["fast_interval_sec"] == 240.0
    assert doc["version"] == 1


def test_load_falls_back_on_corrupt_file_and_save_refuses(hud_home: Path) -> None:
    path = tui.daemon_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")

    settings = tui.load_daemon_settings()
    assert settings == tui.DaemonSettings()

    with pytest.raises(tui.DaemonConfigError):
        tui.save_daemon_settings(settings)
    assert path.read_text(encoding="utf-8") == "{not json"


def test_load_tolerates_out_of_range_values(hud_home: Path) -> None:
    path = tui.daemon_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "fast_interval_sec": 5,
                "slow_interval_sec": "soon",
                "provider_timeouts": {"codex": 9999, "agy": 60},
                "provider_retries": {"codex": 99, "kimi": 2},
            }
        ),
        encoding="utf-8",
    )
    settings = tui.load_daemon_settings()
    assert settings.polling_lanes["fast"]["interval_sec"] == 300.0
    assert settings.polling_lanes["slow"]["interval_sec"] == 600.0
    assert settings.timeouts["codex"] == 15.0
    assert settings.timeouts["antigravity"] == 60.0
    assert settings.retries["codex"] == 0
    assert settings.retries["kimi"] == 2


def test_save_rejects_out_of_range_values(hud_home: Path) -> None:
    settings = tui.DaemonSettings()
    settings.polling_lanes["fast"]["interval_sec"] = 10.0
    with pytest.raises(tui.DaemonConfigError):
        tui.save_daemon_settings(settings)
    settings = tui.DaemonSettings()
    settings.timeouts["codex"] = 1000.0
    with pytest.raises(tui.DaemonConfigError):
        tui.save_daemon_settings(settings)
    settings = tui.DaemonSettings()
    settings.retries["codex"] = 9
    with pytest.raises(tui.DaemonConfigError):
        tui.save_daemon_settings(settings)
    assert not tui.daemon_config_path().exists()


def test_controller_settings_flow(hud_home: Path, tmp_path: Path) -> None:
    ctrl = tui.TUIController(tmp_path / "snap.json", "http://127.0.0.1:1", 2.0, False)
    assert ctrl.settings_open is False

    assert ctrl.handle_key("s") is True
    assert ctrl.settings_open is True
    assert ctrl.handle_key("q") is True  # q closes the panel instead of quitting
    assert ctrl.settings_open is False

    ctrl.handle_key("s")
    assert ctrl.handle_key("DOWN") is True
    assert ctrl.settings_row == 1
    assert ctrl.handle_key("j") is True
    assert ctrl.settings_row == 2
    assert ctrl.handle_key("k") is True
    assert ctrl.settings_row == 1
    assert ctrl.handle_key("UP") is True
    assert ctrl.settings_row == 0

    # fast interval row: +1 minute, saved immediately
    assert ctrl.handle_key("+") is True
    assert ctrl.settings.polling_lanes["fast"]["interval_sec"] == 360.0
    assert ctrl.settings_status == tui.SETTINGS_SAVED_HINT
    assert ctrl.handle_key("-") is True
    assert ctrl.settings.polling_lanes["fast"]["interval_sec"] == 300.0

    # move to the antigravity timeout row and step by 5 seconds
    rows = tui.settings_rows()
    target = next(i for i, r in enumerate(rows) if r.kind == "timeout" and r.provider == "antigravity")
    ctrl.settings_row = target
    ctrl.handle_key("]")
    assert ctrl.settings.timeouts["antigravity"] == 50.0
    ctrl.handle_key("[")
    assert ctrl.settings.timeouts["antigravity"] == 45.0

    path = tui.daemon_config_path()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert doc["fast_interval_sec"] == 300.0
    assert doc["provider_timeouts"]["antigravity"] == 45.0

    # restore defaults with r and 0
    ctrl.settings_row = 0
    ctrl.handle_key("+")
    assert ctrl.settings.polling_lanes["fast"]["interval_sec"] == 360.0
    ctrl.handle_key("r")
    assert ctrl.settings.polling_lanes["fast"]["interval_sec"] == 300.0
    assert ctrl.settings.timeouts["antigravity"] == 45.0
    assert ctrl.settings.retries["antigravity"] == 1
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert doc["fast_interval_sec"] == 300.0

    ctrl.handle_key("0")
    assert ctrl.settings == tui.DaemonSettings()

    rendered = render_to_str(ctrl.snapshot_renderable(108))
    assert "采集设置" in rendered

    assert ctrl.handle_key("ESC") is True
    assert ctrl.settings_open is False
    rendered_main = render_to_str(ctrl.snapshot_renderable(108))
    assert "采集设置" in rendered_main  # footer shortcut stays visible


def test_controller_settings_reload_and_corrupt_protection(hud_home: Path, tmp_path: Path) -> None:
    path = tui.daemon_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"fast_interval_sec": 120}), encoding="utf-8")

    ctrl = tui.TUIController(tmp_path / "snap.json", "http://127.0.0.1:1", 2.0, False)
    ctrl.handle_key("s")
    assert ctrl.settings.polling_lanes["fast"]["interval_sec"] == 120.0

    path.write_text("{broken", encoding="utf-8")
    ctrl.handle_key("+")
    assert ctrl.settings_error is not None
    assert path.read_text(encoding="utf-8") == "{broken"

    ctrl.handle_key("s")  # close
    ctrl.handle_key("s")  # reopening must still warn while the file is corrupt
    assert ctrl.settings_error is not None
    assert ctrl.settings.polling_lanes["fast"]["interval_sec"] == 300.0


@pytest.mark.parametrize("kind", ["symlink", "directory", "fifo", "oversize", "", "[]",
                                  '{"proxy":null}', '{"proxy":[]}', '{"proxy":1}'])
def test_w1_protects_original_on_save_and_reset(hud_home, kind):
    path = tui.daemon_config_path()
    path.parent.mkdir()
    if kind == "symlink":
        target = hud_home / "valid"
        target.write_text('{"fast_interval_sec":120}')
        path.symlink_to(target)
    elif kind == "directory":
        path.mkdir()
    elif kind == "fifo":
        os.mkfifo(path)
    else:
        path.write_text("{}" + " " * 262143 if kind == "oversize" else kind)
    original = path.lstat()
    content = path.read_bytes() if stat.S_ISREG(original.st_mode) else None
    settings = tui.load_daemon_settings()
    assert settings == tui.DaemonSettings()
    for reset in (False, True):
        with pytest.raises(tui.DaemonConfigError):
            tui.save_daemon_settings(settings, reset=reset)
        after = path.lstat()
        assert (after.st_ino, after.st_mode, after.st_size) == (original.st_ino, original.st_mode, original.st_size)
        if content is not None:
            assert path.read_bytes() == content


def test_proxy_explicit_ports_before_default(hud_home):
    path = tui.daemon_config_path()
    hud_home.mkdir()
    path.write_text('{"proxy":{"antigravity":{"enabled":false},"agy":{"enabled":false,"port":8901},'
                    '"agy-claude":{"enabled":false,"port":8900}}}')
    settings = tui.load_daemon_settings()
    assert settings.warning and settings.proxy["antigravity"] == tui.ProviderProxy(False, 8900)
    path.write_text('{"proxy":{" ANTIGRAVITY ":{"enabled":false,"port":8901},"agy":{"enabled":false,"port":1}}}')
    assert tui.load_daemon_settings().proxy["antigravity"] == tui.ProviderProxy(False, 8901)


def test_proxy_write_size_limit(hud_home):
    path = tui.daemon_config_path()
    hud_home.mkdir()
    original = json.dumps({"future": "x" * (262144 - len('{"future": ""}'))}).encode()
    path.write_bytes(original)
    settings = tui.load_daemon_settings()
    assert settings.warning is None
    with pytest.raises(tui.DaemonConfigError):
        tui.save_daemon_settings(settings)
    assert path.read_bytes() == original


def test_proxy_alias_groups_and_extensions(hud_home):
    path = tui.daemon_config_path()
    hud_home.mkdir()
    pairs = [(" AGY ", dict(enabled=True, port=7892, future=1, Auth="discard")),
             ("agy-claude", dict(enabled=True, port=7892, extra=2)),
             ("claude-code", dict(enabled=True)), (" HOST ", 1),
             ("offline", dict(enabled=True, port=65535, mode="next", URL=1, socks=2))]
    for entries in (pairs, reversed(pairs)):
        path.write_text(json.dumps(dict(proxy=dict(entries))))
        settings = tui.load_daemon_settings()
        settings.polling_lanes["fast"]["interval_sec"] = 360
        tui.save_daemon_settings(settings)
        proxy = json.loads(path.read_bytes())["proxy"]
        assert not {" AGY ", "agy-claude", " HOST "} & proxy.keys()
        assert proxy["antigravity"] == dict(enabled=True, port=7892, future=1, extra=2)
        assert proxy["claude-code"] == dict(enabled=True, port=7890)
        assert proxy["offline"] == dict(enabled=True, port=65535, mode="next")
        assert settings.proxy["antigravity"] == tui.ProviderProxy(True, 7892)
        assert settings.proxy["claude-code"] == tui.ProviderProxy(True, 7890)
        path.write_text(json.dumps(dict(proxy={"kimi": dict(enabled=True, port=1)})))
        settings.proxy["claude-code"] = tui.ProviderProxy(True, 7894)
        tui.save_daemon_settings(settings, confirmed_ids={"claude-code"})
        latest = tui.load_daemon_settings()
        assert latest.proxy["kimi"] == tui.ProviderProxy(True, 1)
        assert latest.proxy["claude-code"] == tui.ProviderProxy(True, 7894)


@pytest.mark.parametrize("bad", [" Enabled ", "port", "providers", "reset_radar", "bad id", "_a", "a" * 49])
def test_proxy_w2_only_reset_preserves_valid_offline(hud_home, bad):
    path = tui.daemon_config_path()
    hud_home.mkdir()
    path.write_text(json.dumps(dict(proxy={bad: {}, "codex": dict(enabled=True, port=8888),
                                          "future": dict(enabled=False, extension=3), "broken": []})))
    original = path.read_bytes()
    settings = tui.load_daemon_settings()
    with pytest.raises(tui.DaemonConfigError):
        tui.save_daemon_settings(settings)
    assert path.read_bytes() == original
    ctrl = tui.TUIController(hud_home / "snap", "http://127.0.0.1:1", 2, False)
    ctrl.open_settings()
    assert ctrl.settings_error
    ctrl.handle_key("r")
    proxy = json.loads(path.read_bytes())["proxy"]
    assert proxy.pop("future") == dict(enabled=False, extension=3)
    assert set(proxy) == set(settings.timeouts)
    assert all(v == dict(enabled=False, port=7890) for v in proxy.values())


@pytest.mark.parametrize("other", [dict(enabled=False, port=7892), dict(enabled=True, port=7893),
                                   dict(enabled=1), {}, [], None])
def test_proxy_w3_alias_conflicts_require_confirmation_in_both_orders(hud_home, other):
    path = tui.daemon_config_path()
    hud_home.mkdir()
    stale = tui.load_daemon_settings()
    pairs = [("antigravity", dict(enabled=True, port=7892)), (" AGY-GEMINI ", other)]
    for entries in (pairs, reversed(pairs)):
        path.write_text(json.dumps(dict(proxy=dict(entries))))
        original = path.read_bytes()
        with pytest.raises(tui.DaemonConfigError):
            tui.save_daemon_settings(stale)
        assert path.read_bytes() == original
        settings = tui.load_daemon_settings()
        assert settings.warning
        settings.proxy["antigravity"] = tui.ProviderProxy(True, 7891)
        tui.save_daemon_settings(settings, confirmed_ids={"antigravity"})
        saved = json.loads(path.read_bytes())["proxy"]
        assert " AGY-GEMINI " not in saved and saved["antigravity"] == dict(enabled=True, port=7891)


@pytest.mark.parametrize("port", [True, 7890.0, "7890", 0, 65536, None])
def test_proxy_w3_strict_port_and_all_confirmed(hud_home, port):
    path = tui.daemon_config_path()
    hud_home.mkdir()
    path.write_text(json.dumps(dict(proxy={"codex": dict(enabled=False, port=port),
                                          "kimi": dict(enabled=True, port=port),
                                          "agy": dict(enabled=False, port=1),
                                          "antigravity": dict(enabled=False, port=7892)})))
    settings = tui.load_daemon_settings()
    with pytest.raises(tui.DaemonConfigError):
        tui.save_daemon_settings(settings)
    assert settings.proxy["codex"] == tui.ProviderProxy(False, 7890)
    assert settings.proxy["antigravity"] == tui.ProviderProxy(False, 7892)
    settings.proxy["kimi"] = tui.ProviderProxy(True, 7890)
    with pytest.raises(tui.DaemonConfigError):
        tui.save_daemon_settings(settings, confirmed_ids={"codex", "kimi"})
    tui.save_daemon_settings(settings, confirmed_ids={"codex", "kimi", "antigravity"})
    saved = json.loads(path.read_bytes())["proxy"]
    assert saved["codex"] == dict(enabled=False, port=7890) and type(saved["codex"]["port"]) is int
    assert saved["kimi"] == dict(enabled=True, port=7890) and "agy" not in saved
    settings.proxy["kimi"] = tui.ProviderProxy(True, port)
    with pytest.raises(tui.DaemonConfigError):
        tui.save_daemon_settings(settings, confirmed_ids={"kimi"})
    tui.save_daemon_settings(settings, reset=True)
    assert tui.load_daemon_settings().proxy["kimi"] == tui.ProviderProxy(False, 7890)


def test_proxy_refuses_forbidden_write_targets(hud_home):
    for key in ("host", " URL ", "socks", "AUTH", "port", "bad id"):
        settings = tui.DaemonSettings()
        settings.proxy[key] = tui.ProviderProxy(True, 1)
        with pytest.raises(tui.DaemonConfigError):
            tui.save_daemon_settings(settings, confirmed_ids={key})
    assert not tui.daemon_config_path().exists()


def test_system_proxy_parser():
    http = "  HTTPEnable : 1\n HTTPProxy : localhost\n HTTPPort : 1\n"
    https = "HTTPSEnable : 1\nHTTPSProxy : 127.0.0.1\nHTTPSPort : 65535"
    assert tui.parse_system_proxy_port(http + https) == 65535
    assert tui.parse_system_proxy_port(http + https.replace("65535", "65536")) == 1
    for bad in ("0", "-1", "65536", "7890.0", "true", "７８９０", "+7890", "7890xyz"):
        assert tui.parse_system_proxy_port(https.replace("65535", bad)) is None
    for bad in (http.replace("localhost", "proxy.example"), http.replace("localhost", "::1"),
                http.replace("Enable : 1", "Enable : 0"), http.replace("HTTP", "SOCKS"),
                "ProxyAutoConfigEnable : 1\nProxyAutoConfigURLString : http://localhost:7892"):
        assert tui.parse_system_proxy_port(bad) is None


def test_proxy_draft_confirmation_and_discard(hud_home, monkeypatch):
    import subprocess

    ctrl = tui.TUIController(hud_home / "snap", "http://127.0.0.1:1", 2, False)
    ctrl.open_settings()
    path = tui.daemon_config_path()
    calls = []

    def probe(args, **kwargs):
        calls.append((args, kwargs["timeout"]))
        return subprocess.CompletedProcess(args, 0, "HTTPEnable : 1\nHTTPProxy : localhost\nHTTPPort : 7892")

    monkeypatch.setattr(subprocess, "run", probe)
    ctrl.handle_key("p")
    assert not calls and ctrl.settings_status and not path.exists()
    ctrl.handle_key("UP")
    ctrl.handle_key("p")
    assert calls == [(["/usr/sbin/scutil", "--proxy"], 2)]
    assert ctrl.port_draft == ("claude-code", "7892") and not path.exists()
    assert ctrl.settings.proxy["claude-code"] == tui.ProviderProxy()
    screen = render_to_str(ctrl.snapshot_renderable(108))
    assert "127.0.0.1:7892" in screen
    assert "[Enter] 确认" in screen and "[p] 读取系统代理" in screen
    ctrl.handle_key("ENTER")
    assert ctrl.port_draft is None
    assert tui.load_daemon_settings().proxy["claude-code"] == tui.ProviderProxy(False, 7892)
    previous = path.read_bytes()
    for key in ("0", "\r", "\x7f", "6", "5", "5", "3", "6", "\n"):
        ctrl.handle_key(key)
    assert ctrl.settings_error and path.read_bytes() == previous
    for key in ("\b", "BACKSPACE", "UP", "DOWN"):
        ctrl.handle_key(key)
    assert ctrl.port_draft is None and path.read_bytes() == previous
    for action, expected in [("l", (True, 7892)), ("+", (True, 7893)), ("-", (True, 7892)), (" ", (False, 7892))]:
        ctrl.handle_key("9")
        ctrl.handle_key(action)
        assert ctrl.port_draft is None
        assert tui.load_daemon_settings().proxy["claude-code"] == tui.ProviderProxy(*expected)
    for key in ("1", "0", "\b", "2", "\n"):
        ctrl.handle_key(key)
    assert tui.load_daemon_settings().proxy["claude-code"] == tui.ProviderProxy(False, 12)
    ctrl.handle_key("p")
    ctrl.handle_key("s")
    assert ctrl.port_draft is None and tui.load_daemon_settings().proxy["claude-code"].port == 12
    ctrl.open_settings()
    ctrl.handle_key("UP")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, ""))
    previous = path.read_bytes()
    ctrl.handle_key("p")
    assert ctrl.settings_status and ctrl.port_draft is None and path.read_bytes() == previous


def test_proxy_w3_same_value_enter_and_multiple_repairs(hud_home):
    hud_home.mkdir()
    path = tui.daemon_config_path()
    path.write_text('{"proxy":{"codex":{"enabled":false,"port":"7890"},"agy":null}}')
    original = path.read_bytes()
    ctrl = tui.TUIController(hud_home / "snap", "http://127.0.0.1:1", 2, False)
    ctrl.open_settings()
    assert ctrl.settings_error and "codex" in ctrl.settings_error
    ctrl.handle_key("+")
    assert path.read_bytes() == original
    ctrl.settings_row = 16
    for key in (*"7890", "\r"):
        ctrl.handle_key(key)
    assert ctrl.settings_error and "antigravity" in ctrl.settings_error and path.read_bytes() == original
    for key in ("DOWN", *"7891", "ENTER"):
        ctrl.handle_key(key)
    assert not ctrl.settings_error and not ctrl.confirmed_ids and ctrl.port_draft is None
    saved = json.loads(path.read_bytes())
    assert saved["proxy"]["codex"] == dict(enabled=False, port=7890)
    assert saved["proxy"]["antigravity"] == dict(enabled=True, port=7891) and "agy" not in saved["proxy"]
    assert saved["fast_interval_sec"] == 300


def test_dynamic_seventh_provider_and_lane_toggle(hud_home: Path, tmp_path: Path) -> None:
    snap_path = tmp_path / "snap.json"
    snap_path.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "generated_at": "2026-12-17T12:00:00Z",
                "auto_refresh": {"enabled": True, "screen_locked": False},
                "provider_registry": [
                    {
                        "id": "codex",
                        "display_name": "Codex",
                        "channel_ids": ["codex"],
                        "default_lane": "fast",
                        "default_timeout": 15,
                        "default_retries": 0,
                        "detected": True,
                    },
                    {
                        "id": "antigravity",
                        "display_name": "Antigravity",
                        "channel_ids": ["agy-gemini", "agy-claude"],
                        "default_lane": "slow",
                        "default_timeout": 45,
                        "default_retries": 1,
                        "detected": True,
                    },
                    {
                        "id": "cursor",
                        "display_name": "Cursor",
                        "channel_ids": ["cursor"],
                        "default_lane": "fast",
                        "default_timeout": 22,
                        "default_retries": 2,
                        "detected": True,
                    },
                ],
                "channels": [],
            }
        ),
        encoding="utf-8",
    )

    ctrl = tui.TUIController(snap_path, "http://127.0.0.1:1", 2.0, False)
    ctrl.handle_key("s")
    assert [m.id for m in ctrl.settings_providers] == ["codex", "antigravity", "cursor"]
    assert ctrl.settings.timeouts["cursor"] == 22.0
    assert ctrl.settings.retries["cursor"] == 2
    assert ctrl.settings.lanes["cursor"] == "fast"

    rows = tui.settings_rows(ctrl.settings_providers)
    cursor_row = next(i for i, r in enumerate(rows) if r.kind == "timeout" and r.provider == "cursor")
    ctrl.settings_row = cursor_row

    # Press 'l' to toggle cursor from fast -> slow
    assert ctrl.handle_key("l") is True
    assert ctrl.settings.lanes["cursor"] == "slow"
    assert ctrl.settings_status == tui.SETTINGS_SAVED_HINT

    rendered = render_to_str(ctrl.snapshot_renderable(108))
    assert "Cursor 超时" in rendered
    assert "22s" in rendered
    assert "Antigravity · Cursor" in rendered

    doc = json.loads(tui.daemon_config_path().read_text(encoding="utf-8"))
    assert doc["provider_lanes"]["cursor"] == "slow"
    assert doc["provider_timeouts"]["cursor"] == 22.0
    assert doc["provider_retries"]["cursor"] == 2

    # Press space to toggle cursor back slow -> fast
    assert ctrl.handle_key(" ") is True
    assert ctrl.settings.lanes["cursor"] == "fast"
    doc2 = json.loads(tui.daemon_config_path().read_text(encoding="utf-8"))
    assert doc2["provider_lanes"]["cursor"] == "fast"

    # Toggle to slow, then reset with 'r'
    ctrl.handle_key("l")
    assert ctrl.settings.lanes["cursor"] == "slow"
    ctrl.handle_key("r")
    assert ctrl.settings.lanes["cursor"] == "fast"
    assert ctrl.settings.lanes["antigravity"] == "slow"


def test_invalid_provider_lane_rejected_and_tolerated(hud_home: Path) -> None:
    settings = tui.DaemonSettings()
    settings.lanes["codex"] = "turbo"
    with pytest.raises(tui.DaemonConfigError):
        tui.save_daemon_settings(settings)

    path = tui.daemon_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "provider_lanes": {"codex": "turbo", "bailian": "slow", "agy": "fast"},
            }
        ),
        encoding="utf-8",
    )
    loaded = tui.load_daemon_settings()
    assert loaded.lanes["codex"] == "fast"
    assert loaded.lanes["alibabatokenplan"] == "slow"
    assert loaded.lanes["antigravity"] == "fast"


def test_custom_settings_stale_merge_and_reset(hud_home, tmp_path):
    path = tui.daemon_config_path()
    path.parent.mkdir(parents=True)
    rows = [dict(id=f"x{i}", name=f"计划{i}", interval_sec=65.25+i, extra=i) for i in range(20)]
    doc = dict(polling_lanes=rows, provider_lanes={"codex":"x18", "offline":"x5", "gone":"slow"},
               provider_timeouts={"antigravity":72, "agy":55, "offline":44})
    path.write_text(json.dumps(doc))
    ctrl = tui.TUIController(tmp_path / "snap", "http://127.0.0.1:1", 2, False)
    ctrl.handle_key("s")
    assert ctrl.settings.timeouts["antigravity"] == 72
    ctrl.settings_row = 19
    assert "计划19" in render_to_str(ctrl.snapshot_renderable(108))
    ctrl.handle_key("+")
    rows[19]["interval_sec"] = 120
    assert json.loads(path.read_text())["polling_lanes"] == rows
    ctrl.handle_key("DOWN")
    ctrl.handle_key("l")
    assert ctrl.settings.lanes["codex"] == "x19"
    stale = tui.load_daemon_settings()
    doc = json.loads(path.read_text())
    assert "agy" not in doc["provider_timeouts"]
    doc["polling_lanes"].pop()
    doc["provider_lanes"]["codex"] = "x3"
    path.write_text(json.dumps(doc))
    ctrl.handle_key("+")
    saved = json.loads(path.read_text())
    assert saved["polling_lanes"] == rows[:-1] and saved["provider_lanes"]["codex"] == "x3"
    assert saved["provider_timeouts"]["codex"] == 20
    stale.lanes["kimi"] = "x19"
    with pytest.raises(tui.DaemonConfigError):
        tui.save_daemon_settings(stale)
    assert json.loads(path.read_text()) == saved
    ctrl.handle_key("0")
    ctrl.handle_key("+")
    saved = json.loads(path.read_text())
    assert [r["id"] for r in saved["polling_lanes"]] == ["fast", "slow"]
    assert saved["provider_lanes"]["offline"] == "fast" and saved["provider_lanes"]["gone"] == "slow"
    assert saved["provider_timeouts"]["offline"] == 44


def test_locale_preferences(hud_home, monkeypatch):
    monkeypatch.delenv("AI_QUOTA_LANG")
    catalog = tui.LocaleCatalog()
    prefs = hud_home / "ui-preferences.json"
    assert not prefs.exists()
    catalog.select("en")
    assert catalog.selection == catalog.code == "en"
    assert stat.S_IMODE(hud_home.stat().st_mode) == 0o700
    assert stat.S_IMODE(prefs.stat().st_mode) == 0o600
    prefs.write_text(json.dumps(dict(version=1, language="en", extra={"key": 2})))
    old = prefs.stat().st_ino
    catalog.select("system")
    doc = json.loads(prefs.read_bytes())
    assert doc["language"] == "system" and doc["extra"] == {"key": 2}
    assert doc["updated_at"].endswith("Z") and old != prefs.stat().st_ino
    catalog.select("zh-Hans")
    for raw in (b"{}", b"{", b"[]", b'{"version":true,"language":"en"}',
                b'{"version":1.0,"language":"en"}', b'{"version":1,"language":"??"}',
                b'{"version":1,"language":"system"}'.ljust(65537)):
        prefs.write_bytes(raw)
        with pytest.raises(ValueError, match="ui-preferences.json 无法解析，请修复或删除后重试"):
            catalog.select("en")
        assert prefs.read_bytes() == raw and catalog.selection == "zh-Hans"
    prefix = b'{"version":1,"language":"zh-Hans","extra":"'
    raw = prefix.ljust(65534, b"x") + b'"}'
    prefs.write_bytes(raw)
    with pytest.raises(ValueError, match="64 KiB"):
        catalog.select("en")
    assert prefs.read_bytes() == raw and catalog.selection == "zh-Hans"
    prefs.unlink()
    prefs.symlink_to(hud_home / "missing")
    with pytest.raises(ValueError):
        catalog.select("system")
    assert prefs.is_symlink() and not prefs.exists()


def test_locale_system_precedence(hud_home, tmp_path, monkeypatch):
    import plistlib

    monkeypatch.delenv("AI_QUOTA_LANG")
    for key in ("LC_ALL", "LC_MESSAGES", "LANG"):
        monkeypatch.delenv(key, raising=False)
    catalog = tui.LocaleCatalog()
    assert catalog.code is None
    monkeypatch.setenv("LC_ALL", "zh_CN.UTF-8")
    monkeypatch.setenv("LANG", "en_US")
    catalog.rescan()
    assert catalog.code == "zh-Hans"
    path = tmp_path / "Library/Preferences/.GlobalPreferences.plist"
    path.parent.mkdir(parents=True)
    path.write_bytes(plistlib.dumps({"AppleLanguages": ["en-GB"]}))
    catalog.rescan()
    assert catalog.code == "en"


def test_locale_hotplug_in_account_panel(hud_home, tmp_path, locale_fixtures, monkeypatch):
    monkeypatch.delenv("AI_QUOTA_LANG")
    monkeypatch.setenv("LC_ALL", "en_US.UTF-8")
    hud_home.mkdir()
    daemon = tui.daemon_config_path()
    daemon.write_bytes(b"{bad")
    catalog = tui.LocaleCatalog()
    monkeypatch.setattr(tui, "i18n", catalog)
    controller = tui.TUIController(tmp_path / "stub", "http://127.0.0.1:1", 30, False)
    channel = tui.ChannelQuota("codex", "Codex", [], account_label="Ada", selected_key="acct")
    controller.widget = tui.WidgetSnapshot(None, [channel], False)
    controller.handle_key("g")
    prefs = hud_home / "ui-preferences.json"
    assert not prefs.exists() and "ja" not in catalog.packs
    ja = hud_home / "locales/ja.json"
    ja.parent.mkdir()
    sample = (locale_fixtures / "user/ja.json").read_bytes()
    ja.write_bytes(sample)
    catalog.check_for_changes()
    assert ("ja", "日本語") in catalog.available_languages
    controller.handle_key("s")
    controller.handle_key("j")
    for language in ("en", "ja"):
        controller.handle_key("g")
        assert json.loads(prefs.read_bytes())["language"] == language
    assert controller.settings_row == 1 and daemon.read_bytes() == b"{bad"
    assert "[g] Language: 日本語" in render_to_str(controller.snapshot_renderable(108))
    controller.handle_key("s")
    controller.handle_key("a")
    panel = lambda: render_to_str(controller.snapshot_renderable(108))
    assert "表示中  Ada" in panel() and "Enter show" in panel()
    assert tui._t("设为显示") == "Show in HUD" and tui._t("未覆盖") == "未覆盖"
    saved = prefs.read_bytes()
    ja.unlink()
    catalog.check_for_changes()
    assert "Showing  Ada" in panel() and "ja" not in catalog.packs
    ja.write_bytes(sample)
    catalog.check_for_changes()
    assert "表示中  Ada" in panel() and prefs.read_bytes() == saved
    controller.handle_key("ESC")
    controller.handle_key("s")
    controller.handle_key("g")
    assert catalog.selection == "zh-Hans"
    prefs.write_bytes(b"broken")
    controller.handle_key("g")
    assert "ui-preferences.json 无法解析，请修复或删除后重试" in render_to_str(controller.snapshot_renderable(108))
    assert prefs.read_bytes() == b"broken" and daemon.read_bytes() == b"{bad"


def test_locale_paused_terminal_refresh(hud_home, tmp_path, monkeypatch):
    import pty
    import select
    import subprocess
    import time

    monkeypatch.delenv("AI_QUOTA_LANG")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("COLUMNS", "108")
    monkeypatch.setenv("TERM", "xterm")
    hud_home.mkdir()
    prefs = hud_home / "ui-preferences.json"
    prefs.write_text('{"version":1,"language":"zh-Hans"}')
    snap = tmp_path / "snap.json"
    snap.write_text('{"schema_version":2,"channels":[],"auto_refresh":{"enabled":false}}')
    master, slave = pty.openpty()

    def wait_for(label, timeout):
        deadline = time.monotonic() + timeout
        output = b""
        while label.encode() not in output:
            assert select.select([master], [], [], max(0, deadline - time.monotonic()))[0], label
            output += os.read(master, 16384)

    try:
        with subprocess.Popen([sys.executable, str(TUI_DIR / "ai_quota_tui.py"), "--interval", "30",
                               "--ao-url", "http://127.0.0.1:1", "--snapshot", str(snap)],
                              stdin=slave, stdout=slave) as child:
            try:
                wait_for("已暂停", 5)
                prefs.write_text('{"version":1,"language":"en"}')
                wait_for("Paused", 1.5)
                os.write(master, b"q")
                # Live flushes its final frame before restoring the terminal.
                deadline = time.monotonic() + 3
                while child.poll() is None and time.monotonic() < deadline:
                    if select.select([master], [], [], 0.05)[0]:
                        os.read(master, 16384)
                assert child.wait(timeout=3) == 0
            finally:
                if child.poll() is None:
                    child.terminate()
    finally:
        os.close(master)
        os.close(slave)


def test_locale_english_persists_original_lane_names(english, tmp_path):
    controller = tui.TUIController(tmp_path / "stub", "http://127.0.0.1:1", 30, True)
    controller.handle_key("s")
    controller.handle_key("+")
    output = render_to_str(controller.snapshot_renderable(108))
    assert "Fast interval" in output and "Slow interval" in output
    lanes = json.loads(tui.daemon_config_path().read_bytes())["polling_lanes"]
    assert [(lane["id"], lane["name"]) for lane in lanes] == [("fast", "快通道"), ("slow", "慢通道")]
    assert not (tmp_path / "ui-preferences.json").exists()
