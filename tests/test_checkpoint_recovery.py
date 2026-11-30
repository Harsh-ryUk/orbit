"""Resume saved workflows without bypassing approvals or replaying remediation."""
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from orbit.graph import Orbit
from orbit.store import Store
from simulator.sim import Sim


class CountingSim(Sim):
    def __init__(self, fault="bad_deploy"):
        super().__init__(seed_time=1000)
        self.executions = []
        self.wait(1200)
        self.inject(fault, "orders")
        self.wait(90)

    def apply(self, action, **params):
        self.executions.append((action, params))
        return super().apply(action, **params)


def config(id):
    return {"configurable": {"thread_id": id}}


def close(orbit):
    if hasattr(orbit, "close"):
        orbit.close()
    else:
        orbit.store.db.close()


@pytest.fixture
def runtime(tmp_path):
    opened = []

    def make(target):
        orbit = Orbit(target, Store(tmp_path / "orbit.db", tmp_path / "audit.jsonl"))
        opened.append(orbit)
        return orbit

    yield make
    for orbit in opened:
        close(orbit)


def open_incident(orbit):
    return orbit.open_incident("orders", dict(reason="recovery test"))["id"]


@pytest.mark.parametrize("approved", [True, False])
def test_pending_approval_survives_restart_and_requires_a_decision(runtime, approved, client_factory):
    target = CountingSim()
    original = runtime(target)
    id = open_incident(original)
    pending = original.investigate(id)
    assert pending["status"] == "AWAITING_APPROVAL"
    close(original)

    recovered = runtime(target)
    assert recovered.graph.get_state(config(id)).next == ("await_approval",)
    with client_factory(recovered) as client:
        response = client.post(f"/api/incidents/{id}/resume")
        assert response.status_code == 200 and response.json() == pending
        assert recovered.investigate(id) == pending
        assert target.executions == []
        response = client.post(f"/api/incidents/{id}/remediation/approve", json=dict(approved=approved, action_id="A1"))
        assert response.status_code == 200
        final = response.json()
        assert final["final_status"] == ("RECOVERED" if approved else "ESCALATED")
        assert len(target.executions) == int(approved)
        assert len(final["actions"]) == 1 and len(final["approvals"]) == 1
        assert client.post(f"/api/incidents/{id}/remediation/approve", json=dict(approved=True, action_id="A1")).status_code == 409
        assert recovered.store.audit_ok()


def test_investigation_checkpoint_survives_abrupt_process_exit(tmp_path, runtime):
    script = """
import os
import sys
from pathlib import Path
from orbit.graph import Orbit
from orbit.store import Store
from simulator.sim import Sim
root = Path(sys.argv[1])
target = Sim(seed_time=1000)
target.wait(1200)
target.inject('bad_deploy', 'orders')
target.wait(90)
orbit = Orbit(target, Store(root / 'orbit.db', root / 'audit.jsonl'))
id = orbit.open_incident('orders', dict(reason='process exit'))['id']
orbit.graph.invoke({'incident_id': id}, {'configurable': {'thread_id': id}}, interrupt_after=['collect'], durability='sync')
os._exit(0)
"""
    subprocess.run([sys.executable, "-c", script, str(tmp_path)], cwd=Path(__file__).resolve().parents[1], check=True, timeout=20)
    target = CountingSim()
    recovered = runtime(target)
    id = "INC-0001"
    assert recovered.graph.get_state(config(id)).next == ("timeline",)
    collected = [e for e in recovered.store.get(id)["evidence"] if e["source"] == "metrics"]
    pending = recovered.investigate(id)
    assert pending["status"] == "AWAITING_APPROVAL"
    # Later settle rounds may legitimately collect fresh telemetry; the completed collection must not replay.
    assert [e for e in pending["evidence"] if e["source"] == "metrics" and e["timestamp"] == 2290] == collected
    events = [json.loads(line)["event"] for line in recovered.store.audit_log]
    assert sum(e.get("agent") == "severity" for e in events) == 1
    assert recovered.approve(id, "alice")["final_status"] == "RECOVERED"
    assert len(target.executions) == 1


@pytest.mark.parametrize("node", ["decide", "execute", "verify", "memory"])
def test_resume_continues_after_completed_nodes_without_repeating_actions(runtime, node):
    target = CountingSim("memory_leak")
    original = runtime(target)
    id = open_incident(original)
    original.graph.invoke({"incident_id": id}, config(id), interrupt_after=[node], durability="sync")
    close(original)

    recovered = runtime(target)
    assert recovered.investigate(id)["final_status"] == "RECOVERED"
    assert len(target.executions) == 1
    count = len(recovered.store.audit_log)
    assert recovered.investigate(id)["status"] == "CLOSED"
    assert len(target.executions) == 1 and len(recovered.store.audit_log) == count


