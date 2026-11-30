# ORBIT real Docker authentication and approval verification

On 30 November 2026, ORBIT passed **43/43 live integration checks**, alongside **107 automated tests** (`.venv/bin/python -m pytest -q`, 14.94 seconds). Viewers and operators could read the real pending investigation, but both approval and rejection returned HTTP 403 before and after an API restart. Every denied request preserved the incident database, LangGraph checkpoints, audit log, dispatch count and Docker container identity. An authorized approver rejected one incident without execution, then approved a fresh investigation of the same fault; ORBIT reached telemetry-verified recovery with exactly one Docker rollback. This is a targeted integration verification of local authentication and role-based approvals, rather than a complete security audit.

## Scope and reproduction

Authorization: the user requested real Docker authentication and role-based approval tests in ORBIT only. See the run's [scope record](../evaluation/reports/auth_real/20261130T070654767362Z/scope.md). The target was the local `orbit` Compose project and an isolated loopback API subprocess using the production `create_app`, authentication store, graph and `RealTarget`. The shared restart-test worker supplied dispatch recording and a test-only readiness endpoint; its crash modes were not enabled. The controller killed and restarted only its owned API process while approval was pending.

The run used private incident, checkpoint, audit, operations-state and authentication files under `data/auth_real/20261130T070654767362Z/`. Random passwords stayed in memory and session tokens were excluded from evidence. The run confirmed that existing application data and tested production source files kept the same content hashes. No remote repository writes were performed.

Run from `/Users/aaa/orbit` with the virtual environment and cached Docker images installed:

```bash
docker compose -p orbit -f infra/docker/docker-compose.yml up -d --no-build
.venv/bin/python -m evaluation.auth_real
```

The runner resets the reference applications, collects 150 seconds of healthy telemetry, injects an orders bad deployment, waits for sustained detection, and performs two investigations. It restores healthy reference applications in its cleanup. Stop the stack after testing if it was initially stopped:

```bash
docker compose -p orbit -f infra/docker/docker-compose.yml stop
```

## Observed permission matrix

All viewer/operator decision requests below used a valid session, valid CSRF token and the actual pending action ID, isolating role enforcement from other request checks.

| Session | Read pending incident | Approve | Reject | After API restart |
|---|---|---|---|---|
| Anonymous | 401 | 401 | 401 | Not tested |
| Viewer | 200 | 403, state unchanged | 403, state unchanged | Session valid; both decisions still 403 |
| Operator | 200 | 403, state unchanged | 403, state unchanged | Session valid; both decisions still 403 |
| Approver | 200 | 200, CLOSED / RECOVERED | 200, ESCALATED without dispatch | Session valid; pending checkpoint preserved |

The test also verified wrong-password rejection, HttpOnly/SameSite=Strict cookie attributes, CSRF and origin enforcement, rejection of client-supplied actor fields, stale action IDs, immediate role downgrade on an existing session, and sign-out followed by an unauthenticated session check. The admin controller signed in through the normal API for readiness/audit operations; this run's successful remediation decisions used the approver role. Admin approval/rejection and session expiry/revocation are additionally covered by automated tests.

## Validated findings

These are informational verification results, not discovered vulnerabilities. Confidence is high for the observed paths and single run.

| ID | Status / severity / category | Location | Evidence | Result and impact |
|---|---|---|---|---|
| F-001 | validated / info / other | `orbit/api.py:require`, approval endpoint | E-001, E-002 | Viewer/operator approve and reject are forbidden before and after restart. Negative requests cannot mutate workflow state or dispatch remediation. |
| F-002 | validated / info / design | `orbit/auth.py:authenticate`; file-backed graph checkpoints | E-001, E-004 | Sessions and pending approval survive restart. Downgrading an approver to viewer blocks its next approval using the existing session. |
| F-003 | validated / info / other | `orbit/graph.py:await_approval`, `execute`; `orbit/real.py` | E-001, E-003 | Authorized rejection escalates without execution. Authorized approval recovers via exactly one rollback; duplicate approval returns 409 without changing state. |
| F-004 | validated / info / other | Human audit events and hash-chain verification | E-001, E-003 | Both decisions record `real-approver`, role `approver` and the pending action ID. The complete audit chain verifies. |

