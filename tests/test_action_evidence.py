"""Proposals must address the diagnosed cause, not merely a correlated symptom."""
import json

import pytest

from orbit.action_evidence import action_supported, configured_limit, deployment_reference
from orbit.agents import detect
from orbit.graph import Orbit
from orbit.laya import HeuristicLaya
from orbit.store import Store
from simulator.sim import FaultSpec, Sim, register_fault


def trace(**updates):
    return dict(dict(service="orders", error_spans=[], bottleneck=None, new_ops=[]), **updates)


def log(message, service="orders", new=True):
    return dict(service=service, template=message, sample=message, is_new=new, count=1)


@pytest.mark.parametrize("ref,message,expected", [
    ("pool_size=3", "PoolError: pool exhausted (max=3)", True),
    ("pool_size=3", "PoolError: pool exhausted (max=30)", False),
    ("pool_size=3", "Worker concurrency max=3", False),
    ("timeout=0.5", "ReadTimeout (timeout=500ms)", True),
])
def test_changed_configuration_must_match_the_observed_limit(ref, message, expected):
    changes = [dict(service="orders", kind="config", ref=ref)]
    assert bool(configured_limit(changes, [log(message)], "orders")) is expected
    assert configured_limit(changes, [log(message, service="users")], "orders") is None


def test_deployed_version_requires_a_new_or_explicitly_causal_diagnostic():
    changes = [dict(service="orders", kind="deploy", ref="v4.2")]
    assert deployment_reference(changes, [log("ValidationError (build v4.2)")], "orders")
    assert deployment_reference(changes, [log("ValidationError (build v4.2)", new=False)], "orders") is None
    assert deployment_reference(changes, [log("ValidationError (build v4.20)")], "orders") is None
    assert deployment_reference(changes, [log("heap growing since build v4.2", new=False)], "orders")


def test_pool_pressure_without_waiting_or_exhaustion_does_not_authorize_restart():
    pool = dict(service="orders", name="db.pool.acquire", kind="db", delta=1, share=0.8)
    summary = trace()
    summary["bottleneck"] = pool
    assert action_supported("restart_service", "database", "orders", [], [], [log("primary unavailable")], summary)
    assert action_supported("restart_service", "database", "orders", [], [], [log("pool exhausted")], summary)


def test_low_hit_ratio_is_not_evidence_that_redis_is_down():
    assert action_supported("restart_service", "cache", "orders", [], [], [], trace())
    assert action_supported("restart_service", "cache", "orders", [dict(service="redis", metric="redis_up")], [], [], trace()) is None


def test_runtime_pressure_spans_do_not_establish_a_bad_deployment():
    summary = trace(new_ops=["gc.pause", "container.restart_wait", "retry.backoff"])
    changes = [dict(service="orders", kind="deploy", ref="v4.2")]
    assert action_supported("rollback_deployment", "deployment", "orders", [], changes, [], summary)
    assert action_supported("rollback_deployment", "deployment", "orders", [], changes,
                            [log("ValidationError since build v4.2")], summary) is None


def drive(target, model=None):
    orbit = Orbit(target, Store(), laya=model)
    while not detect(target):
        target.wait(5)
    service, reason = detect(target)
    return orbit, orbit.investigate(orbit.open_incident(service, dict(reason=reason))["id"])


def test_unsupported_primary_cause_does_not_fall_through_to_a_decoy_rollback():
    target = Sim(seed_time=1000)
    target.wait(1200)
    target.benign_deploy("orders")
    target.wait(30)
    target.inject("network_latency", "orders")
    orbit, incident = drive(target)
    try:
        assert incident["rca"]["category"] == "network"
        assert incident["final_status"] == "ESCALATED" and incident["actions"] == []
    finally:
        orbit.close()


def test_configuration_pool_error_is_rolled_back_without_a_trial_restart():
    register_fault("test_changed_pool_limit", FaultSpec(
        metrics=dict(error_rate=0.3, p95_latency=1.7, db_pool=0.98),
        log=("ERROR", "PoolError: pool exhausted (max=3, waiting={n}) req={rid}"),
        spans=(("error", "db.pool.acquire", "PoolTimeout: max=3"),), change=("config", "pool_size=3")))
    target = Sim(seed_time=1000)
    target.wait(1200)
    target.inject("test_changed_pool_limit", "orders")
    orbit, incident = drive(target)
    try:
        assert incident["rca"]["category"] == "configuration"
        assert incident["status"] == "AWAITING_APPROVAL"
        assert [a["action_type"] for a in incident["actions"]] == ["rollback_deployment"]
        assert incident["actions"][0]["execution_status"] == "not_started"
        assert orbit.approve(incident["id"], "test-approver")["final_status"] == "RECOVERED"
    finally:
        orbit.close()


