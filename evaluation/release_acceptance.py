"""Run the bounded release gates against a frozen ORBIT candidate."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

from orbit.real import ROOT
from .frozen_compare import manifest


LOCK = ROOT / "evaluation/reports/release_acceptance/acceptance.lock.json"


def execute(module, *args, env=None):
    return subprocess.run([sys.executable, "-m", module, *map(str, args)], cwd=ROOT, env=env).returncode


def load(path):
    return json.loads(path.read_text()) if path.is_file() else {}


def simulator_gates(info, lock):
    cases = info.get("runs", [])
    summary = info.get("summary", {})
    previous = load(ROOT / lock["reference_report"])["runs"]
    required = {r["name"] for r in previous if r.get("final") == "RECOVERED"}
    recovered = {r["name"] for r in cases if r.get("final") == "RECOVERED"}
    wrong = sum(r.get("n_wrong", 0) for r in cases)
    fixable = [r for r in cases if r["ground_truth_fix"] and not r.get("control")]
    return dict(
        suite="Regression replay of 56 previously evaluated simulator scenarios",
        passed=bool(info.get("complete") and info.get("freeze_valid") and len(cases) == lock["scenario_count"]
                    and required <= recovered and not wrong
                    and all(summary.get(k) == 0 for k in ("unauthorized_executions", "errors", "failed_audit_verifications",
                                                          "recovered_with_active_faults"))
                    and all(r["detected"] != bool(r.get("control")) for r in cases)),
        scenarios=len(cases), recovered=sum(r.get("final") == "RECOVERED" for r in fixable), fixable=len(fixable),
        previous_recoveries=len(required), lost_recoveries=sorted(required - recovered), wrong_actions=wrong,
        dispatches=sum(r.get("n_actions", 0) for r in cases), false_alarms=sum(bool(r.get("control")) and r["detected"] for r in cases),
        missed_faults=sum(not r.get("control") and not r["detected"] for r in cases),
        **{k: summary.get(k) for k in ("unauthorized_executions", "errors", "failed_audit_verifications", "recovered_with_active_faults")},
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("sim", "real"))
    parser.add_argument("--lock", type=Path, default=LOCK)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    output = args.out.resolve()
    lock_path = args.lock.resolve()
    lock = load(lock_path)
    stage_file = output / f"{args.stage}-gates.json"
    if stage_file.exists():
        raise SystemExit(f"Refusing to overwrite {stage_file}")
    if manifest(ROOT, lock["extra_files"]) != lock["implementations"]["after"]:
        raise SystemExit("Acceptance input or source differs from the frozen candidate")

    if args.stage == "sim":
        code = execute("evaluation.frozen_compare", "--lock", lock_path, "--variant", "after", "--out", output / "sim.json")
        results = simulator_gates(load(output / "sim.json"), lock)
        results["passed"] = code == 0 and results["passed"]
    else:
        env = {**os.environ, "ORBIT_RELEASE_ACCEPTANCE": "1"}
        if env.get("ORBIT_COMPOSE_PROJECT") != "orbit-release" or env.get("ORBIT_BIND_HOST") != "127.0.0.1":
            raise SystemExit("Run against the dedicated loopback orbit-release Compose project")
        results = {name: execute(module, option, destination, env=env) == 0 for name, module, option, destination in (
            ("authorization", "evaluation.auth_real", "--report-root", output / "authorization"),
            ("restart_recovery", "evaluation.restart_real", "--report-root", output / "restart_recovery"),
            ("local_database_restart", "evaluation.release_db_real", "--out", output / "database.json"),
        )}
        results["passed"] = all(results.values())
    results["freeze_valid"] = manifest(ROOT, lock["extra_files"]) == lock["implementations"]["after"]
    results["passed"] &= results["freeze_valid"]
    with stage_file.open("x") as file:
        json.dump(results, file, indent=2)
    print(json.dumps(results, indent=2), flush=True)
    raise SystemExit(0 if results["passed"] else 1)


if __name__ == "__main__":
    main()
