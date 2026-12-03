# ORBIT final release decision — 2026-12-03

**SHIP.** All four frozen Docker scenarios have passing evidence. The database restart was the only scenario rerun. The other three results carry forward from the [rollback candidate run](rollback-rerun.md) because the product source, their test code, and the acceptance criteria match the previous freeze.

| Release check | Final result |
| --- | ---: |
| Frozen Docker scenarios | 4/4 passed, up from 3/4 |
| Assertions across the four scenarios | 71/71 passed |
| Live authorization | 44/44 checks passed |
| Verified deployment rollbacks | 2/2, including recovery after an API crash |
| Docker-confirmed remediations | 4 total, zero duplicates |
| Targeted database rerun | 6/6 checks passed |

The earlier database run verified recovery, then timed out waiting for a historical Docker event query. The rerun records the live event stream between two daemon-issued markers. The observer must stay connected across that interval and the check still requires exactly one real `restart` event for the users service. The duplicate-event and stream-disconnection unit checks both passed.

The rerun captured one application dispatch and one independent Docker restart. Checkout evidence identified four retained connections. The pool returned from full utilization to 0%, the request error rate fell from 100% to 0%, and p95 latency fell from 2.43 s to 9.29 ms. The API audit chain verified after recovery.

The [candidate freeze](acceptance.docker-events.lock.json) records only the database event harness and its focused tests as changes from the previous candidate. The earlier simulator result remains 21/36 fixable recoveries and 0/21 wrong action types. The isolated Docker test stack was stopped after collection.

To replay the simulator gate against the release checkout, use the final candidate lock and a fresh output directory.

```sh
python -m evaluation.release_acceptance sim --lock evaluation/reports/release_acceptance/acceptance.docker-events.lock.json --out artifacts/release_sim_replay
```

[Combined gates](evidence/final-combined-gates.json) · [Database rerun](evidence/final-database.json) · [Docker event stream](evidence/final-docker-events.jsonl)