To reproduce F-001 through F-004, run the commands above and inspect the named assertions and before/after digests in each fresh `results.json`. No application fix was required by this run; the new regression runner and documentation preserve the checks for future changes.

## Evidence

All evidence below is local to this repository. Re-running the integration test produces a new timestamped directory and new hashes. The exact original credential-bearing requests cannot be replayed because test passwords and cookies were deliberately not exported; use the runner to provision fresh sessions.

### E-001: results.json

- observed_at: 2026-11-30T07:14:53+00:00; health evidence has its own later observation timestamp.
- source_type: file
- source_ref / artifact_path: [results.json](../evaluation/reports/auth_real/20261130T070654767362Z/results.json)
- content_hash (SHA-256): `3a77ff0f7d315294bb3a2c39b14b0ba271171d554767722e21c1e8694b50f391`
- repro_command: `.venv/bin/python -m evaluation.auth_real` (live Docker stack required; creates fresh evidence).
- raw_excerpt: State digests, real recovery, human audit events and Docker lifecycle evidence.
- linked_workitem: n/a; supersedes: none.

### E-002: requests.jsonl

- observed_at: 2026-11-30T07:14:53+00:00; health evidence has its own later observation timestamp.
- source_type: file
- source_ref / artifact_path: [requests.jsonl](../evaluation/reports/auth_real/20261130T070654767362Z/requests.jsonl)
- content_hash (SHA-256): `6b85a84503dd31e11756972524c38679332cf47a7aaacc4a956a034ad58a7c7e`
- repro_command: `.venv/bin/python -m evaluation.auth_real` (live Docker stack required; creates fresh evidence).
- raw_excerpt: Role, method, endpoint and HTTP status; no credentials.
- linked_workitem: n/a; supersedes: none.

### E-003: dispatches.jsonl

- observed_at: 2026-11-30T07:14:53+00:00; health evidence has its own later observation timestamp.
- source_type: file
- source_ref / artifact_path: [dispatches.jsonl](../evaluation/reports/auth_real/20261130T070654767362Z/dispatches.jsonl)
- content_hash (SHA-256): `850244abe312b9a5029ecb47d964e21e4d2636427f0eeced8deaa4885754050f`
- repro_command: `.venv/bin/python -m evaluation.auth_real` (live Docker stack required; creates fresh evidence).
- raw_excerpt: Exactly one apply_begin/apply_end rollback pair.
- linked_workitem: n/a; supersedes: none.

### E-004: timeline.jsonl

- observed_at: 2026-11-30T07:14:53+00:00; health evidence has its own later observation timestamp.
- source_type: file
- source_ref / artifact_path: [timeline.jsonl](../evaluation/reports/auth_real/20261130T070654767362Z/timeline.jsonl)
- content_hash (SHA-256): `e84ace5a7de76e24557f09b851888b00d3b6a5515bd9e7f37dfa3a0c9c80cfea`
- repro_command: `.venv/bin/python -m evaluation.auth_real` (live Docker stack required; creates fresh evidence).
- raw_excerpt: Real fault injection, owned API process starts and abrupt stops.
- linked_workitem: n/a; supersedes: none.

### E-005: post_run_health.json

- observed_at: 2026-11-30T07:14:53+00:00; health evidence has its own later observation timestamp.
- source_type: file
- source_ref / artifact_path: [post_run_health.json](../evaluation/reports/auth_real/20261130T070654767362Z/post_run_health.json)
- content_hash (SHA-256): `cbcc875973a6a62702132e3bcc37e77e3a63bc915a2a022041824f38d4192846`
- repro_command: `.venv/bin/python -m evaluation.auth_real` (live Docker stack required; creates fresh evidence).
- raw_excerpt: All eight app/telemetry health endpoints returned HTTP 200 after cleanup.
- linked_workitem: n/a; supersedes: none.