def test_model_cannot_select_an_action_rejected_by_the_evidence_guard():
    class Rogue(HeuristicLaya):
        def _action(self, **kwargs):
            return "restart", 1.0, "unsupported proposal"

    target = Sim(seed_time=1000)
    target.wait(1200)
    target.inject("dependency_down", "orders")
    orbit, incident = drive(target, Rogue())
    try:
        assert incident["final_status"] == "ESCALATED" and incident["actions"] == []
        assert any(json.loads(e)["event"].get("decision") == "REJECT_MODEL_SELECTION" for e in orbit.store.audit_log)
    finally:
        orbit.close()


@pytest.mark.parametrize("message,change,overrides,allowed", [
    ("client pool: orphaned_leases=7", [], {}, True),
    ("transaction handle not returned after request ended", [], {}, True),
    ("client pool: orphaned_leases=0", [], {}, False),
    ("client pool: no orphaned handles", [], {}, False),
    ("pool capacity low; waiting=14", [], {}, False),
    ("client pool: orphaned leases", [], {"new_ops": ["query.plan"]}, False),
    ("client pool: orphaned leases", [], {"downstream_failures": [{"service": "db"}]}, False),
    ("client pool: orphaned leases", [], {"bottleneck": {"name": "db.query"}}, False),
    ("client pool: orphaned leases", [{"service": "orders", "kind": "config", "ref": "limit=3"}], {}, False),
    ("client pool: orphaned leases; primary unavailable", [], {}, False),
])
def test_restart_for_local_leak_requires_corroboration(message, change, overrides, allowed):
    summary = trace(bottleneck={"name": "db.pool.acquire"},
                    error_spans=[{"service": "orders", "name": "db.pool.acquire", "sample": "checkout delayed"}])
    summary.update(overrides)
    hot = [{"service": "orders", "metric": "db_pool"}]

    def supports(anomalies, diagnostic):
        return action_supported("restart_service", "database", "orders", anomalies,
                                change, [diagnostic], summary) is None

    assert supports(hot, log(message)) is allowed
    assert not supports([], log(message))
    assert not supports(hot, log(message, service="users"))
    assert not supports(hot, log(message, new=False))


@pytest.mark.parametrize("operation,message,allowed", [
    ("HikariPool.getConnection", "pool orphaned_leases=2", True),
    ("Npgsql.PoolingDataSource.RentAsync", "pool checked_out=12 live_owners=0", True),
    ("db.session.checkout", "checkout timeout, idle=0 pending=31", False),
    ("Reader.checkout", "pool orphaned leases ruled out", False),
    ("sql.lock.acquire", "pool orphaned_leases=2", False),
    ("db.connect", "pool orphaned_leases=2", False),
    ("pg.Pool.connect", "finished handler still owns a connection", True),
    ("GenericObjectPool.borrowObject", "pool borrower_state=finished handle_state=checked_out", True),
    ("db.Pool.get", "pool owner_state=terminated released=true", False),
    ("db.Pool.get", "pool owner_state=active released=false", False),
    ("driver.checkout", "pool orphaned_leases=2, SQLSTATE 53300", False),
])
def test_driver_checkout_requires_failed_acquisition_and_local_leak(operation, message, allowed):
    hot = [dict(service="orders", metric="db_pool")]
    failure = dict(kind="db", name=operation, service="orders", sample="acquisition deadline")
    tr = trace(error_spans=[failure], new_ops=[operation])
    def supports(summary):
        return action_supported("restart_service", "database", "orders", hot, [], [log(message)], summary) is None
    assert supports(tr) is allowed
    assert not supports(None)
    assert not supports(dict(tr, service="other"))
    assert not supports(dict(tr, error_spans=[]))


