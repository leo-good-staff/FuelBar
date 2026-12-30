"""Antigravity provider plugin: `agy usage --output-format json` dual cards."""

from __future__ import annotations

import base64
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import contextmanager, nullcontext
from functools import cache
import json
import math
import os
from pathlib import Path
import re
import signal
import subprocess
import tempfile
import time
from typing import Any

from ..account_registry import (
    fingerprint,
    is_forbidden_ao_path,
    local_registry_path,
    make_claim_digest,
    new_member_entry,
    remove_managed_slot,
    resolve_locator_path,
)
from ..base import WEEK, FIVE_HOURS, Channel, ChannelResult, ProviderPlugin
from ..credentials import atomic_write_bytes, find_executable, read_json_dict, read_regular_file, sanitize_error_text
from ..proxy_guard import ProxyBlockedError, ProxyRoute, cli_env, route_kwargs
from ..schema import GaugeWindow, clamp_pct, to_utc_iso, utc_iso
from ..store import append_daemon_log

AUTH_RETRY_DELAY_SEC = 1.5

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_AUTH_KEYWORDS = (
    "not logged in",
    "please log in",
    "login required",
    "unauthenticated",
    "sign in",
)
_UNKNOWN_FLAG_KEYWORDS = (
    "unknown flag",
    "unknown shorthand",
    "flag provided but not defined",
    "flags provided but not defined",
    "unknown subcommand",
    "unknown command",
)
_TOKEN_RELATIVE_PATHS = tuple(
    Path(folder) / filename
    for folder in ("antigravity-cli", "antigravity-acp")
    for filename in ("antigravity-oauth-token-unified", "antigravity-oauth-token")
)
_LOG_EMAIL_RES = (
    re.compile(r"applyAuthResult:\s*email=([^\s,;]+)", re.IGNORECASE),
    re.compile(r"authenticated successfully as\s+([^\s,;]+)", re.IGNORECASE),
)
_MIN_ENV_KEYS = ("PATH", "HOME", "TMPDIR", "LANG")


def _strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text or "")


def _extract_json_payload(raw_stdout: str) -> dict[str, Any] | None:
    cleaned = _strip_ansi(raw_stdout).strip()
    if not cleaned:
        return None
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else None
    except ValueError:
        pass
    idx = cleaned.find("{")
    if idx != -1:
        try:
            parsed = json.loads(cleaned[idx:])
            return parsed if isinstance(parsed, dict) else None
        except ValueError:
            return None
    return None


def _extract_buckets(payload: dict[str, Any]) -> dict[str, dict[str, Any]] | None:
    legacy = payload.get("quota")
    if isinstance(legacy, dict):
        return legacy
    status = payload.get("status")
    if not isinstance(status, str) or status.upper() != "SUCCESS":
        return None
    command = payload.get("command")
    if not isinstance(command, dict) or command.get("name") != "usage":
        return None
    data = command.get("data")
    groups = data.get("groups") if isinstance(data, dict) else None
    if not isinstance(groups, list):
        return None
    buckets_out: dict[str, dict[str, Any]] = {}
    for group in groups:
        if not isinstance(group, dict):
            continue
        group_name = str(group.get("name") or "").casefold()
        buckets = group.get("buckets")
        if not isinstance(buckets, list):
            continue
        for bucket in buckets:
            if not isinstance(bucket, dict):
                continue
            bid = bucket.get("id")
            if bid in {"gemini-5h", "gemini-weekly", "3p-5h", "3p-weekly"}:
                buckets_out[bid] = bucket
                continue
            win = bucket.get("window")
            if win not in {"5h", "weekly"}:
                continue
            if "gemini" in group_name:
                buckets_out[f"gemini-{win}"] = bucket
            elif "claude" in group_name or "gpt" in group_name:
                buckets_out[f"3p-{win}"] = bucket
    return buckets_out


