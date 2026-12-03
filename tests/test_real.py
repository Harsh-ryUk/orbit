"""RealTarget parsing/state logic against canned backend responses (no docker needed)."""
from contextlib import ExitStack

import httpx
import pytest

from apps.shop.checkout import CheckoutOccupancy
from orbit.action_evidence import resolve_deployment
from orbit.agents import _error_spans, _span_stats, log_agent, trace_agent
from orbit.real import RealTarget
from orbit.telemetry import normalized_evidence


def target(handler, tmp_path):
    t = RealTarget(state_path=tmp_path / "s.json", compose=False)
    t.http = httpx.Client(transport=httpx.MockTransport(handler))
    return t


def prom(rows):
    return {"status": "success", "data": {"result": [{"metric": m, "value": [0, v]} for m, v in rows]}}


def test_metrics_map_to_orbit_vocabulary_and_drop_nan(tmp_path):
    def h(req):
        q = req.url.params["query"]
        if "shop_redis_up" in q:
            return httpx.Response(200, json=prom([({}, "0")]))
        if q.startswith("(sum by (service)(rate(shop_requests_total{status=\"error\"}"):
            return httpx.Response(200, json=prom([({"service": "orders"}, "0.31"), ({"service": "users"}, "NaN"), ({"service": "external"}, "0.9")]))
        return httpx.Response(200, json=prom([]))
    m = target(h, tmp_path).metrics()
    assert m == {("orders", "error_rate"): 0.31, ("redis", "redis_up"): 0.0}   # NaN dropped, unmonitored service ignored


def test_logs_levels_and_prefix(tmp_path):
    body = {"data": {"result": [{"stream": {"service_name": "orders", "severity_text": "ERROR"},
                                 "values": [["2000000000", "ERROR PoolError: exhausted"], ["1000000000", "WARN slow"]]},
                                {"stream": {"service_name": "users", "severity_text": "WARNING"}, "values": [["3000000000", "plain line"]]}]}}
    L = target(lambda r: httpx.Response(200, json=body), tmp_path).logs(0, 9)
    assert [(l["t"], l["service"], l["level"], l["msg"]) for l in L] == [
        (1.0, "orders", "ERROR", "slow"), (2.0, "orders", "ERROR", "PoolError: exhausted"), (3.0, "users", "WARN", "plain line")]


def span(name, parent, t0, t1, kind, err=None, sid="x"):
    s = {"name": name, "spanId": sid, "startTimeUnixNano": str(int(t0 * 1e9)), "endTimeUnixNano": str(int(t1 * 1e9)),
         "attributes": [{"key": "orbit.kind", "value": {"stringValue": kind}}]}
    if parent:
        s["parentSpanId"] = parent
    if err:
        s["status"] = {"code": 2, "message": err}
    return s


def test_trace_conversion_keeps_root_first_and_cross_service_spans(tmp_path):
    doc = {"batches": [
        {"resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "payments"}}]},
         "scopeSpans": [{"spans": [span("external_api.call", "b", 1.1, 1.2, "external", "503 Service Unavailable", "c")]}]},
        {"resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "orders"}}]},
         "scopeSpans": [{"spans": [span("db.query", "a", 1.02, 1.05, "db", sid="d"), span("POST /orders", None, 1.0, 1.3, "server", "x", "a")]}]}]}
    tr = RealTarget._convert(doc, "orders")
    assert [s["name"] for s in tr["spans"]] == ["POST /orders", "db.query", "external_api.call"]
    assert tr["spans"][2]["service"] == "payments" and tr["spans"][2]["err"] == "503 Service Unavailable" and tr["spans"][1]["err"] is None
    assert round(tr["spans"][0]["dur"], 2) == 0.3 and tr["service"] == "orders" and tr["t"] == 1.0
    assert _span_stats([tr])["external_api.call"]["errs"] == 1          # the trace agent consumes this shape unchanged


