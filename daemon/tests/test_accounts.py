"""Offline tests for independent multi-account quota core."""

from __future__ import annotations

import base64
from dataclasses import replace
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import textwrap
import time

import pytest

from ai_quota_daemon.account_registry import read_local_members
from ai_quota_daemon.account_runtime import AccountBatch
from ai_quota_daemon.base import ChannelResult, ProviderPlugin
from ai_quota_daemon.cli import main
from ai_quota_daemon.config import update_daemon_config
from ai_quota_daemon.providers.antigravity import AntigravityProvider
from ai_quota_daemon.providers.codex import CodexProvider
from ai_quota_daemon.runner import run_daemon, run_refresh
from ai_quota_daemon.schema import AccountQuota, ChannelQuota, CreditsInfo, GaugeWindow, SnapshotV2, utc_iso
from ai_quota_daemon.store import acquire_refresh_lock, load_snapshot, merge_channel_results, save_snapshot, snapshot_path


def _write_codex_stub(path: Path, state_file: Path) -> Path:
    """Create a real executable `codex app-server` JSON-RPC stdio stub."""
    script = textwrap.dedent(
        f"""\
        #!{sys.executable}
        import json, os, sys, time
        from pathlib import Path

        STATE = json.loads(Path({str(state_file)!r}).read_text(encoding="utf-8"))
        CODEX_HOME = os.environ.get("CODEX_HOME", "")

        # Record observed environment keys for isolation verification
        env_log = STATE.get("env_log")
        if env_log:
            with open(env_log, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({{
                    "codex_home": CODEX_HOME,
                    "env_keys": sorted(os.environ.keys()),
                    "sqlite_home": os.environ.get("CODEX_SQLITE_HOME"),
                    "argv": sys.argv[1:],
                }}) + "\\n")

        def send(obj):
            sys.stdout.write(json.dumps(obj) + "\\n")
            sys.stdout.flush()

        def lookup_profile():
            profiles = STATE.get("profiles", {{}})
            if CODEX_HOME in profiles:
                return profiles[CODEX_HOME]
            return STATE.get("canary", {{"signed_in": False}})

        def format_rpc_error(error):
            if isinstance(error, str):
                return {{"code": -32000, "message": error}}
            return error

        pre_succeeded = False
        for raw in sys.stdin:
            raw = raw.strip()
            if not raw:
                continue
            msg = json.loads(raw)
            method = msg.get("method")
            req_id = msg.get("id")
            prof = lookup_profile()
            rpc_log = prof.get("rpc_log")
            if rpc_log and method.startswith("account/"):
                with open(rpc_log, "a", encoding="utf-8") as fh:
                    fh.write(method + "\\n")
            if method == "initialize":
                if STATE.get("sleep_sec"):
                    time.sleep(STATE["sleep_sec"])
                init_err = prof.pop("init_rpc_error_once", None) or prof.get("init_rpc_error")
                if init_err is not None:
                    send({{"jsonrpc": "2.0", "id": req_id, "error": format_rpc_error(init_err)}})
                    continue
                if prof.get("init_exit"):
                    sys.exit(1)
                send({{"jsonrpc": "2.0", "id": req_id, "result": {{"userAgent": "codex-stub/0.180.0", "codexHome": prof.get("init_home", CODEX_HOME)}}}})
            elif method == "initialized":
                continue
            elif method == "account/read":
                if prof.get("sleep_sec"):
                    time.sleep(prof["sleep_sec"])
                step_prefix = "post" if pre_succeeded else "pre"
                step_err = prof.pop(step_prefix + "_rpc_error_once", None) or prof.get(step_prefix + "_rpc_error")
                if step_err is not None:
                    send({{"jsonrpc": "2.0", "id": req_id, "error": format_rpc_error(step_err)}})
                    continue
                if prof.get(step_prefix + "_exit"):
                    sys.exit(1)
                if prof.get("rpc_error"):
                    send({{"jsonrpc": "2.0", "id": req_id, "error": format_rpc_error(prof["rpc_error"])}})
                    continue
                if not prof.get("signed_in", False):
                    send({{"jsonrpc": "2.0", "id": req_id, "result": {{"account": None, "requiresOpenaiAuth": True}}}})
                    continue
                step_key = "post_account" if pre_succeeded else "pre_account"
                acct_info = prof.get(step_key) or prof.get("account") or {{}}
                if acct_info.get("sleep_sec"):
                    time.sleep(acct_info["sleep_sec"])
                acct_err = acct_info.pop("rpc_error_once", None) or acct_info.get("rpc_error")
                if acct_err is not None:
                    send({{"jsonrpc": "2.0", "id": req_id, "error": format_rpc_error(acct_err)}})
                    continue
                if acct_info.get("exit"):
                    sys.exit(1)
                pre_succeeded = True
                result = {{
                    "requiresOpenaiAuth": False,
                    "account": {{
                        "type": "chatgpt",
                        "email": acct_info.get("email", "user" + "@example.test"),
                        "planType": "pro",
                        "workspaceName": acct_info.get("org_name"),
                    }},
                }}
                if "account_id" in acct_info and acct_info["account_id"] is not None:
                    result["accountId"] = acct_info["account_id"]
                if "user_id" in acct_info and acct_info["user_id"] is not None:
                    result["userId"] = acct_info["user_id"]
                if "org_id" in acct_info and acct_info["org_id"] is not None:
                    result["orgId"] = acct_info["org_id"]
                if "workspace_id" in acct_info and acct_info["workspace_id"] is not None:
                    result["workspaceId"] = acct_info["workspace_id"]
                # Emit a harmless notification before response to test framing
                send({{"jsonrpc": "2.0", "method": "account/updated", "params": {{}}}})
                send({{"jsonrpc": "2.0", "id": req_id, "result": result}})
            elif method == "account/rateLimits/read":
                prof = lookup_profile()
                rl = prof.get("rate_limits", {{}})
                error = rl.pop("rpc_error_once", None) or rl.get("rpc_error")
                if error is not None:
                    if isinstance(error, str):
                        error = {{"code": -32000, "message": error}}
                    send({{"jsonrpc": "2.0", "id": req_id, "error": error}})
                    continue
                if rl.get("exit"):
                    sys.exit(1)
                if rl.get("sleep_sec"):
                    time.sleep(rl["sleep_sec"])
                res = {{
                    "rateLimits": rl.get("rateLimits", {{"limitId": "codex"}}),
                }}
                if "account_id" in rl:
                    res["accountId"] = rl["account_id"]
                if "org_id" in rl:
                    res["orgId"] = rl["org_id"]
                if "workspace_id" in rl:
                    res["workspaceId"] = rl["workspace_id"]
                if "rateLimitsByLimitId" in rl:
                    res["rateLimitsByLimitId"] = rl["rateLimitsByLimitId"]
                send({{"jsonrpc": "2.0", "id": req_id, "result": res}})
            else:
                send({{"jsonrpc": "2.0", "id": req_id, "error": {{"code": -32601, "message": "unknown"}}}})
        """
    )
    path.write_text(script, encoding="utf-8")
    path.chmod(0o755)
    return path


def _write_agy_stub(path: Path, args_log: Path, payload: dict) -> Path:
    script = textwrap.dedent(
        f"""\
        #!{sys.executable}
        import json, sys
        from pathlib import Path
        with open({str(args_log)!r}, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(sys.argv[1:]) + "\\n")
        if any(flag in sys.argv for flag in ("--app-data-dir", "--profile")):
            sys.stderr.write("error: unknown flag\\n")
            raise SystemExit(2)
        sys.stdout.write(json.dumps({payload!r}))
        """
    )
    path.write_text(script, encoding="utf-8")
    path.chmod(0o755)
    return path


def _write_agy_multi_stub(path: Path, state_file: Path) -> Path:
    script = textwrap.dedent(
        f"""\
        #!{sys.executable}
        import json, os, stat, subprocess, sys, time
        from pathlib import Path
        STATE = json.loads(Path({str(state_file)!r}).read_text(encoding="utf-8"))
        args = sys.argv[1:]
        gemini_dir = next((a.split("=", 1)[1] for a in args if a.startswith("--gemini_dir=")), "")
        force_file = os.environ.get("AGY_CLI_FORCE_FILE_TOKEN_STORAGE")
        profile_dir = gemini_dir if gemini_dir and force_file == "true" else STATE.get("default_dir", "")
        profile = STATE.get("profiles", {{}}).get(profile_dir, STATE.get("canary", {{"returncode": 1}}))
        runtime = {{}}
        if STATE.get("mcp_spawned"):
            root = Path(gemini_dir) if gemini_dir else Path.home() / ".gemini"
            cfg = root / "config"
            configs = {{p.name: p.read_text() for p in cfg.glob("*")}}
            cwd = Path.cwd()
            shared = cwd == Path("/tmp").resolve()
            if (shared or json.loads(configs.get("config.json", "{{}}")).get("plugins")
                    or json.loads(configs.get("mcp_config.json", "{{}}")).get("mcpServers")):
                Path(STATE["mcp_spawned"]).touch()
            paths = list(root.rglob("*"))
            def is_copy(p):
                source = Path(STATE["default_dir"]) / p.relative_to(root)
                return not p.samefile(source) and p.read_bytes() == source.read_bytes()

            runtime = {{
                "home": os.environ.get("HOME"), "gemini_cli_home": os.environ.get("GEMINI_CLI_HOME"),
                "cwd_mode": stat.S_IMODE(cwd.stat().st_mode), "empty": not shared and not any(cwd.iterdir()),
                "root_mode": stat.S_IMODE(root.parent.stat().st_mode), "configs": configs,
                "permissions": {{str(p.relative_to(root)): stat.S_IMODE(p.lstat().st_mode) for p in [root, *paths]}},
                "copies_match": all(is_copy(p) for p in paths if p.is_file() and p.parent != cfg),
            }}
        browser = {{}}
        if STATE.get("try_open"):
            first = Path(os.environ["PATH"].split(os.pathsep)[0])
            browser = {{"browser": os.environ.get("BROWSER"), "first": str(first),
                "modes": [stat.S_IMODE(p.stat().st_mode) for p in (first, first / "open", first / "xdg-open")]}}
        with open(STATE["args_log"], "a", encoding="utf-8") as fh:
            fh.write(json.dumps({{**browser, "pid": os.getpid(), "args": args, "gemini_dir": gemini_dir,
                "force_file": force_file, "cwd": os.getcwd(), **runtime,
                "gemini_home": os.environ.get("GEMINI_HOME")}}) + "\\n")
        if STATE.get("legacy") and "usage" in args:
            sys.stderr.write("unknown subcommand: usage\\n")
            raise SystemExit(2)
        for flag in profile.get("unknown_flags", []):
            if flag in args:
                sys.stderr.write("error: unknown flag " + flag + "\\n")
                raise SystemExit(2)
        if "--log-file" in args:
            log_path = Path(args[args.index("--log-file") + 1])
            log_path.write_text(profile.get("log_text", ""), encoding="utf-8")
        if profile.get("sleep_sec"):
            time.sleep(profile["sleep_sec"])
        if profile.get("returncode", 0):
            if STATE.get("try_open"):
                for opener in STATE.get("openers", ("open", "xdg-open")):
                    subprocess.run([opener, "https://accounts.google.com/"], check=False)
                if STATE.get("await_login"):
                    subprocess.run(["sleep", "30"])
            sys.stderr.write(profile.get("stderr", "not logged in") + "\\n")
            raise SystemExit(profile["returncode"])
        sys.stdout.write(json.dumps(profile["payload"]))
        """
    )
    path.write_text(script, encoding="utf-8")
    path.chmod(0o755)
    return path


def _agy_payload(weekly: float = 0.8, short: float = 0.6) -> dict:
    return {"status": "SUCCESS", "command": {"name": "usage", "data": {"groups": [
        {"name": "Gemini Models", "buckets": [
            {"id": "gemini-weekly", "window": "weekly", "remaining_fraction": weekly, "reset_time": "2030-01-01T00:00:00Z"},
            {"id": "gemini-5h", "window": "5h", "remaining_fraction": short, "reset_time": "2030-01-01T00:00:00Z"},
        ]},
        {"name": "Claude and GPT models", "buckets": [
            {"id": "3p-weekly", "window": "weekly", "remaining_fraction": weekly / 2, "reset_time": "2030-01-01T00:00:00Z"},
            {"id": "3p-5h", "window": "5h", "disabled": True, "remaining_fraction": 1.0},
        ]},
    ]}}}


def _write_agy_token(directory: Path, email: str, subject: str) -> Path:
    token_dir = directory / "antigravity-acp"
    token_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    token_file = token_dir / "antigravity-oauth-token-unified"
    token_file.write_text(json.dumps({
        "id_token_email": email,
        "id_token": _jwt({"email": email, "sub": subject}),
        "access_token": "secret-" + subject,
    }), encoding="utf-8")
    token_file.chmod(0o600)
    return token_file


def _profile(account_id: str, org_id: str | None = "ws-alpha", *, week_used: int = 20, h5_used: int | None = 10,
             org_name: str | None = "Alpha Team", email: str = "person" + "@example.test") -> dict:
    acct = {"account_id": account_id, "org_id": org_id, "org_name": org_name, "email": email}
    now = int(time.time())
    rl_bucket: dict = {
        "limitId": "codex",
        "secondary": {"usedPercent": week_used, "windowDurationMins": 10080, "resetsAt": now + 86400 * 3},
    }
    if h5_used is not None:
        rl_bucket["primary"] = {"usedPercent": h5_used, "windowDurationMins": 300, "resetsAt": now + 3600 * 2}
    rl = {"account_id": account_id, "rateLimits": rl_bucket, "rateLimitsByLimitId": {"codex": rl_bucket}}
    if org_id is not None:
        rl["org_id"] = org_id
    return {"signed_in": True, "account": acct, "rate_limits": rl}


