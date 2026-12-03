# Evaluation protocol: what each number does and does not mean

## Three kinds of evidence, kept apart
1. **Development suite** (`evaluation/scenarios.py`, 12 scenarios; `evaluation/run.py`). Written by the system's author alongside the system, and the
   hypothesis tests were tuned against it. A regression suite. 100% here means "the pipeline still works", not "it generalizes".
2. **Held-out suite** (`evaluation/heldout_scenarios.py`; `python -m evaluation.heldout`). Authored by a separate agent that was forbidden from reading the
   diagnosis, decision, policy and runbook code (it saw only the simulator, the scenario dataclass with the dev scenarios, and the tool menu). It is noisy
   (seeded measurement jitter), randomised in timing, and includes decoys, combined faults, out-of-distribution faults the system has no tool or category
   for, and no-fault controls. Limits that remain: the author is an LLM from the same model family as the system's author; the simulator is authored by the
   system's author, so fault signals are still synthetic; it measures robustness to unseen scenarios, not production accuracy.
3. **Real-stack runs** (`evaluation/real.py`, docker stack). Real telemetry and real containers, but few scenarios (7 types) and one operator's fault definitions.

## Freeze rule
The held-out run records a fingerprint of the system source (`evaluation/reports/heldout.lock.json`) on the first run. A later run on different code is labelled
**NOT HELD-OUT** in the report. If a held-out failure leads to a fix, the set is contaminated: write new scenarios with new seeds for the next held-out result.
The first result is reported whatever it is.

## Intervals
Proportions are shown with 95% Wilson intervals. 60 of 60 correct only supports "at least ~94%", and 9 of 12 supports 47% to 91%. Do not quote a point
estimate without its interval.

## Autonomy is three numbers, not one
- **recovered**: the incident was resolved and verified from telemetry.
- **recovered with no human approval**: policy auto-executed (restart, scale, clear cache). This is the figure to call "autonomous".
- **recovered after a human approval**: the action was high risk (rollback, config change) so policy required a person, by design.
A "90% autonomous" claim would require changing the policy so rollbacks auto-execute. That is a risk decision for the owner, not something to do to move a metric.
Report the split and the reason for it.

## MTTR
MTTR reduction = 1 - T_orbit / T_human. It cannot be reported without a measured human T_human from `docs/human-baseline.md`.
`python -m evaluation.mttr_claim` shows ORBIT's measured times, the human median each target reduction would require (70% needs >= ~217 s on current data),
and, once sessions exist, the measured reduction with a bootstrap interval. ORBIT's ~65 s alert-to-verified-recovery is mostly an action-plus-verification
window any responder pays, so the gain is in diagnosis time, and it will be larger on hard incidents than on easy ones.

## History of the held-out sets (kept so the numbers cannot be read out of context)
**Set 1** (`heldout_scenarios.py`, 81 scenarios). First look, system fingerprint a93273074feafc5d: root cause 86%, handled 84%, 21% of incidents with a wrong
action, 33% recovered without a human. Failures: combined faults, out-of-distribution faults, slow-ramping symptoms. Set 1 is now **development data**.

**Changes made after seeing set 1** (so set 1 numbers after this point are development results, not held-out):
1. Re-diagnose from fresh telemetry after a failed or partial remediation, focused on the service that is still hurting (replan used stale hypotheses).
2. "Settle": before acting on a diagnosis below 90% confidence, or one that changed since the last look, wait 30 s and look again (up to 2 times).
3. A null hypothesis "unknown" with a fixed prior, so weak evidence escalates instead of guessing. The prior was swept (0.5 to 3.0) on development data: low priors
   gave more coverage but 16% of incidents with a wrong action; 3.0 started failing ordinary memory leaks. Rule fixed before the next held-out run: use the
   smallest prior that keeps wrong-action incidents at about 5% or below on development data, which gave 2.0.
4. Metrics are judged on a 30 s rolling median, and onset detection tolerates isolated noisy samples (a single noisy reading was flipping verdicts).
5. A rolled-back change no longer counts as causal evidence; a "bottleneck" requires a span that got at least 50 ms slower (a +0.00 s bottleneck was earning credit).
Development-data result after these changes (93 scenarios = 12 original + set 1; NOT held-out): root cause 96%, handled 90%, 2% of incidents with a wrong action,
42% recovered without a human, 0/11 false alarms. Remaining development failures are fixable out-of-distribution or mild faults that the system escalates rather than guesses.

**Set 2** (`heldout2_scenarios.py`): authored by a second independent agent under the same read restrictions, with new seeds and adversarial instructions. Run once
with `python -m evaluation.heldout --set heldout2`; its fingerprint is locked on that first run, and after it the set is spent.

