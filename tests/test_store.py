"""Durability and audit recovery across connections and process restarts."""
import json
import sqlite3
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from orbit.graph import Orbit
from orbit.store import Store
from simulator.sim import Sim


def test_incidents_and_memory_are_committed_before_connection_closes(tmp_path):
    path = tmp_path / "orbit.db"
    store = Store(path)
    try:
        incident = store.create(service="orders")
        store.update(incident["id"], status="CLOSED", final_status="RECOVERED")
        record = dict(incident_id=incident["id"], service="orders", symptoms=["memory"], category="memory")
        store.remember(incident["id"], record)
        with sqlite3.connect(path) as reader:
            saved = json.loads(reader.execute("select data from incidents").fetchone()[0])
            memory = json.loads(reader.execute("select data from memory").fetchone()[0])
        assert saved["status"] == "CLOSED" and saved["final_status"] == "RECOVERED"
        assert memory == record
    finally:
        store.db.close()


def test_failed_database_write_rolls_back_and_releases_writer(tmp_path):
    path = tmp_path / "orbit.db"
    store, other = Store(path), Store(path)
    try:
        with pytest.raises(TypeError):
            store.create(service=object())
        incident = other.create(service="orders")
        assert incident["id"] == "INC-0001"
        with pytest.raises(TypeError):
            store.update(incident["id"], status=object())
        other.update(incident["id"], status="CLOSED")
        assert store.get(incident["id"])["status"] == "CLOSED"
    finally:
        store.db.close()
        other.db.close()


def test_concurrent_connections_allocate_distinct_incident_ids(tmp_path):
    path = tmp_path / "orbit.db"
    stores = [Store(path), Store(path)]
    ready = threading.Barrier(2)

    def create(store):
        ready.wait(timeout=5)
        return [store.create(service="orders")["id"] for _ in range(20)]

    try:
        with ThreadPoolExecutor(2) as pool:
            ids = [id for batch in pool.map(create, stores) for id in batch]
        assert len(set(ids)) == 40
        assert len(stores[0].list()) == 40
    finally:
        for store in stores:
            store.db.close()


def test_incidents_memory_and_audit_survive_abrupt_process_exit(tmp_path):
    # os._exit skips connection cleanup and interpreter shutdown.
    script = """
import os
import sys
from pathlib import Path
from orbit.store import Store
root = Path(sys.argv[1])
store = Store(root / 'orbit.db', root / 'audit.jsonl')
incident = store.create(service='orders')
store.update(incident['id'], status='CLOSED', final_status='RECOVERED')
store.remember(incident['id'], dict(incident_id=incident['id'], service='orders', symptoms=['memory'], category='memory'))
store.audit(incident_id=incident['id'], decision='recovered', token='private-value')
os._exit(0)
"""
    subprocess.run([sys.executable, "-c", script, str(tmp_path)], cwd=Path(__file__).resolve().parents[1], check=True, timeout=15)
    store = Store(tmp_path / "orbit.db", tmp_path / "audit.jsonl")
    try:
        assert store.get("INC-0001")["final_status"] == "RECOVERED"
        assert store.similar("orders", {"memory"})[0]["incident_id"] == "INC-0001"
        assert len(store.audit_log) == 1 and store.audit_ok()
        assert "private-value" not in store.audit_log[0]
        assert store.create(service="users")["id"] == "INC-0002"
        store.audit(incident_id="INC-0002", decision="opened")
        assert len(store.audit_log) == 2 and store.audit_ok()
    finally:
        store.db.close()


def test_audit_history_is_available_through_api_after_restart(tmp_path, client_factory):
    path, audit = tmp_path / "orbit.db", tmp_path / "audit.jsonl"
    original = Store(path, audit)
    incident = original.create(service="orders")
    original.audit(incident_id=incident["id"], decision="opened")
    original.audit(incident_id=incident["id"], decision="investigated")
    original.db.close()

    recovered = Store(path, audit)
    try:
        with client_factory(Orbit(Sim(), recovered)) as client:
            assert client.get(f"/api/incidents/{incident['id']}").json()["service"] == "orders"
            assert client.get("/api/audit/verify").json() == dict(chain_ok=True, events=2)
            events = client.get(f"/api/incidents/{incident['id']}/audit").json()
            assert [e["decision"] for e in events] == ["opened", "investigated"]
    finally:
        recovered.db.close()


