"""Local per-provider transport policy. No configuration or provider imports."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
import http.client
import inspect
import socket
import urllib.error
from urllib.parse import urlsplit
import urllib.request

PROXY_HOST = "127.0.0.1"
PORT_RANGE = (1, 65535)
DEFAULT_PORT = 7890
PROBE_TIMEOUT_SEC = 0.25
FORBIDDEN_PROXY_KEYS = frozenset({"host", "url", "socks", "auth"})
RESERVED_PROXY_KEYS = frozenset({"enabled", "port", "providers", "reset_radar"})


def valid_port(port: object) -> bool:
    return type(port) is int and PORT_RANGE[0] <= port <= PORT_RANGE[1]


@dataclass(frozen=True)
class ProviderProxyConfig:
    enabled: bool = False
    port: int | None = DEFAULT_PORT


@dataclass(frozen=True)
class ProxyRoute:
    enabled: bool = False
    port: int | None = DEFAULT_PORT
    blocked: bool = False


@dataclass(frozen=True)
class ProxyPolicy:
    providers: dict[str, ProviderProxyConfig]
    unknown: bool = False

    def route_for(self, provider_id: str) -> ProxyRoute:
        setting = self.providers.get(provider_id, ProviderProxyConfig())
        if self.unknown or (setting.enabled and not valid_port(setting.port)):
            return ProxyRoute(True, None, True)
        return ProxyRoute(setting.enabled, setting.port)

    def active_ports(self, provider_ids: Iterable[str]) -> set[int]:
        return {route.port for pid in provider_ids if (route := self.route_for(pid)).enabled
                and route.port is not None and not route.blocked}


class ProxyBlockedError(RuntimeError):
    """No usable protected route. Skip this provider without publishing a result."""


def accepts_proxy_route(fn) -> bool:
    try:
        param = inspect.signature(fn).parameters.get("proxy_route")
    except (TypeError, ValueError):
        return False
    return param is not None and param.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD,
                                                 inspect.Parameter.KEYWORD_ONLY)


def route_kwargs(fn, route: ProxyRoute | None) -> dict[str, ProxyRoute]:
    """Only explicit opt-in is a promise to honor a protected route."""
    if route is None:
        return {}
    if not route.blocked and accepts_proxy_route(fn):
        return {"proxy_route": route}
    if route.blocked or route.enabled:
        raise ProxyBlockedError(blocked_detail(route))
    return {}


def blocked_detail(route: ProxyRoute) -> str:
    if route.blocked or not valid_port(route.port):
        return "proxy blocked: invalid configuration"
    return f"proxy blocked: {PROXY_HOST}:{route.port}"


def probe(port: int, *, timeout: float = PROBE_TIMEOUT_SEC) -> bool:
    if not valid_port(port):
        return False
    try:
        with socket.create_connection((PROXY_HOST, port), timeout=timeout):
            return True
    except OSError:
        return False


def require_proxy(route: ProxyRoute) -> None:
    if route.blocked or not valid_port(route.port) or not probe(route.port):
        raise ProxyBlockedError(blocked_detail(route))


class _Redirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        dest = urlsplit(newurl)
        if dest.scheme != "https":
            fp.close()
            raise urllib.error.URLError("insecure redirect")
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected and dest.netloc != req.host:
            for key in tuple(redirected.headers):
                if key.lower() not in {"accept", "user-agent"}:
                    redirected.remove_header(key)
        return redirected


def tunnel_opener(route: ProxyRoute, *, context=None):
    """Use CONNECT for every hop, even when system bypass rules match the origin."""
    if not route.enabled and not route.blocked:
        return urllib.request.build_opener()
    if route.blocked or not valid_port(route.port):
        raise ProxyBlockedError(blocked_detail(route))

    class Tunnel(urllib.request.HTTPHandler, urllib.request.HTTPSHandler):
        def default_open(self, req):
            # Do not delegate unsupported schemes to urllib's other handlers.
            if req.type not in {"http", "https"}:
                raise urllib.error.URLError("unsupported protocol")

        def http_open(self, req):
            def connect(host, *, timeout):
                target = urlsplit(req.full_url)
                require_proxy(route)
                if target.scheme == "https":
                    conn = http.client.HTTPSConnection(PROXY_HOST, route.port, timeout=timeout, context=context)
                    port = target.port or 443
                else:
                    conn = http.client.HTTPConnection(PROXY_HOST, route.port, timeout=timeout)
                    port = target.port or 80
                conn.set_tunnel(target.hostname, port)
                return conn

            return self.do_open(connect, req)

        https_open = http_open

    return urllib.request.build_opener(urllib.request.ProxyHandler({}), Tunnel(), _Redirect())


def request_via_tunnel(request, route: ProxyRoute | None, *, timeout: float, context=None, opener=None):
    if route is None or not (route.enabled or route.blocked):
        return (opener or urllib.request.urlopen)(request, timeout=timeout)
    try:
        return tunnel_opener(route, context=context).open(request, timeout=timeout)
    except (urllib.error.URLError, TimeoutError):
        raise
    except (OSError, http.client.HTTPException, ValueError) as exc:
        raise urllib.error.URLError("tunnel failure") from exc


def cli_env(env: Mapping[str, str], route: ProxyRoute | None) -> dict[str, str]:
    child = dict(env)
    if route and (route.enabled or route.blocked):
        require_proxy(route)
        for key in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY"):
            child[key] = child[key.lower()] = f"http://{PROXY_HOST}:{route.port}"
        child["NO_PROXY"] = child["no_proxy"] = "127.0.0.1,localhost,::1"
    return child
