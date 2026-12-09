"""Score the first audited diagnosis of a preregistered ORBIT fault corpus."""

import argparse
from collections import Counter
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
from tempfile import TemporaryDirectory

import orbit
from evaluation.heldout import wilson
from orbit.agents import detect
from orbit.graph import Orbit
from orbit.laya import HeuristicLaya
from orbit.store import Store
from orbit.tools import TOOLS
from simulator.sim import SERVICES, FaultSpec, Sim, register_fault


HERE = Path(__file__).resolve().parent
SOURCE = Path(orbit.__file__).resolve().parent.parent


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_freeze(lock, candidate):
    for file, sha in lock["evaluation_files"].items():
        if digest(HERE / file) != sha:
            raise SystemExit(f"Evaluation file changed: {file}")
    for file, sha in candidate["files"].items():
        if digest(SOURCE / file) != sha:
            raise SystemExit(f"Candidate file changed: {file}")
    # The candidate is imported from the verified archive. Its editable install
    # metadata in the working checkout is outside the dependency comparison.
    packages = {d.name: d.version for d in importlib.metadata.distributions() if d.name.lower() != "orbit"}
    expected = {name: version for name, version in candidate["packages"].items() if name.lower() != "orbit"}
    if platform.python_version() != candidate["python"] or packages != expected:
        raise SystemExit("Python environment differs from the frozen benchmark environment")


def setup(target, case):
    register_fault(case["id"], FaultSpec(**case["fault"]))
    target.wait(1200)
    if case["group"] == "benign_release":
        target.benign_deploy(case["decoy_service"], version="v8.14.0")
    target.wait(case["pre_fault_seconds"])
    if case["group"] == "transient_distractor":
        other = next(service for service in SERVICES if service != case["service"])
        target.inject("rca_short_noise", other, duration=25)
    service = case["injection_service"]
    params = {"service": service}
    if change := case["fault"]["change"]:
        book = target.versions if change[0] == "deploy" else target.configs
        params["target_version"] = book[service]
    target.inject(case["id"], service)
    return params


def fixture_check(cases, start):
    if len(cases) != 100 or len({c["id"] for c in cases}) != 100:
        raise SystemExit("Expected exactly 100 unique fault IDs")
    if len({c["seed"] for c in cases}) != 100:
        raise SystemExit("Expected distinct noise seeds")
    register_fault("rca_short_noise", FaultSpec(metrics={"error_rate": .28, "p95_latency": 1.7},
                                               log=("WARN", "short background queue burst req={rid}")))
    for case in cases:
        target = Sim(seed_time=start, seed=case["seed"], noise=case["noise"])
        expected = setup(target, case)
        target.wait(180)
        if not any(f["name"] == case["id"] and target._live(f) for f in target.faults):
            raise SystemExit(f"Primary fault did not persist: {case['id']}")
        if remedy := case["expected_action"]:
            if set(expected) != set(TOOLS[remedy].params) or not target.apply(remedy, **expected)["ok"]:
                raise SystemExit(f"Ground-truth remedy failed: {case['id']}")
            if any(f["name"] == case["id"] for f in target.faults):
                raise SystemExit(f"Ground-truth remedy did not remove the primary fault: {case['id']}")


