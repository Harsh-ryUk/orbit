# CI checks

The [ORBIT CI workflow](../.github/workflows/ci.yml) runs on every push, pull request and manual dispatch. It uses GitHub-hosted
Ubuntu 24.04 runners, read-only repository permissions and commit-pinned GitHub actions. No account passwords, API keys or other
repository secrets are needed. A newer run cancels an older run for the same branch or pull request.

## What must pass

| Check | Coverage |
|---|---|
| Python regression (3.10), Python regression (3.12) | Authentication/session behavior; viewer/operator/approver/admin approve and reject permissions; CSRF and actor forgery; SQLite persistence and audit recovery; LangGraph checkpoints, crash windows and duplicate execution prevention; remaining regression tests. |
| Real Docker (auth_real) | Real sign-in and role checks before/after API restart; unchanged state after viewer/operator denials; authorized rejection and approval; telemetry recovery and exactly one Docker rollback. |
| Real Docker (restart_real) | Abrupt process exits during investigation, pending approval, committed command result and uncertain command outcome; no automatic replay; Docker lifecycle evidence and complete audit verification. |
| ORBIT CI passed | Succeeds only if both Python versions and both Docker suites succeed. Failed, cancelled or skipped dependencies cannot produce a passing gate. |

The Docker jobs start after Python checks pass and run on separate runners. Each uses its own `orbit` Compose project and isolated test
accounts/data. The jobs build the reference images, wait for all eight application/telemetry HTTP readiness endpoints, and run the
existing opt-in integration harnesses without bypassing authentication. Readiness polling tolerates the Loki/Tempo startup grace period.
Each Docker job has a 35-minute timeout to accommodate image downloads, telemetry windows and recovery checks.

## Read a failed run

Open **Actions → ORBIT CI → the run**, then inspect the failed step. Download the matching artifact:

- `python-3.10-results` / `python-3.12-results`: JUnit XML for authentication, persistence/recovery and remaining tests.
- `docker-auth_real-results` / `docker-restart_real-results`: only the current run's timestamped Markdown/JSON reports, dispatch and
  lifecycle evidence, plus `compose-ps.txt` and the last 250 log lines per container.

Artifacts are retained for seven days, including when a test fails. An early startup failure may have Docker diagnostics without a
scenario report. Private authentication databases, cookies, passwords and incident database files are excluded from uploads. The
workflow attempts diagnostics, teardown and artifact upload even when an earlier step fails or is cancelled; infrastructure termination
can interrupt these steps. Docker teardown removes volumes only on the job's disposable runner.

The report directory override keeps historical checked-in evidence out of CI artifacts. Existing default report locations are preserved
for local use. Runtime files stay under the ignored `data/` directory; local CI-style reports under `artifacts/` are ignored too.

## Run the same checks locally

From `/Users/aaa/orbit`, with the virtual environment installed:

```bash
.venv/bin/python -m pytest -q tests/test_auth.py --junitxml=artifacts/auth.xml
.venv/bin/python -m pytest -q tests/test_store.py tests/test_checkpoint_recovery.py --junitxml=artifacts/recovery.xml
.venv/bin/python -m pytest -q --ignore=tests/test_auth.py --ignore=tests/test_store.py --ignore=tests/test_checkpoint_recovery.py --junitxml=artifacts/regression.xml
```

For real integration tests, start this repository's reference stack. These tests reset its applications and inject faults; run the two
commands sequentially on a local shared stack:

```bash
docker compose -p orbit -f infra/docker/docker-compose.yml up -d --build
.venv/bin/python -m evaluation.auth_real --report-root artifacts/auth_real
.venv/bin/python -m evaluation.restart_real --report-root artifacts/restart_real
docker compose -p orbit -f infra/docker/docker-compose.yml stop
```

Local `stop` preserves volumes. The workflow uses `down --volumes` because its runner and test data are disposable. Do not run CI's
teardown command against a local stack whose volumes you want to keep.

## Require the CI gate before merging

The workflow becomes active when the workflow and its supporting code/tests are pushed to `Harsh-ryUk/orbit`. New workflow files in a
local checkout do not trigger GitHub Actions by themselves. After the first run registers the checks, a repository administrator can
add **ORBIT CI passed** as a required status check in the target branch's ruleset or branch protection. This task adds the workflow;
it does not change repository rules or publish local changes.

The workflow follows GitHub's [Python testing and JUnit artifact guidance](https://docs.github.com/en/actions/tutorials/build-and-test-code/python).
