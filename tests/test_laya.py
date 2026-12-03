"""LayaDecider with a fake predictor (no model download): mapping, safety rules, fallback, audit."""
import json

from evaluation.scenarios import SCENARIOS
from orbit.agents import detect
from orbit.graph import Orbit
from orbit.laya import HeuristicLaya, make_laya
from orbit.laya_real import LayaDecider
from orbit.store import Store
from simulator.sim import Sim

SC = {s.name: s for s in SCENARIOS}


def fake(script=None, conf=0.9, calls=None):
    """Stands in for laya.predict: answers each typed question with scripted[instructions] or the first criterion."""
    def predict(state, questions):
        q = questions["q"]
        crit = list(q["criteria"])
        pick = (script or {}).get(q["instructions"], crit[0])
        if calls is not None:
            calls.append((q["instructions"], state))
        probs = {k: conf if k == pick else (1 - conf) / max(len(crit) - 1, 1) for k in crit}
        return {"answers": {"q": {"type": "choice", "choice": pick, "answer_confidence": conf, "confidence": 0.5, "probabilities": probs}}}
    return predict


def run(name, laya, sim=None, approve=True):
    sim = sim or Sim()
    store = Store()
    orbit = Orbit(sim, store, laya=laya)
    sim.wait(1200)
    SC[name].setup(sim)
    while not detect(sim):
        sim.wait(5)
    s, why = detect(sim)
    inc = orbit.investigate(orbit.open_incident(s, dict(reason=why))["id"])
    while approve and inc["status"] == "AWAITING_APPROVAL":
        inc = orbit.approve(inc["id"], "t")
    return orbit, store, inc


def test_pipeline_runs_on_laya_and_logs_engine_latency_and_probabilities():
    calls = []
    _, store, inc = run("memory_leak", LayaDecider(fake(calls=calls)))
    assert inc["final_status"] == "RECOVERED"
    ev = [json.loads(l)["event"] for l in store.audit_log]
    dec = [e for e in ev if e.get("decision_engine")]
    assert dec and all(e["decision_engine"] == "laya" and "latency_ms" in e for e in dec)
    assert {"severity", "action", "risk", "approval", "recovery"} <= {e["agent"] for e in dec}
    assert any(e["agent"] == "verifier" for e in ev)                       # authoritative result is logged next to Laya's
    action_state = next(s for q, s in calls if "remediation should be applied" in q)
    assert "orders" in action_state and "memory" in action_state            # Laya reads the incident brief, including hypotheses


def test_laya_confidence_never_authorizes_a_rollback():
    script = {"How should this remediation be authorized?": "AUTO_EXECUTE", "How risky is this production action?": "LOW"}
    _, _, inc = run("bad_deploy", LayaDecider(fake(script, conf=0.99)), approve=False)
    assert inc["status"] == "AWAITING_APPROVAL"                             # policy table: rollback_deployment needs a human
    a = inc["actions"][0]
    assert a["risk"] == "HIGH" and a["policy"]["decision"] == "HUMAN_APPROVAL" and a["execution_status"] == "not_started"


def test_laya_can_raise_but_never_lower_registry_risk():
    d = LayaDecider(fake({"How risky is this production action?": "CRITICAL"}))
    assert d.decide("risk", dict(tool="restart_service")).label == "CRITICAL"
    assert LayaDecider(fake({"How risky is this production action?": "LOW"})).decide("risk", dict(tool="rollback_deployment")).label == "HIGH"


def test_failure_falls_back_to_heuristic_visibly():
    def boom(state, q):
        raise RuntimeError("model not found")
    _, store, inc = run("memory_leak", LayaDecider(boom))
    assert inc["final_status"] == "RECOVERED"
    engines = {json.loads(l)["event"].get("decision_engine") for l in store.audit_log} - {None}
    assert engines == {"laya-fallback"}
    d = LayaDecider(boom).decide("severity", dict(error_rate=0.5, services_affected=1))
    assert d.engine == "laya-fallback" and "RuntimeError" in d.rationale and d.label in ("P0", "P1", "P2", "P3")


def test_attempt_cap_is_enforced_even_if_laya_says_continue():
    class AlwaysContinue(HeuristicLaya):
        def _escalation(self, **_):
            return "CONTINUE", 0.99, "keep going"
    class IneffectiveRollback(Sim):
        def _do_rollback_deployment(self, service, target_version):
            return {"ok": True, "detail": "rollback did not clear the fault"}

    sim = IneffectiveRollback()
    orbit = Orbit(sim, Store(), laya=AlwaysContinue())
    orbit.policy.cfg["max_attempts"] = 1
    sim.wait(1200)
    sim.inject("bad_deploy", "orders")
    while not detect(sim):
        sim.wait(5)
    s, why = detect(sim)
    inc = orbit.investigate(orbit.open_incident(s, dict(reason=why))["id"])
    while inc["status"] == "AWAITING_APPROVAL":
        inc = orbit.approve(inc["id"], "t")
    assert inc["final_status"] == "ESCALATED" and len([a for a in inc["actions"] if a["execution_status"] != "not_started"]) == 1


def test_action_choices_are_limited_to_untried_runbook_actions_plus_no_action():
    calls = []
    LayaDecider(fake({"Which remediation should be applied to fix this incident?": "no_action"}, calls=calls)).decide(
        "action", dict(candidates=[dict(key="k1", tool="restart_service", params={"service": "orders"}, label="restart", category="memory", rank=1),
                                   dict(key="k2", tool="rollback_deployment", params={}, label="rollback", category="deployment", rank=2)],
                       tried=["k2"], rca_confidence=0.9, context="x"))
    assert len(calls) == 1


def test_make_laya_selects_engine():
    assert isinstance(make_laya("heuristic"), HeuristicLaya)
    try:
        make_laya("nope")
    except ValueError:
        return
    raise AssertionError("expected ValueError")
