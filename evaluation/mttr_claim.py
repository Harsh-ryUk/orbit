"""What an MTTR-reduction claim requires, and what the data supports. `python -m evaluation.mttr_claim [--target 0.7]`

reduction = 1 - T_orbit / T_human, so a target reduction fixes how slow the human baseline must be. This prints (1) ORBIT's measured
times from the real-stack runs, (2) the human median each target would require, and (3) if human sessions exist, the measured reduction
with a bootstrap 95% interval. It never fills in a human number that was not measured.
"""
import argparse
import json
import random
from pathlib import Path
from statistics import median

REPORTS = Path(__file__).parent / "reports"


def load(name):
    p = REPORTS / name
    return [json.loads(l) for l in p.read_text().splitlines() if l.strip()] if p.exists() else []


def boot(h, o, n=4000, seed=1):
    rng = random.Random(seed)
    xs = sorted(1 - median(rng.choices(o, k=len(o))) / median(rng.choices(h, k=len(h))) for _ in range(n))
    return xs[int(0.025 * n)], xs[int(0.975 * n)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", type=float, default=0.7)
    a = ap.parse_args()
    O = [r for r in load("orbit_real_runs.jsonl") if r.get("detected") and r.get("final") == r.get("expected") == "RECOVERED"]
    H = [r for r in load("human_baseline.jsonl") if r["outcome"] == r["expected"] == "RECOVERED"]
    to = [r["time_to_resolution_s"] for r in O if r.get("time_to_resolution_s")]
    ta = [r["time_to_action_s"] for r in O if r.get("time_to_action_s") is not None]
    print("ORBIT, real stack, recovered runs (alert -> verified recovery):")
    print(f"  n={len(to)}  median {median(to):.0f}s  range {min(to):.0f}-{max(to):.0f}s;  alert -> first action median {median(ta):.1f}s")
    print(f"  so ~{median(to) - median(ta):.0f}s of ORBIT's time is the action + verification window that ANY responder also pays.")
    print("\nHuman median (alert -> verified recovery) that a given reduction would require:")
    for r in (0.3, 0.5, 0.7, 0.9):
        print(f"  {r:.0%} reduction needs human median >= {median(to) / (1 - r):.0f}s ({median(to) / (1 - r) / 60:.1f} min)")
    print(f"  Even with INSTANT diagnosis, a human is slower than ORBIT only by the ~{median(ta):.0f}s ORBIT spends before acting: "
          f"best case reduction ~{median(ta) / median(to):.0%}.")
    if not H:
        print("\nNo human sessions recorded: there is no measured reduction. Collect them (docs/human-baseline.md), then rerun.")
        return
    th = [r["time_to_resolution_s"] for r in H]
    lo, hi = boot(th, to)
    red = 1 - median(to) / median(th)
    print(f"\nMeasured: human n={len(th)} median {median(th):.0f}s; reduction {red:.0%} (95% bootstrap CI {lo:.0%} to {hi:.0%}).")
    print(f"Target {a.target:.0%} is {'inside' if lo <= a.target <= hi else 'outside'} that interval; "
          f"{'supported' if lo >= a.target else 'NOT supported at the lower bound'}.")


if __name__ == "__main__":
    main()
