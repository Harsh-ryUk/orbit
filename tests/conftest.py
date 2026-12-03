import pytest
from fastapi.testclient import TestClient

from orbit.api import create_app
from orbit.auth import AuthStore

PASSWORD = "orbit-tests-only-passphrase"


@pytest.fixture
def auth_store(tmp_path):
    auth = AuthStore(tmp_path / "auth.db")
    for role in ("viewer", "operator", "approver", "admin"):
        auth.add_user(role, PASSWORD, role)
    yield auth
    auth.close()


@pytest.fixture
def client_factory(auth_store):
    clients = []

    def make(orbit, username="admin"):
        client = TestClient(create_app(orbit, auth=auth_store))
        clients.append(client)
        response = client.post("/api/auth/login", json=dict(username=username, password=PASSWORD))
        assert response.status_code == 200
        client.headers["X-CSRF-Token"] = response.json()["csrf_token"]
        return client

    yield make
    for client in clients:
        client.close()


@pytest.fixture
def confirmed_pool_fault():
    from simulator.sim import FaultSpec, register_fault

    name = "test_confirmed_pool_leak"
    register_fault(name, FaultSpec(
        metrics=dict(error_rate=.31, p95_latency=2.1, db_pool=.97),
        log=("ERROR", "Pool exhausted: orphaned_leases=6 req={rid}"),
        spans=(("slow", "db.pool.acquire", 1.8), ("add", "Jdbc.getConnection", "db", 1.6, "checkout expired")),
        fixed_by=("restart_service",)))
    return name