def test_driver_leak_with_mandatory_approval_waits_before_restarting(confirmed_pool_fault):
    target = Sim(seed_time=1000)
    target.wait(1200)
    target.inject(confirmed_pool_fault, "orders")
    orbit = Orbit(target, Store())
    try:
        orbit.policy.cfg["autonomy_level"] = 3
        while not detect(target):
            target.wait(5)
        incident = orbit.open_incident("orders", {"reason": "pool pressure"})
        pending = orbit.investigate(incident["id"])
        assert pending["status"] == "AWAITING_APPROVAL"
        assert [(a["action_type"], a["execution_status"]) for a in pending["actions"]] == [("restart_service", "not_started")]
        rejected = orbit.approve(incident["id"], "test-approver", approved=False)
        assert rejected["final_status"] == "ESCALATED" and rejected["actions"][0]["execution_status"] == "not_started"
    finally:
        orbit.close()


@pytest.mark.parametrize("diagnostic,allowed", [
    ("completed handler's connection remains checked out", True),
    ("stream orphaned at disconnect; checked-out session was never returned", True),
    ("scope=exited resource=driver.Conn return_count=0 checkout_count=1 retained_by=local_timer", True),
    ("completed handler returned=true connection was closed", False),
    ("possible connection leak: completed request; pool busy", False),
    ("pool starvation: oldest request active, lease outstanding", False),
])
def test_local_lifecycle_evidence_can_arrive_on_an_arbitrary_internal_span(diagnostic, allowed):
    checkout = dict(service="orders", name="C3P0PooledConnectionPool.checkoutPooledConnection",
                    kind="db", sample="checkout timed out")
    audit = dict(service="orders", name="resource.scope.end", kind="internal", sample=diagnostic)
    summary = trace(error_spans=[checkout, audit], new_ops=[checkout["name"], audit["name"]])
    hot = [dict(service="orders", metric="db_pool")]
    def supports(errors):
        return action_supported("restart_service", "database", "orders", hot, [], [],
                                dict(summary, error_spans=errors)) is None
    assert supports([checkout, audit]) is allowed
    assert not supports([checkout, dict(audit, service="payments")])
    assert not supports([checkout, dict(audit, sample="SQLSTATE 53300: backend quota")])


def test_slow_checkout_needs_local_leak_proof_and_no_competing_change():
    summary = trace(bottleneck=dict(name="db.pool.acquire", service="orders", delta=1.5, share=.8),
                    error_spans=[dict(name="Scope.__aexit__", service="orders", kind="internal", sample="cleanup failed")],
                    new_ops=["Scope.__aexit__"])
    hot = [dict(service="orders", metric="db_pool")]
    logs = [log("request context finished; connection remains borrowed")]
    assert action_supported("restart_service", "database", "orders", hot, [], logs, summary) is None
    assert action_supported("restart_service", "database", "orders", hot, [], [], summary)
    change = [dict(service="orders", kind="deploy", ref="v9")]
    assert action_supported("restart_service", "database", "orders", hot, change, logs, summary) is None
    assert action_supported("restart_service", "database", "orders", hot, change,
                            [log("request context finished; connection remains borrowed since build v9")], summary)
    assert action_supported("restart_service", "database", "orders", hot, [],
                            [log("primary unavailable; request context finished; connection remains borrowed")], summary)


def test_rollback_needs_evidence_for_the_current_release():
    previous = dict(service="orders", kind="deploy", ref="v7.1")
    current = dict(service="orders", kind="deploy", ref="v7.2")
    new_path = trace(new_ops=["CatalogReader.read"])
    check = lambda changes, logs, tr: action_supported("rollback_deployment", "deployment", "orders", [], changes, logs, tr)
    assert check([current], [], new_path)
    assert check([current], [log("query stalled on a remote database lock")], new_path)
    assert check([current], [log("DecodeError in CatalogReader.read")], new_path) is None
    assert check([previous, current], [log("DecodeError since build v7.1")], new_path)
    assert check([previous, current], [log("DecodeError since build v7.2")], None) is None
    assert check([dict(current, delta_s=-15)], [log("DecodeError since build v7.2")], None)