### E-006: stack_restored.json

- observed_at: 2026-11-30T07:17:07.142618+00:00
- source_type: file
- source_ref / artifact_path: [stack_restored.json](../evaluation/reports/auth_real/20261130T070654767362Z/stack_restored.json)
- content_hash (SHA-256): `94836b6e8d180066331f18977db620c6f512ee327554fd340e90647da787279d`
- repro_command: `docker compose -p orbit -f infra/docker/docker-compose.yml ps --all --format '{{.Service}} {{.State}}'`
- raw_excerpt: All twelve services exited; volumes preserved by Compose stop.
- linked_workitem: n/a; supersedes: none.

## P-001: Authenticate, pause, deny, recover

- path_type: callflow
- start: Healthy local reference stack and isolated authentication database.
- goal: Enforce human approval roles around a real, persistent remediation workflow.
- steps:
  1. Inject a bad deployment and investigate real telemetry to a paused rollback proposal (E-001, E-004).
  2. Replay both decisions as anonymous, viewer and operator; compare full logical database/checkpoint hashes, audit hash, dispatch count and container identity (E-001, E-002; F-001).
  3. Kill/restart the owned API, reuse the existing role sessions, repeat denials, and downgrade the approver before another approval attempt (E-001, E-004; F-002).
  4. Restore the approver role and reject the first incident; start a second investigation of the same real fault (E-001, E-002; F-003).
  5. Approve the second incident, verify telemetry recovery, reject a duplicate decision, and verify dispatch count, Docker events and audited actor identity (E-001, E-003; F-003, F-004).
  6. Reset reference applications, check application/telemetry health and restore the stack's original stopped state (E-005, E-006).
- residual_risks: One development fault and two incidents in one process topology; no claim of multi-worker concurrency, distributed rate-limit enforcement, SSO/MFA coverage or comprehensive API security coverage. Browser UI behavior was not retested in this Docker run. Sign-out testing here checked the cookie-cleared client; replay of a revoked cookie is covered by automated tests.

## Timeline and cleanup

- 2026-11-30T07:06:54+00:00: Successful run began.
- 2026-11-30T07:09:28+00:00: fault_injected.
- 2026-11-30T07:10:39+00:00: server_started (API PID 16276).
- 2026-11-30T07:11:43+00:00: server_stopped (API PID 16276).
- 2026-11-30T07:11:44+00:00: server_started (API PID 16316).
- 2026-11-30T07:14:52+00:00: server_stopped (API PID 16316).
- 2026-11-30T07:14:53+00:00: All 43 checks passed and healthy application reset completed; elapsed 479 seconds.

All twelve services were running after cleanup and all eight configured HTTP health/readiness checks returned 200. The first explicit Loki/Tempo readiness probes returned 503; subsequent probes returned 200. Both observations are retained in `post_run_health_initial.json` and `post_run_health.json`. The stack was stopped afterward to restore its initial state, with volumes preserved.

An earlier attempt is retained in [the failed-run report](../evaluation/reports/auth_real/20261130T070250786725Z/report.md). It stopped after fault detection because the test logger supplied `path` twice to its append helper. The field was renamed `request_path`, passed a smoke test, and the full scenario was rerun from fresh data. No approval checks ran in that failed attempt; its healthy cleanup and existing-data hash checks passed.

## Artifacts and next use

The repeatable runner is [evaluation/auth_real.py](../evaluation/auth_real.py); its operational instructions are in [authentication.md](authentication.md#run-the-real-docker-approval-test). Keep this opt-in test for changes to authentication, approval handling or persistence. The raw report records source hashes and Docker server version; it contains no passwords or session tokens.
