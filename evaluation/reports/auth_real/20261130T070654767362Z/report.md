# Real Docker authentication and role-based approvals

UTC run: 20261130T070654767362Z

Overall: PASS. Scope: [scope.md](scope.md).

One real bad deployment, two investigations, real HTTP sessions and Docker remediation. Targeted integration test; not a complete security audit.

Existing data unchanged: True. Tested source unchanged: True. Healthy application cleanup: True.

- PASS: real telemetry detects bad deployment
- PASS: viewer signs in with correct permissions
- PASS: viewer session cookie is HttpOnly and SameSite strict
- PASS: operator signs in with correct permissions
- PASS: operator session cookie is HttpOnly and SameSite strict
- PASS: approver signs in with correct permissions
- PASS: approver session cookie is HttpOnly and SameSite strict
- PASS: incorrect password denied
- PASS: anonymous incident read denied
- PASS: operator investigates to policy-gated real rollback
- PASS: viewer can read pending incident
- PASS: operator can read pending incident
- PASS: approver can read pending incident
- PASS: anonymous cannot approve
- PASS: anonymous cannot reject
- PASS: viewer cannot approve
- PASS: viewer cannot reject
- PASS: operator cannot approve
- PASS: operator cannot reject
- PASS: viewer cannot resume investigation
- PASS: approver cannot operate investigation
- PASS: approver cannot write without CSRF
- PASS: untrusted origin cannot approve
- PASS: client cannot forge approval actor
- PASS: stale action cannot be approved
- PASS: pending approval and checkpoint survive API restart
- PASS: viewer session survives API restart
- PASS: operator session survives API restart
- PASS: approver session survives API restart
- PASS: viewer cannot approve after restart
- PASS: viewer cannot reject after restart
- PASS: operator cannot approve after restart
- PASS: operator cannot reject after restart
- PASS: role downgrade takes effect on existing session
- PASS: authorized rejection escalates without executing remediation
- PASS: second real rollback also requires approval
- PASS: authorized approval reaches telemetry-verified recovery
- PASS: duplicate approval cannot execute again
- PASS: exactly one successful real remediation dispatch
- PASS: Docker independently confirms exactly one rollback
- PASS: audit records verified approver identity for both decisions
- PASS: complete audit hash chain verifies
- PASS: logout revokes session
