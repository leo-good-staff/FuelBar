"""Native Claude Code usage, with a simulated local profile and offline HTTP."""

import io
import json
import os
import pwd
import subprocess
import sys
from types import SimpleNamespace
import urllib.error

import pytest

from ai_quota_daemon import credentials
from ai_quota_daemon.config import update_daemon_config
from ai_quota_daemon.providers import builtin_plugins
from ai_quota_daemon.runner import run_refresh
from ai_quota_daemon.store import snapshot_path

USAGE = {"seven_day": {"utilization": 13, "resets_at": "2099-01-01T00:00:00Z"},
         "five_hour": {"utilization": 33, "resets_at": "2099-01-01T00:00:00Z"},
         "extra_usage": {"is_enabled": True, "monthly_limit": 123}}
PROFILE = json.dumps({"claudeAiOauth": {"accessToken": "fixture-only"}}).encode()


@pytest.fixture
def provider():
    match = [p for p in builtin_plugins() if p.provider_id == "claude-code"]
    assert len(match) == 1
    return type(match[0])


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    for key in ("CLAUDE_CONFIG_DIR", "AI_QUOTA_CLAUDE_KEYCHAIN", "AI_QUOTA_HOME"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **kw: pytest.fail("unexpected request"))


def profile(home, data=PROFILE):
    path = home / ".claude" / ".credentials.json"
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_bytes(data)
    return path


def refresh(home, plugin):
    snap = run_refresh(home, plugins=[plugin], provider_filter="claude-code", lock_checker=lambda: False)
    return next(ch for ch in snap.channels if ch.id == "claude-code")


def test_native_usage_identity_headers_and_idle(provider, tmp_path):
    path = profile(tmp_path)
    calls = []
    payload = dict(USAGE)

    def opener(req, timeout):
        calls.append((req.full_url, req.get_method(), dict(req.header_items()), timeout))
        return io.BytesIO(json.dumps(payload).encode())

    plugin = provider(opener=opener)
    assert plugin.channel_ids == ("claude-code",) and plugin.order == 70
    assert plugin.display_name == "Claude Code" and plugin.aliases == ()
    result = refresh(tmp_path, plugin)
    assert [(g.period_id, g.window_minutes, g.remaining_pct) for g in result.gauges] == [
        ("week", 10080, 87.0), ("5h", 300, 67.0)]
    assert result.credits is None
    assert calls == [("https://api.anthropic.com/api/oauth/usage", "GET", {
        "Authorization": "Bearer fixture-only", "Anthropic-beta": "oauth-2025-04-20",
        "User-agent": "claude-code/2.1.0", "Accept": "application/json"}, 15.0)]
    payload["five_hour"] = {"utilization": 0, "resets_at": None}
    idle = refresh(tmp_path, plugin).gauges[-1]
    assert (idle.remaining_pct, idle.resets_at) == (100, None)
    assert path.read_bytes() == PROFILE and b"fixture-only" not in snapshot_path(tmp_path).read_bytes()


@pytest.mark.parametrize("invalid", [None, False, "0", -1, 100.1, float("nan"), float("inf"), 10 ** 400])
def test_bad_single_window_cannot_carry_over(provider, tmp_path, invalid):
    profile(tmp_path)
    payload = dict(USAGE)
    plugin = provider(opener=lambda *a, **kw: io.BytesIO(json.dumps(payload).encode()))
    assert len(refresh(tmp_path, plugin).gauges) == 2
    payload["five_hour"] = {"utilization": invalid} if invalid is not None else None
    assert plugin.fetch(tmp_path, 1)[0].no_carry_periods == ("5h",)
    assert [g.period for g in refresh(tmp_path, plugin).gauges] == ["周"]
    payload["seven_day"] = {"utilization": invalid}
    bad = plugin.fetch(tmp_path, 1)[0]
    assert (bad.status, bad.error_code) == ("error", "parse")


