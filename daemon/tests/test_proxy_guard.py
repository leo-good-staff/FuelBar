"""Offline transport and dispatch contracts for the local proxy guard."""

from contextlib import contextmanager
import io
import json
import os
import socketserver
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

import pytest

from ai_quota_daemon import proxy_guard as guard
from ai_quota_daemon.base import ChannelResult, ProviderPlugin
from ai_quota_daemon.config import config_path, update_daemon_config
from ai_quota_daemon.proxy_guard import ProxyRoute
from ai_quota_daemon.runner import run_refresh
from ai_quota_daemon.schema import GaugeWindow
from ai_quota_daemon.store import daemon_log_path


@pytest.fixture
def loopback_only():
    events = []
    active = True

    def audit(event, args):
        if active and event in {"socket.connect", "socket.getaddrinfo", "subprocess.Popen"}:
            host = args[1][0] if event == "socket.connect" else args[0]
            events.append((event, host))
            if event != "subprocess.Popen" and host != "127.0.0.1":
                raise AssertionError("non-loopback destination")

    sys.addaudithook(audit)
    try:
        yield events
    finally:
        active = False
        assert all(host == "127.0.0.1" for event, host in events if event != "subprocess.Popen")


@contextmanager
def proxy_server(tls=None):
    targets = []

    class Proxy(socketserver.StreamRequestHandler):
        def handle(self):
            self.connection.settimeout(2)
            line = self.rfile.readline()
            if not line:  # TCP probe
                return
            targets.append(line.split()[1].decode() if line.startswith(b"CONNECT ") else "invalid")
            while self.rfile.readline() not in (b"\r\n", b""):
                pass
            if tls is None:
                self.wfile.write(b"HTTP/1.1 403 Forbidden\r\n\r\n")
                return
            self.wfile.write(b"HTTP/1.1 200 OK\r\n\r\n")
            with tls.wrap_socket(self.connection, server_side=True) as conn:
                data = conn.recv(8192)
                if b"GET /start " in data:
                    response = b"302 Found\r\nLocation: https://next.invalid:8443/end"
                elif b"GET /down " in data:
                    response = b"302 Found\r\nLocation: http://next.invalid/end"
                else:
                    response = b"200 OK\r\nContent-Length: 2"
                conn.sendall(b"HTTP/1.1 " + response + b"\r\nConnection: close\r\n\r\nok")

    with socketserver.TCPServer(("127.0.0.1", 0), Proxy) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        try:
            yield ProxyRoute(True, server.server_address[1]), targets
        finally:
            server.shutdown()
            thread.join()


@pytest.fixture
def tls_pair(tmp_path):
    key, cert, conf = (tmp_path / name for name in ("key.pem", "cert.pem", "cert.cnf"))
    conf.write_text("[req]\ndistinguished_name=dn\nx509_extensions=ext\n[dn]\n[ext]\n"
                    "subjectAltName=DNS:first.invalid,DNS:second.invalid,DNS:next.invalid\n")
    subprocess.run(["openssl", "req", "-x509", "-nodes", "-newkey", "rsa:2048", "-days", "1",
                    "-subj", "/CN=first.invalid", "-config", conf, "-out", cert, "-keyout", key],
                   capture_output=True, check=True, timeout=10)
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(cert, key)
    names = []
    server.set_servername_callback(lambda sock, name, ctx: names.append(name))
    return server, ssl.create_default_context(cafile=str(cert)), names


def test_two_tunnels_redirect_sni_and_no_downgrade(tls_pair, loopback_only, monkeypatch):
    tls, client, names = tls_pair
    for key in ("no_proxy", "NO_PROXY"):
        monkeypatch.setenv(key, "*")
    monkeypatch.setattr(urllib.request, "proxy_bypass", lambda *_: pytest.fail("bypass consulted"))
    with proxy_server(tls) as (a, first), proxy_server(tls) as (b, second):
        for host, route in [("first", a), ("second", b)]:
            with guard.request_via_tunnel(f"https://{host}.invalid/start", route, timeout=2, context=client) as response:
                assert response.read() == b"ok"
        assert names == ["first.invalid", "next.invalid", "second.invalid", "next.invalid"]
        with pytest.raises(urllib.error.URLError):
            guard.tunnel_opener(a, context=client).open("https://first.invalid/down", timeout=2)
        assert first == ["first.invalid:443", "next.invalid:8443", "first.invalid:443"]
        assert second == ["second.invalid:443", "next.invalid:8443"]
    assert sum(event == "socket.connect" for event, _ in loopback_only) == 10


def test_rejected_and_closed_proxy_never_fall_back(loopback_only):
    with proxy_server() as (route, targets):
        with pytest.raises(urllib.error.URLError):
            guard.request_via_tunnel("https://first.invalid", route, timeout=1)
        assert targets == ["first.invalid:443"]
    start = time.monotonic()
    with pytest.raises(guard.ProxyBlockedError):
        guard.request_via_tunnel("https://first.invalid", route, timeout=1)
    assert time.monotonic() - start < 0.5


def test_cli_and_urlopen_preserve_system_defaults(monkeypatch):
    env = {"PATH": "bin", "HTTPS_PROXY": "system", "NO_PROXY": "*"}
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout: (req, timeout))
    assert guard.request_via_tunnel("https://first.invalid", ProxyRoute(), timeout=4) == ("https://first.invalid", 4)
    assert guard.cli_env(env, ProxyRoute()) == env
    with proxy_server() as (route, _):
        before = dict(os.environ)
        child = guard.cli_env(env, route)
        for var in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY"):
            assert child[var] == child[var.lower()] == f"http://127.0.0.1:{route.port}"
        assert child["no_proxy"] == child["NO_PROXY"] == "127.0.0.1,localhost,::1"
        assert env["HTTPS_PROXY"] == "system" and dict(os.environ) == before
    for bad in [route, ProxyRoute(True, None, True), ProxyRoute(True, True)]:
        with pytest.raises(guard.ProxyBlockedError):
            guard.cli_env(env, bad)