@pytest.mark.parametrize("damage", ["event", "link", "hash", "truncated", "shape", "blank"])
def test_damaged_audit_is_rejected_on_restart_without_modifying_file(tmp_path, damage):
    audit = tmp_path / "audit.jsonl"
    original = Store(audit_path=audit)
    original.audit(decision="opened")
    original.audit(decision="investigated")
    original.db.close()
    lines = audit.read_text().splitlines()
    if damage in ("event", "link", "hash"):
        row = json.loads(lines[0])
        if damage == "event":
            row["event"]["decision"] = "changed"
        else:
            row["prev" if damage == "link" else "hash"] = "f" * 64
        lines[0] = json.dumps(row)
    elif damage == "truncated":
        lines[-1] = lines[-1][:20]
    elif damage == "shape":
        lines[0] = "[]"
    else:
        lines.insert(1, "")
    damaged = "\n".join(lines) + "\n"
    audit.write_text(damaged)

    with pytest.raises(ValueError, match="audit"):
        Store(audit_path=audit)
    assert audit.read_text() == damaged


@pytest.mark.parametrize("damage", ["event", "truncated", "deleted", "prefix_only"])
def test_audit_verification_detects_disk_damage_and_blocks_append(tmp_path, damage):
    audit = tmp_path / "audit.jsonl"
    store = Store(audit_path=audit)
    try:
        store.audit(decision="opened")
        store.audit(decision="investigated")
        lines = audit.read_text().splitlines()
        if damage == "event":
            row = json.loads(lines[0])
            row["event"]["decision"] = "changed"
            audit.write_text(json.dumps(row) + "\n" + lines[1] + "\n")
        elif damage == "truncated":
            audit.write_text("\n".join(lines)[:-15])
        elif damage == "prefix_only":
            audit.write_text(lines[0] + "\n")
        else:
            audit.unlink()
        damaged = audit.read_bytes() if audit.exists() else None
        assert store.audit_ok() is False
        with pytest.raises(ValueError, match="audit"):
            store.audit(decision="must not append")
        assert len(store.audit_log) == 2
        assert (audit.read_bytes() if audit.exists() else None) == damaged
    finally:
        store.db.close()


def test_complete_audit_record_without_trailing_newline_can_be_extended(tmp_path):
    audit = tmp_path / "audit.jsonl"
    original = Store(audit_path=audit)
    original.audit(decision="opened")
    original.db.close()
    audit.write_text(audit.read_text().rstrip("\n"))

    store = Store(audit_path=audit)
    try:
        store.audit(decision="investigated")
        lines = audit.read_text().splitlines()
        assert len(lines) == 2 and store.audit_ok()
        assert [json.loads(line)["event"]["decision"] for line in lines] == ["opened", "investigated"]
    finally:
        store.db.close()


def test_failed_audit_write_does_not_publish_an_in_memory_event(tmp_path):
    parent = tmp_path / "not-a-directory"
    parent.write_text("occupied")
    store = Store(audit_path=parent / "audit.jsonl")
    try:
        with pytest.raises(OSError):
            store.audit(decision="not written")
        assert store.audit_log == []
    finally:
        store.db.close()


def test_uncertain_audit_write_blocks_retry_until_file_is_validated_on_reopen(tmp_path, monkeypatch):
    audit = tmp_path / "audit.jsonl"
    store = Store(audit_path=audit)

    def fail_sync(fd):
        raise OSError("sync failed")

    try:
        with monkeypatch.context() as patch:
            patch.setattr("orbit.store.os.fsync", fail_sync)
            with pytest.raises(OSError, match="sync failed"):
                store.audit(decision="uncertain")
        assert store.audit_log == [] and store.audit_ok() is False
        contents = audit.read_bytes()
        with pytest.raises(ValueError, match="audit"):
            store.audit(decision="must not retry")
        assert audit.read_bytes() == contents
    finally:
        store.db.close()

    recovered = Store(audit_path=audit)
    try:
        # The complete record reached the file even though durability was not acknowledged.
        assert len(recovered.audit_log) == 1 and recovered.audit_ok()
        recovered.audit(decision="continued after validation")
        assert len(recovered.audit_log) == 2 and recovered.audit_ok()
    finally:
        recovered.db.close()


@pytest.mark.parametrize("record", ["{", "[]", "null", '{"event": {}, "hash": "x"}'])
def test_malformed_in_memory_audit_returns_false(record):
    store = Store()
    try:
        store.audit_log.append(record)
        assert store.audit_ok() is False
    finally:
        store.db.close()
