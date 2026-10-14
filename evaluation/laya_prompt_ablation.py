"""Exploratory: is zero-shot Laya's no_action collapse a prompt artifact? Same 12 captured briefs, six menu wordings/orderings.
Run: python -m evaluation.laya_prompt_ablation  (needs the laya checkpoint). Not a tuned benchmark; n is small."""
import re
import warnings
warnings.filterwarnings("ignore")
import evaluation.laya_experiment as E
from evaluation.scenarios import SCENARIOS
from orbit.laya_real import LayaDecider
from orbit.agents import detect
from orbit.graph import Orbit
from orbit.store import Store
from orbit.tools import TOOLS
from simulator.sim import Sim

laya = LayaDecider()
briefs = {}
for sc in SCENARIOS:
    sim, cap = Sim(), E.Capture()
    orbit = Orbit(sim, Store(), laya=cap)
    sim.wait(1200); sc.setup(sim)
    while not detect(sim): sim.wait(5)
    s, why = detect(sim)
    inc = orbit.investigate(orbit.open_incident(s, dict(reason=why))["id"])
    while inc["status"] == "AWAITING_APPROVAL": inc = orbit.approve(inc["id"], "x")
    briefs[sc.name] = cap.briefs[0]

D = {t.label: t.description for t in TOOLS.values()}
KNOW = {"restart": "restart the service: fixes memory leaks, leaked connections, a crashed cache",
        "rollback": "roll back to the previous version or config: fixes a bad deploy or config change",
        "scale": "add capacity: fixes CPU saturation",
        "clear_cache": "flush the cache: fixes stale cached data"}
NONE_NEUTRAL = "none of the above applies"
NONE_ESC = "no safe automated fix exists, escalate to a human"
V = {
 "V0 current (no_action last, 'escalate' wording)": {**D, "no_action": NONE_ESC},
 "V1 no_action first": {"no_action": NONE_ESC, **D},
 "V2 neutral no_action wording": {**D, "no_action": NONE_NEUTRAL},
 "V3 no no_action option (4-way)": dict(D),
 "V4 runbook-style 'when to use' descriptions": {**KNOW, "no_action": NONE_NEUTRAL},
 "V5 V4 + no_action first": {"no_action": NONE_NEUTRAL, **KNOW},
}
Q = "Which remediation should be applied to fix this incident?"
for name, menu in V.items():
    ok = tot = 0; picks = {}
    for sc in SCENARIOS:
        t = E.truth(sc)
        if "no_action" not in menu and t == {"no_action"}: continue   # 4-way cannot be right on escalate cases: score fixable only
        for variant in (briefs[sc.name], re.sub(r"Hypotheses: .*?%\. ?", "", briefs[sc.name], count=1)):
            c, conf, p = laya._ask(variant, Q, menu); tot += 1; ok += c in t; picks[c] = picks.get(c, 0) + 1
    print(f"{name:52s} {ok:2d}/{tot:2d} = {ok/tot:4.0%}  picks={picks}", flush=True)
