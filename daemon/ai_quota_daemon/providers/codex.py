"""Codex provider plugin: direct ChatGPT wham/usage + isolated local `codex app-server` adapter."""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
import hashlib
import json
import math
import os
from pathlib import Path
import queue
import re
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time
from typing import Any
import urllib.error
import urllib.request

from ..account_identity import directory_view
from ..account_registry import (
    fingerprint,
    is_forbidden_ao_path,
    local_registry_path,
    make_claim_digest,
    new_member_entry,
    remove_managed_slot,
    resolve_locator_path,
    safe_label,
)
from ..base import DAY, FIVE_HOURS, MONTH, WEEK, Channel, ChannelResult, ProviderPlugin
from ..credentials import (
    atomic_write_json,
    codex_auth_path,
    ensure_private_dir,
    find_executable,
    read_codex_auth,
    read_json_dict,
    resolve_home,
    sanitize_error_text,
)
from ..proxy_guard import ProxyBlockedError, ProxyRoute, cli_env, request_via_tunnel, route_kwargs
from ..schema import GaugeWindow, clamp_pct, parse_iso_or_epoch, sort_and_dedupe_gauges, to_utc_iso, utc_iso

WHAM_USAGE_URL = "https://chatgpt.com/backend-api/wham/usage"
_MIN_ENV_KEYS: tuple[str, ...] = ("PATH", "HOME", "TMPDIR", "LANG")
_COLD_MIGRATION_TIMEOUT = 300.0


def _classify_window(limit_window_seconds: Any, default_period: str, default_minutes: int) -> tuple[str, int]:
    if not isinstance(limit_window_seconds, bool) and isinstance(limit_window_seconds, (int, float)):
        secs = float(limit_window_seconds)
        if math.isfinite(secs) and secs > 0:
            minutes = max(1, int(round(secs / 60.0)))
            if secs <= 21600:
                return "5h", minutes
            if secs == 86400:
                return "日", minutes
            if secs <= 86400 * 10:
                return "周", minutes
            return "月", minutes
    return default_period, default_minutes


def _classify_window_minutes(mins: Any, default_period: str, default_minutes: int) -> tuple[str, int]:
    if not isinstance(mins, bool) and isinstance(mins, (int, float)):
        val = float(mins)
        if math.isfinite(val) and val > 0:
            minutes = max(1, int(round(val)))
            if minutes <= 360:
                return "5h", minutes
            if minutes == 1440:
                return "日", minutes
            if minutes <= 14400:
                return "周", minutes
            return "月", minutes
    return default_period, default_minutes


def _parse_wham_window(
    window: Any,
    *,
    default_period: str,
    default_minutes: int,
    now_ts: float,
) -> GaugeWindow | None:
    if not isinstance(window, dict):
        return None
    used = window.get("used_percent")
    if isinstance(used, bool) or not isinstance(used, (int, float)) or not math.isfinite(float(used)):
        return None
    used_f = float(used)
    if not (0.0 <= used_f <= 100.0):
        return None
    remaining = clamp_pct(100.0 - used_f)
    period, window_minutes = _classify_window(
        window.get("limit_window_seconds"), default_period, default_minutes
    )
    resets_at = to_utc_iso(window.get("reset_at"))
    if resets_at is None:
        ras = window.get("reset_after_seconds")
        if not isinstance(ras, bool) and isinstance(ras, (int, float)) and math.isfinite(float(ras)) and float(ras) > 0:
            resets_at = utc_iso(now_ts + float(ras))
    return GaugeWindow(
        period=period,
        window_minutes=window_minutes,
        remaining_pct=remaining,
        resets_at=resets_at,
    )


def _fetch_wham_direct(auth: dict[str, str], timeout: float, *,
                       proxy_route: ProxyRoute | None = None) -> tuple[list[GaugeWindow] | None, str | None, str | None]:
    """Return (gauges, failure_status, error_code)."""
    headers = {
        "Authorization": f"Bearer {auth['access_token']}",
        "Accept": "application/json",
        "User-Agent": "CodexCLI/1.0",
    }
    if auth.get("account_id"):
        headers["ChatGPT-Account-Id"] = auth["account_id"]
    req = urllib.request.Request(WHAM_USAGE_URL, headers=headers, method="GET")
    try:
        with request_via_tunnel(req, proxy_route, timeout=timeout) as resp:
            payload = json.load(resp)
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            return None, "auth_required", "auth_required"
        return None, "error", "network"
    except (TimeoutError, socket.timeout):
        return None, "timeout", "timeout"
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, (TimeoutError, socket.timeout)):
            return None, "timeout", "timeout"
        return None, "error", "network"
    except (ValueError, TypeError, OSError):
        return None, "error", "parse"

    if not isinstance(payload, dict):
        return None, "error", "parse"
    rate_limit = payload.get("rate_limit")
    if not isinstance(rate_limit, dict):
        return None, "error", "parse"

    now_ts = time.time()
    gauges: list[GaugeWindow] = []
    for key, def_period, def_mins in (
        ("primary_window", "5h", 300),
        ("secondary_window", "周", 10080),
    ):
        g = _parse_wham_window(
            rate_limit.get(key),
            default_period=def_period,
            default_minutes=def_mins,
            now_ts=now_ts,
        )
        if g is not None:
            gauges.append(g)

    if not gauges:
        return None, "error", "parse"
    return gauges, None, None


