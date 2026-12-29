"""Exercise AGY auto-start through the CLI and the Watchdog turn reader."""
import json
import sys
import time
from types import SimpleNamespace
from urllib.error import HTTPError

import pytest

from conftest import write_json
from test_account_links import ao, spawn_args


MODEL = "gemini-4-carbon-high"
BASE = "gemini-4-carbon"
ERROR = "⚠ failed to construct executor: plan model not specified; you must specify a valid model"
PATH = "sessions/demo-1/conversation"
CONFIG = PATH + "/config-options"
SEND = PATH + "/steer-or-send"


def options(models=(BASE,), current="", level="low"):
    return {"options": [
        dict(id="model", choices=[dict(value=m) for m in models], currentValue=current),
        dict(id="thought_level", choices=[dict(value="low"), dict(value="high")], currentValue=level),
    ]}


def completed(*texts):
    return dict(
        turns=[dict(id=str(i), state="completed", completedAt="2026-01-01T00:00:00Z")
               for i in range(len(texts))],
        messages=[dict(role="assistant", origin="provider", turnId=str(i), text=text)
                  for i, text in enumerate(texts)],
        inFlight=False,
    )


@pytest.fixture
def agy(ao, pool, monkeypatch):
    # Reuse the bridge's isolated two-account directory, quota snapshot and AO binary.
    for account in ao.accounts:
        account["provider"] = "agy"
    ao.snapshot["channels"][0]["id"] = "agy-gemini"
    ao.save()
    write_json(ao.pools, dict(pools=dict(worker=[dict(channel="ao-agy", model=MODEL, harness="agy")])))
    (ao.home / "owners").write_text('{"accountId":"private-b"}\n' * 12)
    monkeypatch.setattr(sys, "argv", ["ao-pool", *spawn_args(), "--json"])
    waits = []
    monkeypatch.setattr(pool, "time", SimpleNamespace(time=time.time, strftime=time.strftime,
                                                     monotonic=lambda: sum(waits), sleep=waits.append))
    request = pool.request_ao_json
    trace = SimpleNamespace(events=[], sent=[], waits=waits, reads=[], owners=ao.home / "owners",
                            settings=[], controller="stopped", actions=ao.home / "actions")

    def transport(method, path, payload=None, **kwargs):
        if not path.startswith(PATH):
            return request(method, path, payload, **kwargs)
        trace.events.append((method, path, payload))
        if path == CONFIG:
            reply = trace.settings.pop(0)
            if isinstance(reply, int):
                raise HTTPError(path, reply, "CHAT_CONTROLLER_NOT_READY", {}, None)
            return reply
        if method == "PATCH":
            return options(current=BASE, level="high" if path.endswith("/thought_level") else "low")
        if path == SEND:
            trace.sent.append(payload)
            return {"outcome": "sent"}
        assert (method, path) == ("GET", PATH)
        if not trace.sent:
            return dict(controller=trace.controller, messages=[], inFlight=False)
        return trace.reads.pop(0)

    monkeypatch.setattr(pool, "request_ao_json", transport)
    return trace


def test_align_before_first_send(agy, pool, capsys):
    agy.settings = [options([]), options()]
    agy.reads = [{"inFlight": True}]
    assert pool.main() == 0
    result = json.loads(capsys.readouterr().out)
    assert result["initialTaskAccepted"] and not result["fastMode"] and result["turnSettings"] == {}
    assert [event for event in agy.events if event[1] != PATH] == [
        ("GET", CONFIG, None), ("GET", CONFIG, None),
        ("PATCH", CONFIG + "/model", {"value": BASE}),
        ("PATCH", CONFIG + "/thought_level", {"value": "high"}),
        ("POST", SEND, agy.sent[0]),
    ]
    assert agy.waits == [0.4, 0.35]


def test_lazy_controller_retries_once_after_alignment(agy, pool):
    agy.settings = [409, 409, options([]), options()]
    agy.reads = [completed("\n" + ERROR + "\n"), completed(ERROR, "ready")]
    assert pool.main() == 0
    assert [s["clientMessageId"] for s in agy.sent] == ["req-one", "req-one:agy-retry1"]
    assert agy.sent[1] == dict(agy.sent[0], clientMessageId="req-one:agy-retry1")
    assert [path for method, path, _ in agy.events if path != PATH] == [
        CONFIG, CONFIG, SEND, CONFIG, CONFIG, CONFIG + "/model", CONFIG + "/thought_level", SEND,
    ]
    assert agy.waits == [0.4, 0.35, 0.4, 0.6]
    assert "session kill" not in agy.actions.read_text()


@pytest.mark.parametrize("fresh", [True, False])
def test_repeated_failure_only_cleans_up_new_session(ao, agy, pool, capsys, fresh):
    ao.fresh = fresh
    agy.settings = [options(), options()]
    agy.reads = [completed(ERROR), completed(ERROR, ERROR)]
    assert pool.main() != 0
    out, err = capsys.readouterr()
    assert "initialTaskAccepted" not in out
    assert json.loads(err) == {"error": "AO_SPAWN_FAILED", "clientRequestId": "req-one"}
    assert len(agy.sent) == 2
    assert agy.actions.read_text().count("session kill") == int(fresh)


