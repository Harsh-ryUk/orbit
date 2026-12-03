---
category: database
title: Database connection exhaustion
actions:
  - restart_service service=$service
dangerous:
  - database_operation
---
Restart the application service only when its pool is saturated, its checkout spans fail, and its diagnostics confirm lost connection ownership. Escalate ambiguous exhaustion or a database-side failure.
Never kill sessions or fail over the database automatically.
