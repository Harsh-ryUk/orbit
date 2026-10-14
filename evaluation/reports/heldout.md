# Held-out evaluation (simulator, noisy, independently authored)

FIRST LOOK at system fingerprint a93273074feafc5d. This result is held-out. Do not tune the system against it.

Simulator only: virtual time, authored faults and signals. It measures robustness of the pipeline to scenarios it was not tuned on, not production accuracy.

## Overall

- scenarios: 81
- fault scenarios: 70
- no-fault controls: 11
- detected: 70/70 = 100% (95% CI 95%-100%)
- root cause correct (where scored): 48/56 = 86% (95% CI 74%-93%)
- handled correctly (recovered, or escalated when no safe fix): 59/70 = 84% (95% CI 74%-91%)
- recovered (fixable scenarios): 44/55 = 80% (95% CI 68%-88%)
- recovered with NO human approval (fixable): 18/55 = 33% (95% CI 22%-46%)
- recovered after a human approval (fixable): 26/55 = 47% (95% CI 35%-60%)
- incidents with at least one wrong action: 15/70 = 21% (95% CI 13%-32%)
- wrong actions / actions executed: 16/66 = 24% (95% CI 16%-36%)
- false alarms on controls: 0/11 = 0% (95% CI 0%-26%)

## By group

| group | n | detected | root cause correct | handled correctly | wrong action (incidents) | unassisted recovery |
|---|---|---|---|---|---|---|
| combined | 12 | 12/12 = 100% (95% CI 76%-100%) | 12/12 = 100% (95% CI 76%-100%) | 7/12 = 58% (95% CI 32%-81%) | 0/12 = 0% (95% CI 0%-24%) | 3/12 = 25% (95% CI 9%-53%) |
| control | 11 | n/a | n/a | n/a | n/a | n/a |
| decoy | 17 | 17/17 = 100% (95% CI 82%-100%) | 14/17 = 82% (95% CI 59%-94%) | 16/17 = 94% (95% CI 73%-99%) | 3/17 = 18% (95% CI 6%-41%) | 4/14 = 29% (95% CI 12%-55%) |
| ood | 14 | 14/14 = 100% (95% CI 78%-100%) | n/a | 11/14 = 79% (95% CI 52%-92%) | 9/14 = 64% (95% CI 39%-84%) | 1/7 = 14% (95% CI 3%-51%) |
| single | 27 | 27/27 = 100% (95% CI 88%-100%) | 22/27 = 81% (95% CI 63%-92%) | 25/27 = 93% (95% CI 77%-98%) | 3/27 = 11% (95% CI 4%-28%) | 10/22 = 45% (95% CI 27%-65%) |

## Failures (11)

| scenario | group | outcome | expected | actions | root cause ok |
|---|---|---|---|---|---|
| h_single_cpu_saturation_users | single | ESCALATED | RECOVERED | restart_service | False |
| h_single_mild_cpu_creep_users | single | ESCALATED | RECOVERED | restart_service | False |
| h_decoy_two_decoys_before_memory_leak_orders | decoy | ESCALATED | RECOVERED | rollback_deployment, rollback_deployment | False |
| h_combined_db_exhaustion_and_cpu_same_service_orders | combined | ESCALATED | RECOVERED | restart_service | True |
| h_combined_redis_down_and_bad_deploy_payments | combined | ESCALATED | RECOVERED | restart_service | True |
| h_combined_db_users_and_config_orders | combined | ESCALATED | RECOVERED | restart_service | True |
| h_combined_memory_and_bad_deploy_same_service_payments | combined | ESCALATED | RECOVERED | rollback_deployment | True |
| h_combined_mild_cpu_users_and_mild_pool_orders | combined | ESCALATED | RECOVERED | restart_service | True |
| h_ood_disk_full_cache_spill | ood | ESCALATED | RECOVERED | restart_service | None |
| h_ood_queue_backlog | ood | ESCALATED | RECOVERED | restart_service | None |
| h_ood_stale_cache_schema | ood | ESCALATED | RECOVERED | restart_service | None |