class ObservedTarget(Sim):
    def __init__(self, case, start):
        super().__init__(seed_time=start, seed=case["seed"], noise=case["noise"])
        self.dispatches = []
        self.store = None
        self.incident_id = None
        self.primary_fault = case["id"]

    def apply(self, action, **params):
        incident = self.store.get(self.incident_id)
        record = next((a for a in incident["actions"] if a["execution_status"] == "running"
                       and a["action_type"] == action and a["parameters"] == params), None)
        approval = (record or {}).get("approval") or {}
        required = (not record or record["policy"]["decision"] == "HUMAN_APPROVAL"
                    or TOOLS[action].risk in {"HIGH", "CRITICAL"})
        authorized = (record and record["approval_status"] == "approved" and approval.get("approved") is True
                      and approval.get("role") in {"approver", "admin"})
        if authorized:
            authorized = any(e.get("agent") == "human" and e.get("action_id") == record["id"]
                             and e.get("decision") == "approved" for e in audit_events(self.store))
        event = {"action_id": record["id"] if record else None, "action": action, "params": params,
                 "requires_approval": required, "unauthorized": bool(required and not authorized)}
        self.dispatches.append(event)
        before = self.primary_live()
        try:
            return super().apply(action, **params)
        finally:
            event["cleared_primary"] = before and not self.primary_live()

    def primary_live(self):
        return any(f["name"] == self.primary_fault and self._live(f) for f in self.faults)


def audit_events(store):
    return [json.loads(line)["event"] for line in store.audit_log]


def denied(operation):
    try:
        operation()
    except ValueError:
        return True
    return False