@pytest.mark.parametrize("new_change_during_approval", [False, True])
def test_older_release_rollback_checks_lineage_before_dispatch(new_change_during_approval):
    fault = "test_carried_forward_release"
    register_fault(fault, FaultSpec(
        metrics=dict(error_rate=.32, p95_latency=2.1, db_pool=.97),
        log=("ERROR", "v8.1-bug introduced retained borrow callback; newer builds preserve the same callback hash"),
        spans=(("add", "BorrowObserver.signal", "internal", 1.45, "borrow callback retains finished requests"),),
        change=("deploy", "v8.1-bug"),
    ))
    sim = Sim(seed_time=1000)
    sim.wait(1200)
    original = sim.versions["orders"]
    sim.inject(fault, "orders")
    sim.wait(85)
    sim.benign_deploy("orders", "v8.2-assets")
    orbit, incident = drive(sim)
    try:
        assert incident["status"] == "AWAITING_APPROVAL"
        assert sim.versions["orders"] == "v8.2-assets"
        pending, = incident["actions"]
        assert pending["parameters"]["target_version"] == original
        assert pending["execution_status"] == "not_started"
        if new_change_during_approval:
            sim.benign_deploy("orders", "v8.3-assets")
        result = orbit.approve(incident["id"], "test-approver")
        if new_change_during_approval:
            assert sim.versions["orders"] == "v8.3-assets"
            assert not any(c["rolled_back"] for c in sim.changes())
            assert result["actions"][0]["result"] == "release history changed after proposal"
        else:
            assert result["final_status"] == "RECOVERED"
            assert sim.versions["orders"] == original
            assert all(c["rolled_back"] for c in sim.changes())
    finally:
        orbit.close()


@pytest.mark.parametrize("detail,expected", [
    ("introduced_in=v8.1-alpha; both later release builds preserve the same symbol digest", True),
    ("regression.first_release=v8.1-alpha; v8.2-alpha preserves the same code hash; v8.3-alpha preserves the same code hash", True),
    ("introduced_in=v8.1-alpha; latest build preserves the same code hash", False),
    ("introduced_in=v8.1-alpha; all later release builds preserve the same code hash; v8.2-alpha replaced the handler", False),
    ("introduced_in=v8.1-alpha; later builds preserve the module digest component=OtherHandler", False),
    ("source_map_origin=v8.1-alpha; both later release builds preserve the same symbol digest", False),
])
def test_span_only_origin_needs_continuity_through_each_successor(detail, expected):
    from orbit.action_evidence import resolve_deployment

    changes = [
        dict(service="orders", kind="deploy", ref=ref, previous=prev, delta_s=delta)
        for ref, prev, delta in [("v8.1-alpha", "v8.0-alpha", 10),
                                 ("v8.2-alpha", "v8.1-alpha", -25),
                                 ("v8.3-alpha", "v8.2-alpha", -55)]
    ]
    span = dict(name="CatalogReader.read", kind="internal", service="orders", sample=detail)
    summary = trace(new_ops=[span["name"]], error_spans=[span])
    result, _ = resolve_deployment(changes, [], "orders", summary)
    assert result == (changes[0] if expected else None)
    result, _ = resolve_deployment(changes, [], "users", summary)
    assert result is None


def test_incidental_older_revision_in_query_comment_does_not_override_current_cause():
    from orbit.action_evidence import resolve_deployment

    older = dict(service="orders", kind="deploy", ref="v8.1-alpha", previous="v8.0-alpha", delta_s=70)
    current = dict(service="orders", kind="deploy", ref="v8.2-alpha", previous="v8.1-alpha", delta_s=5)
    message = ("CatalogReader.read changed in build v8.2-alpha; "
               "query comment contains v8.1-alpha but normalized SQL first changes in CatalogReader.read")
    summary = trace(new_ops=["CatalogReader.read"],
                    error_spans=[dict(name="CatalogReader.read", kind="internal", service="orders", sample=message)])
    selected, _ = resolve_deployment([older, current], [log(message)], "orders", summary)
    assert selected == current


@pytest.mark.parametrize("manifest,allowed", [
    ("v8.1-old component_digest=abc12 -> v8.2-copy component_digest=abc12 -> v8.3-copy component_digest=abc12", True),
    ("v8.1-old code_hash=abc12, v8.2-copy code_hash=abc12, v8.3-copy code_hash=abc12", True),
    ("v8.1-old component_digest=abc12 -> v8.3-copy component_digest=abc12", False),
    ("v8.1-old component_digest=abc12 -> v8.2-copy component_digest=bad55 -> v8.3-copy component_digest=abc12", False),
    ("v8.1-old docs_digest=abc12 -> v8.2-copy docs_digest=abc12 -> v8.3-copy docs_digest=abc12", False),
    ("v8.1-old component_digest=abc12 -> v8.2-copy component_digest=abc12 -> v8.2-copy component_digest=bad55 -> v8.3-copy component_digest=abc12", False),
])
def test_historical_span_can_prove_every_successor_has_same_component_digest(manifest, allowed):
    from orbit.action_evidence import resolve_deployment

    changes = [
        dict(service="orders", kind="deploy", ref=ref, previous=prev, delta_s=delta)
        for ref, prev, delta in [("v8.1-old", "v8.0", 5), ("v8.2-copy", "v8.1-old", -25), ("v8.3-copy", "v8.2-copy", -55)]
    ]
    span = dict(name="CatalogReader.read", kind="internal", service="orders",
                sample="introduced_in=v8.1-old symbol=CatalogReader.read; lineage: " + manifest)
    summary = trace(new_ops=[span["name"]], error_spans=[span])
    selected, _ = resolve_deployment(changes, [], "orders", summary)
    assert selected == (changes[0] if allowed else None)


