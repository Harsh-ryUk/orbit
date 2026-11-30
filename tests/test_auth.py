import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from orbit.api import create_app
from orbit.auth import AuthStore, COOKIE, InvalidCredentials, token_hash
from orbit.graph import Orbit
from orbit.store import Store
from simulator.sim import Sim

PASSWORD = "orbit-tests-only-passphrase"


@pytest.fixture
def pending():
    target = Sim(seed_time=1000)
    target.wait(1200)
    target.inject("bad_deploy", "orders")
    target.wait(90)
    orbit = Orbit(target, Store())
    incident = orbit.investigate(orbit.open_incident("orders", dict(reason="auth test"))["id"])
    assert incident["status"] == "AWAITING_APPROVAL"
    yield orbit, incident
    orbit.close()


def unchanged(orbit, incident, events, checkpoint):
    assert orbit.store.get(incident["id"]) == incident
    assert orbit.store.audit_log == events
    assert orbit.graph.get_state({"configurable": {"thread_id": incident["id"]}}).values == checkpoint


def test_all_application_routes_require_authentication(auth_store, pending):
    orbit, incident = pending
    client = TestClient(create_app(orbit, auth=auth_store))
    for path, methods in client.app.openapi()["paths"].items():
        if path.startswith("/api/auth/"):
            continue
        for method in methods:
            response = client.request(method, path.replace("{id}", incident["id"]), json={})
            assert response.status_code == 401, (method, path, response.text)


@pytest.mark.parametrize("role", ["viewer", "operator", "approver", "admin"])
@pytest.mark.parametrize("approved", [True, False])
def test_only_authorized_roles_can_approve_or_reject(pending, client_factory, role, approved):
    orbit, incident = pending
    client = client_factory(orbit, role)
    events = list(orbit.store.audit_log)
    checkpoint = orbit.graph.get_state({"configurable": {"thread_id": incident["id"]}}).values
    response = client.post(f"/api/incidents/{incident['id']}/remediation/approve", json=dict(approved=approved, action_id="A1"))
    if role in ("viewer", "operator"):
        assert response.status_code == 403
        unchanged(orbit, incident, events, checkpoint)
    else:
        assert response.status_code == 200
        final = response.json()
        assert final["final_status"] == ("RECOVERED" if approved else "ESCALATED")
        assert final["approvals"] == [dict(by=role, role=role, approved=approved)]
        human = [json.loads(line)["event"] for line in orbit.store.audit_log if json.loads(line)["event"].get("agent") == "human"]
        assert len(human) == 1 and human[0]["approved_by"] == role and human[0]["actor_role"] == role


@pytest.mark.parametrize("extra", [{"by": "admin"}, {"role": "admin"}, {"approved": "false"}, {"approved": None}])
def test_approval_actor_and_decision_cannot_be_forged(pending, client_factory, extra):
    orbit, incident = pending
    client = client_factory(orbit, "approver")
    events = list(orbit.store.audit_log)
    checkpoint = orbit.graph.get_state({"configurable": {"thread_id": incident["id"]}}).values
    body = dict(approved=True, action_id="A1", **{k: v for k, v in extra.items() if k != "approved"})
    if "approved" in extra:
        body["approved"] = extra["approved"]
    response = client.post(f"/api/incidents/{incident['id']}/remediation/approve", json=body)
    assert response.status_code == 422
    unchanged(orbit, incident, events, checkpoint)


def test_stale_action_id_does_not_record_an_approval(pending, client_factory):
    orbit, incident = pending
    client = client_factory(orbit, "approver")
    events = list(orbit.store.audit_log)
    checkpoint = orbit.graph.get_state({"configurable": {"thread_id": incident["id"]}}).values
    assert client.post(f"/api/incidents/{incident['id']}/remediation/approve", json=dict(approved=True, action_id="A2")).status_code == 409
    unchanged(orbit, incident, events, checkpoint)


@pytest.mark.parametrize("headers", [{"X-CSRF-Token": ""}, {"X-CSRF-Token": "forged"}, {"Origin": "https://untrusted.example"}])
def test_csrf_and_untrusted_origin_cannot_change_approval(pending, client_factory, headers):
    orbit, incident = pending
    client = client_factory(orbit, "approver")
    events = list(orbit.store.audit_log)
    checkpoint = orbit.graph.get_state({"configurable": {"thread_id": incident["id"]}}).values
    response = client.post(f"/api/incidents/{incident['id']}/remediation/approve", json=dict(approved=True, action_id="A1"), headers=headers)
    assert response.status_code == 403
    unchanged(orbit, incident, events, checkpoint)


@pytest.mark.parametrize("role", ["viewer", "approver"])
def test_read_only_or_approval_role_cannot_run_operations(pending, client_factory, role):
    orbit, incident = pending
    client = client_factory(orbit, role)
    events = list(orbit.store.audit_log)
    for path, body in [("/api/incidents", {"service": "orders"}), ("/api/detect", {}),
                       (f"/api/incidents/{incident['id']}/resume", {}),
                       (f"/api/incidents/{incident['id']}/investigate", {}),
                       ("/api/sim/inject", {"name": "memory_leak"}), ("/api/sim/advance", {"seconds": 60})]:
        assert client.post(path, json=body).status_code == 403
    assert client.get("/api/incidents").status_code == 200
    assert orbit.store.audit_log == events and orbit.store.get(incident["id"]) == incident