class Plugin(ProviderPlugin):
    def __init__(self, pid, fetch, detected=True):
        self.provider_id = pid
        self.channel_ids = (pid,)
        self.detections = 0
        self.visible = detected
        self.fetch = fetch

    def detect(self, home):
        self.detections += 1
        return self.visible

    def fetch(self, home, timeout):
        raise AssertionError("missing test callback")


def refresh(home, plugins, **kwargs):
    stream = io.StringIO()
    snap = run_refresh(home, plugins=plugins, lock_checker=lambda: False, stream=True,
                       out_stream=stream, retry_delay_sec=0, **kwargs)
    return snap, [json.loads(line) for line in stream.getvalue().splitlines()]


def test_signatures_before_both_detection_paths(tmp_path, monkeypatch, loopback_only):
    calls = []

    def plain(home, timeout):
        calls.append("plain")
        return [ChannelResult.ok("plain", [GaugeWindow("周", 10080, 70)])]

    def flexible(home, timeout, **kwargs):
        calls.append(("flexible", kwargs))
        return [ChannelResult.ok("flexible", [GaugeWindow("周", 10080, 60)])]

    def opted_in(home, timeout, *, proxy_route=None):
        calls.append(proxy_route)
        return [ChannelResult.ok("opted", [GaugeWindow("周", 10080, 50)])]

    legacy = [Plugin("plain", plain), Plugin("flexible", flexible)]
    plugins = legacy + [Plugin("opted", opted_in), Plugin("empty", plain, False)]
    before, _ = refresh(tmp_path, plugins)
    assert "plain" in calls and ("flexible", {}) in calls
    calls.clear()
    probes = []
    monkeypatch.setattr(guard, "probe", lambda port: probes.append(port) or True)
    update_daemon_config(tmp_path, proxy={p.provider_id: {"enabled": True, "port": 7892 if p in legacy else 7893}
                                          for p in plugins[:3]})
    after, events = refresh(tmp_path, plugins)
    assert calls == [ProxyRoute(True, 7893)]
    assert probes == [7893]
    assert [p.detections for p in legacy] == [1, 1]
    assert events[0]["blocked"] == ["plain", "flexible"] and events[0]["skipped"] == ["empty"]
    assert events[0]["providers"] == ["opted"] and events[-1]["done"] == events[-1]["total"] == 1
    assert "plain" in daemon_log_path(tmp_path).read_text()
    again, _ = refresh(tmp_path, plugins, provider_filter="opted")
    assert [p.detections for p in legacy] == [1, 1]
    for snap in (after, again):
        for pid in ("plain", "flexible"):
            assert next(ch for ch in snap.channels if ch.id == pid) == next(ch for ch in before.channels if ch.id == pid)
            assert next(p["detected"] for p in snap.provider_registry if p["id"] == pid)
    assert loopback_only == []


def test_signature_must_be_explicit_and_keyword_compatible():
    assert not guard.accepts_proxy_route(lambda proxy_route, /: None)
    assert not guard.accepts_proxy_route(lambda **proxy_route: None)
    assert not guard.accepts_proxy_route(object())
    assert not guard.accepts_proxy_route(dict)
    assert guard.accepts_proxy_route(lambda proxy_route: None)
    assert guard.accepts_proxy_route(lambda *, proxy_route: None)


def test_mixed_ports_and_failed_reprobe(tmp_path, monkeypatch, loopback_only):
    calls, probes = [], []

    def make_plugin(pid):
        def fetch(home, timeout, *, proxy_route=None):
            calls.append((pid, proxy_route))
            if proxy_route and proxy_route.enabled:
                guard.cli_env({}, proxy_route)
            return [ChannelResult.ok(pid, [GaugeWindow("周", 10080, 80)], provider=pid)]
        return Plugin(pid, fetch)

    plugins = [make_plugin(k) for k in ("codex", "antigravity", "claude-code", "kimi")]
    before, _ = refresh(tmp_path, plugins)
    calls.clear()
    update_daemon_config(tmp_path, proxy={"codex": {"enabled": True, "port": 7892},
                                          "agy": {"enabled": True, "port": 7892},
                                          "claude-code": {"enabled": True, "port": 7893}})
    monkeypatch.setattr(guard, "probe", lambda port: probes.append(port) or port == 7892)
    snap, events = refresh(tmp_path, plugins)
    assert sorted(probes[:2]) == [7892, 7893] and probes[2:] == [7892, 7892]
    assert {pid for pid, route in calls if route.enabled} == {"codex", "antigravity"}
    assert events[0]["blocked"] == ["claude-code"] and plugins[2].detections == 1
    probes.clear()
    monkeypatch.setattr(guard, "probe", lambda port: probes.append(port) or len(probes) == 1)
    stopped, events = refresh(tmp_path, plugins[:1])
    assert events[1]["channels"] == [] and events[-1]["done"] == 1
    assert next(c for c in stopped.channels if c.id == "codex") == next(c for c in snap.channels if c.id == "codex")
    config_path(tmp_path).write_text("{")
    frozen, events = refresh(tmp_path, plugins)
    assert events[0]["total"] == 0 and events[-1]["pending"] == []
    assert frozen.channels == stopped.channels and before.channels
    assert loopback_only == []


def test_tunnel_opener_only_serves_http_protocols(loopback_only):
    with pytest.raises(urllib.error.URLError):
        guard.tunnel_opener(ProxyRoute(True, 7892)).open("data:,unsupported")
    assert loopback_only == []