def _parse_text_fallback(raw_stdout: str) -> dict[str, dict[str, Any]]:
    cleaned = _strip_ansi(raw_stdout)
    out: dict[str, dict[str, Any]] = {}
    for line in cleaned.splitlines():
        parts = [p.strip() for p in line.split("\t") if p.strip()]
        if len(parts) < 3:
            continue
        group_low = parts[0].casefold()
        label_low = parts[1].casefold()
        m_pct = re.search(r"(\d+(?:\.\d+)?)\s*%", parts[2])
        if not m_pct:
            continue
        frac = float(m_pct.group(1)) / 100.0
        reset_val = parts[3] if len(parts) >= 4 else None
        win = "5h" if ("5" in label_low or "five" in label_low) else ("weekly" if "week" in label_low else None)
        if win is None:
            continue
        prefix = "gemini" if "gemini" in group_low else ("3p" if ("claude" in group_low or "gpt" in group_low) else None)
        if prefix:
            out[f"{prefix}-{win}"] = {"remaining_fraction": frac, "reset_time": reset_val}
    return out


def _build_channel_from_buckets(
    channel_id: str,
    buckets: dict[str, dict[str, Any]],
    key_weekly: str,
    key_5h: str,
) -> ChannelResult:
    gauges: list[GaugeWindow] = []
    for key, period, window_minutes in (
        (key_weekly, "周", 10080),
        (key_5h, "5h", 300),
    ):
        bucket = buckets.get(key)
        if not isinstance(bucket, dict) or bucket.get("disabled") is True:
            continue
        raw_frac = bucket.get("remaining_fraction")
        if raw_frac is None or isinstance(raw_frac, bool):
            continue
        try:
            frac = float(raw_frac)
        except (TypeError, ValueError):
            return ChannelResult.failure(channel_id, "error", "parse", detected=True)
        if not math.isfinite(frac) or not (0.0 <= frac <= 1.0):
            return ChannelResult.failure(channel_id, "error", "parse", detected=True)
        gauges.append(
            GaugeWindow(
                period=period,
                window_minutes=window_minutes,
                remaining_pct=clamp_pct(frac * 100.0),
                resets_at=to_utc_iso(bucket.get("reset_time")),
            )
        )
    if not gauges:
        return ChannelResult.failure(channel_id, "error", "parse", detected=True)
    return ChannelResult.ok(channel_id, gauges)


def _reap_process(proc: subprocess.Popen[str]) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (AttributeError, OSError, ProcessLookupError):
        try:
            proc.kill()
        except (AttributeError, OSError):
            pass
    try:
        proc.wait()
    except (AttributeError, OSError, subprocess.TimeoutExpired):
        pass


def _find_token_file(gemini_dir: Path) -> Path | None:
    for relative in _TOKEN_RELATIVE_PATHS:
        candidate = gemini_dir / relative
        try:
            if candidate.is_file() and candidate.stat().st_size > 0:
                return candidate
        except OSError:
            continue
    return None