def test_role_change_and_disable_apply_to_existing_sessions(pending, client_factory, auth_store):
    orbit, incident = pending
    client = client_factory(orbit, "approver")
    auth_store.set_role("approver", "viewer")
    response = client.post(f"/api/incidents/{incident['id']}/remediation/approve", json=dict(approved=True, action_id="A1"))
    assert response.status_code == 403
    assert client.get("/api/auth/me").json()["user"]["role"] == "viewer"
    auth_store.disable_user("approver")
    assert client.get("/api/auth/me").status_code == 401
    assert orbit.store.get(incident["id"]) == incident


def test_logout_revokes_session_and_requires_csrf(pending, client_factory, auth_store):
    orbit, _ = pending
    client = client_factory(orbit)
    token = client.cookies.get(COOKIE)
    assert client.post("/api/auth/logout", headers={"X-CSRF-Token": ""}).status_code == 403
    assert client.get("/api/auth/me").status_code == 200
    assert client.post("/api/auth/logout").status_code == 200
    assert client.get("/api/incidents").status_code == 401
    with pytest.raises(InvalidCredentials):
        auth_store.authenticate(token)


def test_sessions_expire_on_the_server(pending, client_factory, auth_store):
    orbit, _ = pending
    client = client_factory(orbit)
    with auth_store.db:
        auth_store.db.execute("update sessions set expires_at=0")
    assert client.get("/api/incidents").status_code == 401


def test_password_reset_revokes_sessions(pending, client_factory, auth_store):
    orbit, _ = pending
    client = client_factory(orbit)
    auth_store.reset_password("admin", "new-tests-only-passphrase")
    assert client.get("/api/incidents").status_code == 401
    assert client.post("/api/auth/login", json=dict(username="admin", password=PASSWORD)).status_code == 401


def test_login_cookie_hashes_and_session_survive_database_reopen(tmp_path):
    path = tmp_path / "auth.db"
    auth = AuthStore(path)
    auth.add_user("alice", PASSWORD, "approver")
    token, user = auth.login("alice", PASSWORD)
    with sqlite3.connect(path) as db:
        encoded = db.execute("select password_hash from users").fetchone()[0]
        saved_token = db.execute("select token_hash from sessions").fetchone()[0]
    assert PASSWORD not in encoded and saved_token == token_hash(token) and saved_token != token
    auth.close()
    restored = AuthStore(path)
    try:
        assert restored.authenticate(token) == user
    finally:
        restored.close()


def test_login_sets_http_only_cookie_and_no_store(pending, auth_store):
    orbit, _ = pending
    client = TestClient(create_app(orbit, auth=auth_store))
    response = client.post("/api/auth/login", json=dict(username="viewer", password=PASSWORD))
    assert response.status_code == 200
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "path=/api" in cookie
    assert response.headers["cache-control"] == "no-store"
    assert client.cookies.get(COOKIE) not in response.text


def test_login_failures_are_generic_and_rate_limited(pending, auth_store):
    orbit, _ = pending
    client = TestClient(create_app(orbit, auth=auth_store))
    responses = [client.post("/api/auth/login", json=dict(username=name, password="wrong")) for name in ["admin", "missing", "admin", "missing", "admin"]]
    assert {r.status_code for r in responses} == {401}
    assert len({r.text for r in responses}) == 1
    assert client.post("/api/auth/login", json=dict(username="admin", password=PASSWORD)).status_code == 429


def test_login_rejects_untrusted_origin_and_does_not_echo_invalid_password(pending, auth_store):
    orbit, _ = pending
    client = TestClient(create_app(orbit, auth=auth_store))
    response = client.post("/api/auth/login", json=dict(username="admin", password=PASSWORD), headers={"Origin": "https://untrusted.example"})
    assert response.status_code == 403 and not client.cookies.get(COOKIE)
    secret = "sensitive" * 200
    response = client.post("/api/auth/login", json=dict(username="admin", password=secret))
    assert response.status_code == 422 and secret not in response.text


def test_empty_auth_store_has_no_default_account(tmp_path, pending):
    orbit, _ = pending
    auth = AuthStore(tmp_path / "empty.db")
    try:
        client = TestClient(create_app(orbit, auth=auth))
        assert client.get("/api/incidents").status_code == 401
        assert client.post("/api/auth/login", json=dict(username="admin", password="admin")).status_code == 401
    finally:
        auth.close()


