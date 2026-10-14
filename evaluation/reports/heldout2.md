# Held-out evaluation (simulator, noisy, independently authored)

FIRST LOOK at system fingerprint c81755fdbbb727c4. This result is held-out. Do not tune the system against it.

Simulator only: virtual time, authored faults and signals. It measures robustness of the pipeline to scenarios it was not tuned on, not production accuracy.

## Overall

- scenarios: 101
- fault scenarios: 84
- no-fault controls: 17
- detected: 84/84 = 100% (95% CI 96%-100%)
- root cause correct (where scored): 54/66 = 82% (95% CI 71%-89%)
- handled correctly (recovered, or escalated when no safe fix): 68/84 = 81% (95% CI 71%-88%)
- recovered (fixable scenarios): 49/65 = 75% (95% CI 64%-84%)
- recovered with NO human approval (fixable): 10/65 = 15% (95% CI 9%-26%)
- recovered after a human approval (fixable): 39/65 = 60% (95% CI 48%-71%)
- incidents with at least one wrong action: 12/84 = 14% (95% CI 8%-23%)
- wrong actions / actions executed: 14/82 = 17% (95% CI 10%-27%)
- false alarms on controls: 0/17 = 0% (95% CI 0%-18%)

## By group

| group | n | detected | root cause correct | handled correctly | wrong action (incidents) | unassisted recovery |
|---|---|---|---|---|---|---|
| combined | 16 | 16/16 = 100% (95% CI 81%-100%) | 14/16 = 88% (95% CI 64%-97%) | 8/16 = 50% (95% CI 28%-72%) | 0/16 = 0% (95% CI 0%-19%) | 0/16 = 0% (95% CI 0%-19%) |
| control | 17 | n/a | n/a | n/a | n/a | n/a |
| decoy | 20 | 20/20 = 100% (95% CI 84%-100%) | 18/20 = 90% (95% CI 70%-97%) | 19/20 = 95% (95% CI 76%-99%) | 5/20 = 25% (95% CI 11%-47%) | 3/16 = 19% (95% CI 7%-43%) |
| ood | 18 | 18/18 = 100% (95% CI 82%-100%) | n/a | 16/18 = 89% (95% CI 67%-97%) | 4/18 = 22% (95% CI 9%-45%) | 1/8 = 12% (95% CI 2%-47%) |
| single | 30 | 30/30 = 100% (95% CI 89%-100%) | 22/30 = 73% (95% CI 56%-86%) | 25/30 = 83% (95% CI 66%-93%) | 3/30 = 10% (95% CI 3%-26%) | 6/25 = 24% (95% CI 11%-43%) |

## Failures (16)

| scenario | group | outcome | expected | actions | root cause ok |
|---|---|---|---|---|---|
| h2_single_gc_spiral_orders | single | ESCALATED | RECOVERED | - | False |
| h2_single_session_bloat_payments | single | ESCALATED | RECOVERED | restart_service | True |
| h2_single_mild_cpu_users | single | ESCALATED | RECOVERED | - | False |
| h2_single_mild_mem_orders | single | ESCALATED | RECOVERED | - | False |
| h2_single_mild_pool_payments | single | ESCALATED | RECOVERED | - | False |
| h2_decoy_deploy_30s_before_slow_ramp_leak | decoy | ESCALATED | RECOVERED | rollback_deployment | False |
| h2_combined_dependency_down_and_config_regression_orders | combined | ESCALATED | RECOVERED | - | True |
| h2_combined_network_latency_and_slow_query_deploy_orders | combined | ESCALATED | RECOVERED | rollback_deployment | True |
| h2_combined_session_bloat_and_memory_leak_users | combined | ESCALATED | RECOVERED | restart_service | True |
| h2_combined_triple_network_orders_db_payments_hot_loop_users | combined | ESCALATED | RECOVERED | - | True |
| h2_combined_triple_redis_dependency_payments_memory_users | combined | ESCALATED | RECOVERED | restart_service | True |
| h2_combined_triple_two_cfg_faults_orders_and_gc_spiral_payments | combined | ESCALATED | RECOVERED | restart_service, restart_service, rollback_deployment | False |
| h2_combined_mild_mem_users_and_mild_cfg_payments | combined | ESCALATED | RECOVERED | - | False |
| h2_combined_dependency_down_payments_then_cpu_saturation_payments | combined | ESCALATED | RECOVERED | - | True |
| h2_ood_goroutine_leak | ood | ESCALATED | RECOVERED | - | None |
| h2_ood_redis_blocking | ood | ESCALATED | RECOVERED | - | None |