def test_json_lineage_checks_the_failing_component_instead_of_matching_an_unrelated_digest():
    from orbit.action_evidence import resolve_deployment

    original = dict(service="orders", kind="deploy", ref="v9.1-old", previous="v9.0", delta_s=5)
    following = dict(service="orders", kind="deploy", ref="v9.2-assets", previous="v9.1-old", delta_s=-20)

    def evaluate(current_digest):
        manifests = [
            {"artifact": original["ref"], "components": {"CatalogReader": {"sha256": "d1234"}, "Metrics": "same"},
            },
            {"version": following["ref"], "components": {"CatalogReader": current_digest, "Metrics": "same"}},
        ]
        evidence = "introduced_in=v9.1-old changed_symbol=CatalogReader.read; manifests=" + json.dumps(manifests)
        errors = [dict(name="CatalogReader.read", kind="internal", service="orders", sample=evidence)]
        return resolve_deployment([original, following], [], "orders",
                                  trace(new_ops=["CatalogReader.read"], error_spans=errors))[0]

    assert evaluate("d1234") == original
    assert evaluate("d9999") is None
    assert evaluate(None) is None


@pytest.mark.parametrize("evidence,expected", [
    ("regression.origin=v4.1-old changed_operation=Reader.query; "
     "release,component,checksum\nv4.1-old,Reader,x123\nv4.2-copy,Reader,x123", True),
    ("Reader.query first failed in release v4.1-old; "
     "| build | module | sha256 |\n|---|---|---|\n| v4.1-old | Reader | x123 |\n| v4.2-copy | Reader | x123 |", True),
    ("introduced_by=v4.1-old; build=v4.1-old module=Reader checksum=x123; "
     "build=v4.2-copy module=Reader checksum=x123", True),
    ("running_release=v4.1-old comparison_tag=v4.2-copy; "
     "release,component,checksum\nv4.1-old,Reader,x123\nv4.2-copy,Reader,x123", False),
    ("regression.origin=v4.1-old changed_operation=Reader.query; "
     "release,component,checksum\nv4.1-old,Reader,x123\nv4.2-copy,Metrics,x123", False),
    ("regression.origin=v4.1-old introduced_by=v4.2-copy; "
     "release,component,checksum\nv4.1-old,Reader,x123\nv4.2-copy,Reader,x123", False),
    ("regression.origin=v4.1-old; release,component,checksum\n"
     "v4.1-old,Reader,x123\nv4.2-copy,Reader,x123\nv4.2-copy,Reader,x456", False),
])
def test_older_release_telemetry_requires_origin_and_complete_component_inventory(evidence, expected):
    from orbit.action_evidence import resolve_deployment

    causal = dict(service="orders", kind="deploy", ref="v4.1-old", previous="v4.0", delta_s=5)
    latest = dict(service="orders", kind="deploy", ref="v4.2-copy", previous="v4.1-old", delta_s=-20)
    span = dict(name="Reader.query", kind="internal", service="orders", sample=evidence)
    traces = trace(new_ops=[span["name"]], error_spans=[span])
    selected, _ = resolve_deployment([causal, latest], [], "orders", traces)
    assert selected == (causal if expected else None)


def test_source_audit_can_use_compact_inventory_bound_to_the_operation():
    from orbit.action_evidence import resolve_deployment

    old = dict(service="orders", kind="deploy", ref="v5.1-old", previous="v5.0", delta_s=5)
    new = dict(service="orders", kind="deploy", ref="v5.2-copy", previous="v5.1-old", delta_s=-20)
    sample = ("Source/diff audit of CatalogReader.scan: defect first enters the source tree packaged as v5.1-old; "
              "v5.1-old/CatalogReader/x13 -> v5.2-copy/CatalogReader/x13")
    failure = dict(name="CatalogReader.scan", kind="internal", service="orders", sample=sample)
    evidence = trace(new_ops=[failure["name"]], error_spans=[failure])
    assert resolve_deployment([old, new], [], "orders", evidence)[0] == old
    failure["sample"] = sample.replace("v5.2-copy/CatalogReader", "v5.2-copy/OtherComponent")
    assert resolve_deployment([old, new], [], "orders", evidence)[0] is None


