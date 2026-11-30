# Authentication and account setup

ORBIT uses local usernames and passwords. All incident, telemetry, evaluation, simulator, and remediation API routes require a valid
session. Approval and rejection additionally require an `approver` or `admin` role. There is no default user, shared password, or
unauthenticated development bypass. GitHub connection permissions are separate from these local ORBIT accounts.

## Create your admin account and sign in

1. In Terminal, open the repository:

   ```bash
   cd /Users/aaa/orbit
   ```

2. Create your account once:

   ```bash
   .venv/bin/python -m orbit.auth add-user Harsh-ryUk --role admin
   ```

   Enter a new password of at least 12 characters, then enter it again. Password input is hidden; nothing appearing while you type is
   normal. Choose the password in your terminal. The command never places it in command-line arguments or shell history.

3. Start the API in that terminal and leave it running:

   ```bash
   .venv/bin/uvicorn orbit.api:app --host 127.0.0.1 --port 8000
   ```

4. Open a second terminal and start the dashboard:

   ```bash
   cd /Users/aaa/orbit/apps/web
   npm run dev -- --webpack
   ```

5. Open [http://localhost:3000](http://localhost:3000), enter `Harsh-ryUk` and the password you chose, then select **Sign in**.
   The dashboard should show `Harsh-ryUk · admin`. Your admin role can investigate incidents and approve or reject remediation.

The default simulator works without Docker and resets its incidents when the API restarts. Accounts and sessions live in `data/auth.db`
and persist across API restarts. The real target additionally persists incidents and workflow checkpoints; start the Compose stack and
set `ORBIT_TARGET=real` when using it.

## Roles

| Role | Read incidents and evidence | Create, detect, investigate, resume; use simulator controls | Approve or reject remediation |
|---|---|---|---|
| viewer | Yes | No | No |
| operator | Yes | Yes | No |
| approver | Yes | No | Yes |
| admin | Yes | Yes | Yes |

The API checks roles on each request. Dashboard controls reflect those permissions, but the API enforces them independently. Changing a
role affects subsequent requests using existing sessions. Disabling a user or resetting their password revokes their sessions.
Previously recorded approval decisions remain part of the durable workflow and audit history.

## Manage accounts from a trusted terminal

Run these commands from `/Users/aaa/orbit`. Account administration requires access to the local authentication database and is not a
public registration or role-editing endpoint.

```bash
.venv/bin/python -m orbit.auth add-user alice --role approver
.venv/bin/python -m orbit.auth add-user bob --role operator
.venv/bin/python -m orbit.auth set-role alice --role viewer
.venv/bin/python -m orbit.auth disable-user bob
.venv/bin/python -m orbit.auth reset-password Harsh-ryUk
```

If `add-user` reports that the username already exists, use `reset-password` if needed and `set-role Harsh-ryUk --role admin` to update
the existing enabled account. Creating a duplicate user never overwrites an existing password or role. A disabled account remains disabled
when its role or password changes.

## Sessions and API requests

Successful `POST /api/auth/login` requests accept `{"username":"…","password":"…"}` and set an HttpOnly, SameSite=Strict cookie.
Session credentials are random, expire after eight hours, and are stored only as SHA-256 hashes in SQLite. Passwords are stored as salted
PBKDF2-HMAC-SHA256 hashes with 600,000 iterations. Login failures use a generic message and are limited to five failures per source IP
per minute within the API process.

`GET /api/auth/me` returns the current user, role, permissions, and a CSRF token bound to the session. Every authenticated write, including
logout, requires that token in `X-CSRF-Token`. Untrusted browser origins are rejected. Login refreshes the session and revokes the previous
cookie's session. `POST /api/auth/logout` revokes the session and clears its cookie. Authenticated API responses use `Cache-Control: no-store`.

For a terminal API client, use a cookie-aware client rather than embedding credentials in URLs:

```python
from getpass import getpass
import httpx

with httpx.Client(base_url="http://localhost:8000") as client:
    response = client.post("/api/auth/login", json={
        "username": input("ORBIT username: "),
        "password": getpass("ORBIT password: "),
    })
    response.raise_for_status()
    client.headers["X-CSRF-Token"] = response.json()["csrf_token"]
    response = client.get("/api/incidents")
    response.raise_for_status()
    print(response.json())
```

The remediation decision endpoint requires an explicit boolean and the pending action ID:

```json
{"approved": true, "action_id": "A1"}
```

Use `false` to reject. Caller-supplied `by`, `role`, and other unexpected fields are rejected. The verified username and role are saved in
the approval record and audit event. A stale action ID returns HTTP 409 without recording a decision. Unauthorized requests cannot change
incident state, checkpoint state, or approvals.

## Configuration and troubleshooting

- `ORBIT_AUTH_DB` overrides the authentication database path. Account-management commands and the API must use the same path. Alternatively,
  use `.venv/bin/python -m orbit.auth --db /absolute/path/auth.db add-user NAME --role admin` for a specific database.
- `ORBIT_ALLOWED_ORIGINS` is a comma-separated list of explicit trusted browser origins. Defaults cover `localhost` and `127.0.0.1` on
  ports 3000 and 8000. Wildcard origins are refused. Include your actual frontend origin if its port changes.
- `ORBIT_COOKIE_SECURE=1` enables Secure cookies and requires HTTPS for deployment outside local development. The local HTTP default is `0`.
- `NEXT_PUBLIC_API` configures the dashboard's API URL. By default it uses the page's hostname on port 8000. Keep the frontend and API on
  the same site and scheme so SameSite cookies work; use `localhost` consistently for the local instructions above.
- A `401` means the session is absent, expired, or revoked. A `403` means the role, CSRF token, or browser origin is not permitted. A `429`
  means the local login failure limit was reached; wait a minute before retrying.

The authentication database is local configuration under the ignored `data/` directory. Runtime configuration contains no default
credentials. The real restart harness provisions isolated test accounts in each run's private data directory and signs in through the
normal API; it does not turn authentication off or change the operator's account database.

Validation includes API role checks for both approval and rejection, forged identities, stale proposals, CSRF/origin enforcement,
session expiry/revocation, authenticated checkpoint recovery, and browser sign-in/viewer/admin flows. This is local account authentication;
SSO/OIDC, MFA, and distributed rate limiting are not implemented.

## Run the real Docker approval test

From the repository root, start this project's reference stack and run the opt-in integration test:

```bash
docker compose -p orbit -f infra/docker/docker-compose.yml up -d --no-build
.venv/bin/python -m evaluation.auth_real
```

The test resets the reference applications, collects healthy telemetry, and injects an `orders` bad deployment. It creates isolated
viewer, operator, and approver accounts with random passwords and signs in through the normal HTTP API. It tries both approval and
rejection as viewer/operator with valid sessions, CSRF tokens, and action IDs, then compares the incident database, LangGraph checkpoints,
audit log, remediation dispatch count, and Docker container identity before and after each denied request. It repeats the role checks
after an API process restart and checks that an existing session loses approval permission when its role is downgraded.

An approver rejects the first investigation without executing remediation, then approves a fresh investigation of the same fault. The
test requires telemetry-verified recovery, exactly one remediation dispatch and Docker rollback, and the authenticated actor in both
audit decisions. It also checks anonymous access, wrong passwords, CSRF, origins, forged actor fields, stale proposals, and duplicate
approval. This takes several minutes because detection and recovery use real telemetry windows.

Each run writes `evaluation/reports/auth_real/<UTC timestamp>/report.md` and machine-readable request, Docker, state-digest, and audit
evidence. Private test databases stay under the ignored `data/auth_real/` directory; passwords and session tokens are not included in
the reports. The test restores the reference applications to healthy defaults and leaves stack shutdown to the caller. If you started
the stack just for this test, stop it afterward while preserving its volumes:

```bash
docker compose -p orbit -f infra/docker/docker-compose.yml stop
```
