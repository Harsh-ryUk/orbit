# ORBIT rollback acceptance rerun — 2026-12-03

**HOLD.** The real deployment rollback blocker is fixed in both frozen scenarios. The fourth Docker scenario recovered the users database pool, then its independent `docker events` check timed out after 60 seconds. The frozen suite requires independent lifecycle confirmation for every executed remediation.

| Release check | Previous candidate | Rollback candidate |
| --- | ---: | ---: |
| Frozen Docker scenarios passed | 2/4 | 3/4 |
| Approved deployment rollbacks verified after execution | 0/2 | 2/2 |
| Live authorization assertions | Stopped before the pending rollback | 44/44 |
| Docker-confirmed duplicate remediations | 0 across 2 confirmed executions | 0 across 3 confirmed executions |
| Fixable simulator cases recovered | 21/36 | 21/36 |
| Simulator dispatches with a wrong action type | 0/21 | 0/21 |
| Python tests passed | 220/220 | 222/222 |

The live authorization test denied 11 unauthorized approve or reject attempts, including one after a role downgrade. Authorized rejection dispatched zero commands. An authorized approval executed one rollback and a duplicate approval was rejected. The separate crash case preserved the pending approval and the committed rollback result across forced exits. Recovery used that result without repeating the rollback. The memory case escalated the uncertain command outcome with one Docker restart and no replay. All three scenarios passed their audit checks.

The database scenario passed its four assertions through verified recovery and exactly one application-recorded dispatch. Docker's independent event read then timed out. The captured incident is `CLOSED` with final status `RECOVERED`. A follow-up read of the same Docker event window returned no retained events. The timeout prevented the final API audit assertion in this scenario from running.

The fix records pool connection time while the release-specific operation is active. ORBIT retrieves the resulting timeout evidence separately from the general Tempo sample and requires two distinct recent traces tying the same new operation to the exact recorded release. A live spot check returned 12 distinct timeouts. `OrderRepository.fetch_batch` on `v2.8.1` occupied 99% of the pool connection time during these waits, which lasted 1,001–1,011 ms.

The original four scenarios, acceptance criteria, approval policy, API authorization, audit store, and telemetry verifier retain their previous source hashes. The isolated staging project ran one complete suite with the new candidate. It was stopped after collection.

[Previous release report](report.md) · [Candidate freeze](acceptance.rollback.lock.json) · [Docker gates](evidence/rollback-real-gates.json) · [Authorization results](evidence/rollback-authorization.json) · [Crash recovery results](evidence/rollback-restart.json) · [Database result](evidence/rollback-database.json) · [Simulator replay](evidence/rollback-sim-gates.json)