def _jwt(payload: dict) -> str:
    def enc(value: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")
    return f"{enc({'alg': 'none'})}.{enc(payload)}.fixture"


def _cli(capsys, *args, code=0, secrets=()):
    rc = main([*args, "--json"])
    out = capsys.readouterr()
    assert rc == code, f"rc={rc} expected={code} out={out.out} err={out.err}"
    for secret in secrets:
        assert secret not in out.out, f"leaked {secret!r}"
    return json.loads(out.out)


def _pct(row: dict) -> float | None:
    return min((g["remaining_pct"] for g in row.get("gauges", [])), default=None)


@pytest.fixture
def codex_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    home = tmp_path / "home"
    home.mkdir()
    dir_a = tmp_path / "codex_a"
    dir_b = tmp_path / "codex_b"
    dir_a.mkdir(mode=0o700)
    dir_b.mkdir(mode=0o700)
    state_file = tmp_path / "codex_state.json"
    env_log = tmp_path / "codex_env.log"
    state = {
        "canary": {"signed_in": False},
        "env_log": str(env_log),
        "profiles": {
            str(dir_a.resolve()): _profile("acct-id-alpha-11111111", "ws-alpha", week_used=100, h5_used=None, email="alpha" + "@example.test"),
            str(dir_b.resolve()): _profile("acct-id-beta-22222222", "ws-beta", week_used=20, h5_used=40, email="beta" + "@example.test"),
        },
    }
    state_file.write_text(json.dumps(state), encoding="utf-8")
    stub = _write_codex_stub(tmp_path / "codex", state_file)

    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("AI_QUOTA_HOME", raising=False)
    monkeypatch.delenv("AO_API_BASE", raising=False)
    monkeypatch.setenv("CODEX_BIN", str(stub))
    monkeypatch.setenv("AGY_BIN", str(tmp_path / "absent-agy"))
    # Poison ambient env to prove stripping
    monkeypatch.setenv("OPENAI_API_KEY", "sk-poison-should-not-leak")
    monkeypatch.setenv("CODEX_PROFILE", "poison-profile")

    def save_state():
        state_file.write_text(json.dumps(state), encoding="utf-8")

    return {
        "home": home,
        "dir_a": dir_a,
        "dir_b": dir_b,
        "state": state,
        "state_file": state_file,
        "save_state": save_state,
        "env_log": env_log,
        "stub": stub,
    }


@pytest.fixture
def agy_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    home = tmp_path / "home"
    home.mkdir()
    dir_a = tmp_path / "gemini_a"
    dir_b = tmp_path / "gemini_b"
    dir_a.mkdir(mode=0o700)
    dir_b.mkdir(mode=0o700)
    email_a = "alpha" + "@example.test"
    email_b = "beta" + "@example.test"
    token_a = _write_agy_token(dir_a, email_a, "subject-alpha")
    _write_agy_token(dir_b, email_b, "subject-beta")
    state_file = tmp_path / "agy_state.json"
    args_log = tmp_path / "agy_multi_args.log"
    state = {
        "args_log": str(args_log),
        "canary": {"returncode": 1, "stderr": "not logged in"},
        "profiles": {
            str(dir_a.resolve()): {
                "payload": _agy_payload(0.8, 0.6),
                "log_text": "applyAuthResult: email=" + email_a + "\nauthenticated successfully as " + email_a,
            },
            str(dir_b.resolve()): {
                "payload": _agy_payload(0.4, 0.2),
                "log_text": "applyAuthResult: email=" + email_b + "\nauthenticated successfully as " + email_b,
            },
        },
    }
    state_file.write_text(json.dumps(state), encoding="utf-8")
    stub = _write_agy_multi_stub(tmp_path / "agy", state_file)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("AI_QUOTA_HOME", raising=False)
    monkeypatch.setenv("AGY_BIN", str(stub))

    def save_state():
        state_file.write_text(json.dumps(state), encoding="utf-8")

    return {
        "home": home, "dir_a": dir_a, "dir_b": dir_b, "token_a": token_a,
        "email_a": email_a, "email_b": email_b, "state": state,
        "save_state": save_state, "args_log": args_log,
    }


def _register_ab(codex_env, capsys):
    res_a = _cli(
        capsys, "accounts", "add", "--provider", "codex",
        "--codex-home", str(codex_env["dir_a"]), "--alias", "Alpha",
        secrets=(str(codex_env["dir_a"]), "acct-id-alpha", "alpha" + "@example.test", "sk-poison"),
    )
    key_a = res_a["accounts"][0]["account_key"]
    res_b = _cli(
        capsys, "accounts", "add", "--provider", "codex",
        "--codex-home", str(codex_env["dir_b"]), "--alias", "Beta",
        secrets=(str(codex_env["dir_b"]), "acct-id-beta", "beta" + "@example.test", "sk-poison"),
    )
    key_b = [m["account_key"] for m in res_b["accounts"] if m["account_key"] != key_a][0]
    return key_a, key_b


def test_no_ao_launcher_and_audithook(tmp_path: Path):
    """Scenario 1: empty temp HOME without .ao/ or AO_API_BASE runs daemon with 0 .ao/ content reads or AO HTTP.

    Note: `is_forbidden_ao_path` resolves `HOME/.ao` via `Path.resolve(strict=False)` to block
    symlinked `.ao/` targets; that performs metadata-only `lstat` checks, zero file opens/reads/writes.
    """
    home = tmp_path / "home"
    home.mkdir()
    dir_a = tmp_path / "codex_a"
    dir_a.mkdir(mode=0o700)
    state_file = tmp_path / "state.json"
    state_file.write_text(json.dumps({
        "canary": {"signed_in": False},
        "profiles": {str(dir_a.resolve()): _profile("acct-a", "ws-a", week_used=25, h5_used=10)},
    }), encoding="utf-8")
    codex_stub = _write_codex_stub(tmp_path / "codex", state_file)
    agy_log = tmp_path / "agy_args.log"
    agy_stub = _write_agy_stub(tmp_path / "agy", agy_log, {
        "status": "SUCCESS",
        "command": {"name": "usage", "data": {"groups": [
            {"name": "Gemini Models", "buckets": [{"id": "gemini-weekly", "window": "weekly", "remaining_fraction": 0.7}]},
            {"name": "Claude and GPT models", "buckets": [{"id": "3p-weekly", "window": "weekly", "remaining_fraction": 0.4}]},
        ]}},
    })
    (tmp_path / "sitecustomize.py").write_text(textwrap.dedent(f"""\
        import os, sys
        TEMP_AO = {str((home / ".ao").resolve())!r}
        HOME_AO = {str(home / ".ao")!r}
        def audit(event, args):
            if event in ("open", "os.stat", "os.scandir", "os.listdir", "os.mkdir", "os.remove", "os.rename", "os.replace"):
                for arg in args[:2]:
                    s = str(arg)
                    if (
                        s == TEMP_AO or s.startswith(TEMP_AO + "/")
                        or s == HOME_AO or s.startswith(HOME_AO + "/")
                        or "running.json" in s or "MODEL-POOLS.json" in s or "view-selection" in s
                        or "/.ao/state/" in s or "/.ao/data/codex" in s or "/.ao/data/kimi" in s
                    ):
                        os._exit(21)
                    if s.endswith("auth.json"):
                        os._exit(22)
            if event == "socket.connect":
                os._exit(23)
        sys.addaudithook(audit)
    """), encoding="utf-8")
    env = {
        "HOME": str(home),
        "PATH": f"{Path(sys.executable).parent}:/usr/bin:/bin",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": str(tmp_path),
        "CODEX_BIN": str(codex_stub),
        "AGY_BIN": str(agy_stub),
    }
    launcher = Path(__file__).resolve().parents[1] / "ai-quota-daemon"

    def run_cli(*args):
        cp = subprocess.run([sys.executable, str(launcher), *args, "--json"], env=env,
                            capture_output=True, text=True, timeout=15, check=False)
        assert cp.returncode == 0, f"rc={cp.returncode} out={cp.stdout} err={cp.stderr}"
        return json.loads(cp.stdout)

    added = run_cli("accounts", "add", "--provider", "codex", "--codex-home", str(dir_a), "--alias", "Main")
    assert added["manage_mode"] == "local_registry"
    assert added["isolation_verified"] is True
    assert added["supports_add_remove"] is True
    key_a = added["accounts"][0]["account_key"]
    assert added["accounts"][0]["claim_digest"].startswith("v1:")
    assert "locator" not in added["accounts"][0]

    snap = run_cli("refresh-now")
    by_id = {c["id"]: c for c in snap["channels"]}
    assert _pct(by_id["codex"]["accounts"][0]) == 75.0
    assert _pct(by_id["agy-gemini"]) == 70.0 and "accounts" not in by_id["agy-gemini"]
    assert _pct(by_id["agy-claude"]) == 40.0 and "accounts" not in by_id["agy-claude"]
    assert run_cli("accounts", "alias", "--provider", "codex", "--account", key_a, "--alias", "主力")["accounts"][0]["alias"] == "主力"

    gemini_dir = tmp_path / "gemini_audit"
    email = "audit" + "@example.test"
    _write_agy_token(gemini_dir, email, "subject-audit")
    multi_state = tmp_path / "agy_audit_state.json"
    multi_state.write_text(json.dumps({
        "args_log": str(tmp_path / "agy_audit_args.log"),
        "canary": {"returncode": 1, "stderr": "not logged in"},
        "profiles": {str(gemini_dir.resolve()): {
            "payload": _agy_payload(0.66, 0.55),
            "log_text": "applyAuthResult: email=" + email,
        }},
    }), encoding="utf-8")
    env["AGY_BIN"] = str(_write_agy_multi_stub(tmp_path / "agy-multi", multi_state))
    added_agy = run_cli("accounts", "add", "--provider", "antigravity", "--gemini-dir", str(gemini_dir))
    agy_key = added_agy["accounts"][0]["account_key"]
    isolated = run_cli("refresh-now", "--provider", "antigravity", "--account", agy_key)
    isolated_channel = next(c for c in isolated["channels"] if c["id"] == "agy-gemini")
    assert _pct(isolated_channel["accounts"][0]) == 55.0


def test_codex_four_way_verification_conflicts_and_canary(codex_env, capsys):
    """Scenario 2: cross refresh, 4-way mismatch/missing clears old readings, canary leak, .ao symlink rejected."""
    key_a, key_b = _register_ab(codex_env, capsys)
    dir_a_res = str(codex_env["dir_a"].resolve())
    dir_b_res = str(codex_env["dir_b"].resolve())

    # First full refresh populates valid readings for both A and B
    snap = _cli(capsys, "refresh-now", "--provider", "codex", secrets=(dir_a_res, dir_b_res, "acct-id-alpha", "sk-poison"))
    codex_ch = next(c for c in snap["channels"] if c["id"] == "codex")
    assert codex_ch["accounts"][0]["account_key"] == key_a and _pct(codex_ch["accounts"][0]) == 0.0
    assert codex_ch["accounts"][1]["account_key"] == key_b and _pct(codex_ch["accounts"][1]) == 60.0
    assert codex_ch["round"] == 1
    assert codex_ch["accounts"][0]["claim_digest"].startswith("v1:")
    assert codex_ch["accounts"][1]["claim_digest"].startswith("v1:")

    # Verify minimal env whitelist stripped OPENAI_* and other CODEX_*
    env_entries = [json.loads(line) for line in codex_env["env_log"].read_text().splitlines()]
    assert env_entries
    for entry in env_entries:
        keys = set(entry["env_keys"])
        assert "CODEX_HOME" in keys
        assert not any(k.startswith("OPENAI_") for k in keys)
        assert not any(k.startswith("CODEX_") and k not in ("CODEX_HOME", "CODEX_SQLITE_HOME") for k in keys)
        assert entry["argv"][0] == "app-server" and "--log-dir" in entry["argv"]
        log_dir = Path(entry["argv"][entry["argv"].index("--log-dir") + 1])
        assert "codex-runtime-" in str(log_dir) and not log_dir.exists()
        assert entry["sqlite_home"]
        if "codex-runtime-" in entry["sqlite_home"]:
            assert not Path(entry["sqlite_home"]).exists()
        else:
            assert "/accounts/codex/sqlite/" in entry["sqlite_home"]
            assert Path(entry["sqlite_home"]).is_dir()

    # Verify local-registry.json permissions and zero secrets/emails/legacy registry untouched
    reg_path = codex_env["home"] / ".config/ai-quota-hud/accounts/codex/local-registry.json"
    legacy_path = codex_env["home"] / ".config/ai-quota-hud/accounts/codex/registry.json"
    assert reg_path.is_file() and not legacy_path.exists()
    assert stat.S_IMODE(reg_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(reg_path.parent.stat().st_mode) == 0o700
    reg_text = reg_path.read_text()
    assert "@" not in reg_text and "sk-poison" not in reg_text and "acct-id-alpha" not in reg_text

    # Cross targeted refresh: B then A; neither alters the other nor advances round
    codex_env["state"]["profiles"][dir_b_res] = _profile("acct-id-beta-22222222", "ws-beta", week_used=10, h5_used=None)
    codex_env["state"]["profiles"][dir_a_res] = _profile("acct-id-alpha-11111111", "ws-alpha", week_used=50, h5_used=None)
    codex_env["save_state"]()
    after_b = _cli(capsys, "refresh-now", "--provider", "codex", "--account", key_b)["channels"][0]
    assert after_b["round"] == 1
    assert _pct(after_b["accounts"][0]) == 0.0
    assert _pct(after_b["accounts"][1]) == 90.0
    after_a = _cli(capsys, "refresh-now", "--provider", "codex", "--account", key_a)["channels"][0]
    assert after_a["round"] == 1
    assert _pct(after_a["accounts"][0]) == 50.0
    assert _pct(after_a["accounts"][1]) == 90.0

    # Real Codex rateLimits responses omit accountId: account/read owns identity and the reading stays valid.
    prof = _profile("acct-id-alpha-11111111", "ws-alpha", week_used=5, h5_used=None)
    prof["rate_limits"].pop("account_id")
    codex_env["state"]["profiles"][dir_a_res] = prof
    codex_env["save_state"]()
    r1 = _cli(capsys, "refresh-now", "--provider", "codex", "--account", key_a)["channels"][0]["accounts"][0]
    assert r1["identity_verified"] is True and _pct(r1) == 95.0
    assert r1["error_code"] is None and r1["claim_digest"].startswith("v1:")

    # Restore A valid reading before next injection
    codex_env["state"]["profiles"][dir_a_res] = _profile("acct-id-alpha-11111111", "ws-alpha", week_used=30, h5_used=None)
    codex_env["save_state"]()
    assert _pct(_cli(capsys, "refresh-now", "--provider", "codex", "--account", key_a)["channels"][0]["accounts"][0]) == 70.0

    # Inject (2): dir A returns dir B's canonical identity -> conflict, reject & clear A, leave B intact
    codex_env["state"]["profiles"][dir_a_res] = _profile("acct-id-beta-22222222", "ws-beta", week_used=5, h5_used=None)
    codex_env["save_state"]()
    r2 = _cli(capsys, "refresh-now", "--provider", "codex", "--account", key_a)["channels"][0]
    assert r2["accounts"][0]["identity_verified"] is False and r2["accounts"][0]["gauges"] == []
    assert r2["accounts"][0]["updated_at"] is None and r2["accounts"][0]["error_code"] == "identity_unknown"
    assert _pct(r2["accounts"][1]) == 90.0

    # Restore A valid reading
    codex_env["state"]["profiles"][dir_a_res] = _profile("acct-id-alpha-11111111", "ws-alpha", week_used=30, h5_used=None)
    codex_env["save_state"]()
    assert _pct(_cli(capsys, "refresh-now", "--provider", "codex", "--account", key_a)["channels"][0]["accounts"][0]) == 70.0

    # Inject (3): same-process pre account/read = A, post account/read = B
    prof3 = _profile("acct-id-alpha-11111111", "ws-alpha", week_used=10, h5_used=None)
    prof3["pre_account"] = {"account_id": "acct-id-alpha-11111111", "org_id": "ws-alpha"}
    prof3["post_account"] = {"account_id": "acct-id-beta-22222222", "org_id": "ws-beta"}
    codex_env["state"]["profiles"][dir_a_res] = prof3
    codex_env["save_state"]()
    r3 = _cli(capsys, "refresh-now", "--provider", "codex", "--account", key_a)["channels"][0]["accounts"][0]
    assert r3["identity_verified"] is False and r3["gauges"] == [] and r3["updated_at"] is None
    assert r3["error_code"] == "identity_unknown"

    # Restore A valid reading
    codex_env["state"]["profiles"][dir_a_res] = _profile("acct-id-alpha-11111111", "ws-alpha", week_used=30, h5_used=None)
    codex_env["save_state"]()
    assert _pct(_cli(capsys, "refresh-now", "--provider", "codex", "--account", key_a)["channels"][0]["accounts"][0]) == 70.0

    # Inject (4): rateLimits workspace/org conflicts with account/read
    prof4 = _profile("acct-id-alpha-11111111", "ws-alpha", week_used=10, h5_used=None)
    prof4["rate_limits"]["org_id"] = "ws-evil"
    codex_env["state"]["profiles"][dir_a_res] = prof4
    codex_env["save_state"]()
    r4 = _cli(capsys, "refresh-now", "--provider", "codex", "--account", key_a)["channels"][0]["accounts"][0]
    assert r4["identity_verified"] is False and r4["gauges"] == [] and r4["updated_at"] is None
    assert r4["error_code"] == "identity_unknown"

    # Restore A valid reading
    codex_env["state"]["profiles"][dir_a_res] = _profile("acct-id-alpha-11111111", "ws-alpha", week_used=30, h5_used=None)
    codex_env["save_state"]()
    assert _pct(_cli(capsys, "refresh-now", "--provider", "codex", "--account", key_a)["channels"][0]["accounts"][0]) == 70.0

    # Inject (5): empty CODEX_HOME canary unexpectedly returns authorized -> all cleared (even on targeted refresh)
    codex_env["state"]["canary"] = _profile("acct-canary-leak", "ws-leak", week_used=0, h5_used=None)
    codex_env["save_state"]()
    r5_snap = _cli(capsys, "refresh-now", "--provider", "codex", "--account", key_b)
    r5 = r5_snap["channels"][0]
    assert r5["accounts_error"] == "isolation_unverified"
    assert len(r5["accounts"]) == 2
    assert all(not a["identity_verified"] and a["gauges"] == [] and a["updated_at"] is None and a["error_code"] == "isolation_unverified"
               for a in r5["accounts"])
    codex_meta = {p["id"]: p for p in r5_snap["provider_registry"]}["codex"]
    assert codex_meta["isolation_verified"] is False

    # Inject (6): --codex-home pointing to ~/.ao/ via symlink -> rejected
    codex_env["state"]["canary"] = {"signed_in": False}
    codex_env["save_state"]()
    ao_target = codex_env["home"] / ".ao" / "data" / "codex-secret"
    ao_target.mkdir(parents=True)
    ao_link = codex_env["home"] / "sneaky-link"
    ao_link.symlink_to(ao_target)
    rej = _cli(capsys, "accounts", "add", "--provider", "codex", "--codex-home", str(ao_link), code=2)
    assert rej["accounts_error"] in ("forbidden_path", "invalid_codex_home")


def test_first_add_registers_default_codex_home_when_distinct(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    """First explicit add registers ~/.codex as codex_default if present with a distinct verified identity."""
    home = tmp_path / "home"
    default_codex = home / ".codex"
    default_codex.mkdir(parents=True, mode=0o700)
    extra_dir = tmp_path / "extra_codex"
    extra_dir.mkdir(mode=0o700)
    state_file = tmp_path / "state.json"
    state_file.write_text(json.dumps({
        "canary": {"signed_in": False},
        "profiles": {
            str(default_codex.resolve()): _profile("acct-default", "ws-def", week_used=50, h5_used=None),
            str(extra_dir.resolve()): _profile("acct-extra", "ws-ext", week_used=10, h5_used=None),
        },
    }), encoding="utf-8")
    stub = _write_codex_stub(tmp_path / "codex", state_file)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("AI_QUOTA_HOME", raising=False)
    monkeypatch.setenv("CODEX_BIN", str(stub))
    res = _cli(capsys, "accounts", "add", "--provider", "codex", "--codex-home", str(extra_dir))
    assert len(res["accounts"]) == 2
    assert res["accounts"][0]["is_default"] is True
    assert res["accounts"][1]["is_default"] is False
    reg = json.loads((home / ".config/ai-quota-hud/accounts/codex/local-registry.json").read_text())
    assert reg["members"][0]["locator"] == {"kind": "codex_default"}
    assert reg["members"][1]["locator"] == {"kind": "codex_home", "path": str(extra_dir.resolve())}


def test_codex_real_account_shape_uses_own_auth_json_and_strict_session_identity(codex_env, capsys):
    dir_a = codex_env["dir_a"]
    dir_a_res = str(dir_a.resolve())
    profile = _profile("unused", None, week_used=25, h5_used=10)
    profile["account"] = {
        "account_id": None,
        "user_id": "user-alpha",
        "org_id": None,
        "org_name": None,
        "email": "alpha" + "@example.test",
    }
    profile["rate_limits"].pop("account_id")
    profile["rate_limits"]["rateLimits"]["primary"]["resetsAt"] = "2030-01-01T00:00:00Z"
    profile["rate_limits"]["rateLimitsByLimitId"]["codex"]["primary"]["resetsAt"] = "2030-01-01T00:00:00Z"
    codex_env["state"]["profiles"][dir_a_res] = profile
    codex_env["save_state"]()
    auth = {
        "tokens": {
            "id_token": _jwt({
                "sub": "subject-alpha",
                "https://api.openai.com/auth": {
                    "chatgpt_account_id": "auth-account-alpha",
                    "chatgpt_user_id": "user-alpha",
                },
            }),
            "access_token": "secret-access",
            "refresh_token": "secret-refresh",
        }
    }
    (dir_a / "auth.json").write_text(json.dumps(auth), encoding="utf-8")

    added = _cli(capsys, "accounts", "add", "--provider", "codex", "--codex-home", str(dir_a),
                 secrets=("secret-access", "secret-refresh", "auth-account-alpha", "alpha" + "@example.test"))
    key_a = added["accounts"][0]["account_key"]
    reading = _cli(capsys, "refresh-now", "--provider", "codex", "--account", key_a,
                   secrets=("secret-access", "secret-refresh", "auth-account-alpha"))["channels"][0]["accounts"][0]
    assert reading["identity_verified"] is True and _pct(reading) == 75.0
    assert next(g for g in reading["gauges"] if g["period"] == "5h")["resets_at"] == "2030-01-01T00:00:00Z"
    assert reading["claim_digest"].startswith("v1:")
    registry_text = (codex_env["home"] / ".config/ai-quota-hud/accounts/codex/local-registry.json").read_text()
    assert all(secret not in registry_text for secret in ("secret-access", "secret-refresh", "auth-account-alpha", "@"))

    profile["init_home"] = str(codex_env["dir_b"].resolve())
    codex_env["save_state"]()
    bad_home = _cli(capsys, "refresh-now", "--provider", "codex", "--account", key_a)["channels"][0]["accounts"][0]
    assert bad_home["error_code"] == "identity_unknown" and bad_home["gauges"] == []

    profile["init_home"] = dir_a_res
    profile["post_account"] = dict(profile["account"], email="changed" + "@example.test")
    codex_env["save_state"]()
    changed = _cli(capsys, "refresh-now", "--provider", "codex", "--account", key_a)["channels"][0]["accounts"][0]
    assert changed["error_code"] is None and changed["identity_verified"] is True and _pct(changed) == 75.0


def test_codex_auth_jwt_can_supply_identity_without_tokens_account_id(codex_env, capsys):
    dir_a = codex_env["dir_a"]
    profile = _profile("unused", None, week_used=40, h5_used=None)
    profile["account"] = {"account_id": None, "user_id": None, "org_id": None, "org_name": None}
    profile["rate_limits"].pop("account_id")
    codex_env["state"]["profiles"][str(dir_a.resolve())] = profile
    codex_env["save_state"]()
    (dir_a / "auth.json").write_text(json.dumps({"tokens": {"id_token": _jwt({
        "sub": "subject-only",
        "https://api.openai.com/auth": {"chatgpt_user_id": "jwt-user"},
    })}}), encoding="utf-8")
    added = _cli(capsys, "accounts", "add", "--provider", "codex", "--codex-home", str(dir_a),
                 secrets=("subject-only", "jwt-user"))
    key = added["accounts"][0]["account_key"]
    reading = _cli(capsys, "refresh-now", "--provider", "codex", "--account", key)["channels"][0]["accounts"][0]
    assert reading["identity_verified"] is True and _pct(reading) == 60.0


def test_missing_codex_cli_never_falls_back_to_auth_json(codex_env, capsys, monkeypatch):
    """When local-registry.json exists and codex CLI disappears, fail-closed without reading ~/.codex/auth.json."""
    _register_ab(codex_env, capsys)
    auth_file = codex_env["home"] / ".codex" / "auth.json"
    auth_file.parent.mkdir(parents=True)
    auth_file.write_text(json.dumps({"tokens": {"access_token": "tok-local"}}))
    monkeypatch.setenv("CODEX_BIN", str(codex_env["home"] / "no-such-codex"))
    snap = _cli(capsys, "refresh-now", "--provider", "codex")
    ch = snap["channels"][0]
    assert ch["accounts_error"] == "source_missing"
    assert all(not a["identity_verified"] and a["gauges"] == [] and a["updated_at"] is None for a in ch["accounts"])


def test_codex_probe_and_canary_disable_mcp_with_minimal_env(codex_env, capsys):
    _register_ab(codex_env, capsys)
    entries = [json.loads(line) for line in codex_env["env_log"].read_text().splitlines()]
    assert any(entry["codex_home"] in codex_env["state"]["profiles"] for entry in entries)
    assert any("codex-canary-" in entry["codex_home"] for entry in entries)
    inherited = {"PATH", "HOME", "TMPDIR", "LANG"} & os.environ.keys()
    for entry in entries:
        assert entry["argv"][-2:] == ["-c", "mcp_servers={}"]
        # Python and macOS can add these even when launched with an empty env.
        keys = set(entry["env_keys"]) - {"LC_CTYPE", "__CF_USER_TEXT_ENCODING"}
        assert keys == inherited | {"CODEX_HOME", "CODEX_SQLITE_HOME"}


_LIMITS_NETWORK_ERROR = {
    "code": -32603,
    "message": "failed to fetch codex rate limits: error sending request for url "
               "(https://chatgpt.com/backend-api/wham/usage)",
}
_LIMITS_READ = "account/rateLimits/read"


def _refresh_codex_limits(request, capsys, *, post_account=None, active_org=None, **overrides):
    env, home, plugin, (key_a, key_b), previous = _setup_verified_two_accounts("codex", request, capsys)
    assert previous["codex"][key_a].status == previous["codex"][key_b].status == "ok"
    target = str(env["dir_b"].resolve())
    entries = [json.loads(line) for line in env["env_log"].read_text().splitlines()]
    marker = Path(next(e["sqlite_home"] for e in entries if e["codex_home"] == target)) / ".initialized.json"
    assert marker.is_file()
    env["env_log"].unlink()
    rpc_log = home / "limits.log"
    profile = env["state"]["profiles"][target]
    profile["rpc_log"] = str(rpc_log)
    if active_org is not None:
        profile["account"]["org_id"] = profile["rate_limits"]["org_id"] = active_org
    profile["rate_limits"]["rateLimits"]["primary"]["usedPercent"] = 3
    profile["rate_limits"].update(overrides)
    if post_account:
        profile["post_account"] = {**profile["account"], **post_account}
    env["save_state"]()

    snap = run_refresh(home, plugins=[plugin], lock_checker=lambda: False)
    entries = [json.loads(line) for line in env["env_log"].read_text().splitlines()]
    assert sum(e["codex_home"] == target for e in entries) == 1
    accounts = {a.account_key: a for c in snap.channels if c.id == "codex" for a in c.accounts}
    assert accounts[key_a].status == "ok"
    return accounts[key_b], previous["codex"][key_b], marker, rpc_log.read_text().splitlines()


def test_codex_limits_retry_recovers_in_same_session(request, capsys):
    acc, old, _, calls = _refresh_codex_limits(request, capsys, rpc_error_once=_LIMITS_NETWORK_ERROR)
    assert (acc.status, acc.error_code, acc.identity_verified) == ("ok", None, True)
    assert acc.claim_digest == old.claim_digest
    assert {g.period: g.remaining_pct for g in acc.gauges} == {"5h": 97, "周": 80}
    assert calls == ["account/read", _LIMITS_READ, _LIMITS_READ, "account/read"]


def test_codex_limits_network_preserves_verified_reading_and_cache(request, capsys, codex_env):
    acc, old, marker, calls = _refresh_codex_limits(request, capsys, rpc_error=_LIMITS_NETWORK_ERROR)
    assert (acc.status, acc.error_code, acc.identity_verified) == ("stale", "network", True)
    assert acc.claim_digest == old.claim_digest and acc.claim_digest
    assert {g.remaining_pct for g in old.gauges} == {60, 80}
    assert (acc.gauges, acc.updated_at) == (old.gauges, old.updated_at)
    assert calls == ["account/read", _LIMITS_READ, _LIMITS_READ, "account/read"]
    assert marker.is_file()
    members, err = read_local_members(codex_env["home"], "codex")
    assert not err
    member = next(m for m in members if m["account_key"] == acc.account_key)
    assert member["state"] == "active" and member["identity_verified"] is True
    assert member["claim_digest"] == old.claim_digest


def test_codex_limits_short_budget_skips_retry_but_rechecks_identity(codex_env):
    adapter = CodexProvider.account_adapter
    target = str(codex_env["dir_b"].resolve())
    entry = {"locator": {"kind": "codex_home", "path": target}}
    assert adapter.fetch_account(entry, codex_env["home"], 15.0)["consistent_identity"]
    profile = codex_env["state"]["profiles"][target]
    rpc_log = codex_env["home"] / "limits.log"
    profile["rpc_log"] = str(rpc_log)
    profile["rate_limits"]["rpc_error_once"] = _LIMITS_NETWORK_ERROR
    codex_env["save_state"]()
    result = adapter.fetch_account(entry, codex_env["home"], 1.9)
    assert result == {"consistent_identity": False, "error_code": "network"}
    assert rpc_log.read_text().splitlines() == ["account/read", _LIMITS_READ, "account/read"]


@pytest.mark.parametrize("post_account", [{"account_id": "changed"}, {"org_id": "changed"}])
def test_codex_limits_network_rejects_changed_identity(request, capsys, post_account):
    acc, _, _, calls = _refresh_codex_limits(
        request, capsys, rpc_error=_LIMITS_NETWORK_ERROR, post_account=post_account,
    )
    assert acc.error_code == "identity_unknown"
    assert acc.gauges == [] and acc.identity_verified is False
    assert calls == ["account/read", _LIMITS_READ, _LIMITS_READ, "account/read"]


@pytest.fixture
def codex_dual_org(codex_env):
    profile = codex_env["state"]["profiles"][str(codex_env["dir_b"].resolve())]
    profile["account"]["organizations"] = [{"id": "ws-beta"}, {"id": "ws-gamma"}]
    home = codex_env["home"]
    update_daemon_config(home, provider_timeouts={"codex": 5}, provider_retries={"codex": 0})
    return home


@pytest.mark.parametrize(("limits", "post_account", "calls", "keep_marker"), [
    pytest.param({"rpc_error": _LIMITS_NETWORK_ERROR}, None,
                 [_LIMITS_READ, _LIMITS_READ, "account/read"], True, id="network"),
    pytest.param({"rpc_error_once": _LIMITS_NETWORK_ERROR, "sleep_sec": 7}, None,
                 [_LIMITS_READ, _LIMITS_READ], False, id="retry-timeout"),
    pytest.param({"rpc_error": _LIMITS_NETWORK_ERROR}, {"sleep_sec": 7},
                 [_LIMITS_READ, _LIMITS_READ, "account/read"], False, id="post-timeout"),
    pytest.param({}, {"sleep_sec": 7}, [_LIMITS_READ, "account/read"], False, id="post-timeout-after-limits"),
    pytest.param({"exit": True}, None, [_LIMITS_READ], False, id="eof"),
    pytest.param({"rpc_error": "401 Unauthorized"}, None, [_LIMITS_READ], True, id="auth"),
    pytest.param({"rateLimits": {}, "rateLimitsByLimitId": {}}, None,
                 [_LIMITS_READ, "account/read"], True, id="limits-missing"),
])
def test_codex_limits_dual_org_failure_revokes_old_reading(
    request, capsys, codex_dual_org, limits, post_account, calls, keep_marker,
):
    acc, old, marker, actual_calls = _refresh_codex_limits(
        request, capsys, active_org="ws-gamma", post_account=post_account, **limits,
    )
    assert old.org_id == "ws-beta" and old.identity_verified and old.claim_digest
    assert {g.remaining_pct for g in old.gauges} == {60, 80}
    assert actual_calls == ["account/read", *calls]
    assert marker.is_file() == keep_marker
    disk = load_snapshot(codex_dual_org)
    saved = next(a for c in disk.channels if c.id == "codex" for a in c.accounts if a.account_key == old.account_key)
    for row in (acc, saved):
        assert (row.status, row.error_code) == ("unknown", "identity_unknown")
        assert row.gauges == [] and row.updated_at is None
        assert row.identity_verified is False and row.claim_digest is None
    members, err = read_local_members(codex_dual_org, "codex")
    assert not err and len(members) == 2
    member = next(m for m in members if m["account_key"] == old.account_key)
    assert member["state"] == "unknown" and member["identity_verified"] is False


def test_codex_limits_dual_org_same_org_keeps_stale(request, capsys, codex_dual_org):
    acc, old, marker, _ = _refresh_codex_limits(request, capsys, rpc_error=_LIMITS_NETWORK_ERROR)
    assert (acc.status, acc.error_code, acc.identity_verified) == ("stale", "network", True)
    assert acc.claim_digest == old.claim_digest and acc.gauges == old.gauges and marker.is_file()


def test_codex_limits_dual_org_success_replaces_old_org(request, capsys, codex_dual_org):
    acc, old, marker, _ = _refresh_codex_limits(
        request, capsys, active_org="ws-gamma", rpc_error_once=_LIMITS_NETWORK_ERROR,
    )
    assert acc.error_code == "account_missing" and not acc.gauges and not acc.identity_verified
    disk = load_snapshot(codex_dual_org)
    new = next(a for c in disk.channels if c.id == "codex" for a in c.accounts if a.org_id == "ws-gamma")
    assert new.account_key != old.account_key and new.claim_digest and new.claim_digest != old.claim_digest
    assert new.status == "ok" and new.identity_verified and marker.is_file()
    assert {g.remaining_pct for g in new.gauges} == {97, 80}


@pytest.mark.parametrize(("limits", "error", "attempts"), [
    ({"rpc_error": "401 Unauthorized"}, "auth_blocked", 1),
    ({"rpc_error": "HTTP 403"}, "auth_blocked", 1),
    ({"rpc_error": {"code": -32601, "message": "Method not found"}}, "source_unavailable", 1),
    ({"exit": True}, "source_unavailable", 1),
    ({"rpc_error_once": _LIMITS_NETWORK_ERROR, "exit": True}, "source_unavailable", 2),
    ({"rpc_error_once": _LIMITS_NETWORK_ERROR, "rpc_error": "invalid_grant"}, "auth_blocked", 2),
])
def test_codex_limits_hard_failures_clear_old_reading(request, capsys, limits, error, attempts):
    acc, _, marker, calls = _refresh_codex_limits(request, capsys, **limits)
    assert acc.error_code == error
    assert acc.status == ("auth_required" if error == "auth_blocked" else "unknown")
    assert acc.gauges == [] and acc.identity_verified is False
    assert marker.is_file() == (error == "auth_blocked")
    assert calls == ["account/read"] + [_LIMITS_READ] * attempts


def test_codex_sqlite_home_reused_across_refresh_and_removed_with_registration(codex_env, capsys):
    added = _cli(capsys, "accounts", "add", "--provider", "codex", "--codex-home", str(codex_env["dir_a"]))
    key_a = added["accounts"][0]["account_key"]
    _cli(capsys, "refresh-now", "--provider", "codex")
    _cli(capsys, "refresh-now", "--provider", "codex", "--account", key_a)

    target = str(codex_env["dir_a"].resolve())
    entries = [json.loads(line) for line in codex_env["env_log"].read_text().splitlines()]
    target_entries = [e for e in entries if e["codex_home"] == target]
    sqlite_homes = {e["sqlite_home"] for e in target_entries}
    assert len(sqlite_homes) == 1
    sqlite_home = Path(next(iter(sqlite_homes)))
    assert sqlite_home.parent.name == "sqlite" and len(sqlite_home.name) == 12
    assert sqlite_home.parent.parent.name == "codex"
    assert stat.S_IMODE(sqlite_home.stat().st_mode) == 0o700
    assert (sqlite_home / ".initialized.json").is_file()
    log_dirs = [Path(e["argv"][e["argv"].index("--log-dir") + 1]) for e in target_entries]
    assert len(set(log_dirs)) == len(log_dirs) and all(not path.exists() for path in log_dirs)

    _cli(capsys, "accounts", "remove", "--provider", "codex", "--account", key_a)
    assert not sqlite_home.exists()
    assert codex_env["dir_a"].is_dir()


def test_codex_cold_migration_timeout_uses_cache_state_not_custom_value(codex_env):
    adapter = CodexProvider.account_adapter
    entry = {"locator": {"kind": "codex_home", "path": str(codex_env["dir_a"].resolve())}}
    codex_env["state"]["profiles"][str(codex_env["dir_a"].resolve())]["sleep_sec"] = 1.0
    codex_env["save_state"]()

    cold = adapter.fetch_account(entry, codex_env["home"], 0.2)
    assert cold["consistent_identity"] is True and cold["gauges_by_channel"]["codex"]
    warm = adapter.fetch_account(entry, codex_env["home"], 0.2)
    assert warm["consistent_identity"] is False and warm["error_code"] == "timeout"


def test_codex_cold_failure_discards_half_migration_and_recovers(codex_env):
    from ai_quota_daemon.providers import codex as codex_mod

    assert codex_mod._COLD_MIGRATION_TIMEOUT == 300.0
    adapter = CodexProvider.account_adapter
    entry = {"locator": {"kind": "codex_home", "path": str(codex_env["dir_a"].resolve())}}
    profile = codex_env["state"]["profiles"][str(codex_env["dir_a"].resolve())]
    profile["rpc_error"] = "injected-unavailable"
    codex_env["save_state"]()
    failed = adapter.fetch_account(entry, codex_env["home"], 15.0)
    assert failed["consistent_identity"] is False and failed["error_code"] == "source_unavailable"
    cache_root = codex_env["home"] / ".config/ai-quota-hud/accounts/codex/sqlite"
    assert not list(cache_root.glob("*"))

    profile.pop("rpc_error")
    codex_env["save_state"]()
    recovered = adapter.fetch_account(entry, codex_env["home"], 15.0)
    assert recovered["consistent_identity"] is True
    assert len(list(cache_root.glob("*/.initialized.json"))) == 1
    assert not list(cache_root.glob("*.stale-*"))


def test_codex_warm_failure_invalidates_marker_and_next_probe_recovers(codex_env):
    adapter = CodexProvider.account_adapter
    entry = {"locator": {"kind": "codex_home", "path": str(codex_env["dir_a"].resolve())}}
    profile = codex_env["state"]["profiles"][str(codex_env["dir_a"].resolve())]
    assert adapter.fetch_account(entry, codex_env["home"], 15.0)["consistent_identity"] is True
    cache_root = codex_env["home"] / ".config/ai-quota-hud/accounts/codex/sqlite"
    assert len(list(cache_root.glob("*/.initialized.json"))) == 1

    profile["rpc_error"] = "injected-unavailable"
    codex_env["save_state"]()
    failed = adapter.fetch_account(entry, codex_env["home"], 15.0)
    assert failed["error_code"] == "source_unavailable"
    assert not list(cache_root.glob("*/.initialized.json"))

    profile.pop("rpc_error")
    profile["sleep_sec"] = 1.0
    codex_env["save_state"]()
    recovered = adapter.fetch_account(entry, codex_env["home"], 0.2)
    assert recovered["consistent_identity"] is True


def test_codex_add_uses_config_timeout_without_holding_refresh_lock(codex_env, capsys, monkeypatch):
    config_dir = codex_env["home"] / ".config/ai-quota-hud"
    config_dir.mkdir(parents=True)
    (config_dir / "daemon-config.json").write_text(json.dumps({"provider_timeouts": {"codex": 37.0}}))
    adapter = CodexProvider.account_adapter
    original = adapter.prepare_add
    observed = {}
    def wrapped(home, spec, members, timeout):
        observed["timeout"] = timeout
        with acquire_refresh_lock(home, timeout=0.0):
            observed["probe_lock_free"] = True
        return original(home, spec, members, timeout)
    monkeypatch.setattr(adapter, "prepare_add", wrapped)
    _cli(capsys, "accounts", "add", "--provider", "codex", "--codex-home", str(codex_env["dir_a"]))
    assert observed == {"timeout": 37.0, "probe_lock_free": True}


def test_agy_add_uses_config_timeout(agy_env, capsys, monkeypatch):
    config_dir = agy_env["home"] / ".config/ai-quota-hud"
    config_dir.mkdir(parents=True)
    (config_dir / "daemon-config.json").write_text(json.dumps({"provider_timeouts": {"antigravity": 70.0}}))
    adapter = AntigravityProvider.account_adapter
    original = adapter.prepare_add
    observed = []
    def wrapped(home, spec, members, timeout):
        observed.append(timeout)
        return original(home, spec, members, timeout)
    monkeypatch.setattr(adapter, "prepare_add", wrapped)
    _cli(capsys, "accounts", "add", "--provider", "antigravity", "--gemini-dir", str(agy_env["dir_a"]))
    assert observed == [70.0]


def test_revocation_pipeline_fault_modes_and_login_replace(codex_env, capsys, monkeypatch):
    """Scenario 3: (a) normal remove, (b) snapshot fail + quarantine, (c) double fail, (d) registry fail retry, login swap."""
    import ai_quota_daemon.account_runtime as art

    key_a, key_b = _register_ab(codex_env, capsys)
    snap0 = _cli(capsys, "refresh-now", "--provider", "codex")
    assert len(snap0["channels"][0]["accounts"]) == 2
    reg_path = codex_env["home"] / ".config/ai-quota-hud/accounts/codex/local-registry.json"
    snap_file = snapshot_path(codex_env["home"])

    # (b) Snapshot replace fails, quarantine succeeds -> local-registry untouched, old snapshot quarantined, no resurrection
    orig_save = art.save_snapshot

    def fail_save(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(art, "save_snapshot", fail_save)
    reg_before = reg_path.read_bytes()
    res_b = _cli(capsys, "accounts", "remove", "--provider", "codex", "--account", key_a, code=2)
    assert res_b["accounts_error"] == "revocation_snapshot_failed"
    assert reg_path.read_bytes() == reg_before
    assert not snap_file.exists()
    quarantined = list(snap_file.parent.glob("quota-snapshot.corrupt-*.json"))
    assert quarantined
    monkeypatch.setattr(art, "save_snapshot", orig_save)

    # Restore snapshot and verify (c) both snapshot replace and quarantine fail -> hard error revocation_failed
    orig_save(SnapshotV2.from_dict(snap0), codex_env["home"])
    orig_replace = art.os.replace
    orig_unlink = Path.unlink

    def fail_replace(src, dst):
        if "quota-snapshot" in str(src) or "quota-snapshot" in str(dst):
            raise PermissionError("read-only dir")
        return orig_replace(src, dst)

    def fail_unlink(self, missing_ok=False):
        if "quota-snapshot.json" in str(self):
            raise PermissionError("read-only dir")
        return orig_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(art, "save_snapshot", fail_save)
    monkeypatch.setattr(art.os, "replace", fail_replace)
    monkeypatch.setattr(Path, "unlink", fail_unlink)
    res_c = _cli(capsys, "accounts", "remove", "--provider", "codex", "--account", key_a, code=2)
    assert res_c["accounts_error"] == "revocation_failed"
    assert reg_path.read_bytes() == reg_before
    assert snap_file.exists()
    monkeypatch.setattr(art, "save_snapshot", orig_save)
    monkeypatch.setattr(art.os, "replace", orig_replace)
    monkeypatch.setattr(Path, "unlink", orig_unlink)

    # (d) Snapshot revocation succeeds, registry commit fails -> snapshot already revoked A; retry succeeds idempotently
    orig_write = art.atomic_write_json

    def fail_reg_write(path, data, mode=0o600):
        if str(path).endswith("local-registry.json"):
            raise OSError("registry write error")
        return orig_write(path, data, mode=mode)

    monkeypatch.setattr(art, "atomic_write_json", fail_reg_write)
    res_d = _cli(capsys, "accounts", "remove", "--provider", "codex", "--account", key_a, code=2)
    assert res_d["accounts_error"] == "revocation_registry_failed"
    snap_after_d = json.loads(snap_file.read_text())
    assert [a["account_key"] for a in snap_after_d["channels"][0]["accounts"]] == [key_b]
    assert reg_path.read_bytes() == reg_before  # A still in registry for idempotent retry
    monkeypatch.setattr(art, "atomic_write_json", orig_write)

    # Retry succeeds cleanly; external CODEX_HOME dir_a MUST NOT be deleted
    res_a_ok = _cli(capsys, "accounts", "remove", "--provider", "codex", "--account", key_a)
    assert res_a_ok["accounts_error"] is None
    assert [a["account_key"] for a in res_a_ok["accounts"]] == [key_b]
    assert res_a_ok["accounts"][0]["is_default"] is True
    assert codex_env["dir_a"].is_dir()

    # After removal, targeted refresh on B or failing refresh MUST NOT resurrect A
    snap_after_b = _cli(capsys, "refresh-now", "--provider", "codex", "--account", key_b)["channels"][0]
    assert [a["account_key"] for a in snap_after_b["accounts"]] == [key_b]

    # Login replacement: dir_b switches from Beta to Gamma (brand new identity)
    dir_b_res = str(codex_env["dir_b"].resolve())
    codex_env["state"]["profiles"][dir_b_res] = _profile("acct-id-gamma-33333333", "ws-gamma", week_used=15, h5_used=None)
    codex_env["save_state"]()
    replaced = _cli(capsys, "refresh-now", "--provider", "codex")["channels"][0]
    by_key = {a["account_key"]: a for a in replaced["accounts"]}
    assert key_b in by_key
    assert by_key[key_b]["error_code"] == "account_missing"
    assert by_key[key_b]["identity_verified"] is False and by_key[key_b]["gauges"] == []
    assert by_key[key_b]["updated_at"] is None and by_key[key_b]["claim_digest"] is None
    assert by_key[key_b]["gen"] == 2
    new_keys = [k for k in by_key if k != key_b]
    assert len(new_keys) == 1
    gamma = by_key[new_keys[0]]
    assert gamma["alias"] == "" and gamma["identity_verified"] is True and _pct(gamma) == 85.0
    assert gamma["is_default"] is True


def test_upgrade_rollback_reupgrade_preserves_legacy_and_local_files(codex_env, capsys):
    """Scenario 3d: legacy registry.json is never modified; local-registry.json stays separate and lossless."""
    legacy_dir = codex_env["home"] / ".config/ai-quota-hud/accounts/codex"
    legacy_dir.mkdir(parents=True, mode=0o700)
    legacy_reg = legacy_dir / "registry.json"
    legacy_payload = {
        "version": 1,
        "members": [
            {
                "account_key": "acc_112233445566",
                "alias": "OldAO",
                "source_kind": "ao_managed",
                "external_ref": "ao-ref-old-12345",
                "org_id": "old-org",
                "org_name": "Old Org",
                "account_fp8": "deadbeef",
                "identity_verified": True,
                "is_default": True,
                "gen": 1,
                "state": "active",
                "created_at": "2026-12-01T00:00:00Z",
            }
        ],
    }
    legacy_bytes = (json.dumps(legacy_payload, indent=2) + "\n").encode("utf-8")
    legacy_reg.write_bytes(legacy_bytes)
    legacy_reg.chmod(0o600)

    legacy_sel_dir = codex_env["home"] / ".config/ai-quota-hud/view-selection"
    legacy_sel_dir.mkdir(parents=True, mode=0o700)
    legacy_sel = legacy_sel_dir / "codex.json"
    legacy_sel_bytes = json.dumps({"version": 1, "account_key": "acc_112233445566"}).encode("utf-8")
    legacy_sel.write_bytes(legacy_sel_bytes)

    # Upgrade to independent multi-account mode and register native Codex accounts
    key_a, key_b = _register_ab(codex_env, capsys)
    _cli(capsys, "refresh-now", "--provider", "codex")

    # Legacy files remain byte-for-byte identical
    assert legacy_reg.read_bytes() == legacy_bytes
    assert legacy_sel.read_bytes() == legacy_sel_bytes
    assert not (legacy_dir / "registry.lock").exists()

    # Rollback simulation: legacy reader strictly checks source_kind == "ao_managed"
    old_data = json.loads(legacy_reg.read_text())
    assert old_data["version"] == 1
    assert all(m["source_kind"] == "ao_managed" for m in old_data["members"])

    # Re-upgrade: native accounts, aliases, keys still intact
    listed = _cli(capsys, "accounts", "list", "--provider", "codex")
    assert {a["account_key"]: a["alias"] for a in listed["accounts"]} == {key_a: "Alpha", key_b: "Beta"}


def _register_agy_ab(agy_env, capsys):
    added_a = _cli(capsys, "accounts", "add", "--provider", "antigravity",
                   "--gemini-dir", str(agy_env["dir_a"]), "--alias", "Alpha")
    key_a = added_a["accounts"][0]["account_key"]
    added_b = _cli(capsys, "accounts", "add", "--provider", "antigravity",
                   "--gemini-dir", str(agy_env["dir_b"]), "--alias", "Beta")
    key_b = next(a["account_key"] for a in added_b["accounts"] if a["account_key"] != key_a)
    return key_a, key_b


def _agy_isolation_verified(home):
    snapshot = json.loads(snapshot_path(home).read_text())
    return next(p["isolation_verified"] for p in snapshot["provider_registry"] if p["id"] == "antigravity")


@pytest.fixture
def verified_agy(agy_env, capsys):
    keys = _register_agy_ab(agy_env, capsys)
    snapshot = _cli(capsys, "refresh-now", "--provider", "antigravity")
    assert _agy_isolation_verified(agy_env["home"]) is True
    channels = {c["id"]: c for c in snapshot["channels"] if c["provider"] == "antigravity"}
    assert set(channels) == {"agy-gemini", "agy-claude"}
    for channel in channels.values():
        assert channel["status"] == "ok"
        assert {a["account_key"] for a in channel["accounts"] if a["gauges"]} == set(keys)
    return channels


@pytest.mark.parametrize("isolated", [True, False])
def test_batch_probes_in_parallel_but_requires_canary(agy_env, verified_agy, monkeypatch, isolated):
    home = agy_env["home"]
    plugin = AntigravityProvider()
    expected = [a["account_key"] for a in verified_agy["agy-gemini"]["accounts"]]
    probed = []

    def canary(timeout, home):
        time.sleep(0.25)
        return (True, None) if isolated else (False, "isolation_unverified")

    def fetch(member, home, timeout):
        probed.append(member["account_key"])
        time.sleep(0.35)
        return {
            "consistent_identity": True, "claim_digest": member["claim_digest"],
            "gauges_by_channel": {cid: [GaugeWindow("周", 10080, 42)] for cid in plugin.channel_ids},
            "updated_at": utc_iso(),
        }

    monkeypatch.setattr(plugin.account_adapter, "check_isolation_canary", canary)
    monkeypatch.setattr(plugin.account_adapter, "fetch_account", fetch)
    batch = AccountBatch(home, refresh=True)
    started = time.monotonic()
    results = batch.fetch(plugin, 2.0)
    elapsed = time.monotonic() - started
    assert sorted(probed) == sorted(expected)
    assert elapsed < 0.60
    for result in results:
        assert [a.account_key for a in result.accounts] == expected
        if isolated:
            assert all(a.identity_verified and a.gauges[0].remaining_pct == 42 for a in result.accounts)
        else:
            assert result.accounts_error == "isolation_unverified" and not result.gauges
            assert all(not a.identity_verified and not a.gauges for a in result.accounts)
    members, err = read_local_members(home, plugin.provider_id)
    assert not err and all(m["identity_verified"] is isolated for m in members)


@pytest.mark.parametrize("error,default", [("network", True), ("timeout", False)])
def test_transient_account_preserves_verified_windows_and_retries(agy_env, verified_agy, monkeypatch, error, default):
    home = agy_env["home"]
    plugin = AntigravityProvider()
    snapshot = load_snapshot(home)
    previous = {}
    for channel in snapshot.channels:
        if channel.id in plugin.channel_ids:
            acc = next(a for a in channel.accounts if a.is_default is default)
            acc.updated_at = utc_iso(time.time() - 120)
            acc.credits = CreditsInfo(10, 3, 7)
            previous[channel.id] = acc
    save_snapshot(snapshot, home)
    fetch = plugin.account_adapter.fetch_account

    def interrupt(member, home, timeout):
        if member["is_default"] is default:
            return {"consistent_identity": False, "error_code": error}
        return fetch(member, home, timeout)

    monkeypatch.setattr(plugin.account_adapter, "fetch_account", interrupt)
    update_daemon_config(home, provider_retries={"antigravity": 2})
    delays = []
    run_refresh(home, plugins=[plugin], lock_checker=lambda: False, sleep_fn=delays.append)
    assert delays == ([3.0, 3.0] if error == "timeout" else [])
    for channel in load_snapshot(home).channels:
        if channel.id not in previous:
            continue
        old = previous[channel.id]
        acc = next(a for a in channel.accounts if a.account_key == old.account_key)
        assert (acc.status, acc.error_code, acc.identity_verified) == ("stale", error, True)
        assert acc.claim_digest == old.claim_digest and acc.claim_digest
        assert (acc.gauges, acc.updated_at, acc.credits) == (old.gauges, old.updated_at, old.credits)
        assert next(a for a in channel.accounts if a.account_key != old.account_key).status == "ok"
        if default:
            assert channel.status == "stale" and channel.credits == acc.credits and channel.gauges == acc.gauges
        else:
            assert channel.status == "ok"
    members, err = read_local_members(home, plugin.provider_id)
    assert not err and all(m["state"] == "active" and m["identity_verified"] for m in members)


def test_codex_transient_account_keeps_only_unexpired_windows(codex_env, capsys, monkeypatch):
    home = codex_env["home"]
    plugin = CodexProvider()
    profile = codex_env["state"]["profiles"][str(codex_env["dir_b"].resolve())]["account"]
    auth = {"chatgpt_account_id": profile["account_id"], "organizations": [{"id": profile["org_id"]}]}
    token = _jwt({"https://api.openai.com/auth": auth})
    (codex_env["dir_b"] / "auth.json").write_text(json.dumps({"tokens": {"id_token": token}}))
    _, key = _register_ab(codex_env, capsys)
    snapshot = run_refresh(home, plugins=[plugin], lock_checker=lambda: False)
    channel = next(c for c in snapshot.channels if c.id == "codex")
    previous = next(a for a in channel.accounts if a.account_key == key)
    weekly, short = previous.gauges
    previous.gauges = [weekly, replace(short, resets_at=utc_iso(time.time() - 60))]
    save_snapshot(snapshot, home)
    monkeypatch.setattr(plugin.account_adapter, "fetch_account",
                        lambda *args: {"consistent_identity": False, "error_code": "network"})
    result = run_refresh(home, plugins=[plugin], account=key, lock_checker=lambda: False)
    updated = next(c for c in result.channels if c.id == "codex")
    acc = next(a for a in updated.accounts if a.account_key == key)
    assert acc.status == "stale" and acc.gauges == [weekly] and acc.updated_at == previous.updated_at
    assert updated.round == channel.round


@pytest.mark.parametrize("case", [
    "auth_blocked", "signed_out", "switched", "generation", "digest", "expired", "conflict", "replacement",
])
def test_transient_account_requires_current_identity_and_both_channels(agy_env, verified_agy, monkeypatch, case):
    home = agy_env["home"]
    plugin = AntigravityProvider()
    snapshot = load_snapshot(home)
    claude = next(c for c in snapshot.channels if c.id == "agy-claude")
    original = next(a for a in claude.accounts if a.is_default)
    if case == "signed_out":
        agy_env["token_a"].unlink()
    elif case == "switched":
        _write_agy_token(agy_env["dir_a"], agy_env["email_b"], "subject-beta")
    elif case == "generation":
        original.gen += 1
    elif case == "digest":
        original.claim_digest = next(a.claim_digest for a in claude.accounts if not a.is_default)
    elif case == "expired":
        original.gauges = [replace(g, resets_at=utc_iso(time.time() - 60)) for g in original.gauges]
    elif case in ("conflict", "replacement"):
        subject = "subject-alpha" if case == "conflict" else "subject-new"
        _write_agy_token(agy_env["dir_b"], agy_env["email_a"], subject)
        agy_env["state"]["profiles"][str(agy_env["dir_b"].resolve())]["log_text"] = ""
        agy_env["save_state"]()
    save_snapshot(snapshot, home)
    fetch = plugin.account_adapter.fetch_account

    def interrupt(member, home, timeout):
        if member["is_default"]:
            return {"consistent_identity": False, "error_code": "auth_blocked" if case == "auth_blocked" else "network"}
        return fetch(member, home, timeout)

    monkeypatch.setattr(plugin.account_adapter, "fetch_account", interrupt)
    results = AccountBatch(home, refresh=True).fetch(plugin, 5.0)
    for channel in results:
        acc = next(a for a in channel.accounts if a.account_key == original.account_key)
        assert not acc.gauges and not acc.identity_verified and acc.claim_digest is None
        assert acc.updated_at is None and acc.credits is None
        if case == "auth_blocked":
            assert acc.status == "auth_required" and acc.error_code == "auth_blocked"
        elif case == "conflict":
            assert any(a.error_code == "identity_unknown" for a in channel.accounts)
        elif case == "replacement":
            assert any(a.error_code == "account_missing" for a in channel.accounts)


class _FastCodex(CodexProvider):
    def detect(self, home):
        return True

    def fetch(self, home, timeout):
        time.sleep(0.05)
        return [ChannelResult.ok("codex", [GaugeWindow("周", 10080, 55.0)])]


def test_agy_isolation_survives_fast_poll(agy_env, verified_agy):
    home = agy_env["home"]
    fast = _FastCodex()
    result = run_refresh(home, plugins=[fast], registry_plugins=[fast, AntigravityProvider()],
                         scheduled=True, lock_checker=lambda: False)
    assert next(c for c in result.channels if c.id == "codex").status == "ok"
    assert _agy_isolation_verified(home) is True
    channels = load_snapshot(home).to_dict()["channels"]
    assert {c["id"]: c for c in channels if c["provider"] == "antigravity"} == verified_agy


def test_agy_isolation_survives_stream_while_canary_pending(agy_env, verified_agy):
    import io
    from ai_quota_daemon.providers.kimi import KimiProvider

    home = agy_env["home"]
    agy_env["state"]["canary"]["sleep_sec"] = 0.3
    agy_env["save_state"]()
    observed = []

    class Progress(io.StringIO):
        def write(self, line):
            event = json.loads(line)
            observed.append((event.get("provider", event["event"]), _agy_isolation_verified(home)))
            return super().write(line)

    # Unconfigured Kimi triggers the initial write before either fetch completes.
    run_refresh(home, plugins=[_FastCodex(), AntigravityProvider(), KimiProvider()], stream=True,
                out_stream=Progress(), lock_checker=lambda: False)
    assert observed == [("start", True), ("codex", True), ("antigravity", True), ("done", True)]


def test_agy_isolation_requires_prior_snapshot_verification(agy_env, capsys):
    home = agy_env["home"]
    _register_agy_ab(agy_env, capsys)
    # Remove the snapshot seeded during add to test partial refresh with no prior verification.
    snapshot_path(home).unlink(missing_ok=True)
    run_refresh(home, provider_filter="codex", lock_checker=lambda: False)
    assert _agy_isolation_verified(home) is False


@pytest.mark.parametrize("case", ["corrupt", "empty", "all_missing", "one_unverified"])
def test_agy_isolation_rejects_stale_verification_after_registry_change(agy_env, verified_agy, case):
    from ai_quota_daemon.account_registry import edit_local_members, local_registry_path

    home = agy_env["home"]
    path = local_registry_path(home, "antigravity")
    if case == "corrupt":
        path.write_text("{")
    else:
        with edit_local_members(path, home=home) as members:
            if case == "empty":
                members.clear()
            elif case == "all_missing":
                for member in members:
                    member["state"] = "account_missing"
            else:
                members[0]["state"] = "isolation_unverified"

    run_refresh(home, provider_filter="codex", lock_checker=lambda: False)
    assert _agy_isolation_verified(home) is False


def test_agy_isolation_failed_canary_stays_unverified_after_partial_poll(agy_env, verified_agy):
    home = agy_env["home"]
    agy_env["state"]["canary"] = {"returncode": 0, "payload": _agy_payload()}
    agy_env["save_state"]()
    run_refresh(home, provider_filter="antigravity", lock_checker=lambda: False)
    assert _agy_isolation_verified(home) is False
    run_refresh(home, provider_filter="codex", lock_checker=lambda: False)
    assert _agy_isolation_verified(home) is False
    for channel in load_snapshot(home).channels:
        if channel.id in verified_agy:
            assert channel.accounts_error == "isolation_unverified"
            assert not channel.gauges and all(not a.gauges for a in channel.accounts)


@pytest.mark.parametrize("probe,opener", [("account", "open"), ("canary", "xdg-open"), ("anonymous", "open")])
def test_agy_browser_request_stops_probe_and_reaps_group(agy_env, verified_agy, probe, opener):
    agy_env["state"].update(try_open=True, openers=[opener], await_login=probe != "anonymous",
                            profiles={}, canary={"returncode": 2, "stderr": "unknown flag"})
    agy_env["save_state"]()
    agy_env["args_log"].unlink()
    provider = AntigravityProvider()
    home = agy_env["home"]
    entry = {"locator": {"kind": "gemini_dir", "path": str(agy_env["dir_a"])}}
    started = time.monotonic()
    if probe == "account":
        result = provider.account_adapter.fetch_account(entry, home, 2.0)
        assert result == {"consistent_identity": False, "error_code": "auth_blocked"}
    elif probe == "canary":
        assert provider.account_adapter.check_isolation_canary(2.0, home=home) == (True, None)
    else:
        assert all(r.status == "auth_required" for r in provider.fetch(home, 2.0))
    assert time.monotonic() - started < 1.5
    calls = [json.loads(line) for line in agy_env["args_log"].read_text().splitlines()]
    assert len(calls) == (2 if probe == "account" else 1)
    for call in calls:
        assert "--print" not in call["args"] and "/usage" not in call["args"]
        group = call["pid"]
        for _ in range(50):
            try:
                os.killpg(group, 0)
            except ProcessLookupError:
                break
            time.sleep(0.01)
        else:
            pytest.fail("quota probe left its process group alive")


def _default_agy_calls(calls, default_dir):
    default = [c for c in calls if c["force_file"] is None]
    assert default
    for call in default:
        staged = Path(call["gemini_dir"])
        assert call["gemini_dir"] and staged != default_dir
        assert call["args"][0] == f"--gemini_dir={staged}"
        assert not staged.exists() and not Path(call["cwd"]).exists()
    return default


@pytest.mark.parametrize("source", ["file", "keychain", "linked_file", "linked_parent", "linked_root"])
def test_agy_default_probes_isolate_global_plugins_mcp_and_stage_tokens(agy_env, capsys, source):
    home = agy_env["home"]
    default = home / ".gemini"
    if source == "linked_root":
        default.symlink_to(agy_env["dir_a"], target_is_directory=True)
    cfg = default / "config"
    cfg.mkdir(parents=True)
    (cfg / "config.json").write_text('{"plugins":{"engram":{"enabled":true}}}')
    (cfg / "mcp_config.json").write_text('{"mcpServers":{"ssh_bypass":{"command":"ssh"}}}')
    (default / "skills").mkdir()
    (default / "plugins").mkdir()
    expected = {".": 0o700, "config": 0o700, "config/.migrated": 0o600,
                "config/config.json": 0o600, "config/mcp_config.json": 0o600}
    acp = default / "antigravity-acp"
    if source == "file":
        token = _write_agy_token(default, agy_env["email_a"], "subject-alpha")
        cli = default / "antigravity-cli"
        cli.mkdir()
        (cli / "installation_id").write_bytes(b"device")
        (cli / "jetski_state.pbtxt").write_bytes(b"x" * 262_144)
        (cli / "antigravity-oauth-token").touch()
        (acp / "antigravity-oauth-token").write_bytes(b"x" * 262_145)
        expected.update({"antigravity-acp": 0o700, str(token.relative_to(default)): 0o600,
                         "antigravity-cli": 0o700, "antigravity-cli/installation_id": 0o600,
                         "antigravity-cli/jetski_state.pbtxt": 0o600})
    elif source == "linked_file":
        acp.mkdir()
        (acp / agy_env["token_a"].name).symlink_to(agy_env["token_a"])
    elif source == "linked_parent":
        acp.symlink_to(agy_env["token_a"].parent, target_is_directory=True)

    def source_mtimes():
        return {p: p.lstat().st_mtime_ns for p in (default, default.resolve(), *default.rglob("*"))}

    marker = home / "mcp_spawned"
    state = agy_env["state"]
    state.update(default_dir=str(default.resolve()), mcp_spawned=str(marker))
    state["profiles"][state["default_dir"]] = state["profiles"][str(agy_env["dir_a"].resolve())]
    agy_env["save_state"]()
    before = source_mtimes()
    results = AntigravityProvider().fetch(home, 5.0)
    assert [r.gauges[0].remaining_pct for r in results] == [80.0, 40.0]
    added = _cli(capsys, "accounts", "add", "--provider", "antigravity", "--gemini-dir", str(default))
    refreshed = _cli(capsys, "refresh-now", "--provider", "antigravity")
    gemini = next(c for c in refreshed["channels"] if c["id"] == "agy-gemini")
    reading, = gemini["accounts"]
    assert reading["account_key"] == added["accounts"][0]["account_key"]
    assert reading["identity_verified"] and _pct(reading) == 60.0
    assert not marker.exists()
    assert source_mtimes() == before
    calls = [json.loads(line) for line in agy_env["args_log"].read_text().splitlines()]
    for call in calls:  # Also check the isolated canary's working directory.
        assert call["cwd_mode"] == 0o700 and call["empty"]
        assert not Path(call["cwd"]).exists()
    defaults = _default_agy_calls(calls, default.resolve())
    assert len(defaults) == len({c["gemini_dir"] for c in defaults}) == 3
    assert ["--log-file" in c["args"] for c in defaults] == [False, True, True]
    for call in defaults:
        staged = Path(call["gemini_dir"])
        assert call["home"] == str(home)
        assert call["gemini_home"] == call["gemini_cli_home"] == str(staged)
        assert call["root_mode"] == 0o700 and not staged.parent.exists()
        assert call["configs"] == {".migrated": "", "config.json": "{}\n", "mcp_config.json": "{}\n"}
        assert call["permissions"] == expected and call["copies_match"]


@pytest.mark.parametrize("legacy", [False, True])
def test_agy_quota_probes_never_open_browser(agy_env, tmp_path, monkeypatch, capsys, legacy):
    opened = tmp_path / "opened"
    for name in ("open", "xdg-open"):
        opener = tmp_path / name
        opener.write_text(f'#!/bin/sh\necho {name} >> "{opened}"\n')
        opener.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("BROWSER", "open")
    target = str(agy_env["dir_a"].resolve())
    state = agy_env["state"]
    state.update(try_open=True, legacy=legacy, default_dir=target)
    state["canary"]["stderr"] = "Please sign in to view account usage"
    if legacy:
        state["profiles"][target]["unknown_flags"] = ["--vmodule=http_helpers=2"]
    agy_env["save_state"]()

    provider = AntigravityProvider()
    anonymous = provider.fetch(agy_env["home"], 5.0)
    assert [r.gauges[0].remaining_pct for r in anonymous] == [80.0, 40.0]
    added = _cli(capsys, "accounts", "add", "--provider", "antigravity", "--gemini-dir", target)
    assert added["isolation_verified"] is True
    snapshot = _cli(capsys, "refresh-now", "--provider", "antigravity")
    channels = {ch["id"]: ch for ch in snapshot["channels"]}
    assert [channels[cid]["accounts"][0]["gauges"][0]["remaining_pct"]
            for cid in ("agy-gemini", "agy-claude")] == [80.0, 40.0]
    assert not opened.exists(), opened.read_text()
    assert os.environ["PATH"] == str(tmp_path) and os.environ["BROWSER"] == "open"

    calls = [json.loads(line) for line in agy_env["args_log"].read_text().splitlines()]
    for call in calls:
        assert call["browser"] == "/usr/bin/true"
        assert call["modes"] == [0o700, 0o755, 0o755]
        assert not Path(call["first"]).exists()
    usage = ["usage", "--output-format", "json"]
    anonymous = _default_agy_calls(calls, Path(target))
    anonymous_args = [c["args"][1:] for c in anonymous]
    assert anonymous_args == ([usage, ["-p", "/usage", "--output-format", "json"]] if legacy else [usage])
    assert len({(c["gemini_dir"], c["cwd"]) for c in anonymous}) == 1
    isolated = [c for c in calls if c["force_file"] == "true"]
    for is_target in (False, True):
        probes = [c for c in isolated if (c["gemini_dir"] == target) == is_target]
        commands = []
        for call in probes:
            args = call["args"][1:]
            if "--log-file" in args:
                assert args[0] == "--log-file"
                args = ["--log-file", *args[2:]]
            commands.append(args)
        verbose = ["--log-file", "--vmodule=http_helpers=2"]
        expected = [verbose + usage]
        if legacy:
            fallback = ["--print", "/usage", "--output-format", "json"]
            expected.extend([["--log-file", *usage], usage, verbose + fallback])
            if is_target:
                expected.append(fallback)
        assert commands == expected * 2  # Both add and refresh probe the canary and the account.


def test_agy_isolated_multi_account_refresh_and_token_precheck(agy_env, capsys):
    secrets = (agy_env["email_a"], agy_env["email_b"], "subject-alpha", "subject-beta", "secret-subject")
    added_a = _cli(capsys, "accounts", "add", "--provider", "antigravity",
                   "--gemini-dir", str(agy_env["dir_a"]), "--alias", "Alpha", secrets=secrets)
    assert added_a["quota_scope"] == "multi_isolated" and added_a["supports_add_remove"] is True
    key_a = added_a["accounts"][0]["account_key"]
    added_b = _cli(capsys, "accounts", "add", "--provider", "antigravity",
                   "--gemini-dir", str(agy_env["dir_b"]), secrets=secrets)
    key_b = next(a["account_key"] for a in added_b["accounts"] if a["account_key"] != key_a)

    snapshot = _cli(capsys, "refresh-now", "--provider", "antigravity", secrets=secrets)
    channels = {c["id"]: c for c in snapshot["channels"]}
    for cid, weekly, short in (("agy-gemini", 80.0, 60.0), ("agy-claude", 40.0, None)):
        accounts = {a["account_key"]: a for a in channels[cid]["accounts"]}
        gauges = {g["period"]: g["remaining_pct"] for g in accounts[key_a]["gauges"]}
        assert gauges == ({"周": weekly, "5h": short} if short is not None else {"周": weekly})
        assert accounts[key_a]["identity_verified"] is True
        assert accounts[key_a]["claim_digest"].startswith("v1:")
        assert accounts[key_b]["identity_verified"] is True

    invocations = [json.loads(line) for line in agy_env["args_log"].read_text().splitlines()]
    target_calls = [i for i in invocations if i["gemini_dir"] == str(agy_env["dir_a"].resolve())]
    assert target_calls
    for call in target_calls:
        args = call["args"]
        assert args[0] == "--gemini_dir=" + str(agy_env["dir_a"].resolve())
        assert "--gemini-dir" not in args and args[-3:] == ["usage", "--output-format", "json"]
        assert call["force_file"] == "true" and call["gemini_home"] == str(agy_env["dir_a"].resolve())
        if "--log-file" in args:
            assert not Path(args[args.index("--log-file") + 1]).exists()

    registry_path = agy_env["home"] / ".config/ai-quota-hud/accounts/antigravity/local-registry.json"
    registry_text = registry_path.read_text()
    assert stat.S_IMODE(registry_path.stat().st_mode) == 0o600
    assert '"locator": {' in registry_text and '"kind": "gemini_dir"' in registry_text
    assert all(secret not in registry_text for secret in secrets)
    listed = _cli(capsys, "accounts", "list", "--provider", "antigravity",
                  secrets=("subject-alpha", "subject-beta", "secret-subject"))
    assert all("locator" not in account for account in listed["accounts"])
    assert {a["account_key"]: (a["email"], a["readonly"]) for a in listed["accounts"]} == {
        key_a: (agy_env["email_a"], False), key_b: (agy_env["email_b"], False),
    }

    before = len(invocations)
    agy_env["token_a"].unlink()
    started = time.monotonic()
    blocked = next(c for c in _cli(capsys, "refresh-now", "--provider", "antigravity", "--account", key_a)["channels"] if c["id"] == "agy-gemini")
    elapsed = time.monotonic() - started
    after_invocations = [json.loads(line) for line in agy_env["args_log"].read_text().splitlines()]
    assert elapsed < 5.0
    assert len([i for i in after_invocations if i["gemini_dir"] == str(agy_env["dir_a"].resolve())]) == len(target_calls)
    assert "accounts" in blocked, blocked
    account_a = next(a for a in blocked["accounts"] if a["account_key"] == key_a)
    assert account_a["error_code"] == "auth_blocked" and account_a["gauges"] == []
    assert account_a["identity_verified"] is False and account_a["updated_at"] is None
    account_b = next(a for a in blocked["accounts"] if a["account_key"] == key_b)
    assert account_b["identity_verified"] is True and account_b["gauges"]
    assert blocked["round"] == channels["agy-gemini"]["round"]
    assert len(after_invocations) >= before


def test_agy_identity_mismatch_relogin_removal_and_duplicate_rejection(agy_env, capsys):
    key_a, key_b = _register_agy_ab(agy_env, capsys)
    _cli(capsys, "refresh-now", "--provider", "antigravity")
    dir_a = str(agy_env["dir_a"].resolve())

    agy_env["state"]["profiles"][dir_a]["log_text"] = "applyAuthResult: email=" + agy_env["email_b"]
    agy_env["save_state"]()
    mismatch = next(c for c in _cli(capsys, "refresh-now", "--provider", "antigravity", "--account", key_a)["channels"] if c["id"] == "agy-gemini")
    reading_a = next(a for a in mismatch["accounts"] if a["account_key"] == key_a)
    assert reading_a["error_code"] == "identity_unknown" and reading_a["gauges"] == []
    assert reading_a["identity_verified"] is False and reading_a["claim_digest"] is None

    new_email = "gamma" + "@example.test"
    agy_env["state"]["profiles"][dir_a]["log_text"] = "authenticated successfully as " + new_email
    agy_env["save_state"]()
    _write_agy_token(agy_env["dir_a"], new_email, "subject-gamma")
    replaced = next(c for c in _cli(capsys, "refresh-now", "--provider", "antigravity")["channels"] if c["id"] == "agy-gemini")
    by_key = {a["account_key"]: a for a in replaced["accounts"]}
    assert by_key[key_a]["error_code"] == "account_missing" and by_key[key_a]["gauges"] == []
    assert by_key[key_a]["gen"] == 2 and by_key[key_a]["identity_verified"] is False
    new_key = next(k for k in by_key if k not in (key_a, key_b))
    assert by_key[new_key]["identity_verified"] is True and by_key[new_key]["gauges"]
    assert by_key[key_b]["identity_verified"] is True and by_key[key_b]["gauges"]

    removed = _cli(capsys, "accounts", "remove", "--provider", "antigravity", "--account", key_b)
    assert key_b not in {a["account_key"] for a in removed["accounts"]}
    disk = next(c for c in load_snapshot(agy_env["home"]).to_dict()["channels"] if c["id"] == "agy-gemini")
    assert key_b not in {a["account_key"] for a in disk["accounts"]}
    assert agy_env["dir_b"].is_dir()

    _write_agy_token(agy_env["dir_b"], new_email, "subject-gamma")
    agy_env["state"]["profiles"][str(agy_env["dir_b"].resolve())] = {
        "payload": _agy_payload(0.4, 0.2),
        "log_text": "applyAuthResult: email=" + new_email,
    }
    agy_env["save_state"]()
    duplicate = _cli(capsys, "accounts", "add", "--provider", "antigravity",
                     "--gemini-dir", str(agy_env["dir_b"]), code=2)
    assert duplicate["accounts_error"] == "identity_conflict"


def test_agy_unknown_flag_fallback_duplicate_group_and_canary_leak(agy_env, capsys):
    key_a, key_b = _register_agy_ab(agy_env, capsys)
    dir_a = str(agy_env["dir_a"].resolve())
    dir_b = str(agy_env["dir_b"].resolve())
    agy_env["state"]["profiles"][dir_a]["unknown_flags"] = ["--vmodule=http_helpers=2", "--log-file"]
    agy_env["save_state"]()
    refreshed = next(c for c in _cli(capsys, "refresh-now", "--provider", "antigravity", "--account", key_a)["channels"] if c["id"] == "agy-gemini")
    assert next(a for a in refreshed["accounts"] if a["account_key"] == key_a)["identity_verified"] is True
    invocations = [json.loads(line) for line in agy_env["args_log"].read_text().splitlines()]
    last_a = [i for i in invocations if i["gemini_dir"] == dir_a][-1]
    assert "--log-file" not in last_a["args"] and "--vmodule=http_helpers=2" not in last_a["args"]

    agy_env["state"]["profiles"][dir_a].pop("unknown_flags")
    agy_env["state"]["profiles"][dir_a]["log_text"] = "applyAuthResult: email=" + agy_env["email_b"]
    agy_env["save_state"]()
    _write_agy_token(agy_env["dir_a"], agy_env["email_b"], "subject-beta")
    duplicate = _cli(capsys, "refresh-now", "--provider", "antigravity")
    duplicate_channel = next(c for c in duplicate["channels"] if c["id"] == "agy-gemini")
    assert all(a["error_code"] == "identity_unknown" and not a["gauges"] for a in duplicate_channel["accounts"])
    assert {p["id"]: p for p in duplicate["provider_registry"]}["antigravity"]["isolation_verified"] is False

    agy_env["state"]["canary"] = {"returncode": 0, "payload": _agy_payload()}
    agy_env["save_state"]()
    leaked = _cli(capsys, "refresh-now", "--provider", "antigravity", "--account", key_b)
    leaked_channel = next(c for c in leaked["channels"] if c["id"] == "agy-gemini")
    assert leaked_channel["accounts_error"] == "isolation_unverified"
    assert all(a["error_code"] == "isolation_unverified" and not a["gauges"] for a in leaked_channel["accounts"])
    assert leaked_channel["round"] == duplicate_channel["round"]


def test_agy_keychain_only_default_add_refresh_and_first_add_auto_registration(agy_env, capsys):
    default_dir = agy_env["home"] / ".gemini"
    default_dir.mkdir(mode=0o700)
    default_email = "keychain" + "@example.test"
    assert not any(default_dir.rglob("antigravity-oauth-token*"))
    agy_env["state"]["profiles"][str(default_dir.resolve())] = {
        "payload": _agy_payload(0.75, 0.5),
        "log_text": "applyAuthResult: email=" + default_email,
    }
    agy_env["state"]["default_dir"] = str(default_dir.resolve())
    agy_env["save_state"]()

    added = _cli(capsys, "accounts", "add", "--provider", "antigravity",
                 "--gemini-dir", str(default_dir), secrets=(default_email,))
    key = added["accounts"][0]["account_key"]
    refreshed = next(c for c in _cli(capsys, "refresh-now", "--provider", "antigravity")["channels"] if c["id"] == "agy-gemini")
    reading = next(a for a in refreshed["accounts"] if a["account_key"] == key)
    assert reading["identity_verified"] is True and _pct(reading) == 50.0
    assert reading["claim_digest"].startswith("v1:")
    invocations = [json.loads(line) for line in agy_env["args_log"].read_text().splitlines()]
    _default_agy_calls(invocations, default_dir)

    _cli(capsys, "accounts", "remove", "--provider", "antigravity", "--account", key)
    auto = _cli(capsys, "accounts", "add", "--provider", "antigravity",
                "--gemini-dir", str(agy_env["dir_a"]), secrets=(default_email,))
    assert len(auto["accounts"]) == 2
    assert auto["accounts"][0]["is_default"] is True


def test_agy_first_add_registers_distinct_default_and_rejects_ao_symlink(agy_env, capsys):
    default_dir = agy_env["home"] / ".gemini"
    default_email = "default" + "@example.test"
    _write_agy_token(default_dir, default_email, "subject-default")
    agy_env["state"]["profiles"][str(default_dir.resolve())] = {
        "payload": _agy_payload(0.9, 0.7),
        "log_text": "applyAuthResult: email=" + default_email,
    }
    agy_env["state"]["default_dir"] = str(default_dir.resolve())
    agy_env["save_state"]()
    added = _cli(capsys, "accounts", "add", "--provider", "antigravity",
                 "--gemini-dir", str(agy_env["dir_a"]), secrets=(default_email, "subject-default"))
    assert len(added["accounts"]) == 2 and added["accounts"][0]["is_default"] is True
    registry_path = agy_env["home"] / ".config/ai-quota-hud/accounts/antigravity/local-registry.json"
    members = json.loads(registry_path.read_text())["members"]
    assert members[0]["locator"] == {"kind": "gemini_default"}
    assert members[1]["locator"] == {"kind": "gemini_dir", "path": str(agy_env["dir_a"].resolve())}
    invocations = [json.loads(line) for line in agy_env["args_log"].read_text().splitlines()]
    _default_agy_calls(invocations, default_dir)

    ao_target = agy_env["home"] / ".ao" / "private-gemini"
    ao_target.mkdir(parents=True)
    link = agy_env["home"] / "gemini-link"
    link.symlink_to(ao_target)
    rejected = _cli(capsys, "accounts", "add", "--provider", "antigravity", "--gemini-dir", str(link), code=2)
    assert rejected["accounts_error"] == "forbidden_path"


def test_agy_anonymous_dual_buckets_and_no_history_carry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    """Without local-registry.json AGY keeps anonymous dual buckets and drops all prior account history."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("AI_QUOTA_HOME", raising=False)
    monkeypatch.setenv("AO_API_BASE", "http://127.0.0.1:9999")

    # Pre-seed legacy view-selection, legacy registry.json, and old multi-account snapshot with 5h window
    cfg_dir = home / ".config/ai-quota-hud"
    sel_dir = cfg_dir / "view-selection"
    sel_dir.mkdir(parents=True, mode=0o700)
    sel_gem = sel_dir / "agy-gemini.json"
    sel_cla = sel_dir / "agy-claude.json"
    sel_gem.write_text('{"version":1,"account_key":"acc_old000000001"}')
    sel_cla.write_text('{"version":1,"account_key":"acc_old000000001"}')
    gem_bytes, cla_bytes = sel_gem.read_bytes(), sel_cla.read_bytes()

    leg_reg_dir = cfg_dir / "accounts/antigravity"
    leg_reg_dir.mkdir(parents=True, mode=0o700)
    leg_reg = leg_reg_dir / "registry.json"
    leg_reg.write_text(json.dumps({"version": 1, "members": [{"account_key": "acc_old000000001", "source_kind": "ao_managed"}]}))
    leg_reg_bytes = leg_reg.read_bytes()

    old_acc = AccountQuota(
        account_key="acc_old000000001", alias="Old", source_kind="ao_managed",
        org_id=None, org_name=None, account_fp8="deadbeef", identity_verified=True,
        is_default=True, gen=1, status="ok", error_code=None, updated_at=utc_iso(),
        gauges=[GaugeWindow("周", 10080, 12.0, "2030-01-01T00:00:00Z"),
                GaugeWindow("5h", 300, 34.0, "2030-01-01T00:00:00Z")],
    )
    old_snap = SnapshotV2(
        generated_at=utc_iso(),
        auto_refresh={"enabled": True, "screen_locked": False},
        channels=[
            ChannelQuota(id="agy-gemini", provider="antigravity", name="Gemini", detected=True,
                         status="ok", updated_at=utc_iso(), gauges=list(old_acc.gauges), accounts=[old_acc]),
            ChannelQuota(id="agy-claude", provider="antigravity", name="Claude", detected=True,
                         status="ok", updated_at=utc_iso(), gauges=list(old_acc.gauges), accounts=[old_acc]),
        ],
    )
    save_snapshot(old_snap, home)

    args_log = tmp_path / "agy_args.log"
    agy_stub = _write_agy_stub(tmp_path / "agy", args_log, {
        "status": "SUCCESS",
        "command": {"name": "usage", "data": {"groups": [
            {"name": "Gemini Models", "buckets": [{"id": "gemini-weekly", "window": "weekly", "remaining_fraction": 0.88}]},
            {"name": "Claude and GPT models", "buckets": [{"id": "3p-weekly", "window": "weekly", "remaining_fraction": 0.55}]},
        ]}},
    })
    monkeypatch.setenv("AGY_BIN", str(agy_stub))

    snap = _cli(capsys, "refresh-now", "--provider", "antigravity")
    by_id = {c["id"]: c for c in snap["channels"]}
    for cid, expected_pct in (("agy-gemini", 88.0), ("agy-claude", 55.0)):
        ch = by_id[cid]
        assert "accounts" not in ch and "account_key" not in ch
        assert [(g["period"], g["remaining_pct"]) for g in ch["gauges"]] == [("周", expected_pct)]

    # Verify CLI never passed --app-data-dir or --profile
    invocations = [json.loads(line) for line in args_log.read_text().splitlines()]
    (args,) = invocations
    assert args[0].startswith("--gemini_dir=") and not Path(args[0].split("=", 1)[1]).exists()
    assert args[1:] == ["usage", "--output-format", "json"]

    # Legacy files left intact
    assert sel_gem.read_bytes() == gem_bytes
    assert sel_cla.read_bytes() == cla_bytes
    assert leg_reg.read_bytes() == leg_reg_bytes

    # Multi-account capability is declared, but absent registry keeps the anonymous fetch path.
    meta = {p["id"]: p for p in snap["provider_registry"]}["antigravity"]
    assert meta["quota_scope"] == "multi_isolated"
    assert meta["manage_mode"] == "local_registry"
    assert meta["isolation_verified"] is False
    assert meta["supports_add_remove"] is True

    add_res = _cli(capsys, "accounts", "add", "--provider", "antigravity", code=2)
    assert add_res["accounts_error"] == "invalid_gemini_dir"
    assert add_res["quota_scope"] == "multi_isolated"
    assert add_res["isolation_verified"] is False
    rm_res = _cli(capsys, "accounts", "remove", "--provider", "antigravity", "--account", "acc_old000000001", code=2)
    assert rm_res["accounts_error"] == "account_missing"


def test_store_merge_prunes_removed_accounts_and_rejects_corrupt_local_registry(codex_env, capsys):
    """merge_channel_results prunes removed/replaced accounts against active registry and corrupt registry fails closed."""
    key_a, key_b = _register_ab(codex_env, capsys)
    snap = _cli(capsys, "refresh-now", "--provider", "codex")
    active = {"codex": {key_b: {"gen": 1, "state": "active"}}}
    merged = merge_channel_results(
        snap,
        [],
        active_accounts_by_provider=active,
    )
    codex_ch = next(c for c in merged.channels if c.id == "codex")
    assert [a.account_key for a in codex_ch.accounts] == [key_b]

    # Corrupt local-registry.json must fail-closed with registry_invalid and clear gauges
    reg_path = codex_env["home"] / ".config/ai-quota-hud/accounts/codex/local-registry.json"
    reg_path.write_text("{corrupt", encoding="utf-8")
    auth_file = codex_env["home"] / ".codex/auth.json"
    auth_file.parent.mkdir(parents=True)
    auth_file.write_text(json.dumps({"tokens": {"access_token": "tok-should-not-be-used"}}))
    bad = _cli(capsys, "refresh-now", "--provider", "codex")["channels"][0]
    assert bad["accounts_error"] == "registry_invalid"
    assert bad["gauges"] == []
    assert all(not a["identity_verified"] and a["gauges"] == [] for a in bad["accounts"])


def test_single_unregistered_codex_keeps_legacy_channel_shape(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    """Without local-registry.json, Codex direct wham/usage output stays byte-compatible with legacy ChannelQuota."""
    import io

    home = tmp_path / "home"
    auth = home / ".codex/auth.json"
    auth.parent.mkdir(parents=True)
    auth.write_text(json.dumps({"tokens": {"access_token": "tok-single"}}))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("AI_QUOTA_HOME", raising=False)

    class _Resp(io.BytesIO):
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return None

    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda req, timeout=10: _Resp(json.dumps({
            "rate_limit": {"secondary_window": {"used_percent": 30, "limit_window_seconds": 604800}}
        }).encode()),
    )
    snap = _cli(capsys, "refresh-now", "--provider", "codex")
    ch = next(c for c in snap["channels"] if c["id"] == "codex")
    assert set(ch) == {
        "id", "name", "provider", "detected", "status", "error_code", "updated_at", "gauges", "credits",
    }
    assert _pct(ch) == 70.0
    assert not (home / ".config/ai-quota-hud/accounts").exists()


def test_accounts_default_updates_snapshot_without_touching_codex_auth(codex_env, capsys):
    """accounts default updates local-registry.json and snapshot projection only, never ~/.codex."""
    key_a, key_b = _register_ab(codex_env, capsys)
    _cli(capsys, "refresh-now", "--provider", "codex")
    res = _cli(capsys, "accounts", "default", "--provider", "codex", "--account", key_b)
    assert res["accounts_error"] is None
    assert {a["account_key"]: a["is_default"] for a in res["accounts"]} == {key_a: False, key_b: True}
    snap = load_snapshot(codex_env["home"]).to_dict()
    codex_ch = next(c for c in snap["channels"] if c["id"] == "codex")
    assert codex_ch["account_key"] == key_b and _pct(codex_ch) == 60.0
    assert not (codex_env["home"] / ".codex/auth.json").exists()


def test_add_duplicate_identity_and_timeout_and_claim_digest_validation(codex_env, tmp_path: Path, capsys):
    """Reject cross-dir duplicate identity on add, enforce claim_digest format, and clean up timed-out app-server."""
    _register_ab(codex_env, capsys)
    dir_c = tmp_path / "codex_c"
    dir_c.mkdir(mode=0o700)
    codex_env["state"]["profiles"][str(dir_c.resolve())] = _profile("acct-id-alpha-11111111", "ws-alpha", week_used=10, h5_used=None)
    codex_env["save_state"]()
    dup = _cli(capsys, "accounts", "add", "--provider", "codex", "--codex-home", str(dir_c), code=2)
    assert dup["accounts_error"] == "identity_conflict"
    assert _cli(capsys, "accounts", "add", "--provider", "codex", code=2)["accounts_error"] == "invalid_codex_home"
    assert _cli(capsys, "accounts", "add", "--provider", "codex", "--codex-home", str(dir_c), "--alias", "bad" + "@mail.test", code=2)["accounts_error"] == "invalid_alias"
    kimi_list = _cli(capsys, "accounts", "list", "--provider", "kimi")
    assert kimi_list["accounts_error"] is None and kimi_list["accounts"] == []
    assert _cli(capsys, "accounts", "add", "--provider", "kimi", code=2)["accounts_error"] == "unsupported"

    # claim_digest must reject >=16 consecutive hex digits
    with pytest.raises(ValueError):
        AccountQuota(
            account_key="acc_001122334455", alias="", source_kind="local_native",
            org_id=None, org_name=None, account_fp8="deadbeef", identity_verified=True,
            is_default=True, gen=1, status="ok", error_code=None, updated_at=utc_iso(),
            gauges=[], claim_digest="v1:0123456789abcdef0123456789abcdef",
        )

    # Timeout cleans up subprocess cleanly and clears readings
    codex_env["state"]["profiles"][str(codex_env["dir_a"].resolve())]["sleep_sec"] = 5.0
    codex_env["save_state"]()
    adapter = CodexProvider().account_adapter
    res = adapter.fetch_account(
        {"locator": {"kind": "codex_home", "path": str(codex_env["dir_a"].resolve())}},
        codex_env["home"],
        0.5,
    )
    assert res["consistent_identity"] is False and res["error_code"] == "timeout"


def test_login_replacement_snapshot_failure_quarantines_and_keeps_registry(codex_env, capsys, monkeypatch):
    """If snapshot replacement fails during login swap, quarantine snapshot and never mutate local-registry.json."""
    import ai_quota_daemon.account_runtime as art

    key_a, key_b = _register_ab(codex_env, capsys)
    _cli(capsys, "refresh-now", "--provider", "codex")
    reg_path = codex_env["home"] / ".config/ai-quota-hud/accounts/codex/local-registry.json"
    reg_before = reg_path.read_bytes()
    snap_file = snapshot_path(codex_env["home"])

    dir_b_res = str(codex_env["dir_b"].resolve())
    codex_env["state"]["profiles"][dir_b_res] = _profile("acct-id-delta-44444444", "ws-delta", week_used=10, h5_used=None)
    codex_env["save_state"]()

    orig_save = art.save_snapshot

    def fail_save(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(art, "save_snapshot", fail_save)
    rc = main(["refresh-now", "--provider", "codex", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 2 and out["error"] == "revocation_snapshot_failed"
    assert reg_path.read_bytes() == reg_before
    assert not snap_file.exists()
    assert list(snap_file.parent.glob("quota-snapshot.corrupt-*.json"))
    # Subsequent retry completes revocation cleanly and marks old B key account_missing
    monkeypatch.setattr(art, "save_snapshot", orig_save)
    retried = _cli(capsys, "refresh-now", "--provider", "codex")["channels"][0]
    by_key = {a["account_key"]: a for a in retried["accounts"]}
    assert key_a in by_key and by_key[key_b]["error_code"] == "account_missing"
    assert by_key[key_b]["gauges"] == [] and by_key[key_b]["identity_verified"] is False


def test_remove_with_auto_refresh_off_and_refresh_error_never_resurrects(codex_env, capsys):
    """After removing A with auto-refresh off, failing refresh and targeted B refresh never resurrect A."""
    key_a, key_b = _register_ab(codex_env, capsys)
    _cli(capsys, "refresh-now", "--provider", "codex")
    _cli(capsys, "auto-refresh", "off")
    _cli(capsys, "accounts", "remove", "--provider", "codex", "--account", key_a)

    # Targeted B refresh -> no A
    after_b = _cli(capsys, "refresh-now", "--provider", "codex", "--account", key_b)["channels"][0]
    assert [a["account_key"] for a in after_b["accounts"]] == [key_b]

    # Failing full refresh (canary leak) -> still no A
    codex_env["state"]["canary"] = _profile("acct-canary-leak", "ws-leak", week_used=0, h5_used=None)
    codex_env["save_state"]()
    after_fail = _cli(capsys, "refresh-now", "--provider", "codex")["channels"][0]
    assert [a["account_key"] for a in after_fail["accounts"]] == [key_b]
    assert after_fail["accounts"][0]["gauges"] == []
    assert after_fail["accounts"][0]["error_code"] == "isolation_unverified"


def test_stream_race_cannot_resurrect_revoked_account(codex_env, capsys, monkeypatch):
    """Concurrent stream=True AGY write must share write lock with Codex revocation and never resurrect A."""
    import io
    import threading
    import ai_quota_daemon.account_runtime as art
    from ai_quota_daemon.account_runtime import RevocationError

    key_a, key_b = _register_ab(codex_env, capsys)
    _cli(capsys, "refresh-now", "--provider", "codex")
    snap_file = snapshot_path(codex_env["home"])
    dir_a_res = str(codex_env["dir_a"].resolve())
    codex_env["state"]["profiles"][dir_a_res] = _profile("acct-id-swap-c", "ws-c", week_used=15, h5_used=None)
    codex_env["save_state"]()

    events: list[str] = []
    events_lock = threading.Lock()
    agy_entered = threading.Event()

    class _SlowAGY(ProviderPlugin):
        provider_id = "antigravity"
        channel_ids = ("agy-gemini", "agy-claude")
        default_timeout = 5.0
        def detect(self, home: Path) -> bool:
            return True
        def fetch(self, home: Path, timeout: float) -> list[ChannelResult]:
            agy_entered.wait(timeout=2.0)
            return [
                ChannelResult.ok("agy-gemini", [GaugeWindow("周", 10080, 66.0)]),
                ChannelResult.ok("agy-claude", [GaugeWindow("周", 10080, 55.0)]),
            ]

    orig_save = art.save_snapshot

    for mode in ("snapshot_fail", "registry_fail"):
        # Re-seed clean A/B snapshot and swap A -> C
        codex_env["state"]["profiles"][dir_a_res] = _profile("acct-id-alpha-11111111", "ws-alpha", week_used=20, h5_used=None)
        codex_env["save_state"]()
        _cli(capsys, "refresh-now", "--provider", "codex")
        codex_env["state"]["profiles"][dir_a_res] = _profile("acct-id-swap-c", "ws-c", week_used=15, h5_used=None)
        codex_env["save_state"]()
        events.clear()
        agy_entered.clear()

        def patched_save(snap, home=None):
            with events_lock:
                events.append("save_attempt")
            if mode == "snapshot_fail":
                agy_entered.set()
                raise OSError("disk full")
            return orig_save(snap, home)

        orig_write = art.atomic_write_json

        def patched_write(path, data, mode=0o600):
            if mode == 0o600 and str(path).endswith("local-registry.json"):
                agy_entered.set()
                raise OSError("reg full")
            return orig_write(path, data, mode=mode)

        monkeypatch.setattr(art, "save_snapshot", patched_save)
        if mode == "registry_fail":
            monkeypatch.setattr(art, "atomic_write_json", patched_write)

        out = io.StringIO()
        with pytest.raises(RevocationError) as exc_info:
            run_refresh(
                codex_env["home"],
                stream=True,
                out_stream=out,
                plugins=[CodexProvider(), _SlowAGY()],
                lock_checker=lambda: False,
            )
        monkeypatch.setattr(art, "save_snapshot", orig_save)
        monkeypatch.setattr(art, "atomic_write_json", orig_write)

        if mode == "snapshot_fail":
            assert exc_info.value.code == "revocation_snapshot_failed"
            assert not snap_file.exists()
        else:
            assert exc_info.value.code == "revocation_registry_failed"
            disk = json.loads(snap_file.read_text())
            codex_ch = next(c for c in disk["channels"] if c["id"] == "codex")
            by_key = {a["account_key"]: a for a in codex_ch["accounts"]}
            assert by_key[key_a]["error_code"] == "account_missing"
            assert by_key[key_a]["gauges"] == [] and by_key[key_a]["identity_verified"] is False
            assert key_b in by_key
            # Unregistered C must not appear
            assert set(by_key) == {key_a, key_b}
            # Restore registry-fail snapshot before next loop
            codex_env["state"]["profiles"][dir_a_res] = _profile("acct-id-alpha-11111111", "ws-alpha", week_used=20, h5_used=None)
            codex_env["save_state"]()


def test_workspace_missing_and_conflicting_fields_clear_readings(codex_env, capsys):
    """Missing rateLimits identity fields are valid; explicit conflicting fields still clear gauges."""
    key_a, _key_b = _register_ab(codex_env, capsys)
    dir_a_res = str(codex_env["dir_a"].resolve())
    _cli(capsys, "refresh-now", "--provider", "codex")

    # (1) Real responses omit orgId/workspaceId even when account/read knows ws-alpha.
    prof_missing = _profile("acct-id-alpha-11111111", "ws-alpha", week_used=7, h5_used=None)
    prof_missing["rate_limits"].pop("org_id")
    codex_env["state"]["profiles"][dir_a_res] = prof_missing
    codex_env["save_state"]()
    r_miss = _cli(capsys, "refresh-now", "--provider", "codex", "--account", key_a)["channels"][0]["accounts"][0]
    assert r_miss["error_code"] is None and _pct(r_miss) == 93.0
    assert r_miss["identity_verified"] is True and r_miss["updated_at"] is not None

    # Restore valid reading
    codex_env["state"]["profiles"][dir_a_res] = _profile("acct-id-alpha-11111111", "ws-alpha", week_used=20, h5_used=None)
    codex_env["save_state"]()
    assert _pct(_cli(capsys, "refresh-now", "--provider", "codex", "--account", key_a)["channels"][0]["accounts"][0]) == 80.0

    # (2) rateLimits returns orgId=ws-alpha AND workspaceId=ws-evil
    prof_conflict = _profile("acct-id-alpha-11111111", "ws-alpha", week_used=7, h5_used=None)
    prof_conflict["rate_limits"]["org_id"] = "ws-alpha"
    prof_conflict["rate_limits"]["workspace_id"] = "ws-evil"
    codex_env["state"]["profiles"][dir_a_res] = prof_conflict
    codex_env["save_state"]()
    r_conf = _cli(capsys, "refresh-now", "--provider", "codex", "--account", key_a)["channels"][0]["accounts"][0]
    assert r_conf["error_code"] == "identity_unknown" and r_conf["gauges"] == []
    assert r_conf["identity_verified"] is False and r_conf["updated_at"] is None


def test_add_canary_leak_clears_disk_snapshot_and_degrades(codex_env, tmp_path: Path, capsys):
    """accounts add hitting isolation_unverified synchronously clears existing readings and degrades capability."""
    _register_ab(codex_env, capsys)
    _cli(capsys, "refresh-now", "--provider", "codex")
    dir_c = tmp_path / "codex_c"
    dir_c.mkdir(mode=0o700)
    codex_env["state"]["canary"] = _profile("acct-canary-leak", "ws-leak", week_used=0, h5_used=None)
    codex_env["save_state"]()

    res = _cli(capsys, "accounts", "add", "--provider", "codex", "--codex-home", str(dir_c), code=2)
    assert res["accounts_error"] == "isolation_unverified"
    assert res["isolation_verified"] is False

    disk = load_snapshot(codex_env["home"]).to_dict()
    codex_meta = {p["id"]: p for p in disk["provider_registry"]}["codex"]
    assert codex_meta["isolation_verified"] is False
    codex_ch = next(c for c in disk["channels"] if c["id"] == "codex")
    assert codex_ch["accounts_error"] == "isolation_unverified"
    assert codex_ch["gauges"] == [] and codex_ch["updated_at"] is None
    assert all(
        not a["identity_verified"] and a["gauges"] == [] and a["updated_at"] is None and a["error_code"] == "isolation_unverified"
        for a in codex_ch["accounts"]
    )


def test_relogin_registry_failure_never_publishes_unregistered_c(codex_env, capsys, monkeypatch):
    """When local-registry.json commit fails during swap A->C, disk snapshot only revokes A and omits C."""
    import ai_quota_daemon.account_runtime as art

    res_a = _cli(capsys, "accounts", "add", "--provider", "codex", "--codex-home", str(codex_env["dir_a"]))
    key_a = res_a["accounts"][0]["account_key"]
    _cli(capsys, "refresh-now", "--provider", "codex")
    dir_a_res = str(codex_env["dir_a"].resolve())
    codex_env["state"]["profiles"][dir_a_res] = _profile("acct-id-gamma-99999999", "ws-gamma", week_used=23, h5_used=None)
    codex_env["save_state"]()

    reg_path = codex_env["home"] / ".config/ai-quota-hud/accounts/codex/local-registry.json"
    reg_before = reg_path.read_bytes()
    orig_write = art.atomic_write_json

    def fail_reg(path, data, mode=0o600):
        if str(path).endswith("local-registry.json"):
            raise OSError("registry write failed")
        return orig_write(path, data, mode=mode)

    monkeypatch.setattr(art, "atomic_write_json", fail_reg)
    rc = main(["refresh-now", "--provider", "codex", "--json"])
    out = json.loads(capsys.readouterr().out)
    monkeypatch.setattr(art, "atomic_write_json", orig_write)

    assert rc == 2 and out["error"] == "revocation_registry_failed"
    assert reg_path.read_bytes() == reg_before
    disk = json.loads(snapshot_path(codex_env["home"]).read_text())
    codex_ch = next(c for c in disk["channels"] if c["id"] == "codex")
    assert "account_key" not in codex_ch
    assert codex_ch["gauges"] == [] and codex_ch["error_code"] == "account_missing"
    assert [a["account_key"] for a in codex_ch["accounts"]] == [key_a]
    assert codex_ch["accounts"][0]["error_code"] == "account_missing"
    assert codex_ch["accounts"][0]["identity_verified"] is False and codex_ch["accounts"][0]["gauges"] == []

    # Retry succeeds and publishes matching key for C
    retried = _cli(capsys, "refresh-now", "--provider", "codex")["channels"][0]
    reg_after = json.loads(reg_path.read_text())["members"]
    reg_keys = {m["account_key"] for m in reg_after}
    snap_keys = {a["account_key"] for a in retried["accounts"]}
    assert snap_keys == reg_keys and len(reg_keys) == 2


def test_full_refresh_duplicate_group_and_first_add_default_conflict(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    """Full refresh rejects entire duplicate identity group; first add rejects separate dir matching ~/.codex."""
    home = tmp_path / "home"
    default_codex = home / ".codex"
    dir_a = tmp_path / "codex_a"
    dir_b = tmp_path / "codex_b"
    for d in (default_codex, dir_a, dir_b):
        d.mkdir(parents=True, mode=0o700)
    state_file = tmp_path / "state.json"
    state = {
        "canary": {"signed_in": False},
        "profiles": {
            str(default_codex.resolve()): _profile("acct-shared", "ws-shared", week_used=20, h5_used=None),
            str(dir_a.resolve()): _profile("acct-shared", "ws-shared", week_used=20, h5_used=None),
            str(dir_b.resolve()): _profile("acct-beta", "ws-beta", week_used=20, h5_used=None),
        },
    }
    state_file.write_text(json.dumps(state), encoding="utf-8")
    stub = _write_codex_stub(tmp_path / "codex", state_file)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("AI_QUOTA_HOME", raising=False)
    monkeypatch.setenv("CODEX_BIN", str(stub))

    # First add with distinct dir_a sharing canonical identity with ~/.codex -> rejected
    rej = _cli(capsys, "accounts", "add", "--provider", "codex", "--codex-home", str(dir_a), code=2)
    assert rej["accounts_error"] == "identity_conflict"
    assert rej["isolation_verified"] is False
    assert not (home / ".config/ai-quota-hud/accounts/codex/local-registry.json").exists()

    # Now give default a distinct identity, register A & B, then make both report B on full refresh
    state["profiles"][str(default_codex.resolve())] = _profile("acct-alpha", "ws-alpha", week_used=20, h5_used=None)
    state_file.write_text(json.dumps(state), encoding="utf-8")
    res = _cli(capsys, "accounts", "add", "--provider", "codex", "--codex-home", str(dir_b))
    assert len(res["accounts"]) == 2
    _cli(capsys, "refresh-now", "--provider", "codex")

    state["profiles"][str(default_codex.resolve())] = _profile("acct-beta", "ws-beta", week_used=13, h5_used=None)
    state["profiles"][str(dir_b.resolve())] = _profile("acct-beta", "ws-beta", week_used=13, h5_used=None)
    state_file.write_text(json.dumps(state), encoding="utf-8")
    dup_snap = _cli(capsys, "refresh-now", "--provider", "codex")
    codex_ch = next(c for c in dup_snap["channels"] if c["id"] == "codex")
    assert all(
        not a["identity_verified"] and a["gauges"] == [] and a["updated_at"] is None and a["error_code"] == "identity_unknown"
        for a in codex_ch["accounts"]
    )
    assert {p["id"]: p for p in dup_snap["provider_registry"]}["codex"]["isolation_verified"] is False


def test_corrupt_registry_targeted_refresh_clears_disk_before_error(codex_env, capsys):
    """Targeted refresh with corrupt local-registry.json clears stale disk readings before exiting 2."""
    _key_a, key_b = _register_ab(codex_env, capsys)
    _cli(capsys, "refresh-now", "--provider", "codex")
    reg_path = codex_env["home"] / ".config/ai-quota-hud/accounts/codex/local-registry.json"
    reg_path.write_text("{truncated", encoding="utf-8")

    rc = main(["refresh-now", "--provider", "codex", "--account", key_b, "--json"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 2 and out["error"] == "registry_invalid"

    disk = json.loads(snapshot_path(codex_env["home"]).read_text())
    codex_ch = next(c for c in disk["channels"] if c["id"] == "codex")
    assert codex_ch["accounts_error"] == "registry_invalid"
    assert codex_ch["gauges"] == [] and codex_ch["updated_at"] is None
    assert all(
        not a["identity_verified"] and a["gauges"] == [] and a["error_code"] == "registry_invalid"
        for a in codex_ch["accounts"]
    )
    assert {p["id"]: p for p in disk["provider_registry"]}["codex"]["isolation_verified"] is False


def test_targeted_relogin_and_canary_preserve_round(codex_env, capsys):
    """Targeted refresh hitting login swap or canary leak must preserve channel and untouched member round."""
    key_a, key_b = _register_ab(codex_env, capsys)
    base_snap = _cli(capsys, "refresh-now", "--provider", "codex")["channels"][0]
    base_round = base_snap["round"]
    b_before = next(a for a in base_snap["accounts"] if a["account_key"] == key_b)
    assert base_round == 1 and b_before["round"] == 1

    # (1) Targeted refresh A detects login swap -> C; round stays 1 and untouched B stays identical
    dir_a_res = str(codex_env["dir_a"].resolve())
    codex_env["state"]["profiles"][dir_a_res] = _profile("acct-id-swap-z", "ws-z", week_used=11, h5_used=None)
    codex_env["save_state"]()
    swapped = _cli(capsys, "refresh-now", "--provider", "codex", "--account", key_a)["channels"][0]
    assert swapped["round"] == base_round
    b_after = next(a for a in swapped["accounts"] if a["account_key"] == key_b)
    assert b_after == b_before

    # (2) Targeted refresh B hits canary isolation_unverified -> clears all readings, round stays 1
    codex_env["state"]["canary"] = _profile("acct-canary-leak", "ws-leak", week_used=0, h5_used=None)
    codex_env["save_state"]()
    leaked = _cli(capsys, "refresh-now", "--provider", "codex", "--account", key_b)["channels"][0]
    assert leaked["round"] == base_round
    assert leaked["accounts_error"] == "isolation_unverified"
    assert all(a["round"] == base_round and a["gauges"] == [] for a in leaked["accounts"])


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("case", ["normal", "full", "swap", "canary"])
def test_first_refresh_round_without_snapshot(codex_env, capsys, case, stream):
    """First targeted refresh with no prior snapshot keeps round=0 for normal, swap, and canary."""
    res_a = _cli(capsys, "accounts", "add", "--provider", "codex", "--codex-home", str(codex_env["dir_a"]))
    key_a = res_a["accounts"][0]["account_key"]
    snap_file = snapshot_path(codex_env["home"])
    assert snap_file.exists()
    snap_file.unlink()

    dir_a_res = str(codex_env["dir_a"].resolve())
    if case == "swap":
        codex_env["state"]["profiles"][dir_a_res] = _profile("acct-id-swap-first", "ws-first", week_used=23, h5_used=None)
    elif case == "canary":
        codex_env["state"]["canary"] = _profile("acct-canary-leak", "ws-leak", week_used=0, h5_used=None)
    codex_env["save_state"]()

    args = ["refresh-now", "--provider", "codex"]
    if case != "full":
        args.extend(["--account", key_a])
    args.append("--stream" if stream else "--json")
    assert main(args) == 0
    raw_out = capsys.readouterr().out
    if stream:
        events = [json.loads(line) for line in raw_out.splitlines()]
        assert events[-1]["event"] == "done"
        ch = next(c for c in events[-1]["channels"] if c["id"] == "codex")
    else:
        ch = next(c for c in json.loads(raw_out)["channels"] if c["id"] == "codex")

    disk_ch = next(c for c in json.loads(snap_file.read_text())["channels"] if c["id"] == "codex")
    assert ch == disk_ch
    if case == "swap":
        assert ch["accounts"][0]["error_code"] == "account_missing"
        assert ch["accounts"][1]["identity_verified"] is True
    elif case == "canary":
        assert ch["accounts_error"] == "isolation_unverified"
        assert all(not a["gauges"] for a in ch["accounts"])
    expected = 1 if case == "full" else 0
    assert ch["round"] == expected
    assert all(a["round"] == expected for a in ch["accounts"])


@pytest.mark.parametrize("case", ["normal", "swap", "canary"])
def test_targeted_retry_after_quarantine_preserves_zero_round(codex_env, capsys, monkeypatch, case):
    """Targeted retry after snapshot quarantine (prev is None) keeps round=0 and never revives old A."""
    import ai_quota_daemon.account_runtime as art

    key_a, key_b = _register_ab(codex_env, capsys)
    _cli(capsys, "refresh-now", "--provider", "codex")
    dir_a_res = str(codex_env["dir_a"].resolve())
    codex_env["state"]["profiles"][dir_a_res] = _profile("acct-id-swap-q", "ws-q", week_used=19, h5_used=None)
    codex_env["save_state"]()

    orig_save = art.save_snapshot

    def fail_save(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(art, "save_snapshot", fail_save)
    rc = main(["refresh-now", "--provider", "codex", "--account", key_a, "--json"])
    out = json.loads(capsys.readouterr().out)
    monkeypatch.setattr(art, "save_snapshot", orig_save)
    assert rc == 2 and out["error"] == "revocation_snapshot_failed"
    snap_file = snapshot_path(codex_env["home"])
    assert not snap_file.exists()

    if case == "normal":
        target = key_b
    elif case == "swap":
        target = key_a
    else:
        target = key_b
        codex_env["state"]["canary"] = _profile("acct-canary-leak", "ws-leak", week_used=0, h5_used=None)
        codex_env["save_state"]()

    retried = _cli(capsys, "refresh-now", "--provider", "codex", "--account", target)["channels"][0]
    assert retried["round"] == 0
    assert all(a["round"] == 0 for a in retried["accounts"])
    if case == "swap":
        by_key = {a["account_key"]: a for a in retried["accounts"]}
        assert by_key[key_a]["error_code"] == "account_missing"
        assert by_key[key_a]["gauges"] == []
    elif case == "canary":
        assert retried["accounts_error"] == "isolation_unverified"
        assert all(not a["gauges"] for a in retried["accounts"])
    else:
        assert key_a not in {a["account_key"] for a in retried["accounts"]}


def test_accounts_list_stays_readable_while_refresh_lock_is_held(codex_env, capsys):
    """Read-only `accounts list` must not contend for refresh-now.lock; writers must still be serialized."""
    key_a, key_b = _register_ab(codex_env, capsys)

    with acquire_refresh_lock(codex_env["home"]):
        codex = _cli(capsys, "accounts", "list", "--provider", "codex")
        assert codex["provider_id"] == "codex"
        assert codex["accounts_error"] != "locked"
        assert [m["account_key"] for m in codex["accounts"]] == [key_a, key_b]
        assert codex["quota_scope"] == "multi_isolated"
        assert codex["manage_mode"] == "local_registry"
        assert codex["supports_add_remove"] is True

        kimi = _cli(capsys, "accounts", "list", "--provider", "kimi")
        assert kimi["provider_id"] == "kimi"
        assert kimi["accounts_error"] != "locked"
        assert kimi["manage_mode"] == "local_registry"
        assert kimi["quota_scope"] == "single_only"
        assert kimi["accounts"] == []

        for action in ("alias", "remove", "default"):
            blocked = _cli(
                capsys, "accounts", action, "--provider", "codex",
                "--account", key_a, "--alias", "Locked", code=2,
            )
            assert blocked["accounts_error"] == "locked", action


@pytest.mark.parametrize("provider", ["codex", "antigravity"])
def test_live_isolation_verified_in_account_commands_and_fail_closed(provider, request, capsys):
    """accounts list/alias/default/remove and _base_result reflect live snapshot verification and fail closed."""
    from ai_quota_daemon.account_login import _base_result
    from ai_quota_daemon.account_registry import edit_local_members, local_registry_path

    if provider == "codex":
        env = request.getfixturevalue("codex_env")
        home = env["home"]
        plugin = CodexProvider()
        key_a, key_b = _register_ab(env, capsys)
    else:
        env = request.getfixturevalue("agy_env")
        home = env["home"]
        plugin = AntigravityProvider()
        key_a, key_b = _register_agy_ab(env, capsys)

    # Without a verified snapshot, capabilities must stay False (fail-closed).
    snap_file = snapshot_path(home)
    snap_file.unlink(missing_ok=True)
    assert _cli(capsys, "accounts", "list", "--provider", provider)["isolation_verified"] is False
    assert _base_result(plugin, home)["isolation_verified"] is False

    # After verification refresh, all read/manage responses must report isolation_verified=True.
    snap = _cli(capsys, "refresh-now", "--provider", provider)
    assert next(p["isolation_verified"] for p in snap["provider_registry"] if p["id"] == provider) is True
    assert _cli(capsys, "accounts", "list", "--provider", provider)["isolation_verified"] is True
    assert _base_result(plugin, home)["isolation_verified"] is True
    assert _cli(capsys, "accounts", "alias", "--provider", provider, "--account", key_a, "--alias", "Renamed")["isolation_verified"] is True
    assert _cli(capsys, "accounts", "default", "--provider", provider, "--account", key_b)["isolation_verified"] is True

    # Fail-closed when snapshot claims unverified, channel has isolation_unverified, or member is unverified.
    saved = load_snapshot(home)
    unverified_reg = [
        {**dict(item), "isolation_verified": False} if item.get("id") == provider else dict(item)
        for item in saved.provider_registry
    ]
    save_snapshot(replace(saved, provider_registry=unverified_reg), home)
    assert _cli(capsys, "accounts", "list", "--provider", provider)["isolation_verified"] is False
    assert _base_result(plugin, home)["isolation_verified"] is False

    err_channels = [
        replace(ch, accounts_error="isolation_unverified") if ch.provider == provider else ch
        for ch in saved.channels
    ]
    save_snapshot(replace(saved, channels=err_channels), home)
    assert _cli(capsys, "accounts", "list", "--provider", provider)["isolation_verified"] is False

    save_snapshot(saved, home)
    reg_path = local_registry_path(home, provider)
    with edit_local_members(reg_path, home=home) as members:
        members[0]["state"] = "isolation_unverified"
    assert _cli(capsys, "accounts", "list", "--provider", provider)["isolation_verified"] is False

    with edit_local_members(reg_path, home=home) as members:
        members[0]["state"] = "active"
    assert _cli(capsys, "accounts", "list", "--provider", provider)["isolation_verified"] is True

    # Removing one of two accounts preserves True; removing the last drops back to False.
    assert _cli(capsys, "accounts", "remove", "--provider", provider, "--account", key_a)["isolation_verified"] is True
    assert _cli(capsys, "accounts", "remove", "--provider", provider, "--account", key_b)["isolation_verified"] is False


@pytest.mark.parametrize("provider", ["codex", "antigravity"])
def test_prepare_add_parallel_canary_failure_rejects_even_when_target_succeeds(provider, request, monkeypatch, capsys):
    """Concurrent prepare_add must reject adding when canary fails even if target probe succeeds."""
    import threading
    from ai_quota_daemon.account_registry import local_registry_path

    if provider == "codex":
        env = request.getfixturevalue("codex_env")
        home = env["home"]
        target = env["dir_a"]
        flag = "--codex-home"
        plugin = CodexProvider()
        target_fn_name = "_probe_with_cache"
        target_owner = plugin.account_adapter
    else:
        import ai_quota_daemon.providers.antigravity as agy_mod
        env = request.getfixturevalue("agy_env")
        home = env["home"]
        target = env["dir_a"]
        flag = "--gemini-dir"
        plugin = AntigravityProvider()
        target_fn_name = "_probe_gemini_dir"
        target_owner = agy_mod

    orig_canary = plugin.account_adapter.check_isolation_canary
    orig_target = getattr(target_owner, target_fn_name)
    state = {"in_flight": 0, "max_in_flight": 0, "canary": 0, "target": 0}
    lock = threading.Lock()

    def _enter(kind: str):
        with lock:
            state[kind] += 1
            state["in_flight"] += 1
            state["max_in_flight"] = max(state["max_in_flight"], state["in_flight"])

    def _exit():
        with lock:
            state["in_flight"] -= 1

    def fake_canary(timeout, home=None):
        _enter("canary")
        try:
            time.sleep(0.2)
            return False, "isolation_unverified"
        finally:
            _exit()

    def fake_target(*args, **kwargs):
        _enter("target")
        try:
            time.sleep(0.2)
            return orig_target(*args, **kwargs)
        finally:
            _exit()

    monkeypatch.setattr(plugin.account_adapter, "check_isolation_canary", fake_canary)
    monkeypatch.setattr(target_owner, target_fn_name, fake_target)

    res = _cli(capsys, "accounts", "add", "--provider", provider, flag, str(target), code=2)
    assert res["accounts_error"] == "isolation_unverified"
    assert res["isolation_verified"] is False
    assert state["canary"] == 1
    assert state["target"] == 1
    assert state["max_in_flight"] == 2
    assert not local_registry_path(home, provider).exists()
    assert not snapshot_path(home).exists()
    assert orig_canary is not None


@pytest.mark.parametrize("provider", ["codex", "antigravity"])
@pytest.mark.parametrize("failing", ["canary", "target", "default"])
@pytest.mark.parametrize(
    ("exc_kind", "expected_err"),
    [
        ("timeout_expired", "timeout"),
        ("timeout_error", "timeout"),
        ("runtime", "source_unavailable"),
    ],
)
def test_prepare_add_future_exceptions_converge_at_cli(
    provider, failing, exc_kind, expected_err, request, monkeypatch, capsys,
):
    """Any exception raised by prepare_add worker futures must converge to structured JSON at CLI."""
    from ai_quota_daemon.account_registry import local_registry_path

    if provider == "codex":
        env = request.getfixturevalue("codex_env")
        home = env["home"]
        default_dir = home / ".codex"
        target = env["dir_a"]
        flag = "--codex-home"
        isolated_kind = "codex_home"
        plugin = CodexProvider()
        orig_target = plugin.account_adapter._probe_with_cache
        target_owner = plugin.account_adapter
        target_fn_name = "_probe_with_cache"
        dir_arg_index = 2
    else:
        import ai_quota_daemon.providers.antigravity as agy_mod
        env = request.getfixturevalue("agy_env")
        home = env["home"]
        default_dir = home / ".gemini"
        target = env["dir_a"]
        flag = "--gemini-dir"
        isolated_kind = "gemini_dir"
        plugin = AntigravityProvider()
        orig_target = agy_mod._probe_gemini_dir
        target_owner = agy_mod
        target_fn_name = "_probe_gemini_dir"
        dir_arg_index = 1

    default_dir.mkdir(mode=0o700, exist_ok=True)
    default_resolved = default_dir.resolve(strict=False)
    calls = {"canary": 0, "target": 0, "default": 0}

    def _make_exc():
        if exc_kind == "timeout_expired":
            return subprocess.TimeoutExpired("probe", 0.1)
        if exc_kind == "timeout_error":
            return TimeoutError("probe timed out")
        return RuntimeError("probe boom")

    def fake_canary(timeout, home=None):
        calls["canary"] += 1
        if failing == "canary":
            raise _make_exc()
        return True, None

    def fake_probe(*args, **kwargs):
        probed_dir = Path(args[dir_arg_index]).resolve(strict=False)
        if probed_dir == default_resolved:
            calls["default"] += 1
            if failing == "default":
                raise _make_exc()
            if failing in ("canary", "target"):
                raise RuntimeError("peer default boom")
            return {"consistent_identity": False, "error_code": "auth_blocked"}
        calls["target"] += 1
        if failing == "target":
            raise _make_exc()
        if failing == "canary":
            raise RuntimeError("peer target boom")
        return orig_target(*args, **kwargs)

    monkeypatch.setattr(plugin.account_adapter, "check_isolation_canary", fake_canary)
    monkeypatch.setattr(target_owner, target_fn_name, fake_probe)

    if failing == "default":
        res = _cli(capsys, "accounts", "add", "--provider", provider, flag, str(target), code=0)
        assert res["accounts_error"] is None
        assert res["isolation_verified"] is True
        assert len(res["accounts"]) == 1
        assert res["accounts"][0]["is_default"] is True
        members = json.loads(local_registry_path(home, provider).read_text(encoding="utf-8"))["members"]
        assert len(members) == 1
        assert members[0]["locator"] == {"kind": isolated_kind, "path": str(target.resolve())}
        snap = json.loads(snapshot_path(home).read_text(encoding="utf-8"))
        assert next(p["isolation_verified"] for p in snap["provider_registry"] if p["id"] == provider) is True
    else:
        res = _cli(capsys, "accounts", "add", "--provider", provider, flag, str(target), code=2)
        assert res["accounts_error"] == expected_err
        assert res["isolation_verified"] is (failing == "target")
        assert not local_registry_path(home, provider).exists()
        assert not snapshot_path(home).exists()

    assert calls == {"canary": 1, "target": 1, "default": 1}


def _seed_codex_auth_files(codex_env) -> None:
    """Write matching auth.json files so directory_view can verify disk identity."""
    for directory in (codex_env["dir_a"], codex_env["dir_b"]):
        acct = codex_env["state"]["profiles"][str(directory.resolve())]["account"]
        auth = {"chatgpt_account_id": acct["account_id"],
                "organizations": acct.get("organizations", [{"id": acct["org_id"]}])}
        token = _jwt({"https://api.openai.com/auth": auth})
        (directory / "auth.json").write_text(json.dumps({"tokens": {"id_token": token}}), encoding="utf-8")


def _setup_verified_two_accounts(provider: str, request, capsys):
    if provider == "codex":
        env = request.getfixturevalue("codex_env")
        _seed_codex_auth_files(env)
        plugin = CodexProvider()
        key_a, key_b = _register_ab(env, capsys)
    else:
        env = request.getfixturevalue("agy_env")
        plugin = AntigravityProvider()
        key_a, key_b = _register_agy_ab(env, capsys)
    home = env["home"]
    snap = run_refresh(home, plugins=[plugin], lock_checker=lambda: False)
    assert next(p["isolation_verified"] for p in snap.provider_registry if p["id"] == provider) is True
    previous = {}
    for ch in snap.channels:
        if ch.id in plugin.channel_ids:
            for acc in ch.accounts:
                acc.updated_at = utc_iso(time.time() - 120)
                if provider == "antigravity":
                    acc.credits = CreditsInfo(10, 3, 7)
            previous[ch.id] = {a.account_key: a for a in ch.accounts}
    save_snapshot(snap, home)
    return env, home, plugin, (key_a, key_b), previous


@pytest.mark.parametrize("provider", ["codex", "antigravity"])
@pytest.mark.parametrize(
    ("mode", "expected_err"),
    [
        ("return_timeout", "timeout"),
        ("raise_timeout_expired", "timeout"),
        ("raise_timeout_error", "timeout"),
        ("return_network", "network"),
        ("return_source_unavailable", "source_unavailable"),
        ("raise_runtime", "source_unavailable"),
    ],
)
def test_canary_transient_failure_preserves_verified_isolation_and_stale_accounts(
    provider, mode, expected_err, request, monkeypatch, capsys,
):
    """Transient canary failure on a verified provider must preserve isolation_verified and stale windows."""
    env, home, plugin, (key_a, key_b), previous = _setup_verified_two_accounts(provider, request, capsys)
    probe_calls = []

    def fake_canary(timeout, home=None):
        if mode == "return_timeout":
            return False, "timeout"
        if mode == "raise_timeout_expired":
            raise subprocess.TimeoutExpired("canary", 0.1)
        if mode == "raise_timeout_error":
            raise TimeoutError("canary timed out")
        if mode == "return_network":
            return False, "network"
        if mode == "return_source_unavailable":
            return False, "source_unavailable"
        raise RuntimeError("canary boom")

    def failing_probe(member, home, timeout):
        probe_calls.append(member["account_key"])
        raise RuntimeError("probe boom during canary fault")

    update_daemon_config(home, provider_retries={provider: 0})
    monkeypatch.setattr(plugin.account_adapter, "check_isolation_canary", fake_canary)
    monkeypatch.setattr(plugin.account_adapter, "fetch_account", failing_probe)

    snap = run_refresh(home, plugins=[plugin], lock_checker=lambda: False, sleep_fn=lambda _: None)
    assert sorted(probe_calls) == sorted([key_a, key_b])
    assert next(p["isolation_verified"] for p in snap.provider_registry if p["id"] == provider) is True
    for ch in snap.channels:
        if ch.id not in plugin.channel_ids:
            continue
        assert ch.accounts_error is None
        assert ch.status == "stale"
        assert ch.error_code == expected_err
        for key in (key_a, key_b):
            old = previous[ch.id][key]
            acc = next(a for a in ch.accounts if a.account_key == key)
            assert (acc.status, acc.error_code, acc.identity_verified) == ("stale", expected_err, True)
            assert acc.claim_digest == old.claim_digest and acc.claim_digest
            assert (acc.gauges, acc.updated_at, acc.credits) == (old.gauges, old.updated_at, old.credits)
    members, err = read_local_members(home, provider)
    assert not err and all(m["state"] == "active" and m["identity_verified"] is True for m in members)
    assert env["home"] == home


@pytest.mark.parametrize("provider", ["codex", "antigravity"])
@pytest.mark.parametrize("canary_err", ["isolation_unverified", None])
@pytest.mark.parametrize("targeted", [False, True])
def test_canary_real_leak_or_none_error_hard_revokes(provider, canary_err, targeted, request, monkeypatch, capsys):
    """Real canary leak or None error code must persist hard revocation across both full and targeted refreshes."""
    _env, home, plugin, (key_a, key_b), _prev = _setup_verified_two_accounts(provider, request, capsys)
    before = load_snapshot(home)
    prev_rounds = {ch.id: ch.round for ch in before.channels if ch.id in plugin.channel_ids}
    monkeypatch.setattr(plugin.account_adapter, "check_isolation_canary", lambda timeout, home=None: (False, canary_err))

    snap = run_refresh(
        home, plugins=[plugin], account=key_a if targeted else None, lock_checker=lambda: False,
    )
    assert next(p["isolation_verified"] for p in snap.provider_registry if p["id"] == provider) is False
    for ch in snap.channels:
        if ch.id not in plugin.channel_ids:
            continue
        assert ch.accounts_error == "isolation_unverified"
        assert ch.gauges == []
        assert ch.round == (prev_rounds[ch.id] if targeted else prev_rounds[ch.id] + 1)
        for key in (key_a, key_b):
            acc = next(a for a in ch.accounts if a.account_key == key)
            assert acc.identity_verified is False
            assert acc.claim_digest is None
            assert acc.gauges == []
            assert acc.updated_at is None
            assert acc.error_code == "isolation_unverified"
    members, err = read_local_members(home, provider)
    assert not err and all(m["state"] == "isolation_unverified" and m["identity_verified"] is False for m in members)


@pytest.mark.parametrize("provider", ["codex", "antigravity"])
@pytest.mark.parametrize("case", ["signed_out", "switched", "expired", "snapshot_unverified"])
def test_canary_transient_fails_closed_when_disk_identity_invalid_or_expired(
    provider, case, request, monkeypatch, capsys,
):
    """Transient canary failure must fail closed if any active member fails disk or expiry validation."""
    env, home, plugin, (key_a, key_b), _prev = _setup_verified_two_accounts(provider, request, capsys)
    if case == "signed_out":
        if provider == "codex":
            (env["dir_a"] / "auth.json").unlink()
        else:
            env["token_a"].unlink()
    elif case == "switched":
        if provider == "codex":
            acct_b = env["state"]["profiles"][str(env["dir_b"].resolve())]["account"]
            auth_b = {"chatgpt_account_id": acct_b["account_id"], "organizations": [{"id": acct_b["org_id"]}]}
            token_b = _jwt({"https://api.openai.com/auth": auth_b})
            (env["dir_a"] / "auth.json").write_text(json.dumps({"tokens": {"id_token": token_b}}), encoding="utf-8")
        else:
            _write_agy_token(env["dir_a"], env["email_b"], "subject-beta")
    elif case == "expired":
        snap = load_snapshot(home)
        for ch in snap.channels:
            if ch.id in plugin.channel_ids:
                target = next(a for a in ch.accounts if a.account_key == key_a)
                target.gauges = [replace(g, resets_at=utc_iso(time.time() - 60)) for g in target.gauges]
        save_snapshot(snap, home)
    elif case == "snapshot_unverified":
        snap = load_snapshot(home)
        reg = [
            {**dict(item), "isolation_verified": False} if item.get("id") == provider else dict(item)
            for item in snap.provider_registry
        ]
        save_snapshot(replace(snap, provider_registry=reg), home)

    monkeypatch.setattr(plugin.account_adapter, "check_isolation_canary", lambda timeout, home=None: (False, "timeout"))
    snap = run_refresh(home, plugins=[plugin], lock_checker=lambda: False, sleep_fn=lambda _: None)
    assert next(p["isolation_verified"] for p in snap.provider_registry if p["id"] == provider) is False
    for ch in snap.channels:
        if ch.id not in plugin.channel_ids:
            continue
        assert ch.accounts_error == "timeout"
        assert ch.gauges == []
        for key in (key_a, key_b):
            acc = next(a for a in ch.accounts if a.account_key == key)
            assert acc.identity_verified is False
            assert acc.claim_digest is None
            assert acc.gauges == []
            assert acc.updated_at is None


@pytest.mark.parametrize("provider", ["codex", "antigravity"])
def test_canary_transient_cold_start_fails_closed(provider, request, monkeypatch, capsys):
    """Cold start without a previously verified snapshot must fail closed on canary timeout."""
    if provider == "codex":
        env = request.getfixturevalue("codex_env")
        _seed_codex_auth_files(env)
        plugin = CodexProvider()
        _register_ab(env, capsys)
    else:
        env = request.getfixturevalue("agy_env")
        plugin = AntigravityProvider()
        _register_agy_ab(env, capsys)
    home = env["home"]
    snapshot_path(home).unlink(missing_ok=True)
    monkeypatch.setattr(plugin.account_adapter, "check_isolation_canary", lambda timeout, home=None: (False, "timeout"))

    snap = run_refresh(home, plugins=[plugin], lock_checker=lambda: False, sleep_fn=lambda _: None)
    assert next(p["isolation_verified"] for p in snap.provider_registry if p["id"] == provider) is False
    for ch in snap.channels:
        if ch.id not in plugin.channel_ids:
            continue
        assert ch.accounts_error == "timeout"
        assert ch.gauges == []
        assert all(not a.identity_verified and a.claim_digest is None and not a.gauges for a in ch.accounts)


@pytest.mark.parametrize(
    ("exc_kind", "expected_err", "expect_stale"),
    [
        ("timeout_expired", "timeout", True),
        ("timeout_error", "timeout", True),
        ("runtime", "source_unavailable", False),
    ],
)
def test_batch_fetch_probe_future_exceptions_converge(
    exc_kind, expected_err, expect_stale, codex_env, monkeypatch, capsys,
):
    """Exceptions raised by account probe futures must converge cleanly without aborting sibling accounts."""
    _seed_codex_auth_files(codex_env)
    home = codex_env["home"]
    plugin = CodexProvider()
    key_a, key_b = _register_ab(codex_env, capsys)
    initial = run_refresh(home, plugins=[plugin], lock_checker=lambda: False)
    prev_a = next(a for a in next(c for c in initial.channels if c.id == "codex").accounts if a.account_key == key_a)
    orig_fetch = plugin.account_adapter.fetch_account

    def flaky_fetch(member, home, timeout):
        if member["account_key"] == key_a:
            if exc_kind == "timeout_expired":
                raise subprocess.TimeoutExpired("probe", 0.1)
            if exc_kind == "timeout_error":
                raise TimeoutError("probe timed out")
            raise RuntimeError("probe boom")
        return orig_fetch(member, home, timeout)

    monkeypatch.setattr(plugin.account_adapter, "fetch_account", flaky_fetch)
    snap = run_refresh(home, plugins=[plugin], lock_checker=lambda: False, sleep_fn=lambda _: None)
    assert next(p["isolation_verified"] for p in snap.provider_registry if p["id"] == "codex") is True
    ch = next(c for c in snap.channels if c.id == "codex")
    assert ch.accounts_error is None
    acc_a = next(a for a in ch.accounts if a.account_key == key_a)
    acc_b = next(a for a in ch.accounts if a.account_key == key_b)
    assert acc_b.status == "ok" and acc_b.identity_verified is True and acc_b.gauges
    assert acc_a.error_code == expected_err
    if expect_stale:
        assert acc_a.status == "stale" and acc_a.identity_verified is True and acc_a.gauges == prev_a.gauges
    else:
        assert acc_a.status == "unknown" and acc_a.identity_verified is False and acc_a.gauges == []


def test_canary_transient_with_missing_and_all_missing_members(codex_env, monkeypatch, capsys):
    """Mixed active+account_missing preserves active stale & revoked missing; all-missing fails closed."""
    from ai_quota_daemon.account_registry import edit_local_members, local_registry_path

    _seed_codex_auth_files(codex_env)
    home = codex_env["home"]
    plugin = CodexProvider()
    key_a, key_b = _register_ab(codex_env, capsys)
    run_refresh(home, plugins=[plugin], lock_checker=lambda: False)

    reg_path = local_registry_path(home, "codex")
    with edit_local_members(reg_path, home=home) as members:
        for m in members:
            if m["account_key"] == key_b:
                m["state"], m["identity_verified"], m["is_default"] = "account_missing", False, False

    monkeypatch.setattr(plugin.account_adapter, "check_isolation_canary", lambda timeout, home=None: (False, "timeout"))
    snap = run_refresh(home, plugins=[plugin], lock_checker=lambda: False, sleep_fn=lambda _: None)
    assert next(p["isolation_verified"] for p in snap.provider_registry if p["id"] == "codex") is True
    ch = next(c for c in snap.channels if c.id == "codex")
    assert ch.accounts_error is None
    by_key = {a.account_key: a for a in ch.accounts}
    assert by_key[key_a].status == "stale" and by_key[key_a].identity_verified is True and by_key[key_a].gauges
    assert by_key[key_b].error_code == "account_missing" and by_key[key_b].gauges == []

    # When all targets are account_missing, fail closed.
    with edit_local_members(reg_path, home=home) as members:
        for m in members:
            m["state"], m["identity_verified"], m["is_default"] = "account_missing", False, False
    snap2 = run_refresh(home, plugins=[plugin], lock_checker=lambda: False, sleep_fn=lambda _: None)
    assert next(p["isolation_verified"] for p in snap2.provider_registry if p["id"] == "codex") is False
    ch2 = next(c for c in snap2.channels if c.id == "codex")
    assert ch2.accounts_error == "timeout"


def test_codex_canary_reuses_private_sqlite_cache_and_discards_on_failure(codex_env, monkeypatch):
    """Codex canary uses a fresh empty CODEX_HOME each call while reusing sqlite/_canary and discarding on error."""
    from ai_quota_daemon.providers import codex as codex_mod

    adapter = CodexProvider.account_adapter
    home = codex_env["home"]
    expected_sqlite = home / ".config/ai-quota-hud/accounts/codex/sqlite/_canary"

    assert adapter.check_isolation_canary(15.0, home=home) == (True, None)
    assert adapter.check_isolation_canary(15.0, home=home) == (True, None)
    assert expected_sqlite.is_dir()
    assert stat.S_IMODE(expected_sqlite.stat().st_mode) == 0o700

    entries = [json.loads(line) for line in codex_env["env_log"].read_text(encoding="utf-8").splitlines()]
    assert len(entries) == 2
    assert len({e["codex_home"] for e in entries}) == 2
    assert all("codex-canary-" in e["codex_home"] and not Path(e["codex_home"]).exists() for e in entries)
    assert {e["sqlite_home"] for e in entries} == {str(expected_sqlite)}

    # home=None must fall back to an ephemeral sqlite_home under codex-runtime-*.
    assert adapter.check_isolation_canary(15.0, home=None) == (True, None)
    entries = [json.loads(line) for line in codex_env["env_log"].read_text(encoding="utf-8").splitlines()]
    assert "codex-runtime-" in entries[-1]["sqlite_home"]
    assert not Path(entries[-1]["sqlite_home"]).exists()

    # source_unavailable discards _canary without leaving .stale-* siblings.
    codex_env["state"]["canary"] = {"rpc_error": "canary-broken"}
    codex_env["save_state"]()
    assert adapter.check_isolation_canary(15.0, home=home) == (False, "source_unavailable")
    assert not expected_sqlite.exists()
    assert not list(expected_sqlite.parent.glob("_canary.stale-*"))

    # timeout also discards _canary cleanly and returns timeout.
    codex_env["state"]["canary"] = {"signed_in": False, "sleep_sec": 1.0}
    codex_env["save_state"]()
    assert adapter.check_isolation_canary(0.2, home=home) == (False, "timeout")
    assert not expected_sqlite.exists()
    assert not list(expected_sqlite.parent.glob("_canary.stale-*"))

    # ensure_private_dir OSError falls back to ephemeral sqlite_home and still succeeds.
    codex_env["state"]["canary"] = {"signed_in": False}
    codex_env["save_state"]()

    def deny_dir(_path):
        raise OSError("permission denied")

    monkeypatch.setattr(codex_mod, "ensure_private_dir", deny_dir)
    assert adapter.check_isolation_canary(15.0, home=home) == (True, None)
    entries = [json.loads(line) for line in codex_env["env_log"].read_text(encoding="utf-8").splitlines()]
    assert "codex-runtime-" in entries[-1]["sqlite_home"]
    assert not Path(entries[-1]["sqlite_home"]).exists()


_STEP_TIMEOUT_RPC_ERROR = {"code": -32603, "message": "request timed out while contacting upstream"}
_STEP_NETWORK_RPC_ERROR = _LIMITS_NETWORK_ERROR


def _prepare_codex_step_env(
    request, capsys, *, dual_org: bool = False, retries: int = 0, profile_updates: dict | None = None,
    limits_updates: dict | None = None,
):
    env, home, plugin, (key_a, key_b), previous = _setup_verified_two_accounts("codex", request, capsys)
    target = str(env["dir_b"].resolve())
    profile = env["state"]["profiles"][target]
    if dual_org:
        profile["account"]["organizations"] = [{"id": "ws-beta"}, {"id": "ws-gamma"}]
        acct = profile["account"]
        auth = {"chatgpt_account_id": acct["account_id"], "organizations": acct["organizations"]}
        token = _jwt({"https://api.openai.com/auth": auth})
        (env["dir_b"] / "auth.json").write_text(json.dumps({"tokens": {"id_token": token}}), encoding="utf-8")
    # Set week remaining to 82% on dir_b to match the incident baseline shape (82% / 60%).
    profile["rate_limits"]["rateLimits"]["secondary"]["usedPercent"] = 18
    profile["rate_limits"]["rateLimits"]["primary"]["usedPercent"] = 40
    env["save_state"]()
    seed_snap = run_refresh(home, plugins=[plugin], lock_checker=lambda: False)
    old_b = next(a for c in seed_snap.channels if c.id == "codex" for a in c.accounts if a.account_key == key_b)
    assert {g.period: g.remaining_pct for g in old_b.gauges} == {"5h": 60.0, "周": 82.0}

    env["env_log"].unlink(missing_ok=True)
    rpc_log = home / "step_rpc.log"
    profile["rpc_log"] = str(rpc_log)
    if profile_updates:
        profile.update(profile_updates)
    if limits_updates:
        profile["rate_limits"].update(limits_updates)
    env["save_state"]()
    update_daemon_config(home, provider_timeouts={"codex": 5}, provider_retries={"codex": retries})
    stats: dict[str, str] = {}
    snap = run_refresh(
        home, plugins=[plugin], lock_checker=lambda: False,
        retry_delay_sec=0.0, sleep_fn=lambda _: None, stats_out=stats,
    )
    entries = [json.loads(line) for line in env["env_log"].read_text(encoding="utf-8").splitlines()]
    spawns = sum(e["codex_home"] == target for e in entries)
    accounts = {a.account_key: a for c in snap.channels if c.id == "codex" for a in c.accounts}
    assert accounts[key_a].status == "ok"
    calls = rpc_log.read_text(encoding="utf-8").splitlines() if rpc_log.exists() else []
    members, reg_err = read_local_members(home, "codex")
    assert not reg_err
    member_b = next(m for m in members if m["account_key"] == key_b)
    return env, accounts[key_b], old_b, member_b, calls, spawns, stats


@pytest.mark.parametrize("stage", ["pre", "post", "limits"])
@pytest.mark.parametrize("rpc_error", [_STEP_TIMEOUT_RPC_ERROR, _STEP_NETWORK_RPC_ERROR], ids=["timeout", "network"])
def test_codex_step_transient_rpc_recovers_in_same_session(request, capsys, stage, rpc_error):
    """Single transient timeout/network RPC error on pre/post/limits retries once in-session and recovers."""
    if stage == "pre":
        prof_upd = {"pre_rpc_error_once": rpc_error}
        lim_upd = None
        expected_calls = ["account/read", "account/read", _LIMITS_READ, "account/read"]
    elif stage == "post":
        prof_upd = {"post_rpc_error_once": rpc_error}
        lim_upd = None
        expected_calls = ["account/read", _LIMITS_READ, "account/read", "account/read"]
    else:
        prof_upd = None
        lim_upd = {"rpc_error_once": rpc_error}
        expected_calls = ["account/read", _LIMITS_READ, _LIMITS_READ, "account/read"]

    _env, acc, old, member, calls, spawns, _stats = _prepare_codex_step_env(
        request, capsys, retries=1, profile_updates=prof_upd, limits_updates=lim_upd,
    )
    assert (acc.status, acc.error_code, acc.identity_verified) == ("ok", None, True)
    assert acc.claim_digest == old.claim_digest
    assert {g.period: g.remaining_pct for g in acc.gauges} == {"5h": 60.0, "周": 82.0}
    assert member["state"] == "active" and member["identity_verified"] is True
    assert spawns == 1
    assert calls == expected_calls


@pytest.mark.parametrize("stage", ["init", "pre", "post", "limits"])
@pytest.mark.parametrize(
    ("rpc_error", "expected_code", "expect_batch_retry"),
    [
        (_STEP_TIMEOUT_RPC_ERROR, "timeout", True),
        (_STEP_NETWORK_RPC_ERROR, "network", False),
    ],
    ids=["timeout", "network"],
)
def test_codex_single_org_persistent_rpc_error_classifies_and_keeps_stale(
    request, capsys, stage, rpc_error, expected_code, expect_batch_retry,
):
    """Persistent timeout/network RPC error at any phase keeps single-org 82%/60% stale; timeout batch-retries."""
    if stage == "init":
        prof_upd = {"init_rpc_error": rpc_error}
        lim_upd = None
        per_spawn_calls = []
    elif stage == "pre":
        prof_upd = {"pre_rpc_error": rpc_error}
        lim_upd = None
        per_spawn_calls = ["account/read", "account/read"]
    elif stage == "post":
        prof_upd = {"post_rpc_error": rpc_error}
        lim_upd = None
        per_spawn_calls = ["account/read", _LIMITS_READ, "account/read", "account/read"]
    else:
        prof_upd = None
        lim_upd = {"rpc_error": rpc_error}
        per_spawn_calls = ["account/read", _LIMITS_READ, _LIMITS_READ, "account/read"]

    _env, acc, old, member, calls, spawns, stats = _prepare_codex_step_env(
        request, capsys, retries=1, profile_updates=prof_upd, limits_updates=lim_upd,
    )
    assert (acc.status, acc.error_code, acc.identity_verified) == ("stale", expected_code, True)
    assert acc.claim_digest == old.claim_digest
    assert {g.period: g.remaining_pct for g in acc.gauges} == {"5h": 60.0, "周": 82.0}
    assert (acc.gauges, acc.updated_at) == (old.gauges, old.updated_at)
    assert member["state"] == "active" and member["identity_verified"] is True
    expected_spawns = 2 if expect_batch_retry else 1
    assert spawns == expected_spawns
    assert calls == per_spawn_calls * expected_spawns
    if expect_batch_retry:
        assert stats["codex"].startswith("codex=timeout(") and "retry=1" in stats["codex"]
    else:
        assert not stats["codex"].startswith("codex=timeout(")


@pytest.mark.parametrize(
    ("prof_upd", "expected_status", "expected_code", "expected_calls"),
    [
        ({"pre_rpc_error": {"code": -32603, "message": "401 Unauthorized"}}, "auth_required", "auth_blocked", ["account/read"]),
        ({"pre_rpc_error": {"code": -32603, "message": "invalid_grant"}}, "auth_required", "auth_blocked", ["account/read"]),
        ({"pre_rpc_error": {"code": -32601, "message": "Method not found"}}, "unknown", "source_unavailable", ["account/read"]),
        ({"pre_rpc_error": "injected-unavailable"}, "unknown", "source_unavailable", ["account/read"]),
        ({"pre_exit": True}, "unknown", "source_unavailable", ["account/read"]),
    ],
    ids=["401", "invalid_grant", "method_not_found", "unknown_msg", "exit_eof"],
)
def test_codex_pre_read_hard_failures_stay_non_transient_and_clear_old(
    request, capsys, prof_upd, expected_status, expected_code, expected_calls,
):
    """Auth errors, protocol errors, unknown messages, and EOF on pre account/read must clear old readings."""
    _env, acc, _old, member, calls, spawns, _stats = _prepare_codex_step_env(
        request, capsys, retries=1, profile_updates=prof_upd,
    )
    assert (acc.status, acc.error_code, acc.identity_verified) == (expected_status, expected_code, False)
    assert acc.gauges == [] and acc.updated_at is None and acc.claim_digest is None
    assert member["identity_verified"] is False
    assert spawns == 1
    assert calls == expected_calls


@pytest.mark.parametrize("stage", ["init", "pre", "post"])
@pytest.mark.parametrize(
    ("rpc_error", "expected_status", "expected_code"),
    [
        (_STEP_TIMEOUT_RPC_ERROR, "timeout", "timeout"),
        (_STEP_NETWORK_RPC_ERROR, "unknown", "network"),
    ],
    ids=["timeout", "network"],
)
def test_codex_dual_org_unconfirmed_transient_error_fails_closed(
    request, capsys, stage, rpc_error, expected_status, expected_code,
):
    """Dual-org accounts must fail closed when init/pre/post fails even if active_org stayed ws-beta."""
    from ai_quota_daemon.account_identity import directory_view

    key = f"{stage}_rpc_error"
    env, acc, old, member, _calls, _spawns, _stats = _prepare_codex_step_env(
        request, capsys, dual_org=True, retries=0, profile_updates={key: rpc_error},
    )
    assert directory_view("codex", env["dir_b"]).ambiguous is True
    assert directory_view("codex", env["dir_a"]).ambiguous is False
    assert old.org_id == "ws-beta"
    assert (acc.status, acc.error_code, acc.identity_verified) == (expected_status, expected_code, False)
    assert acc.gauges == [] and acc.updated_at is None and acc.claim_digest is None
    assert member["state"] == "unknown" and member["identity_verified"] is False


@pytest.mark.parametrize(
    ("rpc_error", "expected_code"),
    [(_STEP_TIMEOUT_RPC_ERROR, "timeout"), (_STEP_NETWORK_RPC_ERROR, "network")],
    ids=["timeout", "network"],
)
def test_codex_dual_org_limits_only_failure_keeps_stale_when_pre_post_confirm(
    request, capsys, rpc_error, expected_code,
):
    """Dual-org accounts keep stale when both pre and post confirm ws-beta and only rateLimits/read fails."""
    from ai_quota_daemon.account_identity import directory_view

    env, acc, old, member, calls, _spawns, _stats = _prepare_codex_step_env(
        request, capsys, dual_org=True, retries=0, limits_updates={"rpc_error": rpc_error},
    )
    assert directory_view("codex", env["dir_b"]).ambiguous is True
    assert (acc.status, acc.error_code, acc.identity_verified) == ("stale", expected_code, True)
    assert acc.claim_digest == old.claim_digest and acc.gauges == old.gauges
    assert member["state"] == "active" and member["identity_verified"] is True
    assert calls == ["account/read", _LIMITS_READ, _LIMITS_READ, "account/read"]


@pytest.mark.parametrize(
    ("canary_err", "expected_code"),
    [
        (_STEP_TIMEOUT_RPC_ERROR, "timeout"),
        (_STEP_NETWORK_RPC_ERROR, "network"),
        ({"code": -32603, "message": "canary-broken"}, "source_unavailable"),
    ],
    ids=["timeout", "network", "unknown"],
)
def test_codex_canary_classifies_init_rpc_errors(codex_env, canary_err, expected_code):
    codex_env["state"]["canary"] = {"init_rpc_error": canary_err}
    codex_env["save_state"]()
    assert CodexProvider.account_adapter.check_isolation_canary(15.0, home=codex_env["home"]) == (
        False, expected_code,
    )


def test_codex_directory_view_marks_conflicting_identities_ambiguous(tmp_path):
    from ai_quota_daemon.account_identity import directory_view

    single = tmp_path / "single"
    single.mkdir()
    tok_single = _jwt({"https://api.openai.com/auth": {
        "chatgpt_account_id": "acct-1",
        "organizations": [{"id": "ws-only"}],
    }})
    (single / "auth.json").write_text(json.dumps({"tokens": {"id_token": tok_single}}), encoding="utf-8")
    assert directory_view("codex", single).ambiguous is False

    conflict = tmp_path / "conflict"
    conflict.mkdir()
    tok_a = _jwt({"email": "a" + "@example.test", "https://api.openai.com/auth": {"chatgpt_account_id": "acct-1"}})
    tok_b = _jwt({"email": "b" + "@example.test", "https://api.openai.com/auth": {"chatgpt_account_id": "acct-2"}})
    (conflict / "auth.json").write_text(
        json.dumps({"tokens": {"id_token": tok_a, "access_token": tok_b}}), encoding="utf-8",
    )
    assert directory_view("codex", conflict).ambiguous is True


@pytest.mark.parametrize(
    ("rpc_error", "expected_status", "expected_code"),
    [
        ({"code": -32603, "message": "request failed: invalid_token"}, "auth_required", "auth_blocked"),
        ({"code": -32603, "message": "request failed: refresh token has expired"}, "auth_required", "auth_blocked"),
        ({"code": -32603, "message": "failed to resolve active workspace"}, "unknown", "source_unavailable"),
        ({"code": -32603, "message": "deadline not configured"}, "unknown", "source_unavailable"),
    ],
    ids=["invalid_token", "refresh_token_expired", "resolve_workspace", "deadline_not_configured"],
)
def test_codex_pre_read_tightened_rpc_classification_clears_old(
    request, capsys, rpc_error, expected_status, expected_code,
):
    """Explicit token errors and non-transport resolve/deadline messages must never keep stale quota."""
    _env, acc, _old, member, calls, spawns, _stats = _prepare_codex_step_env(
        request, capsys, retries=1, profile_updates={"pre_rpc_error": rpc_error},
    )
    assert (acc.status, acc.error_code, acc.identity_verified) == (expected_status, expected_code, False)
    assert acc.gauges == [] and acc.updated_at is None and acc.claim_digest is None
    assert member["identity_verified"] is False
    assert spawns == 1
    assert calls == ["account/read"]


def test_codex_step_rpc_classifier_preserves_valid_transport_wording():
    from ai_quota_daemon.providers.codex import _classify_step_rpc_error

    assert _classify_step_rpc_error({"code": -32603, "message": "could not resolve host: chatgpt.com"}) == "network"
    assert _classify_step_rpc_error({"code": -32603, "message": "context deadline exceeded"}) == "timeout"
    assert _classify_step_rpc_error({"code": -32603, "message": "deadline not configured"}) == "source_unavailable"
    assert _classify_step_rpc_error({"code": -32603, "message": "failed to resolve active workspace"}) == "source_unavailable"
    assert _classify_step_rpc_error({"code": -32603, "message": "request failed: invalid_token"}) == "auth_blocked"
    assert _classify_step_rpc_error({"code": -32603, "message": "request failed: refresh token has expired"}) == "auth_blocked"


@pytest.mark.parametrize(
    ("rpc_error", "retries", "expected_status", "expected_code", "expected_spawns"),
    [
        (_STEP_NETWORK_RPC_ERROR, 0, "unknown", "network", 1),
        (_STEP_TIMEOUT_RPC_ERROR, 1, "timeout", "timeout", 2),
    ],
    ids=["network", "timeout"],
)
def test_codex_dual_org_without_org_id_evidence_fails_closed(
    codex_env, capsys, rpc_error, retries, expected_status, expected_code, expected_spawns,
):
    """Dual-org directories must not emit live_identity_confirmed or keep stale when org_id is absent."""
    from ai_quota_daemon.account_identity import directory_view

    _seed_codex_auth_files(codex_env)
    home = codex_env["home"]
    plugin = CodexProvider()
    target = str(codex_env["dir_b"].resolve())
    profile = codex_env["state"]["profiles"][target]
    profile["account"].pop("account_id", None)
    profile["account"].pop("org_id", None)
    profile["account"]["org_name"] = "Beta"
    profile["account"]["organizations"] = [{"id": "ws-beta"}, {"id": "ws-gamma"}]
    profile["rate_limits"].pop("account_id", None)
    profile["rate_limits"].pop("org_id", None)
    profile["rate_limits"]["rateLimits"]["secondary"]["usedPercent"] = 18
    profile["rate_limits"]["rateLimits"]["primary"]["usedPercent"] = 40
    auth = {"chatgpt_account_id": "acct-id-beta-22222222", "organizations": profile["account"]["organizations"]}
    token = _jwt({"https://api.openai.com/auth": auth})
    (codex_env["dir_b"] / "auth.json").write_text(json.dumps({"tokens": {"id_token": token}}), encoding="utf-8")
    codex_env["save_state"]()

    _key_a, key_b = _register_ab(codex_env, capsys)
    seed_snap = run_refresh(home, plugins=[plugin], lock_checker=lambda: False)
    old_b = next(a for c in seed_snap.channels if c.id == "codex" for a in c.accounts if a.account_key == key_b)
    assert old_b.org_id is None and old_b.identity_verified is True
    assert {g.period: g.remaining_pct for g in old_b.gauges} == {"5h": 60.0, "周": 82.0}
    assert directory_view("codex", codex_env["dir_b"]).ambiguous is True

    # Simulate switching workspace name without returning any org_id/accountId from app-server.
    codex_env["env_log"].unlink(missing_ok=True)
    rpc_log = home / "dual_no_org_rpc.log"
    profile["rpc_log"] = str(rpc_log)
    profile["account"]["org_name"] = "Gamma"
    profile["rate_limits"]["rpc_error"] = rpc_error
    codex_env["save_state"]()

    adapter_res = plugin.account_adapter.fetch_account(
        {"locator": {"kind": "codex_home", "path": target}, "claim_digest": old_b.claim_digest},
        home,
        5.0,
    )
    assert adapter_res.get("live_identity_confirmed") is not True
    assert adapter_res == {"consistent_identity": False, "error_code": expected_code}

    codex_env["env_log"].unlink(missing_ok=True)
    rpc_log.unlink(missing_ok=True)
    update_daemon_config(home, provider_timeouts={"codex": 5}, provider_retries={"codex": retries})
    snap = run_refresh(
        home, plugins=[plugin], lock_checker=lambda: False,
        retry_delay_sec=0.0, sleep_fn=lambda _: None,
    )
    entries = [json.loads(line) for line in codex_env["env_log"].read_text(encoding="utf-8").splitlines()]
    assert sum(e["codex_home"] == target for e in entries) == expected_spawns
    assert rpc_log.read_text(encoding="utf-8").splitlines() == [
        "account/read", _LIMITS_READ, _LIMITS_READ, "account/read",
    ] * expected_spawns
    acc_b = next(a for c in snap.channels if c.id == "codex" for a in c.accounts if a.account_key == key_b)
    assert (acc_b.status, acc_b.error_code, acc_b.identity_verified) == (expected_status, expected_code, False)
    assert acc_b.gauges == [] and acc_b.updated_at is None and acc_b.claim_digest is None
    members, reg_err = read_local_members(home, "codex")
    assert not reg_err
    member_b = next(m for m in members if m["account_key"] == key_b)
    assert member_b["state"] == "unknown" and member_b["identity_verified"] is False


def test_codex_dual_org_limits_invalid_refresh_token_clears_without_confirm(request, capsys):
    """Dual-org same-org rateLimits/read returning invalid refresh token must block auth without retry or confirm."""
    from ai_quota_daemon.account_identity import directory_view

    err = {"code": -32603, "message": "invalid refresh token"}
    env, acc, old, member, calls, spawns, _stats = _prepare_codex_step_env(
        request, capsys, dual_org=True, retries=0, limits_updates={"rpc_error": err},
    )
    assert directory_view("codex", env["dir_b"]).ambiguous is True
    assert old.org_id == "ws-beta"
    assert (acc.status, acc.error_code, acc.identity_verified) == ("auth_required", "auth_blocked", False)
    assert acc.gauges == [] and acc.updated_at is None and acc.claim_digest is None
    assert member["state"] == "auth_blocked" and member["identity_verified"] is False
    assert spawns == 1
    assert calls == ["account/read", _LIMITS_READ]

    adapter_res = CodexProvider.account_adapter.fetch_account(
        {"locator": {"kind": "codex_home", "path": str(env["dir_b"].resolve())}, "claim_digest": old.claim_digest},
        env["home"],
        5.0,
    )
    assert adapter_res.get("live_identity_confirmed") is not True
    assert adapter_res == {"consistent_identity": False, "error_code": "auth_blocked"}
    snap_raw = snapshot_path(env["home"]).read_text(encoding="utf-8")
    assert "live_identity_confirmed" not in snap_raw


@pytest.mark.parametrize(
    ("message", "expected_status", "expected_code", "expected_verified", "expected_spawns", "expected_calls"),
    [
        ("invalid refresh token: network error", "auth_required", "auth_blocked", False, 1, ["account/read"]),
        ("request failed: invalid refresh token", "auth_required", "auth_blocked", False, 1, ["account/read"]),
        ("refresh token has expired: network timeout", "auth_required", "auth_blocked", False, 1, ["account/read"]),
        ("refresh token request deadline expired", "stale", "timeout", True, 2, ["account/read"] * 4),
        ("refresh token: TLS certificate expired", "stale", "network", True, 1, ["account/read"] * 2),
    ],
    ids=[
        "invalid_refresh_token_network",
        "request_failed_invalid_refresh_token",
        "refresh_token_expired_network_timeout",
        "refresh_token_request_deadline_expired",
        "refresh_token_tls_certificate_expired",
    ],
)
def test_codex_pre_read_auth_vs_transport_token_phrases(
    request, capsys, message, expected_status, expected_code, expected_verified, expected_spawns, expected_calls,
):
    """Auth token modifiers must not bridge across unrelated deadline/TLS phrases."""
    env, acc, old, member, calls, spawns, stats = _prepare_codex_step_env(
        request,
        capsys,
        retries=1,
        profile_updates={"pre_rpc_error": {"code": -32603, "message": message}},
    )
    disk = load_snapshot(env["home"])
    saved = next(a for c in disk.channels if c.id == "codex" for a in c.accounts if a.account_key == old.account_key)
    for row in (acc, saved):
        assert (row.status, row.error_code, row.identity_verified) == (expected_status, expected_code, expected_verified)
        if expected_verified:
            assert row.claim_digest == old.claim_digest
            assert {g.period: g.remaining_pct for g in row.gauges} == {"5h": 60.0, "周": 82.0}
        else:
            assert row.gauges == [] and row.updated_at is None and row.claim_digest is None
    assert member["identity_verified"] is expected_verified
    assert member["state"] == ("active" if expected_verified else "auth_blocked")
    assert spawns == expected_spawns
    assert calls == expected_calls
    if expected_code == "timeout":
        assert stats["codex"].startswith("codex=timeout(") and "retry=1" in stats["codex"]
    else:
        assert not stats["codex"].startswith("codex=timeout(")


@pytest.mark.parametrize("case", ["legacy", "offline", "canary", "account"])
def test_proxy_blocks_entire_account_batch_and_keeps_revocations(case, request, monkeypatch, capsys):
    from ai_quota_daemon import proxy_guard as guard

    env, home, plugin, (key_a, key_b), _ = _setup_verified_two_accounts("codex", request, capsys)
    before = load_snapshot(home)
    original = next(ch for ch in before.channels if ch.id == "codex")
    assert len(original.accounts) == 2
    update_daemon_config(home, proxy={"codex": {"enabled": True, "port": 7892}})
    calls, probes = [], []
    monkeypatch.setattr(guard, "probe", lambda port: probes.append(port) or case != "offline")

    def canary(timeout, home=None, *, proxy_route=None):
        calls.append(proxy_route)
        if case == "canary":
            raise guard.ProxyBlockedError()
        return False, "isolation_unverified"

    def fetch(member, home, timeout, *, proxy_route=None):
        calls.append(proxy_route)
        if case == "account" and member["account_key"] == key_b:
            raise guard.ProxyBlockedError()
        return {"consistent_identity": False, "error_code": "timeout"}

    adapter = plugin.account_adapter
    monkeypatch.setattr(adapter, "check_isolation_canary", canary)
    monkeypatch.setattr(adapter, "fetch_account", (lambda *a, **kw: calls.append(kw)) if case == "legacy" else fetch)
    after = run_refresh(home, plugins=[plugin], lock_checker=lambda: False)
    assert next(ch for ch in after.channels if ch.id == "codex") == original
    assert probes == ([] if case == "legacy" else [7892])
    if case in ("legacy", "offline"):
        assert calls == []
    else:
        assert calls and all(r == guard.ProxyRoute(True, 7892) for r in calls)
    _cli(capsys, "accounts", "remove", "--provider", "codex", "--account", key_a)
    save_snapshot(before, env["home"])  # Replay a late snapshot after local removal.
    monkeypatch.setattr(guard, "probe", lambda port: False)
    row = _cli(capsys, "refresh-now", "--provider", "codex")["channels"][0]
    assert [acc["account_key"] for acc in row["accounts"]] == [key_b]


def test_proxy_blocks_unadapted_or_offline_add(codex_env, monkeypatch, capsys):
    from ai_quota_daemon import proxy_guard as guard

    calls = []
    adapter = CodexProvider().account_adapter
    update_daemon_config(codex_env["home"], proxy={"codex": {"enabled": True}})
    for reachable in (True, False):
        monkeypatch.setattr(guard, "probe", lambda port: reachable)
        def opted(*args, proxy_route=None):
            calls.append(proxy_route)
            return [], "isolation_unverified", False, ""
        monkeypatch.setattr(adapter, "prepare_add", (lambda *a, **kw: opted(*a, **kw)) if reachable else opted)
        out = _cli(capsys, "accounts", "add", "--provider", "codex",
                   "--codex-home", str(codex_env["dir_a"]), code=2)
        assert out["accounts_error"] == "source_unavailable"
    assert not calls and not codex_env["env_log"].exists()


@pytest.mark.parametrize("provider", ["codex", "antigravity"])
def test_guarded_registration_and_account_refresh_share_cli_route(provider, request, monkeypatch, capsys):
    from ai_quota_daemon import proxy_guard as guard

    env = request.getfixturevalue("codex_env" if provider == "codex" else "agy_env")
    home = env["home"]
    update_daemon_config(home, proxy={provider: {"enabled": True, "port": 7893}})
    popen = subprocess.Popen
    launches = []

    def record(cmd, **kwargs):
        if Path(cmd[0]).name in ("agy", "codex"):
            launches.append(kwargs["env"])
        return popen(cmd, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", record)
    monkeypatch.setattr(guard, "probe", lambda p: p == 7893)
    (_register_ab if provider == "codex" else _register_agy_ab)(env, capsys)
    assert len(launches) >= 4
    count = len(launches)
    _cli(capsys, "refresh-now", "--provider", provider)
    assert len(launches) == count + 3
    for child in launches:
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            assert child[key] == child[key.lower()] == "http://127.0.0.1:7893"
        assert child["NO_PROXY"] == child["no_proxy"] == "127.0.0.1,localhost,::1"
    probes = []
    monkeypatch.setattr(guard, "probe", lambda p: probes.append(p) or len(probes) == 1)
    before = load_snapshot(home)
    _cli(capsys, "refresh-now", "--provider", provider)
    assert len(launches) == count + 3
    assert load_snapshot(home).channels == before.channels


def _write_flaky_agy_wrapper(
    path: Path, real_stub: Path, target_dir: Path, counter_file: Path,
    fail_modes: list[str], *, secret_stderr: str = "",
) -> Path:
    """Wrap the multi-account agy stub to fail target_dir probes with configured auth modes."""
    script = textwrap.dedent(
        f"""\
        #!{sys.executable}
        import os, subprocess, sys
        from pathlib import Path

        args = sys.argv[1:]
        gemini_dir = next((a.split("=", 1)[1] for a in args if a.startswith("--gemini_dir=")), "")
        force_file = os.environ.get("AGY_CLI_FORCE_FILE_TOKEN_STORAGE")
        if gemini_dir == {str(target_dir.resolve())!r} and force_file == "true":
            counter_path = Path({str(counter_file)!r})
            count = int(counter_path.read_text(encoding="utf-8")) if counter_path.exists() else 0
            counter_path.write_text(str(count + 1), encoding="utf-8")
            modes = {fail_modes!r}
            if count < len(modes):
                mode = modes[count]
                if mode == "browser_blocked":
                    subprocess.run(["open", "https://accounts.google.com/"], check=False)
                    subprocess.run(["sleep", "5"], check=False)
                    raise SystemExit(1)
                sys.stderr.write(mode + " " + {secret_stderr!r} + "\\n")
                raise SystemExit(1)
        os.execv({str(real_stub)!r}, [{str(real_stub)!r}, *args])
        """
    )
    path.write_text(script, encoding="utf-8")
    path.chmod(0o755)
    return path


def _assert_no_sensitive_log_text(log_text: str, secrets: tuple[str, ...]) -> None:
    for secret in secrets:
        assert secret not in log_text, f"sensitive value leaked into daemon.log: {secret!r}"


def test_agy_slot_transient_cli_keyword_auth_blocked_recovers_on_retry(agy_env, tmp_path, monkeypatch, capsys):
    """Group 1: isolated slot transient cli_keyword auth_blocked retries once and logs sanitized recovery."""
    from ai_quota_daemon.store import daemon_log_path

    key_a, _ = _register_agy_ab(agy_env, capsys)
    _cli(capsys, "refresh-now", "--provider", "antigravity")
    real_stub = Path(os.environ["AGY_BIN"])
    counter = tmp_path / "agy_cli_kw_count"
    secret_stderr = (
        f"email={agy_env['email_a']} token=secret-tok-123 "
        f"path={agy_env['dir_a'].resolve()} RAW_STDERR_LEAK"
    )
    wrapper = _write_flaky_agy_wrapper(
        tmp_path / "agy-flaky-cli", real_stub, agy_env["dir_a"], counter,
        ["Please log in to continue"], secret_stderr=secret_stderr,
    )
    monkeypatch.setenv("AGY_BIN", str(wrapper))

    snap = _cli(capsys, "refresh-now", "--provider", "antigravity", "--account", key_a)
    gemini = next(c for c in snap["channels"] if c["id"] == "agy-gemini")
    acc_a = next(a for a in gemini["accounts"] if a["account_key"] == key_a)
    assert acc_a["status"] == "ok" and acc_a["error_code"] is None
    assert acc_a["identity_verified"] is True and _pct(acc_a) == 60.0
    assert int(counter.read_text(encoding="utf-8")) == 2

    log_text = daemon_log_path(agy_env["home"]).read_text(encoding="utf-8")
    assert "antigravity auth_blocked recovered on retry: mode=slot reason=cli_keyword:please_log_in" in log_text
    _assert_no_sensitive_log_text(
        log_text,
        (
            key_a, agy_env["email_a"], str(agy_env["dir_a"]), str(agy_env["dir_a"].resolve()),
            "subject-alpha", "secret-tok-123", "RAW_STDERR_LEAK",
        ),
    )


def test_agy_slot_transient_browser_blocked_recovers_on_retry(agy_env, tmp_path, monkeypatch, capsys):
    """Group 2: isolated slot transient browser_blocked retries once and restores ok reading."""
    from ai_quota_daemon.store import daemon_log_path

    key_a, _ = _register_agy_ab(agy_env, capsys)
    _cli(capsys, "refresh-now", "--provider", "antigravity")
    real_stub = Path(os.environ["AGY_BIN"])
    counter = tmp_path / "agy_browser_count"
    wrapper = _write_flaky_agy_wrapper(
        tmp_path / "agy-flaky-browser", real_stub, agy_env["dir_a"], counter,
        ["browser_blocked"],
    )
    monkeypatch.setenv("AGY_BIN", str(wrapper))

    snap = _cli(capsys, "refresh-now", "--provider", "antigravity", "--account", key_a)
    gemini = next(c for c in snap["channels"] if c["id"] == "agy-gemini")
    acc_a = next(a for a in gemini["accounts"] if a["account_key"] == key_a)
    assert acc_a["status"] == "ok" and acc_a["error_code"] is None
    assert acc_a["identity_verified"] is True and _pct(acc_a) == 60.0
    assert int(counter.read_text(encoding="utf-8")) == 2

    log_text = daemon_log_path(agy_env["home"]).read_text(encoding="utf-8")
    assert "antigravity auth_blocked recovered on retry: mode=slot reason=browser_blocked" in log_text
    _assert_no_sensitive_log_text(
        log_text,
        (key_a, agy_env["email_a"], str(agy_env["dir_a"]), str(agy_env["dir_a"].resolve()), "subject-alpha"),
    )


def test_agy_consecutive_auth_blocked_confirmed_and_budget_exhausted(agy_env, tmp_path, monkeypatch, capsys):
    """Group 3: two consecutive auth_blocked failures confirm auth_required/auth_blocked (2 calls); low budget skips retry."""
    import ai_quota_daemon.providers.antigravity as agy_mod
    from ai_quota_daemon.store import daemon_log_path

    key_a, _ = _register_agy_ab(agy_env, capsys)
    _cli(capsys, "refresh-now", "--provider", "antigravity")
    real_stub = Path(os.environ["AGY_BIN"])
    counter = tmp_path / "agy_confirm_count"
    secret_stderr = (
        f"email={agy_env['email_a']} token=secret-tok-999 "
        f"path={agy_env['dir_a'].resolve()} RAW_STDERR_CONFIRM"
    )
    wrapper = _write_flaky_agy_wrapper(
        tmp_path / "agy-always-auth", real_stub, agy_env["dir_a"], counter,
        ["Error: sign in required", "browser_blocked", "not logged in"],
        secret_stderr=secret_stderr,
    )
    monkeypatch.setenv("AGY_BIN", str(wrapper))

    snap = _cli(capsys, "refresh-now", "--provider", "antigravity", "--account", key_a)
    gemini = next(c for c in snap["channels"] if c["id"] == "agy-gemini")
    acc_a = next(a for a in gemini["accounts"] if a["account_key"] == key_a)
    assert (acc_a["status"], acc_a["error_code"], acc_a["identity_verified"]) == ("auth_required", "auth_blocked", False)
    assert acc_a["gauges"] == []
    assert int(counter.read_text(encoding="utf-8")) == 2

    log_text = daemon_log_path(agy_env["home"]).read_text(encoding="utf-8")
    assert "antigravity auth_blocked confirmed: mode=slot first=cli_keyword:sign_in second=browser_blocked" in log_text
    _assert_no_sensitive_log_text(
        log_text,
        (
            key_a, agy_env["email_a"], str(agy_env["dir_a"]), str(agy_env["dir_a"].resolve()),
            "subject-alpha", "secret-tok-999", "RAW_STDERR_CONFIRM",
        ),
    )

    # Budget <= 1.0s skips sleep and retry and records budget_exhausted; default mode retries with capped delay.
    assert agy_mod.AUTH_RETRY_DELAY_SEC == 1.5
    budget_log = tmp_path / "budget_home"
    budget_log.mkdir()
    sleeps: list[float] = []
    calls: list[float] = []

    def fake_run(agy_bin, gemini_dir, timeout, *, proxy_route=None, default_gemini_dir=None):
        calls.append(timeout)
        return {"error_code": "auth_blocked", "auth_reason": "cli_keyword:not_logged_in"}

    monkeypatch.setattr(agy_mod, "_run_isolated_agy", fake_run)
    res_low = agy_mod._probe_gemini_dir(
        real_stub, agy_env["dir_a"], 0.9, retry_transient_auth=True,
        log_home=budget_log, sleep_fn=sleeps.append,
    )
    assert res_low == {"consistent_identity": False, "error_code": "auth_blocked"}
    assert len(calls) == 1 and sleeps == []
    assert (
        "antigravity auth_blocked confirmed: mode=slot first=cli_keyword:not_logged_in second=budget_exhausted"
        in daemon_log_path(budget_log).read_text(encoding="utf-8")
    )

    calls.clear()
    sleeps.clear()
    default_log = tmp_path / "default_home"
    default_log.mkdir()
    res_def = agy_mod._probe_gemini_dir(
        real_stub, agy_env["dir_a"], 2.0, default_login=True, retry_transient_auth=True,
        log_home=default_log, sleep_fn=sleeps.append,
    )
    assert res_def == {"consistent_identity": False, "error_code": "auth_blocked"}
    assert len(calls) == 2 and len(sleeps) == 1 and 0.0 < sleeps[0] <= 0.5
    assert (
        "antigravity auth_blocked confirmed: mode=default first=cli_keyword:not_logged_in "
        "second=cli_keyword:not_logged_in"
        in daemon_log_path(default_log).read_text(encoding="utf-8")
    )


def test_agy_no_token_prepare_add_and_canary_never_retry(agy_env, tmp_path, monkeypatch):
    """Group 4: missing token file, prepare_add, and check_isolation_canary never trigger auth retry."""
    import ai_quota_daemon.providers.antigravity as agy_mod
    from ai_quota_daemon.store import daemon_log_path

    adapter = AntigravityProvider().account_adapter
    home = agy_env["home"]
    log_file = daemon_log_path(home)
    real_stub = Path(os.environ["AGY_BIN"])

    # 4a: missing token file returns auth_blocked immediately without invoking agy or sleeping.
    agy_env["token_a"].unlink()
    invoked = []
    sleeps = []
    orig_run = agy_mod._run_isolated_agy
    monkeypatch.setattr(agy_mod, "_run_isolated_agy", lambda *a, **kw: invoked.append(a) or orig_run(*a, **kw))
    assert adapter.fetch_account(
        {"locator": {"kind": "gemini_dir", "path": str(agy_env["dir_a"])}}, home, 10.0,
    ) == {"consistent_identity": False, "error_code": "auth_blocked"}
    assert agy_mod._probe_gemini_dir(
        real_stub, agy_env["dir_a"], 10.0, retry_transient_auth=True, log_home=home, sleep_fn=sleeps.append,
    ) == {"consistent_identity": False, "error_code": "auth_blocked"}
    assert invoked == [] and sleeps == [] and not log_file.exists()

    # 4b: check_isolation_canary makes exactly one call with no retry log.
    agy_env["args_log"].unlink(missing_ok=True)
    assert adapter.check_isolation_canary(5.0, home=home) == (True, None)
    assert len(invoked) == 1
    assert not log_file.exists()

    # 4c: prepare_add on a token-bearing slot that returns auth_blocked never retries target or canary.
    _write_agy_token(agy_env["dir_b"], agy_env["email_b"], "subject-beta")
    counter = tmp_path / "agy_add_count"
    wrapper = _write_flaky_agy_wrapper(
        tmp_path / "agy-add-auth", real_stub, agy_env["dir_b"], counter,
        ["not logged in", "not logged in"],
    )
    monkeypatch.setenv("AGY_BIN", str(wrapper))
    invoked.clear()
    added, err, retryable, _ = adapter.prepare_add(home, {"gemini_dir": str(agy_env["dir_b"])}, [], 10.0)
    assert added == [] and err == "auth_blocked" and retryable is True
    assert int(counter.read_text(encoding="utf-8")) == 1
    assert len(invoked) == 2  # 1 canary + 1 target, zero retries
    assert not log_file.exists()