def test_rollback_reverts_the_right_change_and_cannot_be_replayed(tmp_path):
    t = target(lambda r: httpx.Response(404), tmp_path)
    t.inject("bad_deploy", "orders")
    t.inject("config_regression", "payments")
    assert t.state["versions"]["orders"] == "v2.8.1" and t.state["configs"]["payments"] == "timeout=0.05"
    t.apply("rollback_deployment", service="orders", target_version="v2.8.0")
    assert t.state["versions"]["orders"] == "v2.8.0" and t.state["configs"]["payments"] == "timeout=0.05"
    with pytest.raises(ValueError):
        t.apply("rollback_deployment", service="orders", target_version="v2.8.0")
    with pytest.raises(ValueError):
        t.apply("rollback_deployment", service="orders", target_version="v9.9.9")


def test_only_allowlisted_services_and_actions(tmp_path):
    t = target(lambda r: httpx.Response(404), tmp_path)
    for bad in (lambda: t.apply("restart_service", service="postgres"), lambda: t.apply("scale_service", service="orders"),
                lambda: t.apply("rm_rf", path="/")):
        with pytest.raises((ValueError, AttributeError)):
            bad()


def test_heal_undoes_a_change_and_ends_flag_faults(tmp_path):
    calls = []
    t = target(lambda r: httpx.Response(200, json={}), tmp_path)
    t.inject("bad_deploy", "orders")
    assert t.state["versions"]["orders"] == "v2.8.1"
    t.heal("bad_deploy", "orders")
    assert t.state["versions"]["orders"] == "v2.8.0" and t.state["changes"][-1]["rolled_back"]
    t._fault = lambda svc, name, on=True: calls.append((svc, name, on))
    t.heal("dependency_down")
    t.heal("db_exhaustion", "users")
    assert calls == [("external", "down", False), ("users", "db_leak", False)]
    try:
        t.heal("nope")
    except ValueError:
        return
    raise AssertionError("expected ValueError")


def test_driver_span_accepts_database_attributes_without_orbit_annotation():
    driver = span("r2d2::Pool::get", "root", 1.1, 1.2, "db", "checkout timeout")
    driver["attributes"] = [{"key": "db.system.name", "value": {"stringValue": "postgresql"}}]
    batch = {"resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "orders"}}]},
             "scopeSpans": [{"spans": [span("HTTP", None, 1, 2, "server", sid="root"), driver]}]}
    converted = RealTarget._convert({"batches": [batch]}, "orders")["spans"][1]
    assert (converted["kind"], converted["service"], converted["err"]) == ("db", "orders", "checkout timeout")


def test_service_scoped_retention_is_the_same_from_loki_and_otlp(tmp_path):
    attrs = {"orbit.evidence.kind": "heap.retention", "orbit.evidence.owner": "registry",
             "orbit.evidence.owner_state": "completed", "orbit.evidence.quantity": 4200}
    expected = {"kind": "heap.retention", "owner": "registry", "quantity": 4200}
    metadata = {key.replace(".", "_"): str(value) for key, value in attrs.items()}
    body = {"data": {"result": [{"stream": {"service_name": "orders", "severity_text": "ERROR"},
                                 "values": [["100000000000", "ERROR memory budget exceeded", metadata]]}]}}
    real = target(lambda r: httpx.Response(200, json=body if int(r.url.params["end"]) >= 100 * 10**9 else
                                               {"data": {"result": []}}), tmp_path)
    real.now = lambda: 110
    group, = log_agent(real, 100)
    assert (group["service"], group["is_new"], group["evidence"]) == ("orders", True, expected)

    child = span("heap.inspect", "root", 1.1, 1.2, "internal", "memory budget exceeded")
    child["attributes"] += [{"key": key, "value": {"intValue" if isinstance(val, int) else "stringValue": str(val)}}
                            for key, val in attrs.items()]
    batch = {"resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "payments"}}]},
             "scopeSpans": [{"spans": [child]}]}
    converted = RealTarget._convert({"batches": [batch]}, "orders")
    assert _error_spans(_span_stats([converted], "orders"), "orders") == []
    error, = _error_spans(_span_stats([converted], "payments"), "payments")
    assert (error["service"], error["evidence"]) == ("payments", expected)


@pytest.mark.parametrize("field, value", [("owner", "unresolved"), ("owner_state", "running"),
                                          ("quantity", True), ("quantity", "0"), ("quantity", "2.5")])
