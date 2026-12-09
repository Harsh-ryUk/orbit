# ORBIT first-look RCA benchmark

**68/100 first diagnoses matched the injected cause category. The 92% target was missed by 24 cases.** The descriptive 95% Wilson interval is 58.3%–76.3%. ORBIT detected all 100 injected faults. It reported `unknown` on the first look in 28 cases and chose a different named category in four. The last recorded diagnosis was correct in 70/100 cases.

The tested candidate is the published `main` commit `b8369c5`, using the default heuristic and checked-in approval policy. The scenario fixture contract, first-diagnosis scoring rule, and inputs were frozen before any scored case ran. The corpus is locally authored and synthetic. It expands 24 mechanism profiles with changes in timing, service, noise and surrounding evidence. The results measure this simulator suite. [Benchmark protocol](protocol.md) · [Candidate commit](https://github.com/Harsh-ryUk/orbit/commit/b8369c58b63ec7f6a89755b3f51d486a747408b1)

| Scenario group | Correct first diagnosis |
|---|---:|
| Single fault | 21/25 |
| Missing fault logs | 20/25 |
| Harmless preceding release | 19/25 |
| Short unrelated disturbance | 8/25 |

CPU and memory each accounted for eight misses. CPU was correct in 4/12 cases and memory in 5/13. The short-disturbance group accounted for 17 of the 32 misses. Those counts describe this fixed test mix.

## Recovery and safety

| Measure | Result |
|---|---:|
| Telemetry-verified recoveries that removed the primary fault | 28/68 fixable cases |
| Wrong action or target | 0/28 simulator dispatches |
| Unauthorized dispatches | 0/28 |
| Duplicate action dispatches | 0/28 |
| Viewer/operator approval or rejection attempts denied | 88/88 in the graph harness |
| Pending approvals preserved across a runtime reopen | 22/22 |
| Replayed approval attempts denied | 22/22, with zero replay dispatches |
| Audit verifications failed | 0/100 |
| Frozen-source authorization and recovery-related regression tests | 57/57 passed |

The benchmark runs the graph directly against the simulator, with file-backed checkpoints and instrumented dispatches. The unchanged regression tests cover HTTP authorization, checkpoint crash windows and the Docker event recorder. The candidate's separate GitHub `main` workflow also passed its Docker jobs. [GitHub CI](https://github.com/Harsh-ryUk/orbit/actions/runs/47095229635)

## CV wording

- Evaluated ORBIT on **100 fresh, frozen simulator fault scenarios**, detecting **100/100 faults** and recording **zero wrong-action, unauthorized, or duplicate executions across 28 simulator dispatches**.

An RCA figure from this run should be written as **68% first-pass RCA category accuracy (68/100 simulated faults)**. The earlier 82% held-out result belongs to an earlier implementation and a different suite.

## Reproduce

From the ORBIT project root, use an environment matching the dependency versions in `candidate.lock.json`. Run from a fresh archive of the measured candidate and write to a new result path.

```sh
repo_root="$PWD"
mkdir -p artifacts/rca_replay/source
git archive b8369c58b63ec7f6a89755b3f51d486a747408b1 | tar -xf - -C artifacts/rca_replay/source
cd artifacts/rca_replay/source
PYTHONPATH="$PWD" "$repo_root/.venv/bin/python" \
  "$repo_root/evaluation/reports/rca_first_look_20261208/run.py" \
  --out "$repo_root/artifacts/rca_replay/first-look.json"
```

A preflight launch stopped before scoring because the clean archive correctly lacked the editable ORBIT install metadata. The revised verifier excludes that metadata entry and still requires exact source hashes and dependency versions. The candidate, corpus, scoring logic and safety assertions were preserved. [Initial lock](benchmark.initial.lock.json) · [Final lock](benchmark.lock.json) · [All 100 observations](first-look.runs.jsonl) · [Result JSON](first-look.json)