def _jwt_payload(token: Any) -> dict[str, Any] | None:
    if not isinstance(token, str):
        return None
    parts = token.split(".")
    if len(parts) != 3 or not parts[1]:
        return None
    try:
        payload = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
    except (ValueError, TypeError, UnicodeDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _clean_identity_text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip().strip('"\'<>[](){}')
    return cleaned or None


def _read_token_identity(token_file: Path) -> tuple[str | None, str | None, bool]:
    data = read_json_dict(token_file)
    if data is None:
        return None, None, False
    direct_email = _clean_identity_text(data.get("id_token_email"))
    payload = _jwt_payload(data.get("id_token"))
    jwt_email = _clean_identity_text(payload.get("email")) if payload else None
    subject = _clean_identity_text(payload.get("sub")) if payload else None
    if direct_email and jwt_email and direct_email.casefold() != jwt_email.casefold():
        return None, None, True
    return direct_email or jwt_email, subject, False


def _log_emails(log_text: str) -> set[str]:
    found: set[str] = set()
    for pattern in _LOG_EMAIL_RES:
        for match in pattern.finditer(log_text):
            email = _clean_identity_text(match.group(1))
            if email:
                found.add(email.casefold())
    return found


def _canonical_agy_identity(
    token_file: Path | None, log_text: str,
) -> tuple[str | None, str | None, bool]:
    token_email, subject, token_conflict = _read_token_identity(token_file) if token_file is not None else (None, None, False)
    emails = _log_emails(log_text)
    if token_conflict or len(emails) > 1:
        return None, None, True
    log_email = next(iter(emails), None)
    if token_email and log_email and token_email.casefold() != log_email:
        return None, None, True
    email = (log_email or token_email or "").casefold() or None
    if email is None and subject is None:
        return None, None, True
    canonical_id = subject or email
    if canonical_id is None:
        return None, None, True
    return canonical_id, email if subject else None, False


def _agy_env(gemini_dir: Path | None) -> dict[str, str]:
    env = {key: os.environ[key] for key in _MIN_ENV_KEYS if key in os.environ}
    env["AGY_CLI_DISABLE_AUTO_UPDATE"] = "true"
    if gemini_dir is not None:
        env.update({
            "AGY_CLI_FORCE_FILE_TOKEN_STORAGE": "true",
            "GEMINI_CLI_HOME": str(gemini_dir),
            "GEMINI_HOME": str(gemini_dir),
        })
    return env


@cache
def _browser_shim_source() -> tempfile.TemporaryDirectory:
    """Reuse the script inode to avoid macOS first-execution latency on every poll."""
    source = tempfile.TemporaryDirectory(prefix="ai-quota-opener-")
    script = Path(source.name) / "open"
    script.write_text('#!/bin/sh\n: > "$AI_QUOTA_BROWSER_BLOCKED" 2>/dev/null || true\nexit 1\n', encoding="utf-8")
    script.chmod(0o755)
    return source


@contextmanager
def _no_browser_env(base_env: Mapping[str, str]) -> Iterator[dict[str, str]]:
    """Keep quota probes, including legacy slash commands, from launching a browser."""
    with tempfile.TemporaryDirectory(prefix="ai-quota-nobrowser-") as directory:
        shim_dir = Path(directory)
        shim_dir.chmod(0o700)
        sentinel = shim_dir / "browser_blocked"
        source = _browser_shim_source()
        for name in ("open", "xdg-open"):
            (shim_dir / name).hardlink_to(Path(source.name) / "open")
        env = dict(base_env)
        env["AI_QUOTA_BROWSER_BLOCKED"] = str(sentinel)
        env["PATH"] = directory + os.pathsep + (env.get("PATH") or os.defpath)
        env["BROWSER"] = "/usr/bin/true"
        yield env


@contextmanager
def _staged_default_agy_runtime(source_gemini_dir: Path | None) -> Iterator[tuple[Path, Path]]:
    """Keep the login keychain reachable without loading interactive plugins or MCP servers."""
    with tempfile.TemporaryDirectory(prefix="ai-quota-agy-rt-") as directory:
        root = Path(directory)
        root.chmod(0o700)
        cwd, gdir = root / "cwd", root / "gemini"
        cwd.mkdir(mode=0o700)
        gdir.mkdir(mode=0o700)
        cfg = gdir / "config"
        cfg.mkdir(mode=0o700)
        atomic_write_bytes(cfg / ".migrated", b"")
        atomic_write_bytes(cfg / "config.json", b"{}\n")
        atomic_write_bytes(cfg / "mcp_config.json", b"{}\n")

        if source_gemini_dir is not None and not source_gemini_dir.is_symlink() and source_gemini_dir.is_dir():
            for rel in (
                *_TOKEN_RELATIVE_PATHS,
                Path("antigravity-cli/installation_id"),
                Path("antigravity-cli/jetski_state.pbtxt"),
            ):
                src = source_gemini_dir / rel
                if src.parent.is_symlink() or not src.parent.is_dir() or src.is_symlink() or not src.is_file():
                    continue
                try:
                    data = read_regular_file(src, limit=262_144)
                except (OSError, ValueError):
                    continue
                atomic_write_bytes(gdir / rel, data)
        yield gdir, cwd


@contextmanager
def _agy_usage_runtime(
    gemini_dir: Path | None, default_gemini_dir: Path | None,
) -> Iterator[tuple[Path, Path | None, dict[str, str]]]:
    # Only an explicit account slot forces file storage and persists refreshed tokens.
    runtime = (
        _staged_default_agy_runtime(default_gemini_dir) if gemini_dir is None
        else nullcontext((gemini_dir, None))
    )
    with runtime as (gdir, cwd):
        base_env = _agy_env(gemini_dir)
        if gemini_dir is None:
            base_env.update(GEMINI_CLI_HOME=str(gdir), GEMINI_HOME=str(gdir))
        with _no_browser_env(base_env) as env:
            yield gdir, cwd, env


def _run_agy_usage(
    command: list[str], env: Mapping[str, str], timeout: float, *,
    proxy_route: ProxyRoute | None = None, cwd: Path | str | None = None,
) -> tuple[int, str, str] | None:
    """Drain both pipes during the probe. A blocked browser request returns None."""
    if cwd is None:
        with tempfile.TemporaryDirectory(prefix="ai-quota-agy-cwd-") as clean_cwd:
            return _run_agy_usage(command, env, timeout, proxy_route=proxy_route, cwd=clean_cwd)
    sentinel = Path(env["AI_QUOTA_BROWSER_BLOCKED"])
    sentinel.unlink(missing_ok=True)
    proc = subprocess.Popen(
        [*command, "--output-format", "json"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=str(cwd),
        env=cli_env(env, proxy_route),
        start_new_session=True,
    )
    deadline = time.monotonic() + timeout
    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            io = pool.submit(proc.communicate, timeout=timeout)
            while not io.done() and not sentinel.exists():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(command, timeout)
                wait([io], timeout=min(0.05, remaining))
            # Check even on immediate exit: the shim itself returns nonzero.
            if sentinel.exists():
                wait([io], timeout=min(0.05, max(0, deadline - time.monotonic())))
                _reap_process(proc)
                return None
            out, err = io.result()
        except BaseException:
            _reap_process(proc)
            raise
    combined = _strip_ansi(f"{err}\n{out}").casefold() if proc.returncode else ""
    return proc.returncode, out, combined


def _run_isolated_agy(
    agy_bin: Path, gemini_dir: Path | None, timeout: float, *, proxy_route: ProxyRoute | None = None,
    default_gemini_dir: Path | None = None,
) -> dict[str, Any]:
    fd, raw_log = tempfile.mkstemp(prefix="ai-quota-agy-", suffix=".log")
    os.close(fd)
    log_path = Path(raw_log)
    os.chmod(log_path, 0o600)
    extra_logfile = ["--log-file", str(log_path)]
    extra_vmodule = [*extra_logfile, "--vmodule=http_helpers=2"]
    attempts = (
        [*extra_vmodule, "usage"],
        [*extra_logfile, "usage"],
        ["usage"],
        [*extra_vmodule, "--print", "/usage"],
        ["--print", "/usage"],
    )
    try:
        with _agy_usage_runtime(gemini_dir, default_gemini_dir) as (gdir, cwd, env):
            command = [str(agy_bin), f"--gemini_dir={gdir}"]
            token_file = _find_token_file(gdir)
            for args in attempts:
                result = _run_agy_usage([*command, *args], env, timeout, proxy_route=proxy_route, cwd=cwd)
                if result is None:
                    break
                rc, out, combined = result
                if rc == 0 or not any(keyword in combined for keyword in _UNKNOWN_FLAG_KEYWORDS):
                    break
            else:
                return {"error_code": "source_unavailable"}
            log_text = ""
            try:
                if log_path.is_file():
                    log_text = log_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                pass
            if result is None:
                return {"error_code": "auth_blocked", "auth_reason": "browser_blocked", "log_text": log_text}
            if rc != 0:
                auth_kw = next((keyword for keyword in _AUTH_KEYWORDS if keyword in combined), None)
                if auth_kw is not None:
                    return {
                        "error_code": "auth_blocked",
                        "auth_reason": f"cli_keyword:{auth_kw.replace(' ', '_')}",
                        "log_text": log_text,
                    }
                return {"error_code": "network", "log_text": log_text}
            # Verify the same token the CLI saw before the default runtime is removed.
            identity = _canonical_agy_identity(token_file, log_text)
        payload = _extract_json_payload(out)
        buckets = _extract_buckets(payload) if payload is not None else None
        if buckets is None and payload is not None and isinstance(payload.get("response"), str):
            buckets = _parse_text_fallback(payload["response"])
        if buckets is None:
            buckets = _parse_text_fallback(out) or None
        return {"payload": payload, "buckets": buckets, "log_text": log_text, "identity": identity, "error_code": None}
    except subprocess.TimeoutExpired:
        return {"error_code": "timeout"}
    except OSError:
        return {"error_code": "source_unavailable"}
    finally:
        try:
            log_path.unlink(missing_ok=True)
        except OSError:
            pass


def _probe_gemini_dir(
    agy_bin: Path,
    gemini_dir: Path,
    timeout: float,
    *,
    default_login: bool = False,
    proxy_route: ProxyRoute | None = None,
    retry_transient_auth: bool = False,
    log_home: Path | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    if not default_login and _find_token_file(gemini_dir) is None:
        return {"consistent_identity": False, "error_code": "auth_blocked"}
    deadline = time.monotonic() + timeout
    gdir_arg = None if default_login else gemini_dir
    default_dir_arg = gemini_dir if default_login else None
    result = _run_isolated_agy(
        agy_bin, gdir_arg, timeout, proxy_route=proxy_route,
        default_gemini_dir=default_dir_arg,
    )
    if (
        result.get("error_code") == "auth_blocked"
        and retry_transient_auth
        and (default_login or _find_token_file(gemini_dir) is not None)
    ):
        mode = "default" if default_login else "slot"
        first_reason = result.get("auth_reason") or "auth_blocked"
        remaining = deadline - time.monotonic()
        if remaining > 1.0:
            sleep_fn(min(AUTH_RETRY_DELAY_SEC, remaining * 0.25))
            retry_timeout = deadline - time.monotonic()
            if retry_timeout > 0:
                result = _run_isolated_agy(
                    agy_bin, gdir_arg, retry_timeout, proxy_route=proxy_route,
                    default_gemini_dir=default_dir_arg,
                )
                if log_home is not None:
                    if result.get("error_code") is None:
                        append_daemon_log(
                            f"antigravity auth_blocked recovered on retry: mode={mode} reason={first_reason}",
                            log_home,
                        )
                    else:
                        second_reason_or_err = result.get("auth_reason") or result.get("error_code")
                        append_daemon_log(
                            f"antigravity auth_blocked confirmed: mode={mode} first={first_reason} "
                            f"second={second_reason_or_err}",
                            log_home,
                        )
            elif log_home is not None:
                append_daemon_log(
                    f"antigravity auth_blocked confirmed: mode={mode} first={first_reason} second=budget_exhausted",
                    log_home,
                )
        elif log_home is not None:
            append_daemon_log(
                f"antigravity auth_blocked confirmed: mode={mode} first={first_reason} second=budget_exhausted",
                log_home,
            )
    if result.get("error_code"):
        return {"consistent_identity": False, "error_code": result["error_code"]}
    canonical_id, canonical_org, conflict = result["identity"]
    if conflict or canonical_id is None:
        return {"consistent_identity": False, "error_code": "identity_unknown"}
    buckets = result.get("buckets")
    if not isinstance(buckets, dict):
        return {"consistent_identity": False, "error_code": "parse"}
    channels = (
        _build_channel_from_buckets("agy-gemini", buckets, "gemini-weekly", "gemini-5h"),
        _build_channel_from_buckets("agy-claude", buckets, "3p-weekly", "3p-5h"),
    )
    gauges = {channel.id: channel.gauges for channel in channels}
    has_gauges = any(gauges.values())
    return {
        "consistent_identity": True,
        "claim_digest": make_claim_digest("antigravity", canonical_id, canonical_org),
        "account_fp8": fingerprint("antigravity", canonical_id, canonical_org or ""),
        "org_id": None,
        "org_name": None,
        "gauges_by_channel": gauges,
        "updated_at": utc_iso() if has_gauges else None,
        "error_code": None if has_gauges else "limits_missing",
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


class AntigravityAccountAdapter:
    def check_isolation_canary(self, timeout: float, home: Path | None = None,
                               *, proxy_route: ProxyRoute | None = None) -> tuple[bool, str | None]:
        if home is None:
            return False, "source_unavailable"
        agy_bin = find_executable("agy", home, env_var="AGY_BIN")
        if agy_bin is None:
            return False, "source_missing"
        try:
            with tempfile.TemporaryDirectory(prefix="agy-canary-") as tmp_dir:
                canary_dir = Path(tmp_dir)
                os.chmod(canary_dir, 0o700)
                result = _run_isolated_agy(agy_bin, canary_dir, min(max(0.5, timeout), 5.0), proxy_route=proxy_route)
        except OSError:
            return False, "source_unavailable"
        payload = result.get("payload")
        if result.get("buckets") or (isinstance(payload, dict) and str(payload.get("status", "")).upper() == "SUCCESS"):
            return False, "isolation_unverified"
        if result.get("error_code") in ("auth_blocked", "timeout"):
            return True, None
        return False, result.get("error_code") or "isolation_unverified"

    def inspect_account(self, entry: dict[str, Any], home: Path, timeout: float,
                        *, proxy_route: ProxyRoute | None = None) -> dict[str, Any]:
        return self.fetch_account(entry, home, timeout, **route_kwargs(self.fetch_account, proxy_route))

    def remove_account_cache(self, home: Path, locator: dict[str, Any]) -> None:
        remove_managed_slot(home, "antigravity", locator)

    def fetch_account(self, entry: dict[str, Any], home: Path, timeout: float,
                        *, proxy_route: ProxyRoute | None = None) -> dict[str, Any]:
        target_dir = resolve_locator_path(entry["locator"], home)
        if target_dir is None or not target_dir.is_dir():
            return {"consistent_identity": False, "error_code": "identity_unknown"}
        default_login = entry["locator"].get("kind") == "gemini_default"
        if not default_login and _find_token_file(target_dir) is None:
            return {"consistent_identity": False, "error_code": "auth_blocked"}
        agy_bin = find_executable("agy", home, env_var="AGY_BIN")
        if agy_bin is None:
            return {"consistent_identity": False, "error_code": "source_missing"}
        # Preserve the original path so staging can reject a symlinked default root.
        source_dir = home / ".gemini" if default_login else target_dir
        return _probe_gemini_dir(
            agy_bin, source_dir, timeout, default_login=default_login,
            proxy_route=proxy_route, retry_transient_auth=True, log_home=home,
        )

    def prepare_add(
        self, home: Path, spec: dict[str, Any], members: list[dict[str, Any]], timeout: float,
        *, proxy_route: ProxyRoute | None = None,
    ) -> tuple[list[dict[str, Any]], str | None, bool, str | None]:
        raw_dir = spec.get("gemini_dir")
        if not isinstance(raw_dir, str) or not raw_dir.strip():
            return [], "invalid_gemini_dir", False, "无效的 Gemini 目录"
        target_path = Path(raw_dir).expanduser().resolve(strict=False)
        if is_forbidden_ao_path(target_path, home):
            return [], "forbidden_path", False, "禁止使用 ~/.ao/ 下的目录作为 AGY 账号目录"
        if not target_path.is_dir():
            return [], "source_missing", False, "指定的 Gemini 目录不存在"
        agy_bin = find_executable("agy", home, env_var="AGY_BIN")
        if agy_bin is None:
            return [], "source_missing", False, "未找到 agy CLI"

        default_dir = home / ".gemini"
        default_path = default_dir.resolve(strict=False)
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
            target_fut = pool.submit(
                _probe_gemini_dir, agy_bin, default_dir if target_path == default_path else target_path, timeout,
                default_login=(target_path == default_path), proxy_route=proxy_route,
            )
            default_fut = (
                pool.submit(_probe_gemini_dir, agy_bin, default_dir, timeout, default_login=True, proxy_route=proxy_route)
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
                return [], canary_err or "isolation_unverified", False, "空 Gemini 目录隔离哨兵未通过"
            probed = _await_probe_future(target_fut)
            default_probe = _await_probe_future(default_fut) if default_fut is not None else None

        if not probed.get("consistent_identity"):
            return [], probed.get("error_code") or "identity_unknown", True, "AGY 身份核验未通过"

        matched = next(
            (m for m in existing_active if m.get("claim_digest") == probed["claim_digest"]),
            None,
        )
        adopt_existing = (
            matched
            if spec.get("adopt_isolated_slot")
            and target_path != default_path
            and matched is not None
            and matched["locator"].get("kind") == "gemini_default"
            else None
        )
        if (matched is not None and adopt_existing is None) or target_path in existing_paths:
            message = (
                "该账号已独立登记，无需重复添加"
                if spec.get("adopt_isolated_slot") and matched is not None
                and matched["locator"].get("kind") != "gemini_default"
                else "该账号或目录已登记"
            )
            return [], "identity_conflict", True, message

        to_add: list[dict[str, Any]] = []
        if default_probe is not None and default_probe.get("consistent_identity"):
            if default_probe["claim_digest"] == probed["claim_digest"]:
                if spec.get("adopt_isolated_slot"):
                    pass
                elif spec.get("collapse_matching_default"):
                    entry = new_member_entry(
                        source_kind="local_native",
                        locator={"kind": "gemini_default"},
                        org_id=None,
                        org_name=None,
                        account_fp8=default_probe["account_fp8"],
                        claim_digest=default_probe["claim_digest"],
                        identity_verified=True,
                        is_default=True,
                        alias=str(spec.get("alias") or ""),
                        state="active",
                    )
                    entry["_initial_reading"] = _initial_reading_from_probe(default_probe)
                    return [entry], None, True, None
                else:
                    return [], "identity_conflict", False, "默认目录与指定目录返回相同规范身份，拒绝重复登记"
            if default_probe["claim_digest"] != probed["claim_digest"]:
                default_entry = new_member_entry(
                    source_kind="local_native", locator={"kind": "gemini_default"},
                    org_id=None, org_name=None, account_fp8=default_probe["account_fp8"],
                    claim_digest=default_probe["claim_digest"], identity_verified=True,
                    is_default=True, alias="", state="active",
                )
                default_entry["_implicit_default_backfill"] = True
                default_entry["_initial_reading"] = _initial_reading_from_probe(default_probe)
                to_add.append(default_entry)
        locator = {"kind": "gemini_default"} if target_path == default_path else {"kind": "gemini_dir", "path": str(target_path)}
        is_default = bool(adopt_existing["is_default"]) if adopt_existing is not None else not existing_active and not to_add
        target_entry = new_member_entry(
            source_kind="local_native", locator=locator, org_id=None, org_name=None,
            account_fp8=probed["account_fp8"], claim_digest=probed["claim_digest"],
            identity_verified=True, is_default=is_default,
            alias=str(spec.get("alias") or ""), state="active",
        )
        target_entry["_initial_reading"] = _initial_reading_from_probe(probed)
        if adopt_existing is not None:
            target_entry["_adopt_target_key"] = adopt_existing["account_key"]
        to_add.append(target_entry)
        return to_add, None, True, None


class AntigravityProvider(ProviderPlugin):
    account_adapter = AntigravityAccountAdapter()
    provider_id = "antigravity"
    order = 20
    aliases = ('agy',)
    channels = (
        Channel("agy-gemini", "Gemini", (WEEK, FIVE_HOURS),
                "M 8 0;C 8.9 5 11 7.1 16 8;C 11 8.9 8.9 11 8 16;C 7.1 11 5 8.9 0 8;C 5 7.1 7.1 5 8 0"),
        Channel("agy-claude", "Claude", (WEEK, FIVE_HOURS),
                "M 7.4 0.3;L 9.2 0.7;L 8.6 5.7;L 7.4 5.7;Z;M 11.33 1.032;L 12.689 2.278;L 9.67 6.308;"
                "L 8.63 5.708;Z;M 14.368 3.63;L 14.922 5.389;L 10.292 7.37;L 9.692 6.33;Z;M 15.7 7.4;"
                "L 15.3 9.2;L 10.3 8.6;L 10.3 7.4;Z;M 14.968 11.33;L 13.722 12.689;L 9.692 9.67;"
                "L 10.292 8.63;Z;M 12.37 14.368;L 10.611 14.922;L 8.63 10.292;L 9.67 9.692;Z;M 8.6 15.7;"
                "L 6.8 15.3;L 7.4 10.3;L 8.6 10.3;Z;M 4.67 14.968;L 3.311 13.722;L 6.33 9.692;"
                "L 7.37 10.292;Z;M 1.632 12.37;L 1.078 10.611;L 5.708 8.63;L 6.308 9.67;Z;M 0.3 8.6;"
                "L 0.7 6.8;L 5.7 7.4;L 5.7 8.6;Z;M 1.032 4.67;L 2.278 3.311;L 6.308 6.33;L 5.708 7.37;Z;"
                "M 3.63 1.632;L 5.389 1.078;L 7.37 5.708;L 6.33 6.308;Z;M 10.3 8;"
                "C 10.3 9.27 9.27 10.3 8 10.3;C 6.73 10.3 5.7 9.27 5.7 8;C 5.7 6.73 6.73 5.7 8 5.7;"
                "C 9.27 5.7 10.3 6.73 10.3 8;Z"),
    )
    display_name = "Antigravity"
    slow = True
    default_timeout = 75.0
    default_retries = 1

    def account_capabilities(self, home: Path) -> dict[str, Any]:
        return {
            "quota_scope": "multi_isolated",
            "manage_mode": "local_registry",
            "isolation_verified": False,
            "supports_add_remove": True,
        }

    def detect(self, home: Path) -> bool:
        return local_registry_path(home, self.provider_id).exists() or find_executable("agy", home, env_var="AGY_BIN") is not None

    def _pair_failure(self, status: str, error_code: str, detail: str | None = None) -> list[ChannelResult]:
        return [
            ChannelResult.failure(cid, status, error_code, detected=True, detail=detail)
            for cid in self.channel_ids
        ]

    def fetch(self, home: Path, timeout: float, *, proxy_route: ProxyRoute | None = None) -> list[ChannelResult]:
        agy_bin = find_executable("agy", home, env_var="AGY_BIN")
        if agy_bin is None:
            return [ChannelResult.not_configured(cid) for cid in self.channel_ids]

        try:
            with _agy_usage_runtime(None, home / ".gemini") as (gdir, cwd, env):
                command = [str(agy_bin), f"--gemini_dir={gdir}"]
                result = _run_agy_usage([*command, "usage"], env, timeout, proxy_route=proxy_route, cwd=cwd)
                if result and result[0] != 0 and any(keyword in result[2] for keyword in _UNKNOWN_FLAG_KEYWORDS):
                    result = _run_agy_usage([*command, "-p", "/usage"], env, timeout, proxy_route=proxy_route, cwd=cwd)

            if result is None:
                return self._pair_failure("auth_required", "auth_required")
            rc, out, combined = result
            if rc != 0:
                if any(kw in combined for kw in _AUTH_KEYWORDS):
                    return self._pair_failure("auth_required", "auth_required")
                return self._pair_failure("error", "network", detail=f"exit {rc}")

            payload = _extract_json_payload(out)
            buckets = _extract_buckets(payload) if payload is not None else None
            if buckets is None and payload is not None and isinstance(payload.get("response"), str):
                buckets = _parse_text_fallback(payload["response"])
            if buckets is None:
                text_buckets = _parse_text_fallback(out)
                buckets = text_buckets if text_buckets else None

            if not isinstance(buckets, dict) or not buckets:
                return self._pair_failure("error", "parse")

            return [
                _build_channel_from_buckets("agy-gemini", buckets, "gemini-weekly", "gemini-5h"),
                _build_channel_from_buckets("agy-claude", buckets, "3p-weekly", "3p-5h"),
            ]
        except subprocess.TimeoutExpired:
            return self._pair_failure("timeout", "timeout")
        except ProxyBlockedError:
            raise
        except Exception as exc:
            return self._pair_failure("error", "network", detail=sanitize_error_text(str(exc)))
