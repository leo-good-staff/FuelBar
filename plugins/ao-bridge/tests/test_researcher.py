"""Research pool selection, dispatch and compatibility with three-role pools."""
import json
import os
from pathlib import Path

import pytest

from helpers_quota import run_pool_cli


TEMPLATE = Path(__file__).resolve().parents[1] / "MODEL-POOLS.example.json"
ROLES = ("worker", "researcher", "planner", "reviewer")
EXPECTED = [
    ("ao-agy", "agy", "gemini-4-neon-xhigh", "gemini", 3, None, False),
    ("ao-agy", "agy", "claude-opus-5-5-high", "claude", 3, None, False),
    ("ao-codex", "codex", "gpt-6.3-astra", "openai", 3, "ultra", True),
    ("ao-kimi", "kimi", "kimi-code/k3.1-pro", "kimi", 2, "max", False),
    ("ao-kimi", "kimi", "bailian/qwen4-max", "qwen", 2, "on", False),
    ("ao-kimi", "kimi", "minimax/minimax-m4", "minimax", 2, "max", False),
    ("ao-kimi", "kimi", "bailian/glm-5.4", "glm", 2, "max", False),
]


def test_researcher_template(pool):
    rows = pool.load_pools(TEMPLATE)["researcher"]
    assert [(r["channel"], r["harness"], r["model"], r["family"], r["weight"],
             r.get("effort"), r.get("fast", False)) for r in rows] == EXPECTED
    assert all(r["tier"] == "top" and r["enabled"] is True for r in rows)
    assert not any(s in json.dumps(rows).lower() for s in ("flash", "helium", "medium", "standard"))
    for row in rows:
        assert pool.apply_surplus_boost(row, {"remaining_pct": 100}, "researcher") == (row, None)


def test_researcher_editor(pool, tmp_path, monkeypatch):
    path = tmp_path / "pool.json"
    path.write_text(json.dumps({"pools": {"worker": [], "planner": [], "reviewer": []}}))
    monkeypatch.setattr(pool, "discover_pool_models", lambda: {})
    assert tuple(pool.pools_payload(path)["roles"]) == ROLES
    pool.update_pool_entry(path, role="researcher", action="add", channel="ao-agy", model=EXPECTED[0][2])
    pool.update_pool_entry(path, role="researcher", index=0, weight=3)
    row, = pool.pools_payload(path)["roles"]["researcher"]
    assert (row["model"], row["weight"]) == (EXPECTED[0][2], 3)
    pool.update_pool_entry(path, role="researcher", action="delete", index=0)
    assert pool.pools_payload(path)["roles"]["researcher"] == []


def test_researcher_routing(pool):
    assert pool.resolve_report_kind("researcher", None) == "research"
    pools = {"researcher": [{"enabled": False}, {}]}
    assert pool.resolve_routing_role("worker", "research", pools) == "researcher"
    for role in ROLES:
        assert pool.resolve_routing_role(role, "code", pools) == role
    assert pool.resolve_routing_role("planner", "research", pools) == "planner"
    for rows in ([], [{"enabled": False}]):
        assert pool.resolve_routing_role("worker", "research", {"researcher": rows}) == "worker"


def spawn(path, role, *extra, conflict=False):
    result = run_pool_cli(["spawn", "--project", "demo", "--role", role, "--name", "analysis",
                           "--prompt", "inspect", "--pools", str(path), "--no-quota",
                           "--no-watchdog", "--client-request-id", "inspect-request", *extra])
    if conflict:
        assert result.returncode == 1 and json.loads(result.stderr)["error"] == "REQUEST_ID_CONFLICT"
        return
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize("role", ["researcher", "worker"])
def test_researcher_dry_run(iso_home, role):
    flags = ["--kind", "research"] if role == "worker" else []
    data = spawn(TEMPLATE, role, "--dry-run", *flags)
    assert data["role"] == "researcher"
    assert data["model"] in {model[2] for model in EXPECTED}
    assert data["reportKind"] == "research" and data["reportTemplateAppended"] is True
    if role == "worker":
        assert (data["requested_role"], data["role_upgraded_from_kind"]) == ("worker", "research")
    else:
        assert "requested_role" not in data and "role_upgraded_from_kind" not in data


def test_legacy_research_fallback(iso_home):
    path = iso_home / "pool.json"
    pools = {"worker": [dict(channel="ao-agy", harness="agy", model="old")], "planner": [], "reviewer": []}
    for rows in (None, [], [dict(channel="ao-agy", model="off", enabled=False)]):
        if rows is not None:
            pools["researcher"] = rows
        path.write_text(json.dumps({"pools": pools}))
        data = spawn(path, "worker", "--kind", "research", "--dry-run")
        assert (data["role"], data["model"]) == ("worker", "old")
        assert "requested_role" not in data


def test_upgraded_dispatch_replay_after_pool_change(pool, iso_home):
    path = iso_home / "pool.json"
    path.write_text(json.dumps({"pools": {"worker": [], "researcher": [
        dict(channel="ao-agy", harness="agy", model=EXPECTED[0][2], family="gemini", tier="top")
    ]}}))
    binary = Path(os.environ["AO_BIN"])
    binary.write_text("""#!/bin/sh
if [ "$1" = spawn ]; then
    printf '%s' "$*" >> "$HOME/sent"
    echo '{"session":{"id":"demo-1"}}'
fi
""")
    binary.chmod(0o755)
    first = spawn(path, "worker", "--kind", "research")
    path.write_text('{"pools":{"worker":[]}}')
    replay = spawn(path, "worker", "--kind", "research")
    for result in (first, replay):
        assert (result["role"], result["requested_role"], result["role_upgraded_from_kind"]) == (
            "researcher", "worker", "research")
    assert replay["delivered"] is True
    spawn(path, "researcher", "--kind", "research", conflict=True)
    template = pool.REPORT_TEMPLATES["research"]
    assert len(template.splitlines()) == 6
    assert (iso_home / "sent").read_text().count(template) == 1
    state = json.loads(pool.DEFAULT_ROTATION_PATH.read_text())
    assert len(state["roles"]["researcher"]["events"]) == 1
    assert not state["roles"].get("worker", {}).get("events")
