"""Run every scenario through ORBIT and report measured accuracy. `python -m evaluation.run`"""
import json
import time
from pathlib import Path

from orbit.agents import detect
from orbit.graph import Orbit
from orbit.store import Store
from simulator.sim import Sim
from .scenarios import SCENARIOS


def run_one(sc, laya=None, blind=False, target=None, warm=1200, poll_max=240, cfg=None):
    """Run one scenario. Default target is a fresh simulator; pass a RealTarget (it is reset first) for the real stack."""
    if target is not None:
        target.reset()
    sim, store = target or Sim(seed=sc.seed, noise=sc.noise), Store()
    if blind:  # ablation: metrics + deployments only
        sim.logs = sim.traces = lambda *a, **k: []
    orbit = Orbit(sim, store, laya=laya)
    orbit.policy.cfg.update(cfg or {})      # policy overrides for experiments
    sim.wait(warm)                          # healthy history for baselines
    t_fault = sim.now()
    sc.setup(sim)
    hit = None
    for _ in range(poll_max):               # poll the detector every 5s
        hit = detect(sim)
        if hit:
            break
        sim.wait(5)
    r = dict(name=sc.name, detected=bool(hit), detector=2, group=sc.group)  # detector 2 = adds the component-down trigger
    if sc.control:   # no fault was injected: the correct outcome is that nothing pages
        r.update(control=True, expected="NO_INCIDENT", final="NO_INCIDENT" if not hit else "FALSE_ALARM", handled=not hit)
        return r
    if not hit:
        return r
    inc = orbit.open_incident(hit[0], dict(reason=hit[1]))
    t0 = time.perf_counter()
    inc = orbit.investigate(inc["id"])
    approvals = 0
    while inc["status"] == "AWAITING_APPROVAL":
        approvals += 1
        inc = orbit.approve(inc["id"], by="eval-human")
    done = [a for a in inc["actions"] if a["execution_status"] != "not_started"]
    cat = (inc["rca"] or {}).get("category")
    cats = sc.categories or ((sc.category,) if sc.category else None)
    recovered = inc["final_status"] == "RECOVERED"
    wrong = [a for a in done if a["action_type"] not in sc.fix]
    first_act = min((a["executed_at"] for a in done), default=None)
    t_end = inc["started_at"] + inc["mttr_s"] if recovered else inc.get("escalated_at")
    # timings, all from the alert (detector trigger) unless named otherwise. Approvals are granted instantly here,
    # so these exclude any real human approval wait.
    r.update(t_fault=t_fault, alert_reason=hit[1], time_to_action_s=first_act and first_act - inc["started_at"],
             time_to_resolution_s=t_end and t_end - inc["started_at"], fault_to_resolution_s=t_end and t_end - t_fault,
             detect_latency_s=inc["started_at"] - t_fault, rca_ok=None if cats is None else cat in cats, rca_conf=(inc["rca"] or {}).get("confidence"),
             service_ok=inc["service"] == sc.service, unassisted=recovered and approvals == 0, expected="ESCALATED" if not sc.fix else "RECOVERED",
             final=inc["final_status"], handled=inc["final_status"] == ("RECOVERED" if sc.fix else "ESCALATED"),
             actions=[a["action_type"] for a in done], n_actions=len(done), n_wrong=len(wrong), approvals=approvals,
             human=bool(approvals) or inc["final_status"] == "ESCALATED", mttr_s=inc.get("mttr_s") if recovered else None,
             investigate_ms=(time.perf_counter() - t0) * 1000, severity=inc["severity"], audit_ok=store.audit_ok(),
             first_action_ok=bool(done) and done[0]["action_type"] in sc.fix, attempts=len(done),
             decisions=[dict(agent=e["agent"], decision=e.get("decision"), conf=e.get("confidence"), ms=e.get("latency_ms"), engine=e.get("decision_engine"))
                        for e in (json.loads(l)["event"] for l in store.audit_log) if e.get("incident_id") == inc["id"] and "latency_ms" in e],
             verifier=[e["decision"] for e in (json.loads(l)["event"] for l in store.audit_log) if e.get("agent") == "verifier"],
             hyps=[dict(category=h["category"], score=h["score"], tests=h["tests"]) for h in inc["hypotheses"]],
             truth=sorted(cats) if cats else ([] if sc.fix else ["unknown"]))
    return r


