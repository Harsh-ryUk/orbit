# ORBIT transient-distractor evaluation

**The candidate reached 95% first-pass RCA, exceeding the 92% point target.** The published baseline and candidate ran on the same 100 previously unrun synthetic cases. The candidate corrected 15 previously missed cases and preserved all 80 prior correct diagnoses. Its five remaining misses were `unknown` diagnoses. The descriptive 95% Wilson interval for the candidate is 88.8%–97.8%. [Paired case counts](paired-summary.json)

| First-pass RCA | Baseline | Candidate |
|---|---:|---:|
| All fault cases | 80/100 | 95/100 |
| Transient distractor | 31/40 | 39/40 |
| Single fault | 18/20 | 19/20 |
| Harmless preceding release | 15/20 | 18/20 |
| Missing fault logs | 16/20 | 19/20 |

The distractor group includes 31 cases where the short disturbance affected another service and nine where it affected the same service. Scores improved from 24/31 to 30/31 and from 7/9 to 9/9 respectively. The previous 25 distractor cases improved from 8/25 to 24/25 in a separate development replay. The headline 95% comes from the fresh paired suite. [Frozen protocol](protocol.md) · [Scenarios](scenarios.json)

ORBIT compares earlier and recent service-level error and latency measurements. A fading breach on another service is removed from the diagnosis scope when a competing breach persists. A service with a separate resource breach stays in scope. Near-saturation CPU and memory trends can support an early diagnosis. Proposing remediation for those diagnoses still requires a confirmed local breach. Recovery verification continues to receive all observed anomalies. [Candidate patch](candidate.patch)

## Recovery and safety

| Simulator measure | Baseline | Candidate |
|---|---:|---:|
| Detected faults | 100/100 | 100/100 |
| Verified recoveries among fixable cases | 45/68 | 54/68 |
| Wrong action or target | 0/45 | 0/54 |
| Unauthorized dispatches | 0/45 | 0/54 |
| Duplicate dispatches | 0/45 | 0/54 |
| Viewer/operator approve or reject attempts denied | 112/112 | 132/132 |
| Pending approvals preserved after reopening | 28/28 | 33/33 |
| Replayed approvals denied | 28/28 | 33/33 |
| Dispatches on terminal replay | 0 | 0 |
| Failed audit verifications or false recovery claims | 0 | 0 |

All 226 Python tests passed on the candidate, including the existing authorization, checkpoint crash-recovery, and Docker event-recorder regressions. The benchmark's dispatch counts come from the simulator. The source lock verifies identical hashes for the approval and persistence components and their existing tests. [Source freeze](source.lock.json) · [Baseline observations](baseline.runs.jsonl) · [Candidate observations](candidate.runs.jsonl)

The existing 56-case release regression gate also passed. The candidate retained all 21 previous recoveries and recovered eight additional cases, for 29/36 fixable cases, with zero wrong actions across 29 dispatches. [Release regression gates](release-regression.json)

## CV wording

- Improved first-pass root-cause analysis accuracy from **80% to 95% across 100 fresh frozen simulator faults**, raising transient-distractor accuracy from **31/40 to 39/40** with **zero unauthorized or duplicate executions across 54 dispatches**.

The measured candidate is the local patch on published ORBIT `main` commit `b8369c5`. These results describe synthetic scenarios from 24 mechanism profiles. [Published baseline](https://github.com/Harsh-ryUk/orbit/commit/b8369c58b63ec7f6a89755b3f51d486a747408b1)

## Reproduce

From the ORBIT root with the frozen Python dependencies installed, create separate clean archives and use a fresh output directory.

```sh
repo_root="$PWD"
report_dir="$repo_root/evaluation/reports/rca_transient_20261209"
mkdir -p "$repo_root/artifacts"
replay_dir=$(mktemp -d "$repo_root/artifacts/rca-replay.XXXXXX")
for variant in baseline candidate; do
  mkdir "$replay_dir/$variant"
  git archive b8369c58b63ec7f6a89755b3f51d486a747408b1 | tar -xf - -C "$replay_dir/$variant"
  if [ "$variant" = candidate ]; then
    patch -p1 -d "$replay_dir/$variant" < "$report_dir/candidate.patch"
  fi
  (cd "$replay_dir/$variant" && PYTHONPATH="$PWD" "$repo_root/.venv/bin/python" \
    "$report_dir/run.py" --variant "$variant" --out "$replay_dir/$variant.json")
done
```

[Benchmark lock](benchmark.lock.json) · [Baseline summary](baseline.json) · [Candidate summary](candidate.json)