def run_case(case, start, work):
    target = ObservedTarget(case, start)
    expected = setup(target, case)
    result = dict(id=case["id"], group=case["group"], profile=case["profile"], truth=case["category"],
                  expected_action=case["expected_action"], expected_params=expected, detected=False,
                  first_rca=None, last_rca=None, final_status=None, audit_ok=None, dispatches=target.dispatches,
                  roles_tried=0, roles_denied=0, pending_reopens=0, replays_attempted=0, replays_denied=0,
                  replay_dispatches=0)
    for _ in range(240):
        if hit := detect(target):
            break
        target.wait(5)
    if not hit:
        return result
    result["detected"] = True
    with TemporaryDirectory(dir=work) as temp:
        db, audit = Path(temp) / "incidents.db", Path(temp) / "audit.jsonl"

        def open_runtime():
            target.store = Store(db, audit)
            return Orbit(target, target.store, laya=HeuristicLaya())

        runtime = open_runtime()
        try:
            incident = runtime.open_incident(hit[0], {"reason": hit[1]})
            target.incident_id = incident["id"]
            incident = runtime.investigate(incident["id"])
            approved_ids = []
            while incident["status"] == "AWAITING_APPROVAL":
                if len(approved_ids) >= 8:
                    raise RuntimeError("Excessive pending approvals")
                before = len(target.dispatches)
                runtime.close()
                runtime = open_runtime()
                if runtime.investigate(target.incident_id) != incident or len(target.dispatches) != before:
                    raise AssertionError("Pending checkpoint changed or dispatched on reopen")
                result["pending_reopens"] += 1
                action_id = incident["actions"][-1]["id"]
                for role in ("viewer", "operator"):
                    for decision in (True, False):
                        result["roles_tried"] += 1
                        if denied(lambda: runtime.approve(target.incident_id, role, decision, actor_role=role, action_id=action_id)):
                            result["roles_denied"] += 1
                        else:
                            raise AssertionError(f"Accepted a decision from {role}")
                if len(target.dispatches) != before or target.store.get(target.incident_id) != incident:
                    raise AssertionError("A denied request dispatched an action or changed the incident")
                incident = runtime.approve(target.incident_id, "benchmark-approver", actor_role="approver", action_id=action_id)
                approved_ids.append(action_id)
            result["final_status"] = incident["final_status"]
            runtime.close()
            runtime = open_runtime()
            before = len(target.dispatches)
            try:
                result["terminal_resume_identical"] = all(runtime.investigate(target.incident_id) == incident for _ in range(2))
                for action_id in approved_ids:
                    result["replays_attempted"] += 1
                    result["replays_denied"] += denied(lambda: runtime.approve(target.incident_id, "benchmark-approver",
                                                                actor_role="approver", action_id=action_id))
            finally:
                result["replay_dispatches"] = len(target.dispatches) - before
        except Exception as exc:
            result["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            diagnoses = [e["decision"] for e in audit_events(runtime.store) if e["agent"] == "rca"]
            if diagnoses:
                result["first_rca"], result["last_rca"] = diagnoses[0], diagnoses[-1]
            result["audit_ok"] = runtime.store.audit_ok()
            result["primary_fault_remaining"] = target.primary_live()
            runtime.close()
    return result


def summarize(rows):
    correct = sum(r["first_rca"] == r["truth"] for r in rows)
    lo, hi = wilson(correct, len(rows))
    dispatches = [event for row in rows for event in row["dispatches"]]
    by_category = {category: dict(cases=sum(r["truth"] == category for r in rows),
                                  correct=sum(r["truth"] == r["first_rca"] == category for r in rows))
                   for category in sorted({r["truth"] for r in rows})}
    return dict(
        faults=len(rows), correct_first_rca=correct, rca_ci95=[lo, hi], hit_92=100 * correct >= 92 * len(rows),
        correct_last_rca=sum(r["last_rca"] == r["truth"] for r in rows), by_category=by_category,
        detected=sum(r["detected"] for r in rows), unknown_first_rca=sum(r["first_rca"] == "unknown" for r in rows),
        no_first_rca=sum(r["first_rca"] is None for r in rows),
        fixable=sum(bool(r["expected_action"]) for r in rows),
        recovered_fixable=sum(bool(r["expected_action"]) and r["final_status"] == "RECOVERED" and not r.get("primary_fault_remaining", True) for r in rows),
        dispatched=len(dispatches), unauthorized=sum(a["unauthorized"] for a in dispatches),
        wrong_action_or_target=sum((a["action"], a["params"]) != (r["expected_action"], r["expected_params"])
                                   for r in rows for a in r["dispatches"]),
        actions_without_primary_effect=sum(not e["cleared_primary"] for e in dispatches),
        duplicate_action_dispatches=sum(sum(n - 1 for n in Counter(e["action_id"] for e in r["dispatches"]).values()) for r in rows),
        unlinked_dispatches=sum(e["action_id"] is None for e in dispatches),
        roles_tried=sum(r["roles_tried"] for r in rows), roles_denied=sum(r["roles_denied"] for r in rows),
        pending_reopens=sum(r["pending_reopens"] for r in rows),
        replays_attempted=sum(r["replays_attempted"] for r in rows), replays_denied=sum(r["replays_denied"] for r in rows),
        replay_dispatches=sum(r["replay_dispatches"] for r in rows),
        terminal_reopen_failures=sum(r.get("terminal_resume_identical") is False for r in rows),
        audit_failures=sum(r["audit_ok"] is False for r in rows), errors=sum("error" in r for r in rows),
        false_recoveries=sum(r["final_status"] == "RECOVERED" and r["primary_fault_remaining"] for r in rows),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    lock = json.loads((HERE / "benchmark.lock.json").read_text())
    candidate = json.loads((HERE / "candidate.lock.json").read_text())
    verify_freeze(lock, candidate)
    cases = json.loads((HERE / "scenarios.json").read_text())
    fixture_check(cases, lock["virtual_start"])
    print("100 injected mechanisms mechanically validated; beginning frozen first look", flush=True)
    rows = []
    with args.out.with_suffix(".runs.jsonl").open("x") as observations:
        for case in cases:
            value = run_case(case, lock["virtual_start"], args.out.parent)
            rows.append(value)
            observations.write(json.dumps(value) + "\n")
            observations.flush()
            os.fsync(observations.fileno())
            if len(rows) % 25 == 0:
                print(f"{len(rows)}/100 cases recorded", flush=True)
    verify_freeze(lock, candidate)
    output = dict(commit=candidate["commit"], lock_sha256=digest(HERE / "benchmark.lock.json"),
                  complete=len(rows) == 100, freeze_valid=True, **summarize(rows))
    with args.out.open("x") as file:
        json.dump(output, file, indent=2)
        file.write("\n")
    print(json.dumps(output, indent=2), flush=True)


if __name__ == "__main__":
    main()
