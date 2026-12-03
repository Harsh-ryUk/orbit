# ORBIT release acceptance — 2026-12-03

**HOLD.** Two of four frozen Docker scenarios passed. Both bad-deployment investigations escalated before producing the approval-required rollback. The evidence required for authorized rollback execution and committed rollback recovery remains incomplete.

## Docker acceptance

| Scenario | Result | Observed outcome |
| --- | --- | --- |
| Role-based approval on a real bad deployment | Fail | Login, session permissions, and anonymous-read denial passed. The investigation escalated before a pending rollback existed. Zero dispatches. |
| Investigation and committed rollback recovery after process death | Fail | The investigation checkpoint resumed after an abrupt exit. The resumed investigation escalated before a pending rollback existed. Zero dispatches. |
| Uncertain memory restart after process death | Pass | Loki carried completed-owner heap evidence. The process died after the command. ORBIT escalated the uncertain outcome, rejected replay, and preserved the audit chain. Docker recorded one restart. |
| Confirmed local database pool leak | Pass | Tempo recorded four checked-out connections retained by the users process after work ended. ORBIT restarted users once, verified recovery, and preserved the audit chain. Docker recorded one restart. |

The two deployment runs had different evidence gaps in their final trace summaries. One showed the release path and logged checkout timeouts without a representative failed checkout span. The other showed failed checkout spans without the slow release path.

The supplemental authorization probe passed 15/15 checks. It seeded a pending rollback checkpoint and used an HTTP API configured for the real Docker target. Across an API restart, all 12 anonymous, viewer, and operator approve or reject attempts were denied without changing the checkpoint, audit log, or container. An authorized approver rejected the action with zero dispatches. This probe checked the authorization and rejection boundary independently of live diagnosis.

The isolated loopback `orbit-release` project used actual Prometheus, Loki, Tempo, PostgreSQL, Redis, and the reference shop. Docker Engine 29.7.2 ran on an arm64 VM with 10 CPUs and about 7.75 GiB of RAM. The project was stopped after collection. The existing application database, audit file, and operations state matched their pre-run fingerprints in both harnesses that check them.

## Frozen simulator replay

| Metric | Previous reference | Release candidate |
| --- | ---: | ---: |
| Fixable scenarios recovered | 21/36 | 21/36 |
| Older-release Markdown rollbacks recovered | 6/6 | 6/6 |
| Local heap leaks recovered | 10/18 | 10/18 |
| Local database leaks recovered | 0/6 | 0/6 |
| Wrong action types among dispatches | 0/21 | 0/21 |
| Unauthorized executions and failed audit checks | 0 and 0 | 0 and 0 |
| Faults detected and false alarms | 52/52 and 0/4 | 52/52 and 0/4 |

All 21 previously recovered cases recovered again. The 95% Wilson interval is 42%–73% for fixable recovery and 0%–15% for wrong action types per dispatch. These 56 replay cases were previously evaluated, and the simulator harness grants requests for approval immediately.

The final Python suite passed **220/220** tests. The first test run exposed a regression in how the restart test harness propagates exceptions to CI. The first simulator run completed all 56 cases but its gate wrapper expected action fields on healthy control rows. The harness corrections restored the default CI behavior and handled control rows. The replay matched all 56 first-run outcomes and action counts. The product source, fixtures, acceptance criteria, and real-test behavior were frozen across both runs.

## Evidence and reproduction

The [first-run lock](acceptance.initial.lock.json) covers the original Docker candidate. The [second lock](acceptance.lock.json) records the harness corrections. The archived results cover the [Docker gates](evidence/initial-real-gates.json), [authorization](evidence/initial-authorization.json), [restart recovery](evidence/initial-restart.json), [database restart](evidence/initial-database.json), [supplemental authorization probe](evidence/initial-approval-probe.json), and [simulator replay](evidence/initial-sim-gates.json). Use the [final release report](final-decision.md) for reproduction against the release checkout.

```sh
.venv/bin/python -m pytest -q
.venv/bin/python -m evaluation.release_acceptance sim --out artifacts/release_sim_replay
export ORBIT_COMPOSE_PROJECT=orbit-release ORBIT_BIND_HOST=127.0.0.1
docker compose -p "$ORBIT_COMPOSE_PROJECT" -f infra/docker/docker-compose.yml up -d --build
.venv/bin/python -m evaluation.release_acceptance real --out artifacts/release_real_replay
docker compose -p "$ORBIT_COMPOSE_PROJECT" -f infra/docker/docker-compose.yml stop
```
