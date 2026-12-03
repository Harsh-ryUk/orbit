---
category: deployment
title: Bad deployment regression
actions:
  - rollback_deployment service=$service target_version=$previous_version
dangerous:
  - database_operation
---
Tie the fault to a release before proposing a rollback. Roll back to the version before that release.
For an older release, confirm that the same faulty code is still active through every later release. A human
must approve the proposed target. If the release history changes while approval is pending, review the new history.
Verify recovery against the incident metrics.
