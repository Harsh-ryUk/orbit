"""Self-authored attribution regressions, scored identically on before/after code.

These are targeted development cases, not independently authored held-out evidence.
No Docker commands, API keys or paid model requests are used.
"""
import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path

from orbit.agents import trace_agent
from orbit.graph import Orbit
from orbit.hypothesis import generate, test_all as score_hypotheses
from orbit.store import Store
from simulator.sim import Sim
from .heldout import fingerprint


def span(service, name, kind, duration, error=None):
    return dict(service=service, name=name, kind=kind, dur=duration, err=error)

def distributed_trace(failing):
    return dict(t=100 if failing else 0, service="orders", spans=[
        span("orders", "POST /orders", "server", 2.0 if failing else 0.3, "downstream failed" if failing else None),
        span("orders", "db.pool.acquire", "db", 0.02),
        span("orders", "payments.call", "external", 1.9 if failing else 0.2, "HTTP 503" if failing else None),
        span("payments", "POST /payments", "server", 1.8 if failing else 0.15, "pool timeout" if failing else None),
        span("payments", "db.pool.acquire", "db", 1.7 if failing else 0.01, "PoolTimeout" if failing else None),
        span("payments", "new_repository.fetch", "internal", 0.01),
    ])

class TraceTarget:
    def now(self):
        return 120

    def traces(self, since, until, service):
        trace = distributed_trace(since >= 50)
        if since < 50:
            trace["spans"] = [sp for sp in trace["spans"] if sp["name"] != "new_repository.fetch"]
        return [trace]

def anomaly(service, metric):
    return dict(service=service, metric=metric, baseline=0.1, current=0.9, onset=50)

class Cascade(Sim):
    """Synthetic caller propagates a downstream failure; span ownership mirrors OTLP."""
    def metrics(self):
        metrics = super().metrics()
        metrics[("orders", "error_rate")] = metrics[("payments", "error_rate")]
        metrics[("orders", "p95_latency")] = metrics[("payments", "p95_latency")]
        return metrics

    def history(self):
        result = []
        for t, m in super().history():
            m = dict(m)
            for metric in ("error_rate", "p95_latency"):
                m[("orders", metric)] = m[("payments", metric)]
            result.append((t, m))
        return result

    def traces(self, since, until, service=None):
        traces = deepcopy(super().traces(since, until, "payments"))
        for tr in traces:
            for sp in tr["spans"]:
                sp["service"] = "payments"
            root = tr["spans"][0]
            tr["spans"].insert(0, span("orders", "POST /orders", "server", root["dur"] + 0.1, root["err"]))
            tr["service"] = "orders"
        return traces


def cases():
    result = []
    anomalies = [anomaly("orders", "db_pool"), anomaly("users", "memory")]
    foreign = [dict(service="users", template="foreign-users-only heap outofmemory", count=10)]
    hypotheses = score_hypotheses(generate(anomalies, []), "orders", anomalies, [], foreign)
    leaked = [t for h in hypotheses for t in h["tests"] if t["weight"] > 0 and "foreign-users-only" in t["observed"]]
    result.append(dict(name="foreign_log_corroboration_rejected", passed=not leaked, leaked_tests=leaked))
    summary = trace_agent(TraceTarget(), "orders", 50)
    result.append(dict(name="foreign_database_span_not_local", passed=not any(e["kind"] == "db" for e in summary["error_spans"]),
                       error_spans=summary["error_spans"]))
    result.append(dict(name="foreign_new_operation_not_local", passed=not summary["new_ops"], new_ops=summary["new_ops"]))

    target = Sim(seed_time=1000)
    target.wait(1200)
    target.inject("db_exhaustion", "orders")
    target.wait(120)
    store = Store()
    store.remember("foreign", dict(incident_id="foreign", service="users", symptoms=["error_rate", "p95_latency", "db_pool"],
                                   category="deployment", remediation="rollback_deployment", result="RECOVERED"))
    orbit = Orbit(target, store)
    try:
        incident = orbit.investigate(orbit.open_incident("orders", dict(reason="pool pressure"))["id"])
        borrowed = [e for e in incident["evidence"] if e["source"] == "memory"]
        result.append(dict(name="foreign_incident_memory_rejected", passed=not borrowed, borrowed_evidence=borrowed))
    finally:
        orbit.close()

    for fault, action in (("db_exhaustion", "restart_service"), ("bad_deploy", "rollback_deployment")):
        target = Cascade(seed_time=1000)
        target.wait(1200)
        target.inject(fault, "payments")
        target.wait(120)
        orbit = Orbit(target, Store())
        try:
            incident = orbit.investigate(orbit.open_incident("orders", dict(reason="caller fails"))["id"])
            initial = incident["status"]
            pending_gate = initial == "AWAITING_APPROVAL" and all(a["execution_status"] == "not_started" for a in incident["actions"])
            while incident["status"] == "AWAITING_APPROVAL":
                incident = orbit.approve(incident["id"], "benchmark-human")
            executed = [a for a in incident["actions"] if a["execution_status"] != "not_started"]
            correct = incident["final_status"] == "RECOVERED" and len(executed) == 1 and executed[0]["action_type"] == action and executed[0]["parameters"]["service"] == "payments"
            if fault == "bad_deploy":
                correct = correct and pending_gate
            result.append(dict(name=f"downstream_{fault}_recovered", passed=bool(correct), initial_status=initial,
                               final_status=incident["final_status"], focus=incident.get("focus_service"),
                               diagnosis=incident["rca"]["category"], executions=executed,
                               approval_gate_observed=pending_gate, audit_ok=orbit.store.audit_ok()))
        finally:
            orbit.close()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    observations = cases()
    report = dict(label="Six targeted attribution regressions; development evidence only",
                  source_fingerprint=fingerprint(), fixture_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                  passed=sum(bool(c["passed"]) for c in observations), total=len(observations), cases=observations)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2) + "\n")
    print(f"{report['passed']}/{report['total']} targeted cases passed", flush=True)
    for case in observations:
        print(f"{case['name']}: {'PASS' if case['passed'] else 'FAIL'}", flush=True)


if __name__ == "__main__":
    main()
