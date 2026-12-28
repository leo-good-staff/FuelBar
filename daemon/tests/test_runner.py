"""Unit tests for daemon.log enum-only degraded summaries in runner.py."""

from __future__ import annotations

from pathlib import Path
import random
from types import SimpleNamespace

from ai_quota_daemon.account_registry import make_claim_digest
from ai_quota_daemon.base import FIVE_HOURS, WEEK, Channel, ChannelResult, ProviderPlugin
from ai_quota_daemon.runner import run_daemon
from ai_quota_daemon.schema import AccountQuota, GaugeWindow, utc_iso


class _StubProvider(ProviderPlugin):
    def __init__(self, provider_id: str, results: list[ChannelResult]) -> None:
        self.provider_id = provider_id
        self.display_name = provider_id.title()
        self.order = 10
        self.slow = False
        self.channels = (Channel(provider_id, self.display_name, (WEEK, FIVE_HOURS), ""),)
        self.channel_ids = (provider_id,)
        self._results = results

    def detect(self, home: Path) -> bool:
        return True

    def fetch(self, home: Path, timeout: float) -> list[ChannelResult]:
        return list(self._results)


def _ok_gauge() -> list[GaugeWindow]:
    return [GaugeWindow("5h", 300, 82.0, utc_iso(4102444800))]


def _read_daemon_log(home: Path) -> str:
    return (home / ".config" / "ai-quota-hud" / "daemon.log").read_text(encoding="utf-8")


def _poll_line(log_text: str) -> str:
    return next(line for line in log_text.splitlines() if "poll complete:" in line)


def test_daemon_log_omits_degraded_suffix_when_all_ok(tmp_path: Path) -> None:
    acc = AccountQuota(
        account_key="acc_000011112222",
        alias="work",
        source_kind="local_native",
        org_id="ws-alpha",
        org_name="Alpha",
        account_fp8="11223344",
        identity_verified=True,
        is_default=True,
        gen=1,
        status="ok",
        error_code=None,
        updated_at=utc_iso(),
        gauges=_ok_gauge(),
        credits=None,
        round=1,
        claim_digest=make_claim_digest("codex", "acct-ok-1", "ws-alpha"),
    )
    res = ChannelResult.ok("codex", _ok_gauge(), provider="codex", name="Codex")
    res.accounts = [acc]
    run_daemon(tmp_path, plugins=[_StubProvider("codex", [res])], rng=random.Random(1), lock_checker=lambda: False, once=True)

    line = _poll_line(_read_daemon_log(tmp_path))
    assert "degraded=[" not in line
    assert "providers=['codex'] ok=1 timing=[codex=" in line
    assert "acc_000011112222" not in line


def test_daemon_log_appends_deduped_enum_degraded_summary_without_leaks(tmp_path: Path) -> None:
    secret_path = "/Us" "ers/alice/private/auth.json"
    secret_email = "alice" + "@secret.example.test"
    secret_token = "sk-" + "live-secret-token-12345"
    secret_key = "acc_deadbeef1234"
    secret_org = "SecretCorp"

    acc_stale_timeout = AccountQuota(
        account_key=secret_key,
        alias=secret_email,
        source_kind="local_native",
        org_id=secret_org,
        org_name=secret_org,
        account_fp8="deadbeef",
        identity_verified=True,
        is_default=False,
        gen=1,
        status="stale",
        error_code="timeout",
        updated_at=utc_iso(),
        gauges=_ok_gauge(),
        credits=None,
        round=1,
        claim_digest=make_claim_digest("codex", "acct-b", secret_org),
    )
    acc_stale_timeout_dup = AccountQuota(
        account_key="acc_cafebabe5678",
        alias="dup",
        source_kind="local_native",
        org_id="ws-beta",
        org_name="Beta",
        account_fp8="cafebabe",
        identity_verified=True,
        is_default=False,
        gen=1,
        status="stale",
        error_code="timeout",
        updated_at=utc_iso(),
        gauges=_ok_gauge(),
        credits=None,
        round=1,
        claim_digest=make_claim_digest("codex", "acct-c", "ws-beta"),
    )
    acc_source_unavailable = AccountQuota(
        account_key="acc_1234567890ab",
        alias="broken",
        source_kind="local_native",
        org_id="ws-gamma",
        org_name="Gamma",
        account_fp8="12345678",
        identity_verified=False,
        is_default=False,
        gen=1,
        status="unknown",
        error_code="source_unavailable",
        updated_at=None,
        gauges=[],
        credits=None,
        round=1,
        claim_digest=None,
    )
    res = ChannelResult.failure(
        "codex", "stale", "timeout", detected=True,
        detail=f"{secret_path} {secret_email} {secret_token}",
        provider="codex", name="Codex",
    )
    res.accounts = [acc_stale_timeout, acc_stale_timeout_dup, acc_source_unavailable]
    run_daemon(tmp_path, plugins=[_StubProvider("codex", [res])], rng=random.Random(2), lock_checker=lambda: False, once=True)

    log_text = _read_daemon_log(tmp_path)
    line = _poll_line(log_text)
    assert line.endswith(" degraded=[codex:stale/timeout, codex:unknown/source_unavailable]")
    for secret in (secret_path, secret_email, secret_token, secret_key, "acc_cafebabe5678", "acc_1234567890ab", secret_org):
        assert secret not in log_text


