"""Read Claude Code subscription windows without modifying the local profile."""

from __future__ import annotations

import http.client
import json
import math
from pathlib import Path
import time
import urllib.error
import urllib.request

from ..base import FIVE_HOURS, WEEK, Channel, ChannelResult, ProviderPlugin
from ..credentials import ClaudeCredentials, run_claude_keychain, sanitize_error_text
from ..proxy_guard import ProxyRoute, request_via_tunnel
from ..schema import GaugeWindow, clamp_pct, parse_iso_or_epoch, to_utc_iso

CLAUDE_USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
CLAUDE_BETA_HEADER = "oauth-2025-04-20"
CLAUDE_USER_AGENT = "claude-code/2.1.0"
CLAUDE_CODE_ICON = (
    "M 1.6 4.0;L 3.2 2.6;L 8.0 7.4;L 3.2 12.2;L 1.6 10.8;L 5.0 7.4;Z;"
    "M 8.2 11.2;L 14.4 11.2;L 14.4 13.2;L 8.2 13.2;Z;"
    "M 11.6 1.6;L 12.3 4.1;L 14.8 4.8;L 12.3 5.5;L 11.6 8.0;L 10.9 5.5;L 8.4 4.8;L 10.9 4.1;Z"
)
CHANNEL_ID = "claude-code"


def _failure(code: str, detail: str | None = None) -> ChannelResult:
    status = code if code in ("auth_required", "timeout") else "error"
    return ChannelResult.failure(CHANNEL_ID, status, code,
                                 detail=sanitize_error_text(detail) if detail else None)


def parse_claude_usage_payload(payload: object) -> ChannelResult:
    gauges, rejected = [], []
    for key, period, minutes in (("seven_day", WEEK, 10080), ("five_hour", FIVE_HOURS, 300)):
        if not isinstance(payload, dict) or key not in payload:
            continue
        obj = payload[key]
        used = obj.get("utilization") if isinstance(obj, dict) else None
        if (type(used) not in (float, int) or not 0 <= used <= 100
                or not math.isfinite(float(used))):
            rejected.append(period.label)
            continue
        gauges.append(GaugeWindow(period.label, minutes, clamp_pct(100.0 - float(used)),
                                  to_utc_iso(obj.get("resets_at")), period_id=period.id))
    if not gauges:
        return _failure("parse")
    return ChannelResult.ok(CHANNEL_ID, gauges, no_carry_periods=tuple(rejected))


class ClaudeCodeProvider(ProviderPlugin):
    provider_id = CHANNEL_ID
    display_name = "Claude Code"
    order = 70
    channels = (Channel(CHANNEL_ID, display_name, (WEEK, FIVE_HOURS), icon=CLAUDE_CODE_ICON),)

    def __init__(self, *, opener=None, keychain_runner=run_claude_keychain,
                 now=time.time, monotonic=time.monotonic):
        self._credentials = ClaudeCredentials(keychain_runner, monotonic)
        self._opener = opener
        self._now = now

    def detect(self, home: Path | None) -> bool:
        return self._credentials.detect(home)

    def fetch(self, home: Path | None, timeout: float, *, proxy_route: ProxyRoute | None = None) -> list[ChannelResult]:
        try:
            oauth = self._credentials.read(home, timeout)
        except (OSError, ValueError, RecursionError):
            return [_failure("auth_required")]
        if oauth is None:
            return [ChannelResult.not_configured(CHANNEL_ID)]
        expiry = parse_iso_or_epoch(oauth.get("expiresAt"))
        if expiry is not None and expiry <= self._now():
            return [_failure("auth_required", "token expired")]

        request = urllib.request.Request(CLAUDE_USAGE_URL, headers={
            "anthropic-beta": CLAUDE_BETA_HEADER, "User-Agent": CLAUDE_USER_AGENT,
            "Accept": "application/json",
        })
        request.add_unredirected_header("Authorization", "Bearer " + oauth["accessToken"])
        try:
            with request_via_tunnel(request, proxy_route, timeout=timeout, opener=self._opener) as response:
                data = response.read(65537)
            if len(data) > 65536:
                return [_failure("parse")]
            return [parse_claude_usage_payload(json.loads(data))]
        except urllib.error.HTTPError as exc:
            exc.close()
            return [_failure("auth_required" if exc.code in (401, 403) else "network", f"HTTP {exc.code}")]
        except urllib.error.URLError as exc:
            return [_failure("timeout" if isinstance(exc.reason, TimeoutError) else "network")]
        except TimeoutError:
            return [_failure("timeout")]
        except (OSError, http.client.HTTPException):
            return [_failure("network")]
        except (ValueError, RecursionError):
            return [_failure("parse")]
