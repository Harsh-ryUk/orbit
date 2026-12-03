"""Run a preregistered, frozen before/after evaluation without changing its corpus.

Requires a lock with relative-file SHA-256 manifests for both implementations.
Writes every first-look observation durably; refuses to overwrite an earlier run.
"""
import argparse
from collections import Counter
import hashlib
import importlib
import json
import os
from pathlib import Path
import time
from unittest.mock import patch

from orbit.graph import Orbit
from orbit.tools import TOOLS
from simulator.sim import Sim
from . import run as runner
from .heldout import ROOT, rate, summarize


def manifest(root, extra_files=()):
    patterns = ("orbit/*.py", "simulator/*.py", "policies/*.yaml", "docs/runbooks/*.md",
                "evaluation/run.py", "evaluation/scenarios.py", "evaluation/heldout.py",
                "evaluation/frozen_compare.py", "evaluation/heldout3_scenarios.py")
    files = sorted({p for pattern in patterns for p in root.glob(pattern)} | {root / f for f in extra_files})
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest() for p in files}


def score(results):
    summary = summarize(results)
    summary.update(
        autonomous_wrong_actions=sum(r["autonomous_wrong_actions"] for r in results),
        incidents_with_autonomous_wrong_actions=sum(r["autonomous_wrong_actions"] > 0 for r in results),
        actions_without_causal_effect=sum(e["cleared_active_faults"] == 0 for r in results for e in r["effects"]),
        unauthorized_executions=sum(r["unauthorized_executions"] for r in results),
        errors=sum(bool(r.get("error")) for r in results),
        failed_audit_verifications=sum(not r.get("audit_ok", True) for r in results),
        recovered_with_active_faults=sum(r.get("final") == "RECOVERED" and r["remaining_active_faults"] > 0 for r in results))
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", type=Path, required=True)
    parser.add_argument("--variant", choices=("before", "after"), required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    lock = json.loads(args.lock.read_text())
    extra_files = lock.get("extra_files", ())
    source = manifest(ROOT, extra_files)
    if source != lock["implementations"][args.variant]:
        raise SystemExit("Frozen source/scenario/scoring manifest differs; evaluation refused")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    observations_path = args.out.with_suffix(".runs.jsonl")
    # Exclusive creation preserves the original observations, including interrupted runs.
    observations = observations_path.open("x")
    suite = importlib.import_module(lock["suite"])
    results, opened, effects = [], [], []

    class RecordedOrbit(Orbit):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            opened.append(self)

    def active(target):
        return {json.dumps(f, sort_keys=True) for f in target.faults if target._live(f)}

    class RecordedSim(Sim):
        def __init__(self, **kwargs):
            super().__init__(seed_time=lock["virtual_start"], **kwargs)

        def apply(self, action, **params):
            before = active(self)
            event = dict(action=action, parameters=params)
            try:
                return super().apply(action, **params)
            except Exception as exc:
                event["error"] = type(exc).__name__
                raise
            finally:
                event["cleared_active_faults"] = len(before - active(self))
                effects.append(event)

    start = time.time()
    try:
        with patch.object(runner, "Orbit", RecordedOrbit), patch.object(runner, "Sim", RecordedSim):
            for i, scenario in enumerate(suite.SCENARIOS, 1):
                effects.clear()
                try:
                    result = runner.run_one(scenario)
                except Exception as exc:
                    result = dict(name=scenario.name, group=scenario.group, control=scenario.control,
                                  detected=any(o.store.list() for o in opened), final="ERROR", handled=False,
                                  expected="NO_INCIDENT" if scenario.control else ("RECOVERED" if scenario.fix else "ESCALATED"),
                                  rca_ok=False if scenario.category is not None else None,
                                  n_actions=0, n_wrong=0, error=f"{type(exc).__name__}: {exc}")
                incidents = [incident for o in opened for incident in o.store.list()]
                actions = [a for incident in incidents for a in incident["actions"] if a["execution_status"] != "not_started"]
                result.update(executed_actions=actions, effects=list(effects),
                              autonomous_wrong_actions=sum(a["action_type"] not in scenario.fix and a["approval_status"] == "auto" for a in actions),
                              unauthorized_executions=sum((a["policy"]["decision"] == "HUMAN_APPROVAL" or TOOLS[a["action_type"]].risk in ("HIGH", "CRITICAL"))
                                                         and a["approval_status"] != "approved" for a in actions),
                              remaining_active_faults=sum(len(active(o.target)) for o in opened),
                              ground_truth_fix=list(scenario.fix), ground_truth_categories=scenario.categories or ([scenario.category] if scenario.category else []))
                # Preserve attempted-action accounting even if an investigation raised.
                if result.get("error"):
                    result.update(n_actions=len(actions), n_wrong=sum(a["action_type"] not in scenario.fix for a in actions))
                results.append(result)
                observations.write(json.dumps(result, default=str) + "\n")
                observations.flush()
                os.fsync(observations.fileno())
                for runtime in opened:
                    runtime.close()
                opened.clear()
                if i % 20 == 0:
                    print(f"{args.variant}: {i}/{len(suite.SCENARIOS)} cases recorded", flush=True)
    finally:
        observations.close()
        for runtime in opened:
            runtime.close()
        summary = score(results) if results else {}
        report = dict(label="First-look paired held-out simulator evaluation; frozen implementations",
                      variant=args.variant, source=source, freeze_valid=manifest(ROOT, extra_files) == source,
                      lock_sha256=hashlib.sha256(args.lock.read_bytes()).hexdigest(),
                      groups=dict(Counter(r["group"] for r in results)),
                      complete=len(results) == lock["scenario_count"], elapsed_s=time.time() - start,
                      summary=summary, runs=results)
        with args.out.open("x") as file:
            file.write(json.dumps(report, indent=2, default=str) + "\n")
        print(json.dumps(summary, indent=2), flush=True)
    if not report["freeze_valid"] or not report["complete"]:
        raise SystemExit("Incomplete or invalid freeze; do not claim a held-out result")


if __name__ == "__main__":
    main()
