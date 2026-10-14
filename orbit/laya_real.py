"""The real Laya (github.com/NandhaKishorM/laya): a non-autoregressive encoder that answers typed questions
(choice / score / noul) over text in one forward pass. Each ORBIT decision is one typed `choice` question.

Safety posture (Laya's own docs say its confidence is not calibrated as shipped, so it never authorizes anything):
  * `confidence` reported here is Laya's `answer_confidence` (max probability), recorded for evaluation only.
  * risk can only be RAISED by Laya above the tool registry's deterministic rating, never lowered.
  * recovery is advisory; the telemetry verifier decides recovery. The attempt cap is enforced by the graph.
  * any Laya failure falls back to HeuristicLaya and is marked engine="laya-fallback" in the audit log.
  * the checkpoint revision is pinned to Laya's reviewed SHA unless ORBIT_LAYA_REVISION overrides it.
"""
import os
import time

from .laya import Decision, HeuristicLaya
from .tools import NO_ACTION, TOOLS

REPO = "convaiinnovations/laya"
RISKS = ["LOW", "MEDIUM", "HIGH", "CRITICAL"]


def _load_predictor():
    import laya
    revision = os.environ.get("ORBIT_LAYA_REVISION") or getattr(laya, "PINNED_REVISIONS", {}).get(REPO)
    agent = laya.load(REPO, revision=revision) if revision else laya.load(REPO)
    return getattr(agent, "predict", None) or agent.system_one


def _choice(instructions, criteria):
    return {"type": "choice", "instructions": instructions, "criteria": criteria}


class LayaDecider:
    engine = "laya"

    def __init__(self, predictor=None, fallback=None):
        self._predictor = predictor          # callable(state, questions) -> laya result dict; loaded lazily if None
        self.fallback = fallback or HeuristicLaya()

    def _ask(self, state, instructions, criteria):
        if self._predictor is None:
            self._predictor = _load_predictor()
        a = self._predictor(state, {"q": _choice(instructions, criteria)})["answers"]["q"]
        probs = {str(k): round(float(v), 4) for k, v in (a.get("probabilities") or {}).items()}
        return a["choice"], float(a.get("answer_confidence", a.get("confidence", 0.0))), probs

    def decide(self, category, payload):
        t0 = time.perf_counter()
        try:
            label, conf, why, probs = getattr(self, "_" + category)(**payload)
            return Decision(category, label, round(conf, 4), why, (time.perf_counter() - t0) * 1000, self.engine, probs)
        except Exception as e:  # model missing, OOM, bad output: degrade to the heuristic, visibly
            d = self.fallback.decide(category, payload)
            d.engine, d.rationale = "laya-fallback", f"{d.rationale} (laya failed: {type(e).__name__}: {str(e)[:80]})"
            d.latency_ms = (time.perf_counter() - t0) * 1000
            return d

    # -- the six bounded decisions -----------------------------------------------------------------------
    def _severity(self, context="", error_rate=0.0, services_affected=1, **_):
        label, c, p = self._ask(context or f"Error rate {error_rate:.0%}, {services_affected} service(s) affected.",
                                "How severe is this production incident?",
                                {"P0": "outage: most requests failing or several services affected",
                                 "P1": "major degradation of one service",
                                 "P2": "minor degradation, most requests still succeed",
                                 "P3": "no user-visible impact"})
        return label, c, "laya severity", p

    def _action(self, candidates, tried, rca_confidence, context="", **_):
        crit = {}
        for c in candidates:
            if c["key"] not in tried:
                crit.setdefault(c["label"], f"{TOOLS[c['tool']].description}; runbook for {c['category']} causes")
        crit[NO_ACTION] = "no safe automated fix exists, escalate to a human"
        label, conf, p = self._ask(context, "Which remediation should be applied to fix this incident?", crit)
        return label, conf, f"laya chose from {len(crit) - 1} untried runbook action(s) + no_action", p

    def _risk(self, tool, params=None, **_):
        reg = TOOLS[tool].risk if tool in TOOLS else "CRITICAL"
        label, conf, p = self._ask(f"Remediation: {tool} {params or ''}. {TOOLS[tool].description if tool in TOOLS else ''} "
                                   f"Rollback strategy: {TOOLS[tool].rollback_strategy if tool in TOOLS else 'unknown'}.",
                                   "How risky is this production action?",
                                   {"LOW": "safe and easily reversed", "MEDIUM": "some blast radius, mostly reversible",
                                    "HIGH": "changes what is deployed, could affect all users", "CRITICAL": "data loss or irreversible"})
        final = max(label, reg, key=RISKS.index)   # Laya may raise the deterministic rating, never lower it
        return final, conf, f"laya {label}, registry {reg}, using {final}", p

    def _approval(self, risk, confidence, context="", **_):
        label, conf, p = self._ask(f"Remediation of risk {risk}, root cause confidence {confidence:.0%}. {context}",
                                   "How should this remediation be authorized?",
                                   {"AUTO_EXECUTE": "low risk, execute without a human",
                                    "HUMAN_APPROVAL": "a human must approve before execution",
                                    "BLOCK": "do not execute"})
        return label, conf, "laya approval (policy still gates)", p

    def _recovery(self, verification, **_):
        rows = "; ".join(f"{r['metric']} baseline {r['baseline']:.3g}, before {r['before_value']:.3g}, after "
                         f"{'n/a' if r['after_value'] is None else format(r['after_value'], '.3g')}" for r in verification["rows"][:6])
        label, conf, p = self._ask(f"After remediation: {rows or 'no metrics'}.", "Did the system recover?",
                                   {"RECOVERED": "all metrics are back near baseline", "PARTIAL": "improved but some metrics are still bad",
                                    "FAILED": "no meaningful improvement"})
        return label, conf, "laya recovery (telemetry verifier decides)", p

    def _escalation(self, attempts, max_attempts, no_action, context="", **_):
        label, conf, p = self._ask(f"{attempts} of {max_attempts} remediation attempts have failed. "
                                   f"{'No safe automated action remains. ' if no_action else ''}{context}",
                                   "What should happen next?",
                                   {"CONTINUE": "try another remediation", "ASK_HUMAN": "ask a human before continuing",
                                    "ESCALATE": "stop and escalate to a human owner"})
        return label, conf, "laya escalation (attempt cap is enforced separately)", p