def _codex_env(codex_home: Path, sqlite_home: Path | None = None) -> dict[str, str]:
    """Build minimal whitelisted env with target CODEX_HOME, stripping OPENAI_* and other CODEX_*."""
    env = {k: os.environ[k] for k in _MIN_ENV_KEYS if k in os.environ}
    env["CODEX_HOME"] = str(codex_home)
    if sqlite_home is not None:
        env["CODEX_SQLITE_HOME"] = str(sqlite_home)
    return env


def _nonempty_str(value: Any) -> str | None:
    if isinstance(value, str):
        text = value.strip()
        if text:
            return text
    return None


def _reap_proc(proc: subprocess.Popen[str]) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (AttributeError, OSError, ProcessLookupError):
        try:
            proc.kill()
        except (AttributeError, OSError):
            pass
    try:
        proc.wait(timeout=1.0)
    except (AttributeError, OSError, subprocess.TimeoutExpired):
        pass


class _AppServerSession:
    """Short-lived stdio JSON-RPC session against `codex app-server`."""

    def __init__(self, codex_bin: Path, codex_home: Path, timeout: float, sqlite_home: Path | None = None,
                 *, proxy_route: ProxyRoute | None = None) -> None:
        self.deadline = time.monotonic() + max(0.5, float(timeout))
        self.next_id = 1
        self.last_rpc_error: dict[str, Any] | None = None
        self.messages: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self._runtime_dir = tempfile.TemporaryDirectory(prefix="codex-runtime-")
        runtime = Path(self._runtime_dir.name)
        log_dir = runtime / "logs"
        log_dir.mkdir(mode=0o700)
        if sqlite_home is None:
            sqlite_home = runtime / "sqlite"
        sqlite_home.mkdir(parents=True, mode=0o700, exist_ok=True)
        try:
            self.proc = subprocess.Popen(
                [
                    str(codex_bin), "app-server", "--log-dir", str(log_dir),
                    "-c", f'sqlite_home="{sqlite_home}"',
                    "-c", "mcp_servers={}",
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                bufsize=1,
                cwd="/tmp",
                env=cli_env(_codex_env(codex_home, sqlite_home), proxy_route),
                start_new_session=True,
            )
        except Exception:
            self._runtime_dir.cleanup()
            raise
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()

    def _read_loop(self) -> None:
        stdout = self.proc.stdout
        if stdout is None:
            self.messages.put(None)
            return
        try:
            for line in stdout:
                raw = line.strip()
                if not raw:
                    continue
                try:
                    obj = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(obj, dict):
                    self.messages.put(obj)
        finally:
            self.messages.put(None)

    def call(self, method: str, params: dict[str, Any] | None = None) -> tuple[dict[str, Any] | None, str | None]:
        self.last_rpc_error = None
        req_id = self.next_id
        self.next_id += 1
        payload: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            payload["params"] = params
        try:
            assert self.proc.stdin is not None
            self.proc.stdin.write(json.dumps(payload) + "\n")
            self.proc.stdin.flush()
        except (OSError, AssertionError, ValueError):
            return None, "source_unavailable"
        while True:
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                return None, "timeout"
            try:
                msg = self.messages.get(timeout=remaining)
            except queue.Empty:
                return None, "timeout"
            if msg is None:
                return None, "source_unavailable"
            if msg.get("id") != req_id:
                continue
            if "error" in msg and msg["error"] is not None:
                err_obj = msg["error"]
                self.last_rpc_error = err_obj if isinstance(err_obj, dict) else {"message": str(err_obj)}
                return None, "source_unavailable"
            result = msg.get("result")
            if not isinstance(result, dict):
                return None, "parse"
            return result, None

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        try:
            if self.proc.stdin is not None:
                self.proc.stdin.write(json.dumps(payload) + "\n")
                self.proc.stdin.flush()
        except (OSError, ValueError):
            pass

    def initialize(self, codex_home: Path | None = None) -> str | None:
        res, err = self.call(
            "initialize",
            {"clientInfo": {"name": "ai-quota-daemon", "version": "1.0.0"}},
        )
        if err:
            if err == "source_unavailable" and self.last_rpc_error is not None:
                return _classify_step_rpc_error(
                    self.last_rpc_error, default_non_protocol="source_unavailable"
                )
            return err
        if codex_home is not None and res is not None and "codexHome" in res:
            try:
                actual = Path(str(res.get("codexHome") or "")).expanduser().resolve(strict=False)
                expected = codex_home.expanduser().resolve(strict=False)
            except (OSError, RuntimeError, ValueError):
                return "identity_unknown"
            if actual != expected:
                return "identity_unknown"
        self.notify("initialized")
        return None

    def close(self) -> None:
        try:
            if self.proc.stdin is not None:
                self.proc.stdin.close()
        except OSError:
            pass
        _reap_proc(self.proc)
        self._runtime_dir.cleanup()

    def __enter__(self) -> "_AppServerSession":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()


def _collect_workspace_evidence(
    result: dict[str, Any],
    *,
    account: dict[str, Any] | None = None,
    account_id_source: str | None = None,
) -> tuple[bool, str | None, bool]:
    """Collect ALL explicit workspace/org identifiers and detect any conflict or blank value.

    Returns (has_evidence, canonical_org_id, has_conflict).
    """
    values: list[str] = []
    has_evidence = False
    has_conflict = False

    def _record(container: dict[str, Any], keys: tuple[str, ...]) -> None:
        nonlocal has_evidence, has_conflict
        for key in keys:
            if key in container:
                has_evidence = True
                val = _nonempty_str(container.get(key))
                if val is None:
                    has_conflict = True
                else:
                    values.append(val)

    _record(result, ("orgId", "organizationId", "workspaceId"))
    if account is not None:
        _record(account, ("orgId", "organizationId", "workspaceId"))
    ws_routing = result.get("workspaceRouting")
    if isinstance(ws_routing, dict) and "chatgptAccountId" in ws_routing:
        ws_val = _nonempty_str(ws_routing.get("chatgptAccountId"))
        if ws_val is None:
            has_evidence = True
            has_conflict = True
        elif ws_val != account_id_source:
            has_evidence = True
            values.append(ws_val)

    unique = set(values)
    if len(unique) > 1:
        has_conflict = True
    org_id = next(iter(unique)) if len(unique) == 1 and not has_conflict else None
    return has_evidence, org_id, has_conflict


def _jwt_payload(token: Any) -> dict[str, Any] | None:
    if not isinstance(token, str):
        return None
    parts = token.split(".")
    if len(parts) != 3 or not parts[1]:
        return None
    try:
        raw = base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4))
        payload = json.loads(raw)
    except (ValueError, TypeError, UnicodeDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _auth_json_identity(codex_home: Path) -> tuple[str | None, str | None, bool]:
    data = read_json_dict(codex_home / "auth.json")
    tokens = data.get("tokens") if isinstance(data, dict) else None
    if not isinstance(tokens, dict):
        return None, None, False
    account_ids = {_nonempty_str(tokens.get("account_id"))} - {None}
    login_owner_id = _nonempty_str(tokens.get("login_owner_id"))
    jwt_user_ids: list[str] = []
    subjects: list[str] = []
    for key in ("id_token", "access_token"):
        payload = _jwt_payload(tokens.get(key))
        if payload is None:
            continue
        auth_claims = payload.get("https://api.openai.com/auth")
        if isinstance(auth_claims, dict):
            account_id = _nonempty_str(auth_claims.get("chatgpt_account_id"))
            user_id = _nonempty_str(auth_claims.get("chatgpt_user_id"))
            if account_id:
                account_ids.add(account_id)
            if user_id and user_id not in jwt_user_ids:
                jwt_user_ids.append(user_id)
        subject = _nonempty_str(payload.get("sub"))
        if subject and subject not in subjects:
            subjects.append(subject)
    if len(account_ids) > 1:
        return None, None, True
    account_id = next(iter(account_ids), None)
    user_id = login_owner_id or (jwt_user_ids[0] if jwt_user_ids else None) or (subjects[0] if subjects else None)
    return account_id or user_id, user_id, False


def _extract_account_read_identity(
    result: dict[str, Any], codex_home: Path | None = None,
) -> tuple[bool, dict[str, str | None] | None, str | None]:
    """Return (signed_in, identity_dict, error_code) from `account/read` result."""
    account = result.get("account")
    if account is None or result.get("loggedIn") is False or result.get("signedIn") is False:
        return False, None, "auth_blocked"
    if not isinstance(account, dict):
        return False, None, "parse"
    if account.get("type") not in (None, "chatgpt"):
        return False, None, "identity_unknown"
    ws_routing = result.get("workspaceRouting") if isinstance(result.get("workspaceRouting"), dict) else {}
    explicit_account_id = (
        _nonempty_str(result.get("accountId"))
        or _nonempty_str(account.get("accountId"))
        or _nonempty_str(account.get("id"))
    )
    ws_account_id = _nonempty_str(ws_routing.get("chatgptAccountId")) if not explicit_account_id else None
    account_id = explicit_account_id or ws_account_id
    if account_id is None and codex_home is not None:
        auth_account_id, auth_user_id, auth_conflict = _auth_json_identity(codex_home)
        if auth_conflict:
            return True, None, "identity_unknown"
        account_id = auth_account_id or _nonempty_str(result.get("userId")) or auth_user_id
    account_id = account_id or _nonempty_str(result.get("userId"))
    if not account_id:
        return True, None, "identity_unknown"
    _has_org, org_id, org_conflict = _collect_workspace_evidence(
        result, account=account, account_id_source=ws_account_id,
    )
    if org_conflict:
        return True, None, "identity_unknown"
    org_name = (
        _nonempty_str(account.get("workspaceName"))
        or _nonempty_str(account.get("orgName"))
        or _nonempty_str(result.get("workspaceName"))
        or _nonempty_str(result.get("orgName"))
    )
    return True, {"account_id": account_id, "org_id": org_id, "org_name": org_name}, None


def _extract_rate_limits_identity(result: dict[str, Any]) -> tuple[str | None, bool, str | None, bool]:
    """Return (account_id, has_explicit_org, org_id, has_conflict) from `account/rateLimits/read`."""
    account_id = _nonempty_str(result.get("accountId"))
    has_org, org_id, org_conflict = _collect_workspace_evidence(result)
    return account_id, has_org, org_id, org_conflict


def _parse_app_server_gauges(result: dict[str, Any]) -> list[GaugeWindow]:
    by_limit = result.get("rateLimitsByLimitId")
    bucket = None
    if isinstance(by_limit, dict) and isinstance(by_limit.get("codex"), dict):
        bucket = by_limit["codex"]
    elif isinstance(result.get("rateLimits"), dict):
        bucket = result["rateLimits"]
    if not isinstance(bucket, dict):
        return []
    now_ts = time.time()
    chosen: dict[str, GaugeWindow] = {}
    for key, def_period, def_mins in (("primary", "5h", 300), ("secondary", "周", 10080)):
        win = bucket.get(key)
        if not isinstance(win, dict):
            continue
        used = win.get("usedPercent")
        if isinstance(used, bool) or not isinstance(used, (int, float)) or not math.isfinite(float(used)):
            continue
        used_f = float(used)
        if not (0.0 <= used_f <= 100.0):
            continue
        reset_ts = parse_iso_or_epoch(win.get("resetsAt"))
        if reset_ts is not None and reset_ts <= now_ts:
            continue
        period, mins = _classify_window_minutes(win.get("windowDurationMins"), def_period, def_mins)
        try:
            gauge = GaugeWindow(period, mins, clamp_pct(100.0 - used_f), to_utc_iso(reset_ts))
        except (ValueError, OverflowError):
            continue
        if period not in chosen or gauge.remaining_pct < chosen[period].remaining_pct:
            chosen[period] = gauge
    return sort_and_dedupe_gauges(list(chosen.values()), "codex")


_RPC_PROTOCOL_ERROR_CODES = frozenset((-32700, -32600, -32601, -32602))
_RPC_AUTH_ERROR_RE = re.compile(
    r"\b(401|403)\b|unauthorized|unauthenticated|invalid_grant|"
    r"(?:invalid|expired|revoked)[_ -]+(?:access[_ -]+|refresh[_ -]+|id[_ -]+)?token\b|"
    r"\b(?:access[_ -]+|refresh[_ -]+|id[_ -]+)?token"
    r"(?:[_ -]+(?:expired|revoked|invalid)|\s+(?:is\s+|has\s+|was\s+)?(?:expired|revoked|invalid))\b|"
    r"auth[_ -]?required|sign[_ -]?in required|forbidden|re-?authenticate|login required|"
    r"session[_ -]?expired"
)
_RPC_TIMEOUT_ERROR_RE = re.compile(
    r"timed?\s*out|timeout|deadline\s+(?:exceeded|reached|expired)|\b(408|504)\b"
)
_RPC_NETWORK_ERROR_RE = re.compile(
    r"network|connect|connection|dns|resolve\s+(?:host|hostname|address|domain|dns)|"
    r"socket|tls|ssl|handshake|"
    r"reset by peer|broken pipe|unexpected eof|eof while parsing|"
    r"error sending request|transport|unreachable|"
    r"temporarily unavailable|service unavailable|bad gateway|gateway|"
    r"rate limit|too many requests|\b(429|500|502|503)\b"
)


def _classify_step_rpc_error(
    rpc_error: dict[str, Any] | None,
    *,
    default_non_protocol: str = "source_unavailable",
) -> str:
    if rpc_error is None:
        return "source_unavailable"
    code = rpc_error.get("code")
    if not isinstance(code, bool) and code in _RPC_PROTOCOL_ERROR_CODES:
        return "source_unavailable"
    msg = str(rpc_error.get("message") or "").lower()
    if _RPC_AUTH_ERROR_RE.search(msg):
        return "auth_blocked"
    if _RPC_TIMEOUT_ERROR_RE.search(msg):
        return "timeout"
    if _RPC_NETWORK_ERROR_RE.search(msg):
        return "network"
    return default_non_protocol


def _classify_rate_limits_rpc_error(rpc_error: dict[str, Any] | None) -> str:
    return _classify_step_rpc_error(rpc_error, default_non_protocol="network")


def _call_with_retry(
    session: _AppServerSession,
    method: str,
    params: dict[str, Any] | None = None,
    *,
    default_non_protocol: str = "source_unavailable",
) -> tuple[dict[str, Any] | None, str | None]:
    """Call an app-server RPC method, retrying once in-session on transient RPC errors."""
    for attempt in range(2):
        res, err = session.call(method, params)
        if err is None and res is not None:
            return res, None
        has_rpc_err = err == "source_unavailable" and session.last_rpc_error is not None
        step_err = (
            _classify_step_rpc_error(
                session.last_rpc_error, default_non_protocol=default_non_protocol
            )
            if has_rpc_err
            else (err or "source_unavailable")
        )
        if step_err not in ("network", "timeout") or not has_rpc_err:
            return None, step_err
        if attempt == 1 or session.deadline - time.monotonic() < 2.0:
            return None, step_err
        time.sleep(min(0.5, max(0.05, session.deadline - time.monotonic() - 1.5)))
    return None, "source_unavailable"


def _probe_codex_home(
    codex_bin: Path, codex_home: Path, timeout: float, sqlite_home: Path | None = None,
    *, expected_claim: str | None = None, proxy_route: ProxyRoute | None = None,
) -> dict[str, Any]:
    """Run same-process pre account/read -> rateLimits/read -> post account/read."""
    try:
        session = _AppServerSession(codex_bin, codex_home, timeout, sqlite_home, proxy_route=proxy_route)
    except OSError:
        return {"consistent_identity": False, "error_code": "source_unavailable"}
    with session:
        init_err = session.initialize(codex_home)
        if init_err:
            return {"consistent_identity": False, "error_code": init_err}

        pre_res, err = _call_with_retry(
            session, "account/read", {}, default_non_protocol="source_unavailable"
        )
        if err or pre_res is None:
            return {"consistent_identity": False, "error_code": err or "source_unavailable"}
        signed_in, pre_id, id_err = _extract_account_read_identity(pre_res, codex_home)
        if not signed_in or pre_id is None:
            return {"consistent_identity": False, "error_code": id_err or "identity_unknown"}
        raw_org = pre_id["org_id"]
        claim_digest = make_claim_digest("codex", pre_id["account_id"], raw_org)
        claim_changed = expected_claim is not None and expected_claim != claim_digest

        def failure(code: str, *, live_identity_confirmed: bool = False) -> dict[str, Any]:
            # A token can list both organizations. Never reuse the old one's quota after a switch.
            if claim_changed:
                return {"consistent_identity": False, "error_code": "identity_unknown", "_cache_error": code}
            out: dict[str, Any] = {"consistent_identity": False, "error_code": code}
            if live_identity_confirmed:
                out["live_identity_confirmed"] = True
            return out

        rl_res, rl_err = _call_with_retry(
            session, "account/rateLimits/read", {}, default_non_protocol="network"
        )
        if rl_res is None:
            if rl_err not in ("network", "timeout"):
                return failure(rl_err or "source_unavailable")
            if rl_err == "timeout" and session.last_rpc_error is None:
                return failure("timeout")

        if rl_res is not None:
            rl_account_id, rl_has_org, rl_org, rl_org_conflict = _extract_rate_limits_identity(rl_res)
            if (rl_account_id is not None and rl_account_id != pre_id["account_id"]) or rl_org_conflict:
                return {"consistent_identity": False, "error_code": "identity_unknown"}
            if rl_has_org and rl_org != pre_id["org_id"]:
                return {"consistent_identity": False, "error_code": "identity_unknown"}

        # A transient rateLimits/read RPC failure can reuse old gauges only after the same identity check.
        post_res, err = _call_with_retry(
            session, "account/read", {}, default_non_protocol="source_unavailable"
        )
        if err or post_res is None:
            return failure(err or "source_unavailable")
        post_signed_in, post_id, post_err = _extract_account_read_identity(post_res, codex_home)
        if not post_signed_in or post_id is None:
            return failure(post_err or "identity_unknown")
        if post_id["account_id"] != pre_id["account_id"] or post_id["org_id"] != pre_id["org_id"]:
            return {"consistent_identity": False, "error_code": "identity_unknown"}
        if rl_res is None:
            # Emit live_identity_confirmed only for ambiguous directories where both pre and post
            # explicitly confirmed the same non-empty org_id (preserving single-org return dicts).
            is_ambiguous = directory_view("codex", codex_home).ambiguous
            has_live_org = bool(pre_id["org_id"])
            return failure(
                rl_err or "network",
                live_identity_confirmed=is_ambiguous and has_live_org,
            )

    gauges = _parse_app_server_gauges(rl_res)
    if claim_changed and not gauges:
        return {"consistent_identity": False, "error_code": "identity_unknown"}
    raw_org_name = pre_id["org_name"]
    fp8 = fingerprint("codex", pre_id["account_id"], raw_org or "")
    sanitized_org = raw_org if safe_label(raw_org) else (fingerprint(raw_org) if raw_org else None)
    sanitized_org_name = raw_org_name if safe_label(raw_org_name) else None
    updated_at = to_utc_iso(rl_res.get("fetchedAt")) or utc_iso()
    return {
        "consistent_identity": True,
        "claim_digest": claim_digest,
        "account_fp8": fp8,
        "org_id": sanitized_org,
        "org_name": sanitized_org_name,
        "gauges_by_channel": {"codex": gauges},
        "updated_at": updated_at if gauges else None,
        "error_code": None if gauges else "limits_missing",
    }


def _initial_reading_from_probe(probe_res: dict[str, Any]) -> dict[str, Any]:
    return {
        "status": "ok" if probe_res.get("error_code") is None else "unknown",
        "error_code": probe_res.get("error_code"),
        "identity_verified": True,
        "claim_digest": probe_res["claim_digest"],
        "gauges_by_channel": probe_res.get("gauges_by_channel") or {},
        "updated_at": probe_res.get("updated_at"),
    }


def _await_probe_future(fut) -> dict[str, Any]:
    try:
        return fut.result()
    except (TimeoutError, subprocess.TimeoutExpired):
        return {"consistent_identity": False, "error_code": "timeout"}
    except ProxyBlockedError:
        raise
    except Exception:
        return {"consistent_identity": False, "error_code": "source_unavailable"}


class CodexAccountAdapter:
    """Isolated local CODEX_HOME adapter using short-lived `codex app-server` stdio."""

    @staticmethod
    def _cache_path(home: Path, codex_home: Path) -> Path:
        digest = hashlib.sha256(str(codex_home).encode("utf-8")).hexdigest()[:12]
        return local_registry_path(home, "codex").parent / "sqlite" / digest

    @classmethod
    def _cache_state(cls, home: Path, codex_home: Path) -> tuple[Path | None, bool]:
        cache = cls._cache_path(home, codex_home)
        try:
            ensure_private_dir(cache.parent.parent)
            ensure_private_dir(cache.parent)
            ensure_private_dir(cache)
        except OSError:
            return None, True
        return cache, not (cache / ".initialized.json").is_file()

    @staticmethod
    def _discard_cold_cache(cache: Path) -> None:
        stale = cache.with_name(f"{cache.name}.stale-{time.time_ns()}")
        try:
            os.replace(cache, stale)
        except FileNotFoundError:
            return
        shutil.rmtree(stale)

    def _probe_with_cache(
        self, codex_bin: Path, home: Path, codex_home: Path, timeout: float,
        *, expected_claim: str | None = None, proxy_route: ProxyRoute | None = None,
    ) -> dict[str, Any]:
        sqlite_home, cold = self._cache_state(home, codex_home)
        effective_timeout = max(float(timeout), _COLD_MIGRATION_TIMEOUT) if cold else timeout
        try:
            result = _probe_codex_home(codex_bin, codex_home, effective_timeout, sqlite_home,
                                       expected_claim=expected_claim, proxy_route=proxy_route)
        except Exception:
            if cold and sqlite_home is not None:
                self._discard_cold_cache(sqlite_home)
            raise
        cache_error = result.pop("_cache_error", result.get("error_code"))
        if sqlite_home is not None and cold and not result.get("consistent_identity"):
            self._discard_cold_cache(sqlite_home)
        elif sqlite_home is not None and not cold and cache_error in ("timeout", "source_unavailable"):
            try:
                (sqlite_home / ".initialized.json").unlink(missing_ok=True)
            except OSError:
                pass
        if sqlite_home is not None and result.get("consistent_identity"):
            try:
                atomic_write_json(sqlite_home / ".initialized.json", {"initialized": True}, mode=0o600)
            except OSError:
                pass
        return result

    def remove_account_cache(self, home: Path, locator: dict[str, Any]) -> None:
        codex_home = resolve_locator_path(locator, home)
        if codex_home is not None:
            cache = self._cache_path(home, codex_home)
            if cache.exists():
                shutil.rmtree(cache)
        remove_managed_slot(home, "codex", locator)

    def check_isolation_canary(self, timeout: float, home: Path | None = None,
                               *, proxy_route: ProxyRoute | None = None) -> tuple[bool, str | None]:
        codex_bin = find_executable("codex", home, env_var="CODEX_BIN")
        if codex_bin is None:
            return False, "source_missing"
        canary_sqlite: Path | None = None
        if home is not None:
            candidate = local_registry_path(resolve_home(home), "codex").parent / "sqlite" / "_canary"
            try:
                ensure_private_dir(candidate.parent.parent)
                ensure_private_dir(candidate.parent)
                ensure_private_dir(candidate)
                canary_sqlite = candidate
            except OSError:
                canary_sqlite = None
        err_code: str | None = None
        res: dict[str, Any] | None = None
        try:
            with tempfile.TemporaryDirectory(prefix="codex-canary-") as tmp_dir:
                canary_dir = Path(tmp_dir)
                os.chmod(canary_dir, 0o700)
                with _AppServerSession(codex_bin, canary_dir, timeout, sqlite_home=canary_sqlite,
                                       proxy_route=proxy_route) as session:
                    init_err = session.initialize(canary_dir)
                    if init_err:
                        err_code = init_err
                    else:
                        res, call_err = session.call("account/read", {})
                        if call_err or res is None:
                            if call_err == "source_unavailable" and session.last_rpc_error is not None:
                                err_code = _classify_step_rpc_error(
                                    session.last_rpc_error, default_non_protocol="source_unavailable"
                                )
                            else:
                                err_code = call_err or "source_unavailable"
            if err_code is not None:
                if canary_sqlite is not None and err_code in ("timeout", "source_unavailable"):
                    with suppress(OSError):
                        self._discard_cold_cache(canary_sqlite)
                return False, err_code
            assert res is not None
            account = res.get("account")
            if (
                account is not None
                or res.get("loggedIn") is True
                or res.get("signedIn") is True
                or _nonempty_str(res.get("userId")) is not None
                or _nonempty_str(res.get("accountId")) is not None
            ):
                return False, "isolation_unverified"
            return True, None
        except OSError:
            if canary_sqlite is not None:
                with suppress(OSError):
                    self._discard_cold_cache(canary_sqlite)
            return False, "source_unavailable"

    def inspect_account(self, entry: dict[str, Any], home: Path, timeout: float,
                        *, proxy_route: ProxyRoute | None = None) -> dict[str, Any]:
        return self.fetch_account(entry, home, timeout, **route_kwargs(self.fetch_account, proxy_route))

    def fetch_account(self, entry: dict[str, Any], home: Path, timeout: float,
                        *, proxy_route: ProxyRoute | None = None) -> dict[str, Any]:
        codex_bin = find_executable("codex", home, env_var="CODEX_BIN")
        if codex_bin is None:
            return {"consistent_identity": False, "error_code": "source_missing"}
        target_dir = resolve_locator_path(entry["locator"], home)
        if target_dir is None or not target_dir.is_dir():
            return {"consistent_identity": False, "error_code": "identity_unknown"}
        expected_claim = _nonempty_str(entry.get("claim_digest"))
        return self._probe_with_cache(codex_bin, home, target_dir, timeout,
                                      expected_claim=expected_claim, proxy_route=proxy_route)

    def prepare_add(
        self,
        home: Path,
        spec: dict[str, Any],
        members: list[dict[str, Any]],
        timeout: float,
        *, proxy_route: ProxyRoute | None = None,
    ) -> tuple[list[dict[str, Any]], str | None, bool, str | None]:
        raw_dir = spec.get("codex_home")
        if not isinstance(raw_dir, str) or not raw_dir.strip():
            return [], "invalid_codex_home", False, "无效的 CODEX_HOME 目录"
        target_path = Path(raw_dir).expanduser().resolve(strict=False)
        if is_forbidden_ao_path(target_path, home):
            return [], "forbidden_path", False, "禁止使用 ~/.ao/ 下的目录作为 Codex 账号目录"
        if not target_path.is_dir():
            return [], "source_missing", False, "指定的 CODEX_HOME 目录不存在"

        codex_bin = find_executable("codex", home, env_var="CODEX_BIN")
        if codex_bin is None:
            return [], "source_missing", False, "未找到 codex CLI"

        default_path = (home / ".codex").resolve(strict=False)
        existing_active = [m for m in members if m.get("state") != "account_missing"]
        existing_paths = {resolve_locator_path(m["locator"], home) for m in existing_active}
        need_default_probe = (
            not existing_active
            and target_path != default_path
            and default_path.is_dir()
            and not is_forbidden_ao_path(default_path, home)
        )
        with ThreadPoolExecutor(max_workers=3 if need_default_probe else 2) as pool:
            canary_fut = pool.submit(self.check_isolation_canary, timeout, home=home,
                                     **route_kwargs(self.check_isolation_canary, proxy_route))
            target_fut = pool.submit(self._probe_with_cache, codex_bin, home, target_path, timeout, proxy_route=proxy_route)
            default_fut = (
                pool.submit(self._probe_with_cache, codex_bin, home, default_path, timeout, proxy_route=proxy_route)
                if need_default_probe
                else None
            )
            try:
                iso_ok, canary_err = canary_fut.result()
            except ProxyBlockedError:
                raise
            except (TimeoutError, subprocess.TimeoutExpired):
                iso_ok, canary_err = False, "timeout"
            except Exception:
                iso_ok, canary_err = False, "source_unavailable"
            if not iso_ok:
                _await_probe_future(target_fut)
                if default_fut is not None:
                    _await_probe_future(default_fut)
                return [], canary_err or "isolation_unverified", False, "空 CODEX_HOME 隔离哨兵未通过"
            probed = _await_probe_future(target_fut)
            def_probe = _await_probe_future(default_fut) if default_fut is not None else None

        if not probed.get("consistent_identity"):
            return [], probed.get("error_code") or "identity_unknown", True, "四向身份核验未通过"

        matched = next(
            (m for m in existing_active if m.get("claim_digest") == probed["claim_digest"]),
            None,
        )
        adopt_existing = (
            matched
            if spec.get("adopt_isolated_slot")
            and target_path != default_path
            and matched is not None
            and matched["locator"].get("kind") == "codex_default"
            else None
        )
        if (matched is not None and adopt_existing is None) or target_path in existing_paths:
            message = (
                "该账号已独立登记，无需重复添加"
                if spec.get("adopt_isolated_slot") and matched is not None
                and matched["locator"].get("kind") != "codex_default"
                else "该账号或目录已登记"
            )
            return [], "identity_conflict", True, message

        to_add: list[dict[str, Any]] = []
        if def_probe is not None and def_probe.get("consistent_identity"):
            if def_probe["claim_digest"] == probed["claim_digest"]:
                if spec.get("adopt_isolated_slot"):
                    pass
                elif spec.get("collapse_matching_default"):
                    entry = new_member_entry(
                        source_kind="local_native",
                        locator={"kind": "codex_default"},
                        org_id=def_probe.get("org_id"),
                        org_name=def_probe.get("org_name"),
                        account_fp8=def_probe["account_fp8"],
                        claim_digest=def_probe["claim_digest"],
                        identity_verified=True,
                        is_default=True,
                        alias=str(spec.get("alias") or ""),
                        state="active",
                    )
                    entry["_initial_reading"] = _initial_reading_from_probe(def_probe)
                    return [entry], None, True, None
                else:
                    return [], "identity_conflict", False, "默认目录与指定目录返回相同规范身份，拒绝重复登记"
            if def_probe["claim_digest"] != probed["claim_digest"]:
                default_entry = new_member_entry(
                    source_kind="local_native",
                    locator={"kind": "codex_default"},
                    org_id=def_probe.get("org_id"),
                    org_name=def_probe.get("org_name"),
                    account_fp8=def_probe["account_fp8"],
                    claim_digest=def_probe["claim_digest"],
                    identity_verified=True,
                    is_default=True,
                    alias="",
                    state="active",
                )
                default_entry["_implicit_default_backfill"] = True
                default_entry["_initial_reading"] = _initial_reading_from_probe(def_probe)
                to_add.append(default_entry)

        locator = (
            {"kind": "codex_default"}
            if target_path == default_path
            else {"kind": "codex_home", "path": str(target_path)}
        )
        is_default = bool(adopt_existing["is_default"]) if adopt_existing is not None else (not existing_active) and (not to_add)
        target_entry = new_member_entry(
            source_kind="local_native",
            locator=locator,
            org_id=probed.get("org_id"),
            org_name=probed.get("org_name"),
            account_fp8=probed["account_fp8"],
            claim_digest=probed["claim_digest"],
            identity_verified=True,
            is_default=is_default,
            alias=str(spec.get("alias") or ""),
            state="active",
        )
        target_entry["_initial_reading"] = _initial_reading_from_probe(probed)
        if adopt_existing is not None:
            target_entry["_adopt_target_key"] = adopt_existing["account_key"]
        to_add.append(target_entry)
        return to_add, None, True, None


class CodexProvider(ProviderPlugin):
    account_adapter = CodexAccountAdapter()
    provider_id = "codex"
    order = 10
    channels = (
        Channel("codex", "Codex", (MONTH, WEEK, DAY, FIVE_HOURS),
                "M 4.201 3.687;C 4.81 1.402 7.466 0.854 9.328 2.45;C 9.507 2.603 9.748 2.66 9.976 2.603;"
                "C 12.245 2.036 13.964 3.755 13.397 6.024;C 13.34 6.252 13.397 6.493 13.55 6.672;"
                "C 15.146 8.534 14.598 11.19 12.313 11.799;C 12.062 11.866 11.866 12.062 11.799 12.313;"
                "C 11.19 14.598 8.534 15.146 6.672 13.55;C 6.493 13.397 6.252 13.34 6.024 13.397;"
                "C 3.755 13.964 2.036 12.245 2.603 9.976;C 2.66 9.748 2.603 9.507 2.45 9.328;"
                "C 0.854 7.466 1.402 4.81 3.687 4.201;C 3.938 4.134 4.134 3.938 4.201 3.687;Z;"
                "M 2.799 3.313;L 3.313 2.799;C -0.083 3.705 -0.897 7.651 1.35 10.272;L 1.197 9.624;"
                "C 0.364 12.955 3.045 15.636 6.376 14.803;L 5.728 14.65;"
                "C 8.349 16.897 12.295 16.083 13.201 12.687;L 12.687 13.201;"
                "C 16.083 12.295 16.897 8.349 14.65 5.728;L 14.803 6.376;"
                "C 15.636 3.045 12.955 0.364 9.624 1.197;L 10.272 1.35;"
                "C 7.651 -0.897 3.705 -0.083 2.799 3.313;Z;M 4.506 6.416;L 5.906 8.416;L 5.906 7.584;"
                "L 4.506 9.584;C 4.276 9.912 4.356 10.364 4.684 10.594;"
                "C 5.012 10.824 5.464 10.744 5.694 10.416;L 7.094 8.416;"
                "C 7.269 8.166 7.269 7.834 7.094 7.584;L 5.694 5.584;"
                "C 5.464 5.256 5.012 5.176 4.684 5.406;C 4.356 5.636 4.276 6.088 4.506 6.416;Z;"
                "M 8.6 10.725;L 11 10.725;C 11.4 10.725 11.725 10.4 11.725 10;"
                "C 11.725 9.6 11.4 9.275 11 9.275;L 8.6 9.275;C 8.2 9.275 7.875 9.6 7.875 10;"
                "C 7.875 10.4 8.2 10.725 8.6 10.725;Z"),
    )
    display_name = "Codex"
    slow = False
    default_timeout = 30.0
    default_retries = 1

    def account_capabilities(self, home: Path) -> dict[str, Any]:
        return {
            "quota_scope": "multi_isolated",
            "manage_mode": "local_registry",
            "isolation_verified": False,
            "supports_add_remove": True,
        }

    def detect(self, home: Path) -> bool:
        return codex_auth_path(home).is_file() or local_registry_path(home, self.provider_id).exists()

    def fetch(self, home: Path, timeout: float, *, proxy_route: ProxyRoute | None = None) -> list[ChannelResult]:
        try:
            auth = read_codex_auth(home)
            if auth is not None:
                gauges, status, code = _fetch_wham_direct(auth, timeout, proxy_route=proxy_route)
                if gauges:
                    return [ChannelResult.ok("codex", gauges)]
                return [ChannelResult.failure("codex", status or "error", code or "network", detected=True)]
            return [ChannelResult.failure("codex", "auth_required", "auth_required", detected=True)]
        except ProxyBlockedError:
            raise
        except Exception as exc:
            return [
                ChannelResult.failure(
                    "codex",
                    "error",
                    "network",
                    detected=True,
                    detail=sanitize_error_text(str(exc)),
                )
            ]