@pytest.mark.parametrize("approved", [True, False])
def test_saved_approval_decision_is_resumed_without_replacement(runtime, monkeypatch, approved):
    target = CountingSim()
    original = runtime(target)
    id = open_incident(original)
    original.investigate(id)

    def fail_invoke(*args, **kwargs):
        raise RuntimeError("restart before approval node")

    with monkeypatch.context() as patch:
        patch.setattr(original.graph, "invoke", fail_invoke)
        with pytest.raises(RuntimeError, match="restart before approval node"):
            original.approve(id, "alice", approved)
    close(original)

    recovered = runtime(target)
    with pytest.raises(ValueError, match="approval"):
        recovered.approve(id, "bob", not approved)
    final = recovered.investigate(id)
    assert final["final_status"] == ("RECOVERED" if approved else "ESCALATED")
    assert final["approvals"] == [dict(by="alice", approved=approved)]
    assert len(target.executions) == int(approved)
    events = [json.loads(line)["event"] for line in recovered.store.audit_log]
    assert sum(e.get("agent") == "human" for e in events) == 1


@pytest.mark.parametrize("audit_committed", [False, True])
def test_approval_node_can_be_retried_without_duplicate_approval_records(runtime, monkeypatch, audit_committed):
    target = CountingSim()
    original = runtime(target)
    id = open_incident(original)
    original.investigate(id)
    audit = original.store.audit

    def fail_human_audit(**event):
        if event.get("agent") == "human":
            if audit_committed:
                audit(**event)
            raise RuntimeError("restart after approval stored")
        return audit(**event)

    with monkeypatch.context() as patch:
        patch.setattr(original.store, "audit", fail_human_audit)
        with pytest.raises(RuntimeError, match="restart after approval stored"):
            original.approve(id, "alice")
    assert original.store.get(id)["approvals"] == [dict(by="alice", approved=True)]
    close(original)

    recovered = runtime(target)
    final = recovered.investigate(id)
    assert final["final_status"] == "RECOVERED"
    assert final["approvals"] == [dict(by="alice", approved=True)]
    assert len(target.executions) == 1 and recovered.store.audit_ok()
    events = [json.loads(line)["event"] for line in recovered.store.audit_log]
    assert sum(e.get("agent") == "human" for e in events) == 1


@pytest.mark.parametrize("audit_committed", [False, True])
def test_committed_execution_result_is_reused_when_node_checkpoint_is_missing(runtime, monkeypatch, audit_committed):
    target = CountingSim("memory_leak")
    original = runtime(target)
    id = open_incident(original)
    audit = original.store.audit

    def fail_executor_audit(**event):
        if event.get("agent") == "executor":
            if audit_committed:
                audit(**event)
            raise RuntimeError("restart after execution result stored")
        return audit(**event)

    with monkeypatch.context() as patch:
        patch.setattr(original.store, "audit", fail_executor_audit)
        with pytest.raises(RuntimeError, match="restart after execution result stored"):
            original.investigate(id)
    assert len(target.executions) == 1
    assert original.store.get(id)["actions"][0]["execution_status"] == "success"
    close(original)

    recovered = runtime(target)
    assert recovered.investigate(id)["final_status"] == "RECOVERED"
    assert len(target.executions) == 1
    events = [json.loads(line)["event"] for line in recovered.store.audit_log]
    assert sum(e.get("agent") == "executor" for e in events) == 1


def test_uncertain_execution_is_escalated_instead_of_replayed(runtime, monkeypatch):
    target = CountingSim("memory_leak")
    original = runtime(target)
    id = open_incident(original)
    update = original.store.update

    def fail_execution_result(id, **fields):
        if any(a["execution_status"] == "success" for a in fields.get("actions", [])):
            raise RuntimeError("restart before execution result stored")
        return update(id, **fields)

    with monkeypatch.context() as patch:
        patch.setattr(original.store, "update", fail_execution_result)
        with pytest.raises(RuntimeError, match="restart before execution result stored"):
            original.investigate(id)
    assert len(target.executions) == 1
    close(original)

    recovered = runtime(target)
    final = recovered.investigate(id)
    assert final["final_status"] == "ESCALATED"
    assert "unknown" in final["escalation_reason"]
    assert final["actions"][0]["execution_status"] == "unknown"
    assert len(target.executions) == 1


