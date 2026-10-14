# Laya vs heuristic baseline (simulator, 12 scenarios)

Small n, single faults, simulator. Laya is the base English checkpoint, zero-shot, uncalibrated (its docs say so). The heuristic is not a competitor in the usual sense: it follows the hypothesis engine's ranking, so on Part A it is close to an upper bound for this suite.

## A. Full pipeline

| metric | heuristic | Laya |
|---|---|---|
| handled correctly (recovered / correctly escalated) | 12/12 | 4/12 |
| first action in the ground-truth fix set (fixable scenarios) | 9/9 | 1/9 |
| wrong actions executed | 0 | 0 |
| mean actions per incident | 0.75 | 0.08 |
| human interventions (approvals + escalations) | 6/12 | 11/12 |
| recovery calls agreeing with the telemetry verifier | 9/9 | 1/1 |

Decision latency (ms, mean per call; this machine, not a T4):

| decision | heuristic | Laya |
|---|---|---|
| severity | 0.00 (n=12) | 1171.98 (n=12) |
| action | 0.01 (n=12) | 447.00 (n=12) |
| risk | 0.00 (n=9) | 288.47 (n=1) |
| approval | 0.00 (n=9) | 297.10 (n=1) |
| recovery | 0.00 (n=9) | 240.56 (n=1) |
| escalation | - | - |

Laya fallbacks to the heuristic (model errors): 0.

## B. Remediation menu (Laya picks from restart / rollback / scale / clear_cache / no_action)

| input | correct | accuracy |
|---|---|---|
| with hypotheses | 3/12 | 25% |
| evidence only | 3/12 | 25% |
| majority-class baseline (always `restart`) | 5/12 | 42% |
| random over the 5-way menu | - | 20% (expected) |

| scenario | truth | with hypotheses | evidence only |
|---|---|---|---|
| bad_deploy | rollback | no_action WRONG | no_action WRONG |
| bad_deploy_payments | rollback | no_action WRONG | no_action WRONG |
| db_exhaustion | restart | no_action WRONG | no_action WRONG |
| db_exhaustion_decoy_deploy | restart | no_action WRONG | no_action WRONG |
| config_regression | rollback | no_action WRONG | no_action WRONG |
| cpu_saturation | scale | no_action WRONG | no_action WRONG |
| memory_leak | restart | no_action WRONG | no_action WRONG |
| memory_leak_decoy_other_service_deploy | restart | no_action WRONG | no_action WRONG |
| redis_down | restart | no_action WRONG | no_action WRONG |
| dependency_down | no_action | no_action ok | no_action ok |
| dependency_down_decoy_old_deploy | no_action | no_action ok | no_action ok |
| network_latency | no_action | no_action ok | no_action ok |
