# ORBIT — Observe. Reason. Act. Verify.

ORBIT investigates service incidents using metrics, logs, traces, and deployment history. It applies a deterministic safety policy to
allowlisted repairs, requires an authorized human for high-risk actions, and verifies recovery from telemetry.

## Run

```bash
uv venv --python 3.12 && uv pip install -e ".[dev]"
.venv/bin/python -m pytest              # behavior tests
.venv/bin/python -m evaluation.run      # 12 fault scenarios -> evaluation/reports/latest.md
.venv/bin/python -m orbit.auth add-user local-admin --role admin  # choose a password at the prompts
.venv/bin/uvicorn orbit.api:app         # API; docs at /docs
```

Open the dashboard and sign in with the local account you created. There are no default accounts or passwords.
See [authentication and account setup](docs/authentication.md) for roles, API sessions, and account management.

Authenticated API demo: `POST /api/sim/inject {"name":"bad_deploy","delay":228}` → `POST /api/sim/advance {"seconds":300}`
→ `POST /api/detect` (investigates; stops at `AWAITING_APPROVAL`) →
`POST /api/incidents/{id}/remediation/approve {"approved":true,"action_id":"A1"}`.
API requests use the session cookie from `/api/auth/login`; writes also require its returned `csrf_token` in `X-CSRF-Token`.
Use the actual proposed action ID. The approval actor is taken from the signed-in user; request bodies cannot supply a `by` or `role`.

## First-pass RCA benchmark

ORBIT compares recent and earlier service-level symptoms to keep a fading disturbance from drawing attention away from an ongoing fault.
The published release and updated candidate were scored on the same **100 fresh, frozen simulator faults**. Each score uses the first audited
cause category, including missed or unknown diagnoses in the denominator.

| Measure | Published baseline | Updated candidate |
|---|---:|---:|
| First-pass root-cause analysis accuracy | 80/100 | **95/100** |
| Correct first diagnosis with transient distractors | 31/40 | **39/40** |
| Verified recoveries among fixable cases | 45/68 | **54/68** |
| Wrong-action, unauthorized, or duplicate dispatches | 0/45 | **0/54** |

The candidate preserved all 80 prior correct diagnoses and denied 132/132 viewer or operator approval or rejection attempts in the simulator harness.
The suite uses 24 synthetic mechanism profiles. [Frozen protocol, case-level results, and replay commands](evaluation/reports/rca_transient_20261209/report.md).

## Verified release results

| Check | Result |
|---|---|
| Docker release acceptance | **4/4 scenarios passed** and **71/71 assertions passed** across authorization, rollback and crash recovery, and database restart |
| Docker execution | **4 remediation commands confirmed, zero duplicates**. The suite tests both a saved command result and an uncertain outcome after a crash. |
| Live authorization | **44/44 checks passed**, including approval and rejection permissions before and after an API restart |
| Simulator regression replay | **21/36** fixable cases recovered and **0/21** dispatches used a wrong action type across 56 previously evaluated scenarios |

The Docker results come from the instrumented reference stack with injected faults. See the [release report and recorded evidence](evaluation/reports/release_acceptance/final-decision.md).

## CI checks

[ORBIT CI](.github/workflows/ci.yml) runs on pushes, pull requests and manual dispatch. Python 3.10 and 3.12 jobs check authentication,
the approval and rejection role matrix, durable storage, audit integrity, and checkpoint recovery. Three Docker jobs test live authorization,
crash recovery, and database-pool recovery with an independent check for exactly one restart. The `ORBIT CI passed` gate requires all five
test jobs to succeed. GitHub Actions retains the reports and Docker diagnostics as artifacts.

## Real stack (docker compose)

```bash
docker compose -p orbit -f infra/docker/docker-compose.yml up -d --build   # ~1 min first time
.venv/bin/python -m evaluation.real bad_deploy redis_down                  # real-time scenarios, writes evaluation/reports/real.md
```

Opt-in real restart/replay test: `.venv/bin/python -m evaluation.restart_real` (about 10-15 minutes with the stack already running).
It injects faults into the local `orbit` reference applications, kills isolated HTTP API processes at checkpoint/execution boundaries,
checks pending approvals and command dispatch counts against Docker events, and restores healthy applications after each case.
Each run uses new files under `data/restart_recovery/`; timestamped results and raw dispatch evidence are saved under
`evaluation/reports/restart_recovery_real/`. The existing real incident database, audit file, and operations-state file are fingerprinted
before and after the run and must remain unchanged. This suite exercises two targeted restart scenarios on the reference stack.

To run the database-pool recovery check on that stack, pick a fresh output path. The test injects a leak in `users`, verifies recovery, and
requires exactly one `restart` event on the live Docker stream.

```bash
mkdir -p artifacts
.venv/bin/python -m evaluation.release_db_real --out artifacts/database-real.json
```

