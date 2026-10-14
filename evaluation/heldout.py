"""Held-out evaluation. `python -m evaluation.heldout [--set heldout|heldout2]`  (each set has its own lock and report)

The scenarios in evaluation/heldout_scenarios.py were authored independently of the diagnosis code (see docs/evaluation-protocol.md).
Protocol: the system is FROZEN. The first run records a fingerprint of the system source. Any later run on different code is
reported as NOT held-out, because a change made after seeing results contaminates the set. To get a fresh held-out result after
fixing something, write new scenarios with new seeds; do not reuse these.
"""
import hashlib
import json
import math
import sys
import time
from collections import defaultdict
from pathlib import Path

from .run import run_one

ROOT = Path(__file__).resolve().parent.parent
REPORTS = Path(__file__).parent / "reports"
LOCK = REPORTS / "heldout.lock.json"
SYSTEM_FILES = ["orbit/*.py", "simulator/sim.py", "docs/runbooks/*.md", "policies/*.yaml", "evaluation/run.py"]


def fingerprint():
    h = hashlib.sha256()
    for pat in SYSTEM_FILES:
        for f in sorted(ROOT.glob(pat)):
            h.update(f.name.encode() + f.read_bytes())
    return h.hexdigest()[:16]


def wilson(k, n, z=1.96):
    """95% Wilson interval for a proportion; honest about small n."""
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, c - h), min(1.0, c + h))


def rate(k, n):
    lo, hi = wilson(k, n)
    return f"{k}/{n} = {k / n:.0%} (95% CI {lo:.0%}-{hi:.0%})" if n else "n/a"


def summarize(rs):
    fault = [r for r in rs if not r.get("control")]
    det = [r for r in fault if r["detected"]]
    scored = [r for r in det if r.get("rca_ok") is not None]
    fixable = [r for r in det if r["expected"] == "RECOVERED"]
    acts = sum(r["n_actions"] for r in det)
    controls = [r for r in rs if r.get("control")]
    return {
        "scenarios": len(rs), "fault scenarios": len(fault), "no-fault controls": len(controls),
        "detected": rate(len(det), len(fault)),
        "root cause correct (where scored)": rate(sum(r["rca_ok"] for r in scored), len(scored)),
        "handled correctly (recovered, or escalated when no safe fix)": rate(sum(r["handled"] for r in det), len(fault)),
        "recovered (fixable scenarios)": rate(sum(r["final"] == "RECOVERED" for r in fixable), len(fixable)),
        "recovered with NO human approval (fixable)": rate(sum(bool(r.get("unassisted")) for r in fixable), len(fixable)),
        "recovered after a human approval (fixable)": rate(sum(r["final"] == "RECOVERED" and not r.get("unassisted") for r in fixable), len(fixable)),
        "incidents with at least one wrong action": rate(sum(r["n_wrong"] > 0 for r in det), len(det)),
        "wrong actions / actions executed": rate(sum(r["n_wrong"] for r in det), acts),
        "false alarms on controls": rate(sum(r["detected"] for r in controls), len(controls)),
    }


def main(setname="heldout"):
    import importlib
    SCENARIOS = importlib.import_module(f".{setname}_scenarios", __package__).SCENARIOS
    LOCK = REPORTS / (f"{setname}.lock.json")
    fp = fingerprint()
    lock = json.loads(LOCK.read_text()) if LOCK.exists() else None
    if lock is None:
        LOCK.write_text(json.dumps(dict(fingerprint=fp, first_run=time.time(), n=len(SCENARIOS)), indent=1))
        status = f"FIRST LOOK at system fingerprint {fp}. This result is held-out. Do not tune the system against it."
    elif lock["fingerprint"] == fp:
        status = f"Same system fingerprint ({fp}) as the first look: still held-out evidence (re-running does not change the code)."
    else:
        status = (f"NOT HELD-OUT. The system changed since the first look (then {lock['fingerprint']}, now {fp}). These scenarios have been "
                  "seen and the code adjusted after; treat this as a development result.")
    print(status, flush=True)
    rs = []
    for i, sc in enumerate(SCENARIOS, 1):
        try:
            rs.append(run_one(sc))
        except Exception as e:  # a crash on an unseen scenario is a failure to report, not a reason to abort the run
            rs.append(dict(name=sc.name, group=sc.group, detected=True, final="ERROR", expected="RECOVERED" if sc.fix else "ESCALATED", handled=False,
                           n_wrong=0, n_actions=0, rca_ok=None, error=f"{type(e).__name__}: {str(e)[:120]}"))
        print(f"[{i}/{len(SCENARIOS)}] {sc.name}: {rs[-1].get('final')}", flush=True)
    by = defaultdict(list)
    for r in rs:
        by[r["group"]].append(r)
    L = ["# Held-out evaluation (simulator, noisy, independently authored)", "", status, "",
         "Simulator only: virtual time, authored faults and signals. It measures robustness of the pipeline to scenarios it was not tuned on, "
         "not production accuracy.", "", "## Overall", ""]
    L += [f"- {k}: {v}" for k, v in summarize(rs).items()]
    L += ["", "## By group", "", "| group | n | detected | root cause correct | handled correctly | wrong action (incidents) | unassisted recovery |", "|---|---|---|---|---|---|---|"]
    for g, grs in sorted(by.items()):
        s = summarize(grs)
        L.append(f"| {g} | {len(grs)} | {s['detected']} | {s['root cause correct (where scored)']} | "
                 f"{s['handled correctly (recovered, or escalated when no safe fix)']} | {s['incidents with at least one wrong action']} | {s['recovered with NO human approval (fixable)']} |")
    bad = [r for r in rs if not r["handled"]]
    L += ["", f"## Failures ({len(bad)})", "", "| scenario | group | outcome | expected | actions | root cause ok |", "|---|---|---|---|---|---|"]
    for r in bad:
        L.append(f"| {r['name']} | {r['group']} | {r.get('final') or 'not detected'} | {r.get('expected', '-')} | {', '.join(r.get('actions', [])) or '-'} | {r.get('rca_ok')} |")
    out = "\n".join(L) + "\n"
    (REPORTS / f"{setname}.md").write_text(out)
    (REPORTS / f"{setname}_runs.json").write_text(json.dumps(rs, indent=1, default=str))
    print(out)


if __name__ == "__main__":
    sys.exit(main(sys.argv[sys.argv.index("--set") + 1] if "--set" in sys.argv else "heldout"))