**Set 2 first look (system fingerprint c81755fdbbb727c4, 101 scenarios):** detected 84/84, root cause 82% (71-89), handled 81% (71-88), recovered 75%, unassisted 15%,
12/84 incidents with a wrong action (1 autonomous), 0/17 false alarms, 16 failures all ending in escalation (10 with no action). The development-data gains did not fully
carry over (development handled 90% vs 81% fresh; development wrong-action 2% vs 14%). Set 2 is now development data as well.

## Negative result: re-fitting the hypothesis weights does not generalise
`evaluation/fit_weights.py` fits the per-test weights (MAP around the hand weights) on labelled incidents and reports accuracy on a split it never saw, using stored tests.
Cross-author validation (fit on the development scenarios plus one author's set, test on the other author's set): set 2 hand 77.6% vs learned 75-76%; set 1 hand 90.5% vs learned
89-90.5%, across prior strengths 0.5 to 2.0; the same fit gains 2-3 points on its own training data. So the learned weights were **not adopted**: the failures are missing discriminating
evidence (mild faults, config changes that mimic resource faults, decoys), not mis-set weights. Further tuning of weights on simulator data would mostly add overfitting.
Aggregate of the current system over all 194 simulator scenarios (partly in-sample, shown only as a reference): root cause 89%, handled 86%, 8% of incidents with a wrong action, 29% recovered with no human, 0/28 false alarms.

## Set 3: frozen wrong-action reduction experiment (2026-12-02)

An isolated author created 100 new scenarios without diagnosis/code/result access: 20 single, 20 decoy, 20 combined, 20 unfamiliar and
20 healthy controls. The [authoring record](heldout3-authoring.md) documents its read boundary, mechanical validation and limitations.
Both before and after implementations, the corpus and scoring were frozen before the first evaluation. The counts in this section come from that first look.

Wrong-action incidents fell from 14/80 to 1/80 and autonomous wrong actions from 13 to 0. Correct handling fell from 42/80 to 26/80;
recovery fell from 32/70 to 16/70. Root-cause correctness was 64/80 for both, with no false alarms on 20 controls, authorization violations,
audit failures or evaluation errors. This is a safety–coverage trade-off, not evidence of an overall performance improvement. The stricter
action guards remain experimental and were not pushed as a default upgrade.

The set is now spent for future tuning. Development results (194 seen scenarios: wrong-action incidents 14/166 to 0/166) must not replace
the fresh held-out results above. Future model/prompt/guard changes require a new frozen held-out suite to support a fresh claim.

## Release acceptance

The [release lock](../evaluation/reports/release_acceptance/acceptance.docker-events.lock.json) records the source, test inputs, and pass criteria.
The 56 previously evaluated cases are a regression replay. Each previous recovery must survive, and every replay must
preserve the wrong-action, authorization, detector, and verification checks. The Docker checks independently cover role-based
approve and reject, a recovered rollback, an interrupted investigation, a pending approval, a persisted execution result,
an uncertain restart that must never replay, and a confirmed local database leak that must recover. The real scenarios run
serially because they reset the same reference applications. They use fresh test databases and the `orbit-release` Compose project.

### Structured telemetry

The reference services emit typed OpenTelemetry attributes. Tempo spans take ownership from the `service.name` resource.
Loki logs take ownership from the `service_name` stream. Diagnostic fields supply values for the owning service only.

| `orbit.evidence.kind` | Additional `orbit.evidence.*` attributes |
| --- | --- |
| `db.retention` | `owner` names the local registry, `owner_state` is `completed`, and `quantity` counts retained checked-out connections. |
| `heap.retention` | `owner` names the local registry, `owner_state` is `completed`, and `quantity` counts retained bytes. |
| `release.path` | `release` identifies the release and `operation` names the internal span carrying the attributes. |
| `release.checkout` | `release` and `operation` identify the holder. `wait_ms` is the failed checkout's wait and `held_pct` is the share of pool connection time this path occupied during the wait. |

ORBIT decodes dotted OTLP keys and their underscore-normalized Loki equivalents. A retention fact requires a positive integer
and an identified completed owner. The pool-restart check also requires local pool pressure and a failed or stalled checkout,
with no competing cause. For the structured rollback path, ORBIT retrieves failed local checkout spans separately from general
diagnostic traces. Two distinct recent traces must identify the same newly observed operation and the exact recorded release.
Each checkout must have waited at least 900 ms while that operation occupied at least 80% of the local pool's connection time.
Local leak or remote database diagnostics block this attribution. Legacy diagnostic messages remain readable. Policy still decides
whether execution needs approval, and recovery still depends on post-action telemetry.