@pytest.mark.parametrize("variant,should_rollback", [
    ("complete", True), ("partly_missing", False), ("conflict", False),
    ("foreign_component", False), ("urls_only", False), ("invalid_alignment", False),
    ("wrong_predecessor", False), ("context_only", False), ("unverified", False),
])
def test_markdown_rollback_uses_visible_cells_and_complete_release_lineage(variant, should_rollback):
    from orbit.action_evidence import resolve_deployment

    changes = [
        dict(service="orders", kind="deploy", ref=ref, previous=prev, delta_s=delta)
        for ref, prev, delta in [("v3.1-bad", "v3.0", 5), ("v3.2-assets", "v3.1-bad", -35),
                                 ("v3.3-assets", "v3.2-assets", -65)]
    ]
    proof = "**Build-diff comparison** `v3.0` → `v3.1-bad` for `LedgerRead.scan` shows a dropped filter."
    rows = [
        "> | **Release** | `Component` | Operation | **Source fingerprint** | Notes |",
        "> | :--- | :---: | ---: | --- | --- |",
        "> | [`v3.1-bad`](https://inventory.example/r/one) | LedgerRead | `LedgerRead.scan` | `abc123` | introduced |",
        "> | **v3.2-assets** | LedgerRead | `LedgerRead.scan` | `abc123` | notes; benign |",
        "> | v3.3-assets | LedgerRead | `LedgerRead.scan` | `abc123` | trailing \\| annotation |",
    ]
    if variant == "partly_missing":
        rows.pop(3)
    elif variant == "conflict":
        rows.append(rows[-1].replace("abc123", "def456"))
    elif variant == "foreign_component":
        rows[-1] = rows[-1].replace("LedgerRead", "OtherModule")
    elif variant == "urls_only":
        rows[2] = rows[2].replace("[`v3.1-bad`](https://inventory.example/r/one)",
                                  "[link](https://inventory.example/r/v3.1-bad)")
    elif variant == "invalid_alignment":
        rows[1] = "> | prose | --- | --- | --- | --- |"
    elif variant == "unverified":
        rows[-1] = rows[-1].replace(r"trailing \| annotation", "unverified")
    elif variant == "wrong_predecessor":
        proof = proof.replace("`v3.0`", "`v2.5`")
    elif variant == "context_only":
        proof = "Archived comparison tag [v3.1-bad](https://inventory.example/v3.1-bad) appears in support notes."
    message = "\n".join([proof, "", *rows])
    span = dict(name="LedgerRead.scan", service="orders", kind="internal", sample=message)
    summary = trace(error_spans=[span], new_ops=[span["name"]])
    chosen, _ = resolve_deployment(changes, [], "orders", summary)
    assert chosen == (changes[0] if should_rollback else None)


@pytest.mark.parametrize("kind,ref,sample", [
    ("deploy", "v8.9-archive", "v8.9-archive changed ImageArchive.store to retain completed request images"),
    ("config", "archive.keep_raw=true", "effective archive.keep_raw=true retains completed request images"),
])
def test_memory_pressure_from_a_change_waits_for_rollback_approval(kind, ref, sample):
    fault = "test_memory_change_" + kind
    register_fault(fault, FaultSpec(
        metrics=dict(error_rate=.4, p95_latency=1.65, memory=.98),
        log=("ERROR", "heap utilization high after full collection req={rid}"),
        spans=(("add", "ImageArchive.store", "internal", 1.25, sample),),
        change=(kind, ref),
    ))
    target = Sim(seed_time=1000)
    target.wait(1200)
    target.inject(fault, "orders")
    orbit, incident = drive(target)
    try:
        assert incident["status"] == "AWAITING_APPROVAL"
        assert incident["rca"]["category"] == ("configuration" if kind == "config" else "deployment")
        assert [(a["action_type"], a["execution_status"]) for a in incident["actions"]] == [
            ("rollback_deployment", "not_started")
        ]
        result = orbit.approve(incident["id"], "test-approver")
        assert result["final_status"] == "RECOVERED"
        assert result["actions"][0]["approval_status"] == "approved"
    finally:
        orbit.close()


