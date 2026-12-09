"""LangGraph incident workflow with durable checkpoints and guarded remediation replay."""
import json
import sqlite3
import threading
from pathlib import Path
from typing import TypedDict

from langgraph.checkpoint.memory import MemorySaver
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph

from . import hypothesis as hyp
from . import tools as toolbox
from .action_evidence import action_supported, resolve_deployment
from .agents import (approaching_saturation, brief, deployment_agent, diagnosis_scope, fault_service, fmt,
                     log_agent, metrics_agent, timeline, trace_agent)
from .laya import HeuristicLaya
from .policy import Policy
from .rag import load_runbooks, retrieve
from .rollbacks import release_identity, rollback_chain
from .verify import verify

ROOT = Path(__file__).resolve().parent.parent


class IncidentState(TypedDict, total=False):
    incident_id: str
    iteration: int
    tried: list
    anomalies: list
    diagnostic_anomalies: list
    changes: list
    logs: list
    traces: dict
    hypotheses: list
    root_cause: dict
    candidates: list
    selected_action: dict
    laya_decision: dict
    policy_decision: dict
    approval: dict
    execution_result: dict
    recovery_result: dict
    final_status: str
    settle_rounds: int
    focus: str
    prev_category: str


class Orbit:
    def __init__(self, target, store, laya=None, policy=None, runbooks=None):
        self.target, self.store = target, store
        self.laya = laya or HeuristicLaya()
        self.policy = policy or Policy(ROOT / "policies" / "policy.yaml")
        self.runbooks = runbooks or load_runbooks(ROOT / "docs" / "runbooks")
        # Synchronous workflows share a target; serialize starts, resumes and approvals.
        self._run_lock = threading.RLock()
        self._checkpoint_conn = None
        if store.path == ":memory:":
            self.checkpointer = MemorySaver()
        else:
            # Separate connections avoid interleaving Store transactions with LangGraph writes.
            self._checkpoint_conn = sqlite3.connect(store.path, check_same_thread=False)
            self.checkpointer = SqliteSaver(self._checkpoint_conn)
        try:
            self.graph = self._build()
        except Exception:
            if self._checkpoint_conn is not None:
                self._checkpoint_conn.close()
            raise

    # ---- public ---------------------------------------------------------------
    def open_incident(self, service, trigger):
        inc = self.store.create(service=service, environment="production", severity=None, trigger=trigger,
                                started_at=self.target.now(), resolved_at=None, root_cause_confidence=None)
        self.store.audit(incident_id=inc["id"], agent="incident_manager", decision="opened", trigger=trigger)
        return inc

    def investigate(self, id):
        """Start a new incident or continue its latest checkpoint; never replay the entry point."""
        with self._run_lock:
            inc = self._incident(id)
            if inc["status"] in ("CLOSED", "ESCALATED"):
                return inc
            cfg = {"configurable": {"thread_id": id}}
            snapshot = self.graph.get_state(cfg)
            if snapshot.values:
                if snapshot.values.get("incident_id") != id:
                    raise ValueError("checkpoint does not match incident")
                # Invoking None crosses a static interrupt. Keep the gate closed without a saved decision.
                if "await_approval" in snapshot.next and not snapshot.values.get("approval"):
                    return inc
                self.graph.invoke(None, cfg, durability="sync")
            elif inc["status"] == "DETECTED":
                self.graph.invoke({"incident_id": id}, cfg, durability="sync")
            else:
                raise ValueError("incident checkpoint is missing; manual review required before resuming")
            return self.store.get(id)

    def approve(self, id, by, approved=True, actor_role=None, action_id=None):
        with self._run_lock:
            cfg = {"configurable": {"thread_id": id}}
            if self._incident(id)["status"] != "AWAITING_APPROVAL":
                raise ValueError("incident is not awaiting approval")
            snapshot = self.graph.get_state(cfg)
            if (snapshot.values.get("incident_id") != id or not snapshot.values.get("selected_action")
                    or not set(snapshot.next) & {"await_approval", "execute"}):
                raise ValueError("approval checkpoint is missing or inconsistent; manual review required")
            self._action(snapshot.values)
            if action_id is not None and snapshot.values["selected_action"]["action_id"] != action_id:
                raise ValueError("approval action changed; reload the current proposal")
            decision = {"approved": approved, "by": by}
            if actor_role is not None:
                if actor_role not in ("approver", "admin"):
                    raise ValueError("approver role required")
                decision["role"] = actor_role
            saved = snapshot.values.get("approval")
            if saved is not None and saved != decision:
                raise ValueError("approval decision is already recorded; resume the saved decision")
            if saved is None:
                if snapshot.next != ("await_approval",):
                    raise ValueError("incident is not awaiting approval")
                self.graph.update_state(cfg, {"approval": decision})
            self.graph.invoke(None, cfg, durability="sync")
            return self.store.get(id)

    def close(self):
        """Close both database connections after all synchronous workflow work has finished."""
        with self._run_lock:
            if self._checkpoint_conn is not None:
                self._checkpoint_conn.close()
                self._checkpoint_conn = None
            self.store.db.close()

    # ---- helpers --------------------------------------------------------------
    def _incident(self, id):
        inc = self.store.get(id)
        if inc is None:
            raise ValueError("incident not found")
        return inc

    def _action(self, s):
        inc, c = self._incident(s["incident_id"]), s["selected_action"]
        action = next((a for a in inc["actions"] if a["id"] == c["action_id"]), None)
        if action is None or action["action_type"] != c["tool"] or action["parameters"] != c["params"]:
            raise ValueError("checkpoint action does not match stored remediation")
        return inc, action

    def _audit_once(self, key, **event):
        if not any(json.loads(line)["event"].get("event_id") == key for line in self.store.audit_log):
            self.store.audit(event_id=key, **event)

    def _set(self, id, status, **f):
        return self.store.update(id, status=status, **f)

    def _ev(self, id, source, typ, content, relevance="high"):
        inc = self.store.get(id)
        e = dict(id=f"E{len(inc['evidence']) + 1}", source=source, type=typ, timestamp=self.target.now(),
                 content=content, relevance=relevance)
        self.store.update(id, evidence=inc["evidence"] + [e])

    def _decide(self, id, category, payload):
        d = self.laya.decide(category, payload)
        self.store.audit(incident_id=id, agent=category, decision_engine=d.engine, decision=d.label,
                         confidence=d.confidence, rationale=d.rationale, latency_ms=round(d.latency_ms, 3))
        return d

    # ---- graph ----------------------------------------------------------------
    def _build(self):
        S, st, tg = self, self.store, self.target

        def intake(s):
            S._set(s["incident_id"], "INVESTIGATING")
            return dict(iteration=0, tried=[])

        def triage(s):
            inc = st.get(s["incident_id"])
            anoms = metrics_agent(tg)
            err = tg.metrics().get((inc["service"], "error_rate"), 0.0)
            d = S._decide(inc["id"], "severity", dict(error_rate=err, services_affected=len({a["service"] for a in anoms}),
                                                      context=brief(inc["service"], inc["trigger"]["reason"], anoms, [], [], None)))
            st.update(inc["id"], severity=d.label)
            return {}

        def collect(s):
            id = s["incident_id"]
            anoms = metrics_agent(tg)
            for a in anoms:
                S._ev(id, "metrics", "anomaly", fmt(a))
            focus, diagnostic, recovering = diagnosis_scope(tg, anoms, st.get(id)["service"])
            if recovering:
                S.store.audit(incident_id=id, agent="diagnosis_scope", decision=focus,
                              recovering_services=sorted(recovering),
                              rationale="fading SLO excursions separated from a persisting service breach")
            onset = min((a["onset"] for a in diagnostic), default=tg.now())
            changes = deployment_agent(tg, onset)
            for c in changes:
                S._ev(id, "deployment", c["kind"], f"{c['kind']} {c['service']} {c['previous']} -> {c['ref']} "
                      f"{c['delta_s']:.0f}s before onset (correlation {c['correlation']})")
            logs = log_agent(tg, onset)
            for g in logs[:5]:
                S._ev(id, "logs", "signature", f"{g['service']} {g['level']} x{g['count']}{' (new)' if g['is_new'] else ''}: {g['sample']}")
            tr = trace_agent(tg, focus, onset, changes)
            owner = fault_service(focus, diagnostic, tr)
            if owner != focus:
                owner_trace = trace_agent(tg, owner, onset, changes)
                if owner_trace:
                    S.store.audit(incident_id=id, agent="attribution", decision=owner, previous_focus=focus,
                                  rationale="downstream resource error corroborated by service-local anomalous metrics",
                                  evidence=[e for e in tr["downstream_failures"] if e["service"] == owner])
                    focus, tr = owner, owner_trace
            if tr:
                bn = tr["bottleneck"]
                S._ev(id, "traces", "summary", f"{tr['service']}: failing path {' -> '.join(tr['path']) or 'none'}; "
                      f"bottleneck {bn['name'] if bn else 'none'}; new operations {tr['new_ops'] or 'none'}")
            st.update(id, anomalies=anoms, log_signatures=logs[:10], trace_summary=tr, focus_service=focus)  # shown by the dashboard
            return dict(anomalies=anoms, diagnostic_anomalies=diagnostic + approaching_saturation(tg, focus, diagnostic),
                        changes=changes, logs=logs, traces=tr, focus=focus)

        def build_timeline(s):
            st.update(s["incident_id"], timeline=timeline(s["anomalies"], s["changes"], tg.now(), s["logs"]))
            return {}

        def generate(s):
            hs = hyp.generate(s.get("diagnostic_anomalies", s["anomalies"]), s["changes"], service=s["focus"])
            S._set(s["incident_id"], "HYPOTHESIS_FORMED", hypotheses=hs)
            return dict(hypotheses=hs)

        def test(s):
            id = s["incident_id"]
            hs = hyp.test_all(s["hypotheses"], s["focus"], s.get("diagnostic_anomalies", s["anomalies"]), s["changes"], s["logs"], s["traces"],
                              S.policy.cfg.get("unknown_prior", 2.0))
            for h in hs:
                for t in h["tests"]:
                    S._ev(id, "hypothesis_test", h["category"], f"{h['category']}: predicts '{t['prediction']}' -> {t['observed']} "
                          f"({'+' if t['weight'] > 0 else ''}{t['weight']})", "medium")
            st.update(id, hypotheses=hs)
            return dict(hypotheses=hs)

        def rag(s):
            id, hs = s["incident_id"], s["hypotheses"]
            for h in hs[:3]:
                for rb in retrieve(S.runbooks, h["category"]):
                    S._ev(id, "rag", "runbook", f"{rb['source']}: {rb['body']}", "medium")
            symptoms = {a["metric"] for a in s["anomalies"] if a["service"] in (s["focus"], "redis")}
            for m in st.similar(s["focus"], symptoms):
                if m["service"] != s["focus"]:
                    continue  # another service's history does not corroborate this diagnosis
                S._ev(id, "memory", "similar_incident", f"{m['incident_id']} (similarity {m['similarity']}): root cause "
                      f"{m['category']}, fixed by {m['remediation']}, result {m['result']}", "medium")
                if m["result"] == "RECOVERED":  # history is evidence, a nudge, never an instruction
                    for h in hs:
                        if h["category"] == m["category"]:
                            h["score"] += 0.5 * m["similarity"]
                            h["tests"].append(dict(prediction="similar past incident", observed=m["incident_id"], weight=0.5 * m["similarity"]))
            hs = hyp.normalize(hs)
            st.update(id, hypotheses=hs)
            return dict(hypotheses=hs)

        def rca(s):
            id, h = s["incident_id"], s["hypotheses"][0]
            inc = st.get(id)
            r = dict(root_cause=f"{h['description']} on {s['focus']}", category=h["category"], confidence=h["confidence"],
                     supporting_evidence=h["supporting"], contradicting_evidence=h["contradicting"],
                     affected_services=sorted({a["service"] for a in s["anomalies"]}), timeline=inc["timeline"])
            S._set(id, "RCA_CONFIRMED", root_cause=r["root_cause"], root_cause_confidence=h["confidence"], rca=r)
            S.store.audit(incident_id=id, agent="rca", decision=h["category"], confidence=h["confidence"])
            return dict(root_cause=r)

        def route_rca(s):
            """Look again before acting on a diagnosis that is weak or has changed since the last look (symptoms may still be ramping)."""
            cfg, r = S.policy.cfg, s["root_cause"]
            unstable = r["confidence"] < cfg["settle_confidence"] or (s.get("prev_category") is not None and r["category"] != s["prev_category"])
            return "settle" if s.get("settle_rounds", 0) < cfg["settle_rounds"] and unstable else "remediate"

        def settle(s):
            n = s.get("settle_rounds", 0) + 1
            S.store.audit(incident_id=s["incident_id"], agent="settle", decision=f"look again ({n})", rationale=
                          f"diagnosis {s['root_cause']['category']} at {s['root_cause']['confidence']:.0%} is not yet stable")
            tg.wait(S.policy.cfg["settle_wait_s"])
            return dict(settle_rounds=n, prev_category=s["root_cause"]["category"])

        def remediate(s):
            id, svc = s["incident_id"], s["focus"]
            cands = []
            for rank, h in enumerate(s["hypotheses"][:3], 1):
                if h["confidence"] < 0.05 or h["category"] != s["root_cause"]["category"]:
                    continue
                if h["category"] in {"cpu", "memory"} and not any(a["service"] == svc and a["metric"] == h["category"] for a in s["anomalies"]):
                    S.store.audit(incident_id=id, agent="action_evidence", decision="REJECT_PROPOSAL",
                                  category=h["category"], service=svc,
                                  rationale="resource trend is diagnostic only until the local metric breaches")
                    continue
                kind = "config" if h["category"] == "configuration" else "deploy"
                prev = next((c["previous"] for c in reversed(s["changes"]) if c["service"] == svc and c["kind"] == kind
                             and not c["rolled_back"]), None)
                lineage = None
                if h["category"] == "deployment":
                    change, _ = resolve_deployment(s["changes"], s["logs"], svc, s["traces"])
                    if change:
                        prev = change["previous"]
                        try:
                            recorded = release_identity(rollback_chain(s["changes"], svc, prev))
                            lineage = release_identity(rollback_chain(tg.changes(), svc, prev))
                            if lineage != recorded or lineage[0] != release_identity([change])[0]:
                                raise ValueError("deployment history differs from the diagnosed release lineage")
                        except ValueError as e:
                            S.store.audit(incident_id=id, agent="action_evidence", decision="REJECT_PROPOSAL",
                                          action="rollback_deployment", category="deployment", service=svc, rationale=str(e))
                            continue
                for rb in retrieve(S.runbooks, h["category"]):
                    for line in rb["actions"]:
                        name, *kv = line.split()
                        params = {k: v.replace("$service", svc).replace("$previous_version", prev or "") for k, v in (x.split("=") for x in kv)}
                        if name in toolbox.TOOLS and all(params.values()):
                            unsupported = action_supported(name, h["category"], svc, s["anomalies"], s["changes"], s["logs"], s["traces"])
                            if unsupported:
                                S.store.audit(incident_id=id, agent="action_evidence", decision="REJECT_PROPOSAL", action=name,
                                              category=h["category"], service=svc, rationale=unsupported)
                                continue
                            cands.append(dict(key=f"{name}:{sorted(params.items())}", tool=name, params=params,
                                              label=toolbox.TOOLS[name].label, category=h["category"], rank=rank, runbook=rb["source"],
                                              release_lineage=lineage))
            S._set(id, "REMEDIATION_PROPOSED")
            return dict(candidates=cands)

        def decide(s):
            id, rc = s["incident_id"], s["root_cause"]["confidence"]
            inc = st.get(id)
            focus = s["focus"]
            ctx = brief(focus, inc["trigger"]["reason"],
                        [a for a in s["anomalies"] if a["service"] in (focus, "redis")],
                        [c for c in s["changes"] if c["service"] == focus],
                        [g for g in s["logs"] if g["service"] == focus], s["traces"], s["hypotheses"])
            a = S._decide(id, "action", dict(candidates=s["candidates"], tried=s["tried"], rca_confidence=rc, context=ctx))
            if a.label == toolbox.NO_ACTION:
                return dict(selected_action=None, laya_decision=a.dict(), policy_decision=dict(decision="BLOCK", reasons=["no action"]), approval=None)
            c = next((c for c in s["candidates"] if c["key"] not in s["tried"] and c["label"] == a.label), None)
            if c is None:
                S.store.audit(incident_id=id, agent="action_evidence", decision="REJECT_MODEL_SELECTION",
                              rationale="model selected an action outside the supported untried proposals", action=a.label)
                return dict(selected_action=None, laya_decision=a.dict(), policy_decision=dict(decision="BLOCK", reasons=["unsupported model selection"]), approval=None)
            risk = S._decide(id, "risk", dict(tool=c["tool"], params=c["params"]))
            appr = S._decide(id, "approval", dict(risk=risk.label, confidence=a.confidence, context=ctx))
            pol = S.policy.decide(c["tool"], appr.label, rc)
            S.store.audit(incident_id=id, agent="policy", decision=pol["decision"], action=c["tool"], reasons=pol["reasons"])
            rec = dict(id=f"A{len(st.get(id)['actions']) + 1}", action_type=c["tool"], parameters=c["params"], risk=risk.label,
                       approval_status="pending" if pol["decision"] == "HUMAN_APPROVAL" else "auto", execution_status="not_started",
                       executed_at=None, laya=a.dict(), policy=pol, attempt=s["iteration"])
            if c.get("release_lineage"):
                rec["release_lineage"] = c["release_lineage"]
            actions = st.get(id)["actions"]
            existing = next((action for action in actions if action.get("attempt") == s["iteration"]), None)
            if existing is not None:
                # A proposal may commit before this node's checkpoint. Reuse that exact action.
                if (existing["execution_status"] != "not_started" or existing["action_type"] != rec["action_type"]
                        or existing["parameters"] != rec["parameters"] or existing["policy"] != pol
                        or existing.get("release_lineage") != rec.get("release_lineage")):
                    raise ValueError("saved remediation proposal changed; manual review required")
                rec = existing
            else:
                st.update(id, actions=actions + [rec])
            if pol["decision"] == "HUMAN_APPROVAL":
                S._set(id, "AWAITING_APPROVAL")
            return dict(selected_action=dict(c, action_id=rec["id"]), laya_decision=a.dict(), policy_decision=pol, approval=None)

        def route_policy(s):
            return {"AUTO_EXECUTE": "execute", "HUMAN_APPROVAL": "await_approval"}.get(s["policy_decision"]["decision"], "escalate")

        def await_approval(s):  # graph is interrupted before this node; resumes once update_state sets approval
            ap = s.get("approval") or {}
            if not isinstance(ap.get("approved"), bool) or not isinstance(ap.get("by"), str):
                raise ValueError("a recorded human approval decision is required")
            inc, action = S._action(s)
            if action["approval_status"] == "pending":
                action.update(approval_status="approved" if ap["approved"] else "rejected", approval=ap)
                st.update(inc["id"], actions=inc["actions"], approvals=inc["approvals"] + [ap])
            elif action.get("approval") != ap:
                raise ValueError("stored approval does not match checkpoint")
            S._audit_once(f"{inc['id']}:{action['id']}:approval", incident_id=inc["id"], agent="human",
                          decision="approved" if ap["approved"] else "rejected", approved_by=ap["by"],
                          actor_role=ap.get("role"), action_id=action["id"])
            return {}

        def route_approval(s):
            return "execute" if (s.get("approval") or {}).get("approved") else "escalate"

        def execute(s):
            id, c = s["incident_id"], s["selected_action"]
            inc, action = S._action(s)
            if action["policy"]["decision"] == "HUMAN_APPROVAL" and action["approval_status"] != "approved":
                raise ValueError("action requires human approval")
            status = action["execution_status"]
            if status in ("running", "unknown"):
                action["execution_status"] = "unknown"
                st.update(id, actions=inc["actions"])
                S._audit_once(f"{id}:{action['id']}:unknown", incident_id=id, agent="executor", action=c["tool"],
                              action_id=action["id"], execution="unknown", rationale="interrupted execution requires manual reconciliation")
                return dict(execution_result=dict(ok=False, uncertain=True))
            if status in ("success", "failed"):
                # The external effect completed, but its node checkpoint may not have committed.
                res = action["execution_result"]
            elif status == "not_started":
                action.update(execution_status="running", execution_started_at=tg.now())
                S._set(id, "EXECUTING", actions=inc["actions"])
                try:
                    if c.get("release_lineage"):
                        params = c["params"]
                        current = rollback_chain(tg.changes(), params["service"], params["target_version"])
                        if release_identity(current) != c["release_lineage"]:
                            raise ValueError("release history changed after proposal")
                    res = toolbox.run(tg, c["tool"], c["params"])
                except Exception as e:  # a failed execution counts as a failed attempt, never a crash
                    res = dict(ok=False, detail=str(e))
                action.update(execution_status="success" if res["ok"] else "failed", executed_at=tg.now(),
                              result=res.get("detail"), execution_result=res)
                st.update(id, actions=inc["actions"])
            else:
                raise ValueError("unrecognized execution status")
            S._audit_once(f"{id}:{action['id']}:execution", incident_id=id, agent="executor", action=c["tool"],
                          action_id=action["id"], parameters=c["params"], execution="success" if res["ok"] else "failed",
                          approved_by=(s.get("approval") or {}).get("by", "policy"))
            return dict(execution_result=res)

        def verify_node(s):
            id, c = s["incident_id"], s["selected_action"]
            S._set(id, "VERIFYING")
            v = verify(tg, s["anomalies"]) if s["execution_result"]["ok"] else dict(status="FAILED", healthy=0, total=len(s["anomalies"]), samples=[], rows=[])
            d = S._decide(id, "recovery", dict(verification=v))
            st.update(id, recovery=v["rows"])
            S.store.audit(incident_id=id, agent="verifier", decision=v["status"], rationale="telemetry verification (authoritative)")
            tried = s["tried"] + [c["key"]]
            if v["status"] == "RECOVERED":
                return dict(recovery_result=v, tried=tried)
            # ponytail: no undo executed; restart/clear_cache have nothing to undo, scale-up is harmless, a failed rollback stays rolled back.
            S._set(id, "INVESTIGATING")
            return dict(recovery_result=v, tried=tried, iteration=s["iteration"] + 1, settle_rounds=0, prev_category=None)

        def route_verify(s):
            if s["recovery_result"]["status"] == "RECOVERED":
                return "memory"
            cap = S.policy.cfg["max_attempts"]
            if s["iteration"] >= cap:  # policy cap is deterministic: no decision engine can continue past it
                S.store.audit(incident_id=s["incident_id"], agent="policy", decision="ESCALATE", rationale=f"attempt cap {cap} reached")
                return "escalate"
            e = S._decide(s["incident_id"], "escalation", dict(attempts=s["iteration"], max_attempts=cap, no_action=False,
                                                               context=f"Last action {s['selected_action']['tool']} verification {s['recovery_result']['status']}."))
            return "escalate" if e.label == "ESCALATE" else "collect"   # re-diagnose from fresh telemetry, not from the pre-fix hypotheses

        def memory(s):
            id, c = s["incident_id"], s["selected_action"]
            inc = st.get(id)
            now = inc["resolved_at"] if inc["resolved_at"] is not None else tg.now()
            mttr = now - inc["started_at"]
            S._set(id, "RECOVERED", resolved_at=now, mttr_s=mttr, final_status="RECOVERED")
            st.remember(id, dict(incident_id=id, service=s["focus"],
                                 symptoms=sorted({a["metric"] for a in s["anomalies"] if a["service"] in (s["focus"], "redis")}),
                                 category=s["root_cause"]["category"], root_cause=inc["root_cause"], remediation=c["tool"],
                                 result="RECOVERED", mttr=mttr))
            S._audit_once(f"{id}:recovered", incident_id=id, agent="memory", decision="stored", mttr_s=mttr)
            return dict(final_status="RECOVERED")

        def close(s):
            S._set(s["incident_id"], "CLOSED")
            return {}

        def escalate(s):
            id = s["incident_id"]
            why = "execution outcome is unknown after interruption; manual reconciliation required" if (s.get("execution_result") or {}).get("uncertain") else \
                "approval rejected" if (s.get("approval") or {}).get("approved") is False else \
                "no known cause explains the evidence" if (s.get("root_cause") or {}).get("category") == "unknown" else \
                "no safe automated action" if not s.get("selected_action") else "remediation attempts exhausted or blocked"
            S._set(id, "ESCALATED", final_status="ESCALATED", escalation_reason=why, resolved_at=None, escalated_at=tg.now())
            S.store.audit(incident_id=id, agent="escalation", decision="ESCALATE", rationale=why)
            return dict(final_status="ESCALATED")

        g = StateGraph(IncidentState)
        for n, f in [("intake", intake), ("triage", triage), ("collect", collect), ("timeline", build_timeline), ("generate", generate),
                     ("test", test), ("rag", rag), ("rca", rca), ("settle", settle), ("remediate", remediate), ("decide", decide), ("await_approval", await_approval),
                     ("execute", execute), ("verify", verify_node), ("memory", memory), ("close", close), ("escalate", escalate)]:
            g.add_node(n, f)
        g.add_edge(START, "intake")
        for a, b in [("intake", "triage"), ("triage", "collect"), ("collect", "timeline"), ("timeline", "generate"), ("generate", "test"),
                     ("test", "rag"), ("rag", "rca"), ("remediate", "decide"), ("settle", "collect")]:
            g.add_edge(a, b)
        g.add_conditional_edges("rca", route_rca, ["remediate", "settle"])
        g.add_conditional_edges("decide", route_policy, ["execute", "await_approval", "escalate"])
        g.add_conditional_edges("await_approval", route_approval, ["execute", "escalate"])
        g.add_conditional_edges("execute", lambda s: "escalate" if s["execution_result"].get("uncertain") else "verify", ["escalate", "verify"])
        g.add_conditional_edges("verify", route_verify, ["memory", "collect", "escalate"])
        g.add_edge("memory", "close")
        g.add_edge("close", END)
        g.add_edge("escalate", END)
        return g.compile(checkpointer=self.checkpointer, interrupt_before=["await_approval"])