@pytest.mark.parametrize("expiry", [1800000000, 1800000000000, "2027-01-15T08:00:00Z"])
def test_expiry_skips_http(provider, tmp_path, expiry):
    profile(tmp_path, json.dumps({"claudeAiOauth": {"accessToken": "test", "expiresAt": expiry}}).encode())
    row = refresh(tmp_path, provider(now=lambda: 1800000000))
    assert (row.status, row.error_code, row.detected) == ("auth_required", "auth_required", True)


@pytest.mark.parametrize("case,status,code", [(401, "auth_required", "auth_required"),
                                             (403, "auth_required", "auth_required"),
                                             (429, "stale", "network"), (503, "stale", "network"),
                                             ("large", "stale", "parse"), ("bad", "stale", "parse"),
                                             ("timeout", "stale", "timeout"), ("offline", "stale", "network")])
def test_failed_usage_retains_readings(provider, tmp_path, case, status, code):
    profile(tmp_path)

    def request(req, timeout):
        if case == "large":
            return io.BytesIO(json.dumps(USAGE).encode().ljust(65537))
        if case == "bad":
            return io.BytesIO(b"{")
        if case == "offline":
            raise urllib.error.URLError("offline")
        if case == "timeout":
            raise TimeoutError()
        raise urllib.error.HTTPError(req.full_url, case, "failure", {}, io.BytesIO())

    before = refresh(tmp_path, provider(opener=lambda *a, **kw: io.BytesIO(json.dumps(USAGE).encode())))
    after = refresh(tmp_path, provider(opener=request))
    assert before.gauges and before.gauges == after.gauges
    assert (after.status, after.error_code) == (status, code)


@pytest.fixture
def simulated_user(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(pwd, "getpwuid", lambda uid: SimpleNamespace(pw_dir=str(tmp_path)))
    return tmp_path


def never_keychain(*args, **kwargs):
    pytest.fail("keychain not permitted")


def test_temp_home_ignores_external_config_and_keychain(tmp_path, monkeypatch, provider):
    outside = profile(tmp_path / "external")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(outside.parent))
    monkeypatch.setattr(sys, "platform", "darwin")
    accessed = []
    active = True

    def audit(event, args):
        if active and event == "open" and args[0] == str(outside):
            accessed.append(event)

    sys.addaudithook(audit)
    try:
        plugin = provider(keychain_runner=never_keychain)
        for home in (None, tmp_path):
            assert credentials.get_claude_credentials_path(home) == tmp_path / ".claude" / ".credentials.json"
            row = refresh(home, plugin)
            assert (row.detected, row.status) == (False, "not_configured")
            assert plugin.fetch(home, 1)[0].status == "not_configured"
        monkeypatch.delenv("CLAUDE_CONFIG_DIR")
        assert not plugin.detect(tmp_path)
        assert not accessed
    finally:
        active = False


@pytest.mark.parametrize("case", ["symlink", "dangling", "dir", "fifo", b"", b"a" * 65537,
                                  b"{", b"[]", b'{"claudeAiOauth":{"accessToken":" "}}'],
                         ids=["symlink", "dangling", "dir", "fifo", "empty", "large", "bad", "array", "blank"])
def test_invalid_file_never_falls_back(simulated_user, provider, case):
    home = simulated_user
    path = home / ".claude" / ".credentials.json"
    path.parent.mkdir()
    if case == "fifo":
        os.mkfifo(path)
    elif case == "dir":
        path.mkdir()
    elif isinstance(case, bytes):
        path.write_bytes(case)
    else:
        target = home / "target"
        if case == "symlink":
            target.write_bytes(PROFILE)
        path.symlink_to(target)
    plugin = provider(keychain_runner=never_keychain)
    assert plugin.detect(home)
    row = refresh(home, plugin)
    assert row.detected and row.status == row.error_code == "auth_required"