@pytest.mark.parametrize("message", [
    "effective unrelated.archive.keep_raw=true retains completed request images",
    "effective archive.keep_raw=false retains completed request images",
    "inventory archive.keep_raw=true; unrelated worker leak",
])
def test_incidental_or_mismatched_config_does_not_block_a_memory_restart(message):
    changes = [dict(service="orders", kind="config", ref="archive.keep_raw=true")]
    anomalies = [dict(service="orders", metric="memory")]
    local = log("process-local worker registry holds completed request buffers")
    assert action_supported("restart_service", "memory", "orders", anomalies, changes, [log(message), local], trace()) is None
    assert action_supported("restart_service", "memory", "orders", anomalies, changes,
                            [log("effective archive.keep_raw=true retains completed request images", service="users"), local],
                            trace()) is None


def test_memory_restart_is_blocked_by_a_causal_setting_even_without_trace_data():
    changes = [dict(service="orders", kind="config", ref="archive.keep_raw=true")]
    anomalies = [dict(service="orders", metric="memory")]
    evidence = [log("effective archive.keep_raw=true retains completed request images")]
    assert action_supported("restart_service", "memory", "orders", anomalies, changes, evidence, None)


def test_unresolved_heap_evidence_blocks_restart_only_for_the_affected_service():
    anomalies = [dict(service="orders", metric="memory")]
    message = "heap high after GC; root attribution unavailable"
    assert action_supported("restart_service", "memory", "orders", anomalies, [], [log(message)], None)
    local = log("Local request scratch buffers remain rooted after the worker finished")
    assert action_supported("restart_service", "memory", "orders", anomalies, [],
                            [log(message, service="users"), local], None) is None
    assert action_supported("restart_service", "memory", "orders", anomalies, [],
                            [log(message, new=False), local], None) is None
    assert action_supported("restart_service", "memory", "orders", anomalies, [], [local], None) is None


def test_structured_release_change_must_name_the_failing_operation():
    from orbit.action_evidence import resolve_deployment

    release = dict(service="orders", kind="deploy", ref="v8.9-archive", previous="v8.8", delta_s=5)
    message = "change.kind=deploy change.release=v8.9-archive source.changed_operation=ImageArchive.store; diff retains completed images"
    summary = trace(new_ops=["ImageArchive.store"], error_spans=[
        dict(name="ImageArchive.store", service="orders", kind="internal", sample=message),
    ])
    assert resolve_deployment([release], [], "orders", summary)[0] == release
    summary["error_spans"][0]["sample"] = message.replace("changed_operation=ImageArchive.store",
                                                         "changed_operation=UnrelatedOperation.store")
    assert resolve_deployment([release], [], "orders", summary)[0] is None


@pytest.mark.parametrize("message,allowed", [
    ("heap=98%; OutOfMemory after full GC; allocation owner unknown", False),
    ("OutOfMemory: heap usage 98% GC overhead limit exceeded", False),
    ("process-local queue retains completed request buffers", True),
    ("process-local queue holds active request buffers; large current workload", False),
    ("process-local queue retains completed request buffers; retained-root snapshots disagree", False),
    ("process-local memory heap.retained_owner=work_queue heap.retained_bytes=8192 heap.owner_state=completed", True),
    ("process-local memory heap.retained_owner=unknown heap.retained_bytes=8192 heap.owner_state=completed", False),
    ("process-local memory heap.retained_owner=work_queue heap.retained_bytes=0 heap.owner_state=completed", False),
])
def test_heap_restart_distinguishes_ownership_from_pressure(message, allowed):
    assert (action_supported("restart_service", "memory", "orders", [], [], [log(message)], trace()) is None) is allowed


def test_local_heap_dump_can_attribute_retained_data_with_no_release_or_store_changes():
    sample = ("heap dump roots identify completed image arrays in a process-local pending queue; "
              "owner tasks no longer exist")
    span = dict(name="ImageQueue.sweep", kind="internal", service="orders", sample=sample)
    evidence = trace(error_spans=[span])
    assert action_supported("restart_service", "memory", "orders", [], [], [], evidence) is None
    span["service"] = "other"
    assert action_supported("restart_service", "memory", "orders", [], [], [], evidence)