def test_minimal_stub_no_wait(agy, pool):
    agy.settings = [{}]
    agy.reads = [dict(messages=[], inFlight=False)]
    assert pool.main() == 0
    assert agy.waits == [] and len(agy.sent) == 1
    assert not agy.settings and not agy.reads
    assert agy.actions.read_text().count("account.session") == 1


def test_completed_executor_error_is_not_a_rate_limit(pool):
    conv = completed("\n" + ERROR + "\n")
    assert pool.extract_failed_turn(conv, 1767225600) == dict(
        turn_id="0", state="executor_error", error=ERROR, is_rate_limit=False, completed_ts=1767225600)
    assert pool.extract_failed_turn(conv, 1767225601) is None


@pytest.mark.parametrize("text", ["Here is the warning: " + ERROR, ERROR + "x" * 400, "ok"])
def test_discussion_and_old_errors_are_ignored(pool, text):
    assert pool.extract_failed_turn(completed(ERROR, text), 0) is None


def test_running_controller_waits_and_full_model_takes_precedence(agy, pool):
    agy.controller = "starting"
    agy.settings = [409, 503, options([MODEL, BASE], current=MODEL)]
    agy.reads = [dict(messages=[dict(role="user")]), dict(activeTurn={"id": "0"})]
    assert pool.main() == 0
    assert not agy.settings and not agy.reads
    assert agy.waits == [0.4, 0.4, 0.35, 0.85]
    assert [event[1] for event in agy.events if event[0] != "GET"] == [SEND]


def test_wait_rechecks_ownership_before_next_poll(agy, pool):
    agy.owners.write_text('{"accountId":"private-b"}\n{"accountId":"private-a"}\n')
    agy.settings = [options([]), options()]
    assert pool.main() != 0
    assert not agy.sent and agy.settings == [options()]


def test_retry_checks_owner_without_requiring_empty_conversation(agy, pool):
    agy.owners.write_text('{"accountId":"private-b"}\n{"accountId":"private-a"}\n')
    agy.settings = [{}, options()]
    agy.reads = [completed(ERROR)]
    assert pool.main() != 0
    assert len(agy.sent) == 1
    assert not any(method == "PATCH" for method, _, _ in agy.events)
    assert "session kill" not in agy.actions.read_text()


def test_delayed_turn_zero_error_is_not_retry_failure(agy, pool):
    agy.settings = [options(), options()]
    agy.reads = [completed(ERROR), completed(ERROR)]
    assert pool.main() == 0
    assert len(agy.sent) == 2 and "session kill" not in agy.actions.read_text()


def test_watchdog_needs_the_latest_turn_and_no_later_success(pool):
    conv = completed(ERROR, ERROR)
    conv["messages"].pop()
    assert pool.extract_failed_turn(conv, 0) is None
    conv["messages"][0].pop("turnId")
    assert pool.extract_failed_turn(conv, 0) is None
    conv["turns"].pop()
    assert pool.extract_failed_turn(conv, 0)["state"] == "executor_error"
    conv["messages"].append(dict(role="assistant", text="recovered"))
    assert pool.extract_failed_turn(conv, 0) is None


def test_watchdog_pure_error_and_legacy_rate_limit(pool):
    text = "FAILED TO CONSTRUCT EXECUTOR: quota".ljust(400, "!")
    conv = completed("ok", text)
    assert pool.extract_failed_turn(conv, 0) == dict(
        turn_id="1", state="executor_error", error=text[:360], is_rate_limit=False, completed_ts=1767225600)
    conv["messages"][-1]["text"] = ERROR + "\nHere is how to fix that."
    assert pool.extract_failed_turn(conv, 0) is None
    conv["turns"][-1].update(state="failed", errorMessage="quota exceeded")
    assert pool.extract_failed_turn(conv, 0)["is_rate_limit"] is True


def test_model_change_can_reset_a_previously_matching_thought_level(agy, pool):
    agy.settings = [options(current="other", level="high")]
    assert pool.prepare_agy_ready("demo-1", MODEL, lambda: None) == {"model": BASE, "thought_level": "high"}
    assert [event for event in agy.events if event[0] == "PATCH"] == [
        ("PATCH", CONFIG + "/model", {"value": BASE}),
        ("PATCH", CONFIG + "/thought_level", {"value": "high"}),
    ]


def test_empty_catalog_timeout_still_sends(agy, pool, monkeypatch):
    monkeypatch.setattr(pool, "AGY_READY_TIMEOUT_SEC", 0.5)
    agy.settings = [options([]), options([])]
    agy.reads = [completed("done")]
    assert pool.main() == 0
    assert len(agy.sent) == 1 and not agy.settings
    assert agy.waits == pytest.approx([0.4, 0.1, 0.35])


def test_default_lookup_uses_last_assistant_but_watchdog_requires_attribution(pool):
    conv = completed("ok", ERROR)
    assert pool.is_agy_executor_construct_error(conv) == ERROR
    assert pool.is_agy_executor_construct_error(conv, "0") is None
    conv["turns"][-1].pop("id")
    assert pool.extract_failed_turn(conv, 0) is None