def test_daemon_log_degraded_summary_catches_non_ok_account_under_ok_channel(tmp_path: Path) -> None:
    acc_ok = AccountQuota(
        account_key="acc_111111111111",
        alias="primary",
        source_kind="local_native",
        org_id=None,
        org_name=None,
        account_fp8="11111111",
        identity_verified=True,
        is_default=True,
        gen=1,
        status="ok",
        error_code=None,
        updated_at=utc_iso(),
        gauges=_ok_gauge(),
        credits=None,
        round=1,
        claim_digest=make_claim_digest("codex", "acct-d", None),
    )
    acc_net = AccountQuota(
        account_key="acc_222222222222",
        alias="secondary",
        source_kind="local_native",
        org_id=None,
        org_name=None,
        account_fp8="22222222",
        identity_verified=True,
        is_default=False,
        gen=1,
        status="stale",
        error_code="network",
        updated_at=utc_iso(),
        gauges=_ok_gauge(),
        credits=None,
        round=1,
        claim_digest=make_claim_digest("codex", "acct-e", None),
    )
    res = ChannelResult.ok("codex", _ok_gauge(), provider="codex", name="Codex")
    res.accounts = [acc_ok, acc_net]
    run_daemon(tmp_path, plugins=[_StubProvider("codex", [res])], rng=random.Random(3), lock_checker=lambda: False, once=True)

    line = _poll_line(_read_daemon_log(tmp_path))
    assert line.endswith(" degraded=[codex:stale/network]")
    assert "acc_222222222222" not in line


def test_daemon_log_degraded_summary_sanitizes_unexpected_error_values() -> None:
    from ai_quota_daemon.runner import _degraded_summary

    snap = SimpleNamespace(
        channels=[
            SimpleNamespace(
                id="codex",
                status="sk-secret-status",
                error_code="/Us" "ers/alice/token?a=1",
                accounts=[
                    SimpleNamespace(
                        account_key="acc_999999999999",
                        status="user" + "@example.test",
                        error_code="Bearer abcdef",
                    )
                ],
            )
        ]
    )
    summary = _degraded_summary(snap, [_StubProvider("codex", [])])
    assert summary == " degraded=[codex:unknown/unknown]"
    for forbidden in ("sk-secret-status", "/Us" "ers/alice", "user" + "@example.test", "Bearer", "acc_999999999999"):
        assert forbidden not in summary


def test_daemon_log_redacts_reserved_account_prefix_channel_ids(tmp_path: Path) -> None:
    from ai_quota_daemon.account_registry import new_member_entry
    from ai_quota_daemon.runner import _degraded_summary

    acc_channel_id = new_member_entry(
        source_kind="local_native",
        locator={"kind": "codex_default"},
        org_id=None,
        org_name=None,
        account_fp8="aabbccdd",
        claim_digest=None,
        identity_verified=False,
        is_default=True,
    )["account_key"]
    aoa_channel_id = "aoa_0123456789ab"

    class _MultiChannelStub(ProviderPlugin):
        provider_id = "codex"
        display_name = "Codex"
        order = 10
        slow = False
        channels = (
            Channel("codex", "Codex", (WEEK, FIVE_HOURS), ""),
            Channel(acc_channel_id, "Slot", (WEEK, FIVE_HOURS), ""),
            Channel(aoa_channel_id, "Alias", (WEEK, FIVE_HOURS), ""),
        )

        def detect(self, home: Path) -> bool:
            return True

        def fetch(self, home: Path, timeout: float) -> list[ChannelResult]:
            res_ok = ChannelResult.failure("codex", "stale", "timeout", detected=True, provider="codex", name="Codex")
            res_acc = ChannelResult.failure(
                acc_channel_id, "unknown", "source_unavailable", detected=True, provider="codex", name="Slot",
            )
            res_acc.accounts = [
                AccountQuota(
                    account_key=acc_channel_id,
                    alias="",
                    source_kind="local_native",
                    org_id=None,
                    org_name=None,
                    account_fp8="aabbccdd",
                    identity_verified=False,
                    is_default=True,
                    gen=1,
                    status="unknown",
                    error_code="source_unavailable",
                    updated_at=None,
                    gauges=[],
                    credits=None,
                    round=1,
                    claim_digest=None,
                )
            ]
            res_aoa = ChannelResult.failure(
                aoa_channel_id, "unknown", "network", detected=True, provider="codex", name="Alias",
            )
            return [res_ok, res_acc, res_aoa]

    plugin = _MultiChannelStub()
    plugin.validate()
    run_daemon(tmp_path, plugins=[plugin], rng=random.Random(4), lock_checker=lambda: False, once=True)

    log_text = _read_daemon_log(tmp_path)
    line = _poll_line(log_text)
    assert line.endswith(" degraded=[codex:stale/timeout, unknown:unknown/network, unknown:unknown/source_unavailable]")
    assert acc_channel_id not in log_text
    assert aoa_channel_id not in log_text

    mixed = SimpleNamespace(
        channels=[
            SimpleNamespace(id="ACC_deadbeef1234", status="unknown", error_code="timeout", accounts=[]),
            SimpleNamespace(id="AOA_deadbeef1234", status="stale", error_code="network", accounts=[]),
        ]
    )
    mixed_stub = SimpleNamespace(channel_ids=("ACC_deadbeef1234", "AOA_deadbeef1234"))
    assert _degraded_summary(mixed, [mixed_stub]) == " degraded=[unknown:stale/network, unknown:unknown/timeout]"
