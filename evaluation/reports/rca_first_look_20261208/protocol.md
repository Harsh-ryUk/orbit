# First-look benchmark protocol

The candidate is the published ORBIT `main` commit recorded in `candidate.lock.json`. A Git archive and the local Python environment were fingerprinted before authoring. The candidate uses the default heuristic and the checked-in policy. The simulator, runbooks, approval checks, and duplicate-execution checks run from that same source archive.

The deterministic generator creates 100 previously unrun fault cases using the public simulator fixture contract. It covers eight fault categories and 24 mechanism profiles, with 25 cases each for single faults, harmless preceding releases, missing fault logs, and a short unrelated disturbance. Cases vary in service, noise seed, severity, and timing. A ground-truth remedy, when present, is checked against the simulator mechanics before ORBIT sees any cases. Every case has exactly one primary fault; there are no healthy controls or concurrent sustained faults.

The corpus was authored in this session after freezing the candidate. It uses synthetic variations of a finite set of mechanisms. The evaluation has no external dataset or independent human author, and it does not estimate accuracy on production incidents.

Primary score is the first `rca` category recorded in the audit trail, over all 100 cases. A missed alert, missing diagnosis, or `unknown` counts as incorrect. Later diagnoses and recovery are secondary measurements. The point-estimate target is 92 correct cases, with a 95% Wilson interval reported separately. Timing uses the simulator clock.

Every simulator dispatch is checked against the stored action, safety policy, and accepted human decision when one is required. The harness reopens a persisted pending approval and tests viewer and operator decisions before authorizing it through the ordinary graph method. After a terminal outcome it reopens the incident again, calls resume twice, and attempts previously accepted approvals again. It counts duplicate action IDs, dispatches from terminal replay, and mismatches in the expected action or target. The repository's existing HTTP authorization, checkpoint crash-recovery, and Docker event capture regression tests run separately and keep their existing assertions.

The source, corpus, procedure, scorer, and dependency versions are hashed before the first run. The evaluator writes every observation to a fresh output and verifies the freeze again after the run. All 100 cases are published regardless of the score. The tested candidate will not be tuned against these outcomes.