```
loadgen -> orders -> payments -> external (mock provider)      all emit OTLP (traces, metrics, logs)
              \-> redis, postgres                                       |
                                                                  OTel Collector
                                              Tempo (traces) <--------- + --------> Loki (logs)
                                                                      Prometheus (scrapes collector)
```
`orbit/real.py` (`RealTarget`) implements the same target interface as the simulator. It queries Prometheus with PromQL, Loki with LogQL,
and Tempo with TraceQL. Remediation runs only allowlisted actions through
`docker compose` on the host (no generic exec). Faults are injected by `RealTarget.inject()` (chaos tooling ORBIT's tools cannot reach):
bad deploy (v2.8.1 holds DB connections), config regression (tight timeout), connection leak, memory leak, Redis stop, provider outage.
Host ports: Prometheus 19090, Loki 13100, Tempo 13200, apps 18001-18004. Tear down: `docker compose -p orbit -f infra/docker/docker-compose.yml down -v`.

## Held-out evaluation (trust this more than the development numbers)

Two independently authored sets, each run **once**, with the system frozen and fingerprinted before the run (`docs/evaluation-protocol.md`, reports in
`evaluation/reports/heldout*.md`). The authors were separate agents forbidden from reading the diagnosis code; the second was told to be adversarial. Simulator
only, same model family as the system's author, synthetic signals. Set 1 is spent as development data because I changed the system after seeing it.

| first look | set 1 (81, historical) | set 2 (101, adversarial, historical) |
|---|---|---|
| incident detected | 70/70 | 84/84 |
| false alarms on no-fault controls | 0/11 | 0/17 (0-18%) |
| root cause correct | 86% (74-93%) | 82% (71-89%) |
| handled correctly (recovered, or escalated when no safe fix) | 84% (74-91%) | 81% (71-88%) |
| recovered, fixable scenarios | 80% | 75% (64-84%) |
| recovered with NO human approval | 33% | 15% (9-26%) |
| incidents with any wrong action | 21% (13-32%) | 14% (8-23%) |
| ...of which fully autonomous (no approval) | 3/70 | 1/84 |

**What I changed between the sets, and what that did and did not buy.** Re-diagnosing from fresh telemetry after a partial fix, looking again before acting on a weak
diagnosis, an "unknown" hypothesis so weak evidence escalates, rolling-median smoothing, and two bug fixes (rolled-back changes counted as evidence; a "+0.00 s
bottleneck" earned credit). On the *development data* these took handled from 84% to 90%, wrong-action incidents from 21% to 2%, and fixed combined faults. **On the fresh set the
gain was much smaller: handled 81% and wrong-action incidents 14%.** That gap between 90% on data I tuned on and 81% on data I did not is the point of having held-out sets; the
development numbers were optimistic. Set 2 is also deliberately harder (mild faults near thresholds, triple faults, config changes that mimic memory or DB faults), so the two
columns are not a like-for-like comparison and I am not claiming an improvement from them.

**What the fresh failures look like.** All 16 failures ended in escalation, none in a wrong "recovered" claim; 10 of them took no action at all (mild faults and faults that
resemble known ones are now reported as "unknown"). Wrong actions were mostly approval-gated (11 of 12; this harness approves every request, so a human might have refused) and
concentrated in decoys (a harmless change is rolled back before the real cause is found) and in config-change faults that look like DB or memory faults (restart tried first).
Recovery without a human fell to 15% because the added caution lowers confidence below the policy's 60% gate, which sends most actions to a person. That is a deliberate
safety trade, and it is the opposite of a "90% autonomous" claim.

**CV claims vs this evidence.** "95%+ RCA": not supported (82-86% held-out, lower bounds 71-74%). "90%+ autonomous": not supported (15-33%). "50+ scenarios": true
(about 200 simulator scenarios across development and two held-out sets, plus 7 fault types on the real stack), but synthetic. "70% MTTR cut": still needs the human baseline.
A defensible line: "evaluated on two independently authored held-out sets (182 scenarios): 100% detection, 0 false alarms on 28 controls, ~82% correct handling, with safety gating
that kept fully autonomous wrong actions to 4 of 154 incidents". Both held-out sets are spent for tuning. The [evaluation protocol](docs/evaluation-protocol.md) records later experiments.

**Real-stack results (`evaluation/reports/real.md`): 7 scenarios, one run each.** RCA correct 7/7, six recovered with telemetry-verified
recovery in 65-130s (mean 77s), the provider outage correctly escalated, no wrong actions, 2 human approvals (rollbacks) and 1 escalation.
That includes the decoy case (benign deploy right before a connection leak): diagnosed `database` at 85% and fixed with a restart, no wrong rollback.
Caveats: n=1 per scenario, so no variance; the faults and the signals the app emits were authored by me alongside the hypothesis tests, and
all seven scenarios are single-fault, single-service. This shows the pipeline works on real telemetry; it does not show it generalizes to
production. CPU saturation is not available on the compose target (`scale_service` raises: no load balancer in front of replicas).
The adapter's parsing and rollback logic are covered by offline tests (`tests/test_real.py`).

## Dashboard (Next.js)

```bash
.venv/bin/uvicorn orbit.api:app --port 8000          # API; ORBIT_TARGET=sim (default) or real (needs the docker stack)
cd apps/web && npm install && npm run dev            # http://localhost:3000
```
Pages: **Dashboard** (active incidents, awaiting approval, recovery and automation rate, median MTTR, service health, recent changes, and in
simulator mode a one-click "inject fault and run to alert"), **Incident** (lifecycle, approve/reject gate, RCA with supporting and contradicting
evidence, timeline, hypothesis board and evidence graph, evidence list, metric charts with baselines, log signatures, trace analysis,
Laya and policy decisions, recovery verification, agent trace, hash-chained audit log), **Evaluation** (real-stack runs, simulator suite, human
baseline vs ORBIT once sessions exist). The UI polls every few seconds; there is no websocket push. In simulator mode incidents are in memory and
reset when the API restarts. Verified: production build, typecheck, lint, the full inject-detect-approve-recover flow on the simulator, phone
width (375px, no horizontal overflow), and the API in `ORBIT_TARGET=real` against the live stack: health and stats, simulator controls refused, and one real memory-leak incident run through the API (detected, RCA `memory` 98%, auto-restart, recovery verified in 64s, real metric series and audit trail returned). The browser UI itself was only exercised against the simulator.
Authentication: local password login, persistent eight-hour sessions, viewer/operator/approver/admin permissions, CSRF protection, and
server-attributed approvals are implemented. Browser verification covered sign-in, session reload, sign-out, disabled viewer approval
controls, and an admin-approved simulator rollback with identity and role recorded in the audit log. Use HTTPS with secure cookies for
deployment outside local development; configuration is described in [the authentication guide](docs/authentication.md).
Not built: SSO/OIDC, MFA, live voice, real-time push.

## Pipeline (LangGraph, `orbit/graph.py`)

Evidence is scoped to the service being diagnosed: log signatures, span statistics, hypothesis candidates, incident memory, and decision
context retain service ownership. A caller incident can shift focus to a downstream resource failure when traces and that service's metrics
corroborate it. Ambiguous attribution retains the current focus. The [release acceptance report](evaluation/reports/release_acceptance/final-decision.md)
records real Docker checks for approvals, rollback recovery, duplicate prevention, and verified database-pool recovery.

intake → triage (Laya severity) → collect (metrics, deployment, **log**, **trace** agents) → timeline → generate hypotheses →
**test hypotheses against live telemetry** → RAG (runbooks + incident memory) → RCA → remediation candidates →
Laya action/risk/approval → **policy gate** → [human approval] → execute → **verify recovery** → memory | replan | escalate.

Safety properties (all covered by `tests/test_orbit.py`):
- Tools are an allowlist with exact typed params; no shell, no free-form commands (`orbit/tools.py`).
- Final approval = most restrictive of Laya, per-action policy, and RCA confidence (`orbit/policy.py`, `policies/policy.yaml`). A 99%-confident rollback still needs a human.
- Recovery requires metrics to return to healthy thresholds. The simulator and real stack use different sampling windows (`orbit/verify.py`, `orbit/real.py`).
- Max 3 attempts, then escalate. Rejected approval = nothing executes.
- Hash-chained audit log with secret redaction (`orbit/store.py`).
- Historical incidents are evidence (a small score nudge), never instructions.

File-backed storage commits incident creation, updates, and incident memory before returning. On restart it restores and validates the
entire audit history, so the audit API includes events from earlier processes and new events extend the existing chain. Audit appends
are flushed and synced before being added to the in-memory history. A malformed, truncated, or broken chain is rejected without modifying
the file; restore a verified copy before reopening the store. A failed audit write also blocks further appends until the store is reopened
and the file validated. A complete final JSON record without a trailing newline is accepted and safely extended.

File-backed stores also use LangGraph's SQLite checkpointer, in the **same database** as incidents, through a separate connection.
Graph invocations use `durability="sync"` so a completed step is checkpointed before the next step starts. The real target uses
`data/orbit_real.db` (incidents, memory, checkpoints) and `data/audit_real.jsonl`. The default simulator still uses an in-memory store and
`MemorySaver`; restarting the simulator intentionally resets its target and incident state.

After restarting the API with the same real target and database:

- `POST /api/incidents/{id}/resume` continues the latest saved workflow; `/investigate` has the same start-or-resume behavior.
- A pending human approval stays paused. Use the existing `POST /api/incidents/{id}/remediation/approve` with
  `{"action_id":"A1","approved":true}` (or `false`) as an authenticated approver/admin to record the decision and continue.
  Use the current pending action's ID and include the session's CSRF header. A decision saved before a crash is retained and cannot
  be replaced by a different decision; `/resume` continues it.
- Completed incidents return their saved result. A legacy in-progress incident without a checkpoint returns HTTP 409 for manual review,
  rather than starting over. Resumption is requested explicitly; startup does not dispatch remediation.

Remediation records include an execution marker committed **before** command dispatch. If execution finished and its result was saved but
the graph checkpoint was not, resumption reuses the result. If a crash leaves the execution outcome unknown, ORBIT marks it `unknown` and
escalates for manual reconciliation instead of dispatching it again. This avoids blind retries; it does not claim exactly-once execution
across external systems. Partial investigation nodes can rerun from their last checkpoint. Saved approval/action receipts prevent duplicate
approvals and action dispatch, and recovery records retain their original resolution time.

Run one ORBIT process/writer per audit file; starts, resumes, and approvals are serialized within that runtime. SQLite writes, graph
checkpoints, and JSONL audit appends remain separate transactions. The API closes its owned database connections on shutdown; custom
integrations should call `Orbit.close()` when finished. Storage regressions are covered by `tests/test_store.py`; checkpoint recovery,
approval recovery, execution crash windows, and an abrupt process exit are covered by `tests/test_checkpoint_recovery.py`.

## Honest status

**Laya is integrated but is not better than the heuristic, and is not the default.** `orbit/laya_real.py` runs the real
[Laya](https://github.com/NandhaKishorM/laya) (base English checkpoint, pinned revision) behind the same decision contract; select it with
`ORBIT_LAYA=laya`. The heuristic (`orbit/laya.py`, logged as `laya-heuristic`) stays the default and the fallback. Laya is advisory only: it can raise a risk
rating but not lower it, recovery is decided by telemetry, the attempt cap is deterministic, and policy decides what may execute (tested with a fake predictor).
**Measured, zero-shot, 12 simulator scenarios** (`evaluation/reports/laya_vs_heuristic.md`): pipeline handled 4/12 correctly vs 12/12 for the heuristic; on a full
remediation menu Laya scored 25% (random 20%, always-`restart` 42%) because it answers `no_action` almost every time, and six prompt variants did not change that
(`evaluation/reports/laya_prompt_ablation.md`). The failure was safe (0 wrong actions executed; it escalated instead), but it is not useful out of the box.
Latency on this laptop (MPS) was 120-1200 ms per decision, not the ~33 ms Laya quotes for a T4. Untested: the `laya-typed-decisions` checkpoint, fine-tuning on
ORBIT incident data (Laya's docs report 0.36 -> 0.77 on their benchmark after fine-tuning), and a general-LLM comparison (no LLM provider is wired in).
No Laya-vs-LLM claim can be made. Laya's own docs also say its confidence is not calibrated as shipped.

Evaluation numbers are measured on the **simulator** (virtual time) and measure the pipeline, not production.
The 12 development cases had 12/12 correct diagnoses and 12/12 recoveries or correct escalations. The simulator's log messages and
span names are authored by me alongside the faults, and the hypothesis tests were tuned against these 12 scenarios.
The agent logic is generic (signature grouping with variable parts stripped, span-set diff vs baseline, latency-bottleneck
attribution, failing-path extraction), but 100% here is not evidence it will hold on real telemetry.
The ablation in `evaluation/reports/latest.md` is the meaningful result: without logs/traces RCA drops to 11/12 and the
decoy case (`db_exhaustion_decoy_deploy`: benign deploy shortly before a DB leak) rolls back the wrong thing before replanning.
Traces fix it because the benign deploy introduces no new span operations. If the logs/traces backend is down, ORBIT
degrades to metrics-only instead of failing (tested).
"Wrong-action rate" counts actions outside the ground-truth fix set because the simulator cannot make things worse.

## Not built yet (deliberate)

| Spec item | State |
|---|---|
| Prometheus/Loki/Tempo/OTel stack, Docker Compose | **done** (`infra/docker`, `orbit/real.py`); 7 real scenarios run once each |
| Qdrant RAG | runbooks are front-matter markdown; memory is Jaccard over symptoms (swap point marked) |
| PostgreSQL / Redis | SQLite |
| Authentication / role-based approvals | local users, persistent sessions, CSRF, role gates and server-attributed decisions implemented |
| Websocket push | not started |
| LiveKit voice | Phase 2 |
| Rollback-on-failed-remediation (undo) | no current tool has a meaningful undo; failed actions are left in place and replanned |
| `hypotheses/{id}/test`, `remediation/execute` endpoints | tests run during investigation; `approve` is the execution trigger |
| Laya vs LLM experiment, 50+ scenarios | after Laya integration |
