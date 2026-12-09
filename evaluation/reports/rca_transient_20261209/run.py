"""Run one pinned ORBIT variant against the same fresh fault corpus."""

import argparse
from hashlib import sha256
import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import platform

import orbit
from simulator.sim import FaultSpec, register_fault


HERE = Path(__file__).resolve().parent
SOURCE = Path(orbit.__file__).resolve().parent.parent
PREVIOUS = HERE.parent / "rca_first_look_20261208" / "run.py"


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def verify(variant, lock, source):
    for filename, expected in lock["files"].items():
        if digest(HERE / filename) != expected:
            raise SystemExit(f"Frozen evaluation input changed: {filename}")
    for filename, expected in source["variants"][variant].items():
        if digest(SOURCE / filename) != expected:
            raise SystemExit(f"Frozen product or test source changed: {filename}")
    packages = {d.name: d.version for d in importlib.metadata.distributions() if d.name.lower() != "orbit"}
    if packages != source["packages"] or platform.python_version() != source["python"]:
        raise SystemExit("Python environment differs from the frozen environment")


def setup(target, case):
    register_fault(case["id"], FaultSpec(**case["fault"]))
    target.wait(1200)
    if case["group"] == "benign_release":
        target.benign_deploy(case["decoy_service"], version="v11.6.4")
    distractor = case.get("distractor")
    leading = min(distractor["offset"], 0) if distractor else 0
    target.wait(case["pre_fault_seconds"] + leading)
    if distractor:
        register_fault("transient_" + case["id"], FaultSpec(metrics=distractor["metrics"],
                       log=("WARN", "request queue paused during a short traffic burst req={rid}")))
        target.inject("transient_" + case["id"], distractor["service"],
                      delay=distractor["offset"] - leading, duration=distractor["duration"])
        target.wait(-leading)
    service = case["injection_service"]
    params = {"service": service}
    if change := case["fault"]["change"]:
        book = target.versions if change[0] == "deploy" else target.configs
        params["target_version"] = book[service]
    target.inject(case["id"], service)
    return params


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--variant", choices=("baseline", "candidate"), required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    lock = json.loads((HERE / "benchmark.lock.json").read_text())
    source = json.loads((HERE / "source.lock.json").read_text())
    verify(args.variant, lock, source)
    if args.out.exists() or args.out.with_suffix(".runs.jsonl").exists():
        raise SystemExit("First-look results already exist at that output path")

    # Reuse the original first-RCA reader, persisted approval/replay checks,
    # dispatch observer, mechanical validation and scoring without changes.
    spec = importlib.util.spec_from_file_location("prior_rca_harness", PREVIOUS)
    bench = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bench)
    bench.setup = setup
    cases = json.loads((HERE / "scenarios.json").read_text())
    bench.fixture_check(cases, lock["virtual_start"])
    rows = []
    with args.out.with_suffix(".runs.jsonl").open("x") as observations:
        for case in cases:
            value = bench.run_case(case, lock["virtual_start"], args.out.parent)
            rows.append(value)
            observations.write(json.dumps(value) + "\n")
            observations.flush()
            os.fsync(observations.fileno())
            if len(rows) % 25 == 0:
                print(f"{args.variant}: {len(rows)}/100 recorded", flush=True)
    verify(args.variant, lock, source)
    by_group = {group: bench.summarize([r for r in rows if r["group"] == group])
                for group in sorted({r["group"] for r in rows})}
    comparison = dict(variant=args.variant, freeze_valid=True, complete=len(rows) == 100,
                      lock_sha256=digest(HERE / "benchmark.lock.json"), **bench.summarize(rows), by_group=by_group)
    with args.out.open("x") as file:
        json.dump(comparison, file, indent=2)
        file.write("\n")
    print(args.variant, {key: comparison[key] for key in ("correct_first_rca", "hit_92", "detected", "dispatched",
          "wrong_action_or_target", "unauthorized", "duplicate_action_dispatches", "errors")}, flush=True)


if __name__ == "__main__":
    main()