def test_malformed_retention_cannot_become_causal_evidence(field, value):
    attrs = {"orbit.evidence.kind": "db.retention", "orbit.evidence.owner": "registry",
             "orbit.evidence.owner_state": "completed", "orbit.evidence.quantity": 5}
    attrs[f"orbit.evidence.{field}"] = value
    assert normalized_evidence(attrs) is None


def test_checkout_occupancy_counts_only_overlap_with_the_wait():
    now = 0
    occupancy = CheckoutOccupancy(clock=lambda: now)
    with ExitStack() as stack:
        for _ in range(3):
            stack.enter_context(occupancy.holding())
        now = 10  # older connection time must not count
        start = occupancy.snapshot()
        now = 10.5
        stack.enter_context(occupancy.holding())
        now = 11
        assert occupancy.during(start, 4) == (1000, 88)
    now = 12
    assert occupancy.during(start, 4) == (2000, 44)


def test_rollback_uses_distinct_local_checkout_evidence_outside_the_general_trace_sample(tmp_path):
    proof = {"orbit.evidence.kind": "release.checkout", "orbit.evidence.release": "v2.8.1",
             "orbit.evidence.operation": "OrderRepository.fetch_batch", "orbit.evidence.held_pct": 94,
             "orbit.evidence.wait_ms": 1010}
    checkout = span("db.pool.acquire", "root", 21, 22, "db", "checkout timed out")
    checkout["attributes"] += [{"key": k, "value": {"stringValue": str(v)}} for k, v in proof.items()]
    checkout_ok = {key: value for key, value in checkout.items() if key != "status"}

    def batch(service, *spans):
        return {"resource": {"attributes": [{"key": "service.name", "value": {"stringValue": service}}]},
                "scopeSpans": [{"spans": spans}]}

    ordinary = batch("orders", span("POST /orders", None, 20, 20.1, "server", sid="root"))
    docs = {"general": ordinary, "first": batch("orders", checkout), "second": batch("orders", checkout),
            "foreign": batch("payments", checkout), "healthy": batch("orders", checkout_ok)}
    fetched = []

    def handle(request):
        if request.url.path == "/api/search":
            ids = ("first", "first", "second", "foreign", "healthy") if "release.checkout" in request.url.params["q"] else ("general",)
            return httpx.Response(200, json={"traces": [{"traceID": tid} for tid in ids]})
        tid = request.url.path.split("/")[-1]
        fetched.append(tid)
        return httpx.Response(200, json={"batches": [docs[tid]]})

    real = target(handle, tmp_path)
    real.now = lambda: 200
    change = {"service": "orders", "kind": "deploy", "ref": "v2.8.1", "delta_s": 20}
    summary = trace_agent(real, "orders", 100, [change])
    assert fetched.count("first") == 1
    assert summary["error_spans"] == []
    assert summary["release_checkouts"] == [{"release": "v2.8.1", "operation": "OrderRepository.fetch_batch", "count": 2}]
    assert resolve_deployment([change], [], "orders", summary)[0] == change
    assert resolve_deployment([{**change, "ref": "v2.8.2"}], [], "orders", summary)[0] is None
    assert resolve_deployment([change], [], "payments", summary)[0] is None
    conflicting = {"service": "orders", "template": "primary unavailable", "is_new": True}
    assert resolve_deployment([change], [conflicting], "orders", summary)[0] is None
    docs["second"] = docs["healthy"]
    assert trace_agent(real, "orders", 100, [change])["release_checkouts"] == []


def test_older_rollback_retires_superseded_releases_and_preserves_config(tmp_path):
    t = target(lambda r: httpx.Response(404), tmp_path)
    original = t.state["versions"]["orders"]
    t._change("orders", "deploy", "v3.2-bad")
    t._change("orders", "config", "timeout=2.0")
    t._change("orders", "deploy", "v3.3-assets")
    t.apply("rollback_deployment", service="orders", target_version=original)
    assert t.state["versions"]["orders"] == original
    assert t.state["configs"]["orders"] == "timeout=2.0"
    assert [(c["kind"], c["rolled_back"]) for c in t.changes()] == [
        ("deploy", True), ("config", False), ("deploy", True),
    ]