@pytest.mark.parametrize("status", ["INVESTIGATING", "AWAITING_APPROVAL"])
def test_legacy_incident_without_checkpoint_is_not_restarted_or_approved(runtime, status, client_factory):
    target = CountingSim()
    orbit = runtime(target)
    id = open_incident(orbit)
    orbit.store.update(id, status=status)
    count = len(orbit.store.audit_log)
    with client_factory(orbit) as client:
        assert client.post(f"/api/incidents/{id}/resume").status_code == 409
        assert client.post(f"/api/incidents/{id}/investigate").status_code == 409
        assert client.post(f"/api/incidents/{id}/remediation/approve", json=dict(approved=True, action_id="A1")).status_code == 409
        assert client.post("/api/incidents/missing/resume").status_code == 404
    assert target.executions == [] and len(orbit.store.audit_log) == count


def test_concurrent_approvals_execute_only_once(runtime):
    target = CountingSim()
    orbit = runtime(target)
    id = open_incident(orbit)
    orbit.investigate(id)

    def approve(by):
        try:
            return orbit.approve(id, by)["final_status"]
        except ValueError:
            return "conflict"

    with ThreadPoolExecutor(2) as pool:
        outcomes = list(pool.map(approve, ["alice", "bob"]))
    assert sorted(outcomes) == ["RECOVERED", "conflict"]
    assert len(target.executions) == 1
    assert len(orbit.store.get(id)["approvals"]) == 1


def test_partial_decision_does_not_create_an_extra_action_on_resume(runtime, monkeypatch):
    target = CountingSim()
    original = runtime(target)
    id = open_incident(original)
    update = original.store.update

    def fail_after_proposal(id, **fields):
        result = update(id, **fields)
        if fields.get("status") == "AWAITING_APPROVAL":
            raise RuntimeError("restart after proposal saved")
        return result

    with monkeypatch.context() as patch:
        patch.setattr(original.store, "update", fail_after_proposal)
        with pytest.raises(RuntimeError, match="restart after proposal saved"):
            original.investigate(id)
    assert len(original.store.get(id)["actions"]) == 1
    close(original)

    recovered = runtime(target)
    assert recovered.investigate(id)["status"] == "AWAITING_APPROVAL"
    assert len(recovered.store.get(id)["actions"]) == 1
    assert recovered.approve(id, "alice")["final_status"] == "RECOVERED"
    assert len(target.executions) == 1


def test_changed_action_cannot_receive_an_approval_for_old_checkpoint(runtime, client_factory):
    target = CountingSim()
    orbit = runtime(target)
    id = open_incident(orbit)
    pending = orbit.investigate(id)
    pending["actions"][0]["parameters"]["service"] = "payments"
    orbit.store.update(id, actions=pending["actions"])
    with client_factory(orbit) as client:
        response = client.post(f"/api/incidents/{id}/remediation/approve", json=dict(approved=True, action_id="A1"))
        assert response.status_code == 409
    assert orbit.graph.get_state(config(id)).values["approval"] is None
    assert orbit.store.get(id)["approvals"] == [] and target.executions == []


@pytest.mark.parametrize("audit_committed", [False, True])
def test_partial_recovery_record_preserves_original_resolution_time(runtime, monkeypatch, audit_committed):
    target = CountingSim("memory_leak")
    original = runtime(target)
    id = open_incident(original)
    audit = original.store.audit

    def fail_memory_audit(**event):
        if event.get("agent") == "memory":
            if audit_committed:
                audit(**event)
            raise RuntimeError("restart after recovery saved")
        return audit(**event)

    with monkeypatch.context() as patch:
        patch.setattr(original.store, "audit", fail_memory_audit)
        with pytest.raises(RuntimeError, match="restart after recovery saved"):
            original.investigate(id)
    saved = original.store.get(id)
    close(original)
    target.wait(300)

    recovered = runtime(target)
    final = recovered.investigate(id)
    assert final["status"] == "CLOSED"
    assert final["resolved_at"] == saved["resolved_at"] and final["mttr_s"] == saved["mttr_s"]
    assert len(target.executions) == 1
    events = [json.loads(line)["event"] for line in recovered.store.audit_log]
    assert sum(e.get("agent") == "memory" for e in events) == 1
