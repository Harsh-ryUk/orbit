# Transient-distractor RCA benchmark protocol

Both ORBIT source variants were archived and fingerprinted before the new corpus was authored. The baseline is merged commit `b8369c5`. The candidate applies `candidate.patch`. Both use the same Python dependencies, default decision engine, simulator, approval policy, action checks, and audit and recovery tests.

The fixed corpus contains 100 previously unrun simulator faults across 24 locally authored mechanism profiles and eight cause categories. Forty cases include a short secondary disturbance, with varied onset, duration, telemetry, and service placement. The remaining cases include 20 single faults, 20 harmless preceding releases, and 20 with missing fault logs. Each case has one sustained injected cause. This procedural corpus measures simulator performance and has no third-party or independent human author.

The primary score is exact category agreement for the first audited diagnosis across all 100 cases. An unknown or missed diagnosis counts as incorrect. The point target is 92 correct cases. The primary comparison for the targeted change is the 40 distractor cases, and later diagnoses are secondary. Both versions use the prior benchmark's exact safety observer and scoring code. The harness verifies the labeled fix mechanically before scoring, reopens persisted approvals, tests denied roles and duplicate approvals, and inspects each actual simulator dispatch. The repository's existing regressions also run against the candidate.

The corpus, evaluator, candidate patch and baseline source hashes are frozen before either version sees results. The old benchmark is development evidence. Only the two first runs on this new corpus count for the fresh benchmark.
