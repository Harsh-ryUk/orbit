"""Fault ownership must be established before choosing the service to remediate."""
from copy import deepcopy
import json

import pytest

from evaluation.attribution_benchmark import Cascade, TraceTarget, anomaly, span
from orbit.agents import fault_service, trace_agent
from orbit.graph import Orbit
from orbit.hypothesis import generate, test_all as score_hypotheses
from orbit.store import Store
from simulator.sim import Sim


def test_same_named_spans_and_new_operations_stay_with_their_service():
    target = TraceTarget()
    orders = trace_agent(target, "orders", 50)
    payments = trace_agent(target, "payments", 50)
    assert orders["bottleneck"]["name"] == "payments.call"
    assert orders["new_ops"] == []
    assert not any(e["kind"] == "db" for e in orders["error_spans"])
    assert payments["bottleneck"]["name"] == "db.pool.acquire"
    assert payments["bottleneck"]["delta"] == pytest.approx(1.69)
    assert payments["new_ops"] == ["new_repository.fetch"]
    assert payments["path"] == ["POST /payments", "db.pool.acquire"]
    assert {e["service"] for e in payments["error_spans"]} == {"payments"}


def test_only_an_unambiguous_corroborated_downstream_failure_changes_focus():
    summary = trace_agent(TraceTarget(), "orders", 50)
    assert fault_service("orders", [], summary) == "orders"
    anomalies = [anomaly("payments", "db_pool")]
    assert fault_service("orders", anomalies, summary) == "payments"
    # A slow/erroring outbound client alone does not identify who should be restarted.
    without_resource_error = deepcopy(summary)
    without_resource_error["downstream_failures"] = []
    assert fault_service("orders", anomalies, without_resource_error) == "orders"
    ambiguous = deepcopy(summary)
    ambiguous["downstream_failures"].append(dict(service="users", kind="db", name="db.pool.acquire"))
    assert fault_service("orders", anomalies + [anomaly("users", "db_pool")], ambiguous) == "orders"
    local = deepcopy(summary)
    local["error_spans"].append(dict(service="orders", kind="db", name="db.pool.acquire"))
    assert fault_service("orders", anomalies + [anomaly("orders", "db_pool")], local) == "orders"


def test_unmonitored_provider_and_unattributed_spans_do_not_redirect_actions():
    summary = dict(error_spans=[], downstream_failures=[dict(service="provider", kind="external")])
    assert fault_service("orders", [anomaly("payments", "dep_error_rate")], summary) == "orders"

    class Partial(TraceTarget):
        def traces(self, *args):
            return [dict(service="orders", spans=[span("?", "db.pool.acquire", "db", 2.0, "timeout")])]

    assert trace_agent(Partial(), "orders", 50) is None


def test_service_filtered_traces_cannot_label_an_upstream_caller_as_downstream():
    class CallerFault(TraceTarget):
        def traces(self, *args):
            trace = super().traces(*args)[0]
            trace["spans"][1]["err"] = "caller pool failed"
            return [trace]

    summary = trace_agent(CallerFault(), "payments", 50)
    assert summary["downstream_failures"] == []
    assert fault_service("payments", [anomaly("orders", "db_pool")], summary) == "payments"


def test_other_services_cannot_supply_log_or_trace_corroboration():
    anomalies = [anomaly("orders", "db_pool"), anomaly("users", "memory")]
    changes = [dict(service="users", kind="config", ref="timeout=1s", delta_s=0)]
    hypotheses = generate(anomalies, changes, service="orders")
    assert not {"memory", "configuration"} & {h["category"] for h in hypotheses}
    foreign = [dict(service="users", template="pool exhausted heap outofmemory timeout=1s", count=10)]
    clean = score_hypotheses(deepcopy(hypotheses), "orders", anomalies, changes)
    contaminated = score_hypotheses(deepcopy(hypotheses), "orders", anomalies, changes, foreign,
                                    trace_agent(TraceTarget(), "payments", 50))
    assert [(h["category"], h["score"]) for h in contaminated] == [(h["category"], h["score"]) for h in clean]
    own = [dict(service="orders", template="pool exhausted", count=10)]
    supported = score_hypotheses(deepcopy(hypotheses), "orders", anomalies, changes, own)
    assert next(h["score"] for h in supported if h["category"] == "database") > next(h["score"] for h in clean if h["category"] == "database")


def test_other_services_incident_memory_cannot_corroborate_a_diagnosis(confirmed_pool_fault):
    target = Sim(seed_time=1000)
    target.wait(1200)
    target.inject(confirmed_pool_fault, "orders")
    target.wait(120)
    store = Store()
    store.remember("foreign", dict(incident_id="foreign", service="users", symptoms=["error_rate", "p95_latency", "db_pool"],
                                   category="deployment", remediation="rollback_deployment", result="RECOVERED"))
    orbit = Orbit(target, store)
    try:
        result = orbit.investigate(orbit.open_incident("orders", dict(reason="pool pressure"))["id"])
        assert result["final_status"] == "RECOVERED"
        assert not any(e["source"] == "memory" for e in result["evidence"])
    finally:
        orbit.close()


@pytest.mark.parametrize("fault,expected", [("db_exhaustion", "database"), ("bad_deploy", "deployment")])
def test_caller_incident_remediates_the_downstream_owner_and_preserves_approvals(fault, expected, confirmed_pool_fault):
    target = Cascade(seed_time=1000)
    target.wait(1200)
    target.inject(confirmed_pool_fault if fault == "db_exhaustion" else fault, "payments")
    target.wait(120)
    orbit = Orbit(target, Store())
    try:
        pending = orbit.investigate(orbit.open_incident("orders", dict(reason="caller fails"))["id"])
        assert pending["service"] == "orders" and pending["focus_service"] == "payments"
        assert pending["rca"]["category"] == expected
        assert all(a["parameters"]["service"] == "payments" for a in pending["actions"])
        if fault == "bad_deploy":
            assert pending["status"] == "AWAITING_APPROVAL"
            assert pending["actions"][0]["execution_status"] == "not_started"
            final = orbit.approve(pending["id"], "test-approver")
        else:
            final = pending
        assert final["final_status"] == "RECOVERED"
        events = [json.loads(line)["event"] for line in orbit.store.audit_log]
        assert any(e.get("agent") == "attribution" and e["decision"] == "payments" for e in events)
        assert orbit.store.audit_ok()
        assert orbit.store.similar("payments", {"error_rate", "db_pool"})[0]["service"] == "payments"
    finally:
        orbit.close()