def summarize(rs):
    n = len(rs)
    det = [r for r in rs if r["detected"]]
    fixable = [r for r in det if r["expected"] == "RECOVERED"]
    acts = sum(r["n_actions"] for r in det)
    mt = [r["mttr_s"] for r in det if r["mttr_s"]]
    return {
        "scenarios": n,
        "detection accuracy": len(det) / n,
        "RCA accuracy": sum(r["rca_ok"] for r in det) / n,
        "handled correctly (recovered or correctly escalated)": sum(r["handled"] for r in det) / n,
        "recovery success (fixable incidents)": sum(r["final"] == "RECOVERED" for r in fixable) / max(len(fixable), 1),
        "recovered with NO human approval (fixable incidents)": sum(bool(r.get("unassisted")) for r in fixable) / max(len(fixable), 1),
        "recovered after a human approval (fixable incidents)": sum(r["final"] == "RECOVERED" and not r.get("unassisted") for r in fixable) / max(len(fixable), 1),
        "remediation accuracy (recovered / actions executed)": sum(r["final"] == "RECOVERED" for r in det) / max(acts, 1),
        "wrong-action rate (actions outside ground-truth fix set)": sum(r["n_wrong"] for r in det) / max(acts, 1),
        "human intervention rate": sum(r["human"] for r in det) / n,
        "mean MTTR, simulated seconds": sum(mt) / len(mt) if mt else None,
        "mean investigation wall time, ms": sum(r["investigate_ms"] for r in det) / max(len(det), 1),
    }


def report(rs, s):
    L = ["# ORBIT evaluation (simulator)", "", "Virtual-time simulator; numbers measure the pipeline, not production.", "", "## Summary", ""]
    L += [f"- {k}: {v:.1%}" if isinstance(v, float) and v <= 1 else f"- {k}: {v:.1f}" if isinstance(v, float) else f"- {k}: {v}" for k, v in s.items() if v is not None]
    L += ["", "## Scenarios", "", "| scenario | RCA | conf | final | actions | approvals | MTTR s |", "|---|---|---|---|---|---|---|"]
    for r in rs:
        if not r["detected"]:
            L.append(f"| {r['name']} | NOT DETECTED | | | | | |")
            continue
        L.append(f"| {r['name']} | {'ok' if r['rca_ok'] else 'WRONG'} | {r['rca_conf']:.0%} | {r['final']} (want {r['expected']}) | "
                 f"{', '.join(r['actions']) or '-'} | {r['approvals']} | {r['mttr_s'] and round(r['mttr_s'])} |")
    return "\n".join(L) + "\n"


def ablation(full, blind):
    keys = ["RCA accuracy", "handled correctly (recovered or correctly escalated)", "wrong-action rate (actions outside ground-truth fix set)",
            "mean MTTR, simulated seconds"]
    L = ["", "## Ablation: do logs + traces help?", "", "| metric | metrics only | + logs & traces |", "|---|---|---|"]
    f = lambda v: "-" if v is None else f"{v:.1%}" if v <= 1 else f"{v:.0f}"
    return "\n".join(L + [f"| {k} | {f(blind[k])} | {f(full[k])} |" for k in keys]) + "\n"


if __name__ == "__main__":
    rs = [run_one(sc) for sc in SCENARIOS]
    full = summarize(rs)
    out = report(rs, full) + ablation(full, summarize([run_one(sc, blind=True) for sc in SCENARIOS]))
    p = Path(__file__).parent / "reports" / "latest.md"
    p.write_text(out)
    print(out)