def test_session_and_authorized_pending_approval_survive_api_restart(tmp_path):
    from orbit.auth import csrf_token

    auth_path, incident_path = tmp_path / "auth.db", tmp_path / "orbit.db"
    auth = AuthStore(auth_path)
    auth.add_user("alice", PASSWORD, "approver")
    target = Sim(seed_time=1000)
    target.wait(1200)
    target.inject("bad_deploy", "orders")
    target.wait(90)
    original = Orbit(target, Store(incident_path, tmp_path / "audit.jsonl"))
    incident = original.investigate(original.open_incident("orders", dict(reason="authenticated restart"))["id"])
    client = TestClient(create_app(original, auth=auth))
    response = client.post("/api/auth/login", json=dict(username="alice", password=PASSWORD))
    assert response.status_code == 200
    token = client.cookies.get(COOKIE)
    client.close()
    original.close()
    auth.close()

    restored_auth = AuthStore(auth_path)
    restored = Orbit(target, Store(incident_path, tmp_path / "audit.jsonl"))
    try:
        with TestClient(create_app(restored, auth=restored_auth)) as resumed:
            resumed.cookies.set(COOKIE, token, path="/api")
            resumed.headers["X-CSRF-Token"] = csrf_token(token)
            assert resumed.get("/api/auth/me").json()["user"]["username"] == "alice"
            result = resumed.post(f"/api/incidents/{incident['id']}/remediation/approve", json=dict(approved=True, action_id="A1"))
            assert result.status_code == 200 and result.json()["final_status"] == "RECOVERED"
            assert result.json()["approvals"] == [dict(by="alice", role="approver", approved=True)]
            assert resumed.post(f"/api/incidents/{incident['id']}/remediation/approve", json=dict(approved=True, action_id="A1")).status_code == 409
            assert resumed.get("/api/audit/verify").json()["chain_ok"]
    finally:
        restored.close()
        restored_auth.close()


def test_secure_cookie_and_cors_configuration(pending, auth_store, monkeypatch):
    orbit, _ = pending
    monkeypatch.setenv("ORBIT_COOKIE_SECURE", "1")
    client = TestClient(create_app(orbit, auth=auth_store), base_url="https://testserver")
    response = client.post("/api/auth/login", json=dict(username="viewer", password=PASSWORD))
    assert "secure" in response.headers["set-cookie"].lower()
    response = client.options("/api/incidents", headers={"Origin": "http://localhost:3000", "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "X-CSRF-Token"})
    assert response.headers["access-control-allow-origin"] == "http://localhost:3000"
    assert response.headers["access-control-allow-credentials"] == "true"
    response = client.options("/api/incidents", headers={"Origin": "https://untrusted.example", "Access-Control-Request-Method": "GET"})
    assert "access-control-allow-origin" not in response.headers


def test_new_login_rotates_old_session(pending, client_factory, auth_store):
    orbit, _ = pending
    client = client_factory(orbit)
    old = client.cookies.get(COOKIE)
    response = client.post("/api/auth/login", json=dict(username="admin", password=PASSWORD))
    assert response.status_code == 200 and client.cookies.get(COOKIE) != old
    with pytest.raises(InvalidCredentials):
        auth_store.authenticate(old)


def test_admin_cli_creates_account_and_updates_role(tmp_path, monkeypatch, capsys):
    from orbit.auth import main

    path = tmp_path / "accounts.db"
    monkeypatch.setattr("sys.argv", ["orbit.auth", "--db", str(path), "add-user", "Harsh-ryUk", "--role", "admin"])
    answers = iter([PASSWORD, PASSWORD])
    monkeypatch.setattr("orbit.auth.getpass", lambda prompt: next(answers))
    main()
    auth = AuthStore(path)
    try:
        token, user = auth.login("Harsh-ryUk", PASSWORD)
        assert user.role == "admin"
        monkeypatch.setattr("sys.argv", ["orbit.auth", "--db", str(path), "set-role", "Harsh-ryUk", "--role", "approver"])
        main()
        assert auth.authenticate(token).role == "approver"
    finally:
        auth.close()
    assert PASSWORD not in capsys.readouterr().out


def test_duplicate_cli_account_does_not_overwrite_credentials(tmp_path, monkeypatch):
    from orbit.auth import main

    path = tmp_path / "accounts.db"
    auth = AuthStore(path)
    auth.add_user("owner", PASSWORD, "admin")
    auth.close()
    monkeypatch.setattr("sys.argv", ["orbit.auth", "--db", str(path), "add-user", "owner", "--role", "viewer"])
    monkeypatch.setattr("orbit.auth.getpass", lambda prompt: "another-tests-only-password")
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 1
    auth = AuthStore(path)
    try:
        _, user = auth.login("owner", PASSWORD)
        assert user.role == "admin"
    finally:
        auth.close()


def test_cli_password_confirmation_must_match(tmp_path, monkeypatch):
    from orbit.auth import main

    path = tmp_path / "accounts.db"
    monkeypatch.setattr("sys.argv", ["orbit.auth", "--db", str(path), "add-user", "owner", "--role", "admin"])
    answers = iter([PASSWORD, "different-password"])
    monkeypatch.setattr("orbit.auth.getpass", lambda prompt: next(answers))
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 1
    with sqlite3.connect(path) as db:
        assert db.execute("select count(*) from users").fetchone()[0] == 0