def test_keychain_missing_or_disabled(simulated_user, provider, monkeypatch):
    home = simulated_user
    calls = []

    def missing(mode, timeout):
        calls.append((mode, timeout))
        return -25300, b""

    plugin = provider(keychain_runner=missing)
    row = refresh(home, plugin)
    assert not row.detected and row.status == "not_configured"
    assert calls == [("probe", 3.0)]
    for value in ("0", "false", "NO"):
        monkeypatch.setenv("AI_QUOTA_CLAUDE_KEYCHAIN", value)
        assert not plugin.detect(home)
    monkeypatch.delenv("AI_QUOTA_CLAUDE_KEYCHAIN")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / "configured"))
    assert credentials.get_claude_credentials_path(home) == home / "configured" / ".credentials.json"
    assert not plugin.detect(home) and len(calls) == 1


@pytest.mark.parametrize("failure", ["locked", "denied", "timeout", "invalid", "oversized"])
def test_keychain_backoff_and_recovery(simulated_user, provider, failure):
    home = simulated_user
    calls = []
    clock = [100]

    def keychain(mode, timeout):
        calls.append(mode)
        assert timeout <= 3
        if clock[0] in (100, 2000):
            if failure == "timeout":
                raise subprocess.TimeoutExpired("probe", timeout)
            if failure == "denied":
                return -25293, b""
            if mode == "read":
                return {"locked": (-25308, b""), "invalid": (0, b"{"),
                        "oversized": (0, PROFILE.ljust(65537))}[failure]
        return 0, PROFILE if mode == "read" else b""

    plugin = provider(keychain_runner=keychain, monotonic=lambda: clock[0],
                      opener=lambda *a, **kw: io.BytesIO(json.dumps(USAGE).encode()))
    path = profile(home)
    before = refresh(home, plugin)
    path.unlink()
    for now in (100, 101, 1899.9):
        clock[0] = now
        row = refresh(home, plugin)
        assert row.detected and row.status == "auth_required" and row.gauges == before.gauges
        assert calls == (["probe"] if failure in ("denied", "timeout") else ["probe", "read"])
    clock[0] = 1900
    assert refresh(home, plugin).status == "ok" and calls[-2:] == ["probe", "read"]
    clock[0] = 2000
    assert refresh(home, plugin).status == "auth_required"
    assert profile(home) == path and refresh(home, plugin).status == "ok"
    path.unlink()
    clock[0] = 2010
    assert refresh(home, plugin).status == "ok"


def test_guarded_claude_never_uses_direct_opener(provider, tmp_path, monkeypatch):
    from ai_quota_daemon import proxy_guard as guard

    profile(tmp_path)
    probes = []
    monkeypatch.setattr(guard, "probe", lambda port: probes.append(port) or len(probes) == 1)
    update_daemon_config(tmp_path, proxy={"claude-code": {"enabled": True, "port": 7893}})
    row = refresh(tmp_path, provider())
    assert probes == [7893, 7893] and not row.detected


def test_noninteractive_child_contract(simulated_user, provider, monkeypatch):
    calls = []

    def child(argv, *, stdin, capture_output, timeout):
        assert argv[:2] == [sys.executable, "-c"]
        assert stdin == subprocess.DEVNULL and capture_output
        script, mode = argv[2:]
        assert script.index("SecKeychainSetUserInteractionAllowed(0)") < script.index("SecKeychainFindGenericPassword")
        assert "SecKeychainItemFreeContent" in script and "Claude Code-credentials" in script
        calls.append((mode, timeout))
        return subprocess.CompletedProcess(argv, 0, PROFILE if mode == "read" else b"", b"")

    monkeypatch.setattr(subprocess, "run", child)
    plugin = provider(opener=lambda *a, **kw: io.BytesIO(json.dumps(USAGE).encode()))
    assert plugin.detect(simulated_user)
    assert plugin.fetch(simulated_user, 1)[0].status == "ok"
    assert calls == [("probe", 3.0), ("read", 1)]
