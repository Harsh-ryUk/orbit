"""Laya vs the heuristic baseline, on the simulator scenarios. `python -m evaluation.laya_experiment`
Needs `pip install laya` (downloads the checkpoint on first use). Writes evaluation/reports/laya_vs_heuristic.md.

A. Pipeline: the same scenarios end to end with each decision engine (outcomes, wrong actions, attempts, decision latency,
   agreement of Laya's advisory recovery call with the telemetry verifier).
B. Remediation menu: at the action decision, Laya picks from the FULL menu (not just the one or two runbook candidates the
   pipeline normally offers, which is too easy to learn anything from), with and without the hypothesis engine's diagnosis
   in its input, against ground truth, a majority-class baseline and random.
"""
import re
import sys
from pathlib import Path
from statistics import mean

from orbit.graph import Orbit
from orbit.laya import HeuristicLaya
from orbit.laya_real import LayaDecider
from orbit.agents import detect
from orbit.store import Store
from orbit.tools import NO_ACTION, TOOLS
from simulator.sim import Sim
from .run import run_one
from .scenarios import SCENARIOS

MENU = {t.label: f"{t.description}" for t in TOOLS.values()}
MENU[NO_ACTION] = "no safe automated fix exists, escalate to a human"


class Capture(HeuristicLaya):
    """Heuristic decisions, but remembers the briefs the action decision was shown."""
    def __init__(self):
        self.briefs = []

    def _action(self, candidates, tried, rca_confidence, context="", **kw):
        self.briefs.append(context)
        return super()._action(candidates, tried, rca_confidence, **kw)


def truth(sc):
    return {TOOLS[t].label for t in sc.fix} or {NO_ACTION}


def part_b(laya):
    rows = []
    for sc in SCENARIOS:
        sim, cap = Sim(), Capture()
        orbit = Orbit(sim, Store(), laya=cap)
        sim.wait(1200)
        sc.setup(sim)
        while not detect(sim):
            sim.wait(5)
        s, why = detect(sim)
        inc = orbit.investigate(orbit.open_incident(s, dict(reason=why))["id"])
        while inc["status"] == "AWAITING_APPROVAL":
            inc = orbit.approve(inc["id"], "exp")
        ctx = cap.briefs[0] if cap.briefs else ""
        blind = re.sub(r"Hypotheses: .*?%\. ?", "", ctx, count=1)
        for variant, text in (("with hypotheses", ctx), ("evidence only", blind)):
            choice, _, _ = laya._ask(text, "Which remediation should be applied to fix this incident?", MENU)
            rows.append(dict(name=sc.name, variant=variant, choice=choice, ok=choice in truth(sc), truth=sorted(truth(sc))))
    return rows


def main():
    laya = LayaDecider()
    arms = {"heuristic": HeuristicLaya(), "laya": laya}
    res = {k: [run_one(sc, laya=d) for sc in SCENARIOS] for k, d in arms.items()}
    b = part_b(laya)
    n = len(SCENARIOS)
    L = ["# Laya vs heuristic baseline (simulator, 12 scenarios)", "",
         "Small n, single faults, simulator. Laya is the base English checkpoint, zero-shot, uncalibrated (its docs say so). "
         "The heuristic is not a competitor in the usual sense: it follows the hypothesis engine's ranking, so on Part A it is close to an upper bound for this suite.", "",
         "## A. Full pipeline", "", "| metric | heuristic | Laya |", "|---|---|---|"]

    def agg(rs, f):
        return f(rs)
    rows = [
        ("handled correctly (recovered / correctly escalated)", lambda r: f"{sum(x['handled'] for x in r)}/{n}"),
        ("first action in the ground-truth fix set (fixable scenarios)", lambda r: f"{sum(x['first_action_ok'] for x in r if x['expected'] == 'RECOVERED')}/{sum(x['expected'] == 'RECOVERED' for x in r)}"),
        ("wrong actions executed", lambda r: str(sum(x['n_wrong'] for x in r))),
        ("mean actions per incident", lambda r: f"{mean(x['attempts'] for x in r):.2f}"),
        ("human interventions (approvals + escalations)", lambda r: f"{sum(x['human'] for x in r)}/{n}"),
        ("recovery calls agreeing with the telemetry verifier", lambda r: _agree(r)),
    ]
    for name, f in rows:
        L.append(f"| {name} | {f(res['heuristic'])} | {f(res['laya'])} |")
    L += ["", "Decision latency (ms, mean per call; this machine, not a T4):", "", "| decision | heuristic | Laya |", "|---|---|---|"]
    for cat in ["severity", "action", "risk", "approval", "recovery", "escalation"]:
        def lat(r):
            v = [d["ms"] for x in r for d in x.get("decisions", []) if d["agent"] == cat and d["ms"] is not None]
            return f"{mean(v):.2f} (n={len(v)})" if v else "-"
        L.append(f"| {cat} | {lat(res['heuristic'])} | {lat(res['laya'])} |")
    fb = sum(1 for x in res["laya"] for d in x.get("decisions", []) if d["engine"] == "laya-fallback")
    L += ["", f"Laya fallbacks to the heuristic (model errors): {fb}.", "",
          "## B. Remediation menu (Laya picks from restart / rollback / scale / clear_cache / no_action)", "",
          "| input | correct | accuracy |", "|---|---|---|"]
    for v in ("with hypotheses", "evidence only"):
        r = [x for x in b if x["variant"] == v]
        L.append(f"| {v} | {sum(x['ok'] for x in r)}/{len(r)} | {sum(x['ok'] for x in r) / len(r):.0%} |")
    maj = max(set(l for sc in SCENARIOS for l in truth(sc)), key=lambda l: sum(l in truth(sc) for sc in SCENARIOS))
    L += [f"| majority-class baseline (always `{maj}`) | {sum(maj in truth(sc) for sc in SCENARIOS)}/{n} | {sum(maj in truth(sc) for sc in SCENARIOS) / n:.0%} |",
          f"| random over the 5-way menu | - | {sum(len(truth(sc)) for sc in SCENARIOS) / n / 5:.0%} (expected) |", "",
          "| scenario | truth | with hypotheses | evidence only |", "|---|---|---|---|"]
    for sc in SCENARIOS:
        w = next(x for x in b if x["name"] == sc.name and x["variant"] == "with hypotheses")
        e = next(x for x in b if x["name"] == sc.name and x["variant"] == "evidence only")
        L.append(f"| {sc.name} | {', '.join(w['truth'])} | {w['choice']} {'ok' if w['ok'] else 'WRONG'} | {e['choice']} {'ok' if e['ok'] else 'WRONG'} |")
    out = "\n".join(L) + "\n"
    (Path(__file__).parent / "reports" / "laya_vs_heuristic.md").write_text(out)
    print(out)


def _agree(rs):
    ok = tot = 0
    for x in rs:
        laya = [d["decision"] for d in x.get("decisions", []) if d["agent"] == "recovery"]
        for a, v in zip(laya, x.get("verifier", [])):
            tot += 1
            ok += a == v
    return f"{ok}/{tot}"


if __name__ == "__main__":
    sys.exit(main())
