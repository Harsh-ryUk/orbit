# Real Docker restart recovery

UTC run: 20261125T154212018616Z

Real containers, telemetry, HTTP API subprocesses and abrupt exits. Two targeted development scenarios, one run each; not a held-out accuracy benchmark.

Overall: PASS. Existing application database, audit and operations-state files unchanged: True.

## pending_approval_and_committed_result

Result: PASS; final status: RECOVERED; remediation dispatches: 1

- PASS: real telemetry detected incident
- PASS: investigation checkpoint survived abrupt process exit
- PASS: real rollback requires human approval
- PASS: pending approval survived SIGKILL without dispatch
- PASS: real command result committed before graph checkpoint
- PASS: saved rollback result resumed to telemetry-verified recovery
- PASS: one approval record after restart
- PASS: terminal incident is unchanged after another SIGKILL
- PASS: duplicate approval rejected
- PASS: complete audit history verifies after process restarts
- PASS: exactly one actual remediation dispatch
- PASS: Docker lifecycle independently confirms one remediation
- Healthy-stack cleanup: True

## uncertain_command_outcome

Result: PASS; final status: ESCALATED; remediation dispatches: 1

- PASS: real telemetry detected incident
- PASS: crash occurred after real restart command
- PASS: uncertain real execution escalated instead of replayed
- PASS: terminal incident is unchanged after another SIGKILL
- PASS: duplicate approval rejected
- PASS: complete audit history verifies after process restarts
- PASS: exactly one actual remediation dispatch
- PASS: Docker lifecycle independently confirms one remediation
- Healthy-stack cleanup: True

