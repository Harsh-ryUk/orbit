"""Opt-in authentication/approval test against ORBIT's real Docker stack.

Run: python -m evaluation.auth_real
Requires the orbit Compose stack running. Resets the reference applications,
injects one orders bad deployment, and restores healthy applications on exit.
Uses isolated databases and random test credentials; never logs credentials.
"""
import argparse
import hashlib
import json
import os
import secrets
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import httpx

from orbit.agents import detect
from orbit.auth import AuthStore, PERMISSIONS
from orbit.real import ROOT, RealTarget
from .restart_real import Server, append, docker, events, fingerprint, rows, snapshot, wait


def state(root):
    """Logical DB snapshot excludes SQLite housekeeping and includes checkpoint blobs."""
    with closing(sqlite3.connect(f"file:{root / 'orbit.db'}?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        tables = {}
        for table in ("incidents", "memory", "checkpoints", "writes"):
            tables[table] = sorted(db.execute(f'SELECT * FROM "{table}"').fetchall(), key=repr)
    digest = hashlib.sha256(json.dumps(tables, default=lambda b: b.hex(), sort_keys=True).encode()).hexdigest()
    return dict(database_sha256=digest,
                audit_sha256=hashlib.sha256((root / "audit.jsonl").read_bytes()).hexdigest(),
                dispatches=len([e for e in rows(root / "dispatches.jsonl") if e["kind"] == "apply_begin"]),
                container=snapshot())


def run(root, output, report):
    root.mkdir(parents=True)
    timeline = root / "timeline.jsonl"
    target = RealTarget(state_path=root / "ops_state.json")
    server = Server(root, timeline)
    clients = {}
    passwords = {role: secrets.token_urlsafe(32) for role in ("viewer", "operator", "approver")}
    with closing(AuthStore(root / "auth.db")) as auth:
        for role, password in passwords.items():
            auth.add_user(f"real-{role}", password, role)

    def check(name, condition, **details):
        report["checks"].append(dict(name=name, passed=bool(condition), **details))
        print(f"{'PASS' if condition else 'FAIL'}: {name}", flush=True)
        assert condition, name

    def request(role, method, path, **kw):
        response = clients[role].request(method, path, timeout=600, **kw)
        append(root / "requests.jsonl", role=role, method=method, request_path=path, status=response.status_code)
        return response

    def denied(name, role, path, body, expected=403, **kw):
        before = state(root)
        response = request(role, "POST", path, json=body, **kw)
        after = state(root)
        check(name, response.status_code == expected and after == before,
              status=response.status_code, expected=expected, unchanged=after == before,
              before=before, after=after)

    try:
        print("Resetting ORBIT reference applications", flush=True)
        target.reset()
        (root / "case.json").write_text(json.dumps(dict(epoch=target.epoch)))
        wait(150, "Collecting 150s of healthy real telemetry")
        target.inject("bad_deploy", "orders")
        append(timeline, kind="fault_injected", fault="bad_deploy", service="orders")
        print("Waiting for sustained real detector alert", flush=True)
        end, hit = time.monotonic() + 240, None
        while time.monotonic() < end:
            hit = detect(target)
            if hit:
                break
            time.sleep(5)
        check("real telemetry detects bad deployment", bool(hit), alert=hit)
        server.start()
        base = f"http://127.0.0.1:{server.port}"
        clients["anonymous"] = httpx.Client(base_url=base)
        for role, password in passwords.items():
            clients[role] = httpx.Client(base_url=base)
            response = request(role, "POST", "/api/auth/login", json=dict(username=f"real-{role}", password=password))
            response.raise_for_status()
            session = response.json()
            check(f"{role} signs in with correct permissions", session["user"]["role"] == role
                  and set(session["user"]["permissions"]) == PERMISSIONS[role])
            clients[role].headers["X-CSRF-Token"] = session["csrf_token"]
            cookie = response.headers["set-cookie"].lower()
            check(f"{role} session cookie is HttpOnly and SameSite strict",
                  "httponly" in cookie and "samesite=strict" in cookie and "path=/api" in cookie)
        bad = request("anonymous", "POST", "/api/auth/login", json=dict(username="real-viewer", password="wrong-password"))
        check("incorrect password denied", bad.status_code == 401)
        check("anonymous incident read denied", request("anonymous", "GET", "/api/incidents").status_code == 401)

        response = request("operator", "POST", "/api/incidents", json=dict(service=hit[0], reason=hit[1]))
        response.raise_for_status()
        path = f"/api/incidents/{response.json()['id']}"
        response = request("operator", "POST", path + "/investigate")
        response.raise_for_status()
        pending = response.json()
        check("operator investigates to policy-gated real rollback", pending["status"] == "AWAITING_APPROVAL"
              and pending["actions"][-1]["action_type"] == "rollback_deployment")
        if os.environ.get("ORBIT_RELEASE_ACCEPTANCE") == "1":
            paths = (pending.get("trace_summary") or {}).get("release_paths", [])
            check("Tempo retained normalized evidence for the exact rollback release and path",
                  {"release": "v2.8.1", "operation": "OrderRepository.fetch_batch"} in paths, paths=paths)
        report["rejected_incident_id"] = pending["id"]
        endpoint = path + "/remediation/approve"
        action = pending["actions"][-1]["id"]
        for role in ("viewer", "operator", "approver"):
            check(f"{role} can read pending incident", request(role, "GET", path).status_code == 200)
        for role in ("anonymous", "viewer", "operator"):
            for approved in (True, False):
                denied(f"{role} cannot {'approve' if approved else 'reject'}", role, endpoint,
                       dict(approved=approved, action_id=action), expected=401 if role == "anonymous" else 403)
        denied("viewer cannot resume investigation", "viewer", path + "/resume", {})
        denied("approver cannot operate investigation", "approver", path + "/resume", {})
        denied("approver cannot write without CSRF", "approver", endpoint,
               dict(approved=True, action_id=action), headers={"X-CSRF-Token": ""})
        denied("untrusted origin cannot approve", "approver", endpoint,
               dict(approved=True, action_id=action), headers={"Origin": "https://untrusted.invalid"})
        denied("client cannot forge approval actor", "approver", endpoint,
               dict(approved=True, action_id=action, by="restart-real-test", role="admin"), expected=422)
        denied("stale action cannot be approved", "approver", endpoint,
               dict(approved=True, action_id="A999"), expected=409)

        before = state(root)
        server.start()  # SIGKILL with undecided approval, then load the same databases.
        check("pending approval and checkpoint survive API restart", state(root) == before)
        for role in ("viewer", "operator", "approver"):
            response = request(role, "GET", "/api/auth/me")
            check(f"{role} session survives API restart", response.status_code == 200 and response.json()["user"]["role"] == role)
        for role in ("viewer", "operator"):
            for approved in (True, False):
                denied(f"{role} cannot {'approve' if approved else 'reject'} after restart", role, endpoint,
                       dict(approved=approved, action_id=action))
        with closing(AuthStore(root / "auth.db")) as auth:
            auth.set_role("real-approver", "viewer")
        denied("role downgrade takes effect on existing session", "approver", endpoint,
               dict(approved=True, action_id=action))
        with closing(AuthStore(root / "auth.db")) as auth:
            auth.set_role("real-approver", "approver")
        response = request("approver", "POST", endpoint, json=dict(approved=False, action_id=action))
        response.raise_for_status()
        rejected = response.json()
        check("authorized rejection escalates without executing remediation", rejected["status"] == "ESCALATED"
              and state(root)["dispatches"] == 0 and snapshot() == before["container"])

        # Same real fault, a fresh incident: the rejected incident stays terminal.
        response = request("operator", "POST", "/api/incidents", json=dict(service=hit[0], reason=hit[1]))
        response.raise_for_status()
        path = f"/api/incidents/{response.json()['id']}"
        response = request("operator", "POST", path + "/investigate")
        response.raise_for_status()
        pending = response.json()
        report["approved_incident_id"] = pending["id"]
        check("second real rollback also requires approval", pending["status"] == "AWAITING_APPROVAL"
              and pending["actions"][-1]["action_type"] == "rollback_deployment")
        action = pending["actions"][-1]["id"]
        action_start = time.time()
        response = request("approver", "POST", path + "/remediation/approve", json=dict(approved=True, action_id=action))
        response.raise_for_status()
        recovered = response.json()
        check("authorized approval reaches telemetry-verified recovery", recovered["status"] == "CLOSED"
              and recovered["final_status"] == "RECOVERED", recovery=recovered["recovery"])
        denied("duplicate approval cannot execute again", "approver", path + "/remediation/approve",
               dict(approved=True, action_id=action), expected=409)
        dispatches = rows(root / "dispatches.jsonl")
        starts = [e for e in dispatches if e["kind"] == "apply_begin"]
        ends = [e for e in dispatches if e["kind"] == "apply_end"]
        check("exactly one successful real remediation dispatch", len(starts) == len(ends) == 1 and ends[0]["result"]["ok"])
        report["docker_events"] = events(action_start)
        creates = sum(e.get("Action") == "create" for e in report["docker_events"])
        check("Docker independently confirms exactly one rollback", creates == 1, create_count=creates)
        human = [e["event"] for e in rows(root / "audit.jsonl") if e["event"].get("agent") == "human"]
        check("audit records verified approver identity for both decisions", len(human) == 2
              and [e["decision"] for e in human] == ["rejected", "approved"]
              and all(e["approved_by"] == "real-approver" and e["actor_role"] == "approver" and e["action_id"] == action for e in human), audit=human)
        check("complete audit hash chain verifies", server.json("GET", "/api/audit/verify")["chain_ok"])
        response = request("viewer", "POST", "/api/auth/logout")
        check("logout revokes session", response.status_code == 200 and request("viewer", "GET", "/api/auth/me").status_code == 401)
        report.update(scenario_passed=True, final_status=recovered["final_status"], dispatch_count=len(starts))
    finally:
        server.stop()
        server.client.close()
        for client in clients.values():
            client.close()
        print("Restoring healthy ORBIT reference applications", flush=True)
        try:
            target.reset()
            report["cleanup_ok"] = True
        except Exception as exc:
            report.update(cleanup_ok=False, cleanup_error=str(exc))
        finally:
            target.http.close()
        for name in ("dispatches.jsonl", "timeline.jsonl", "requests.jsonl"):
            if (root / name).exists():
                (output / name).write_bytes((root / name).read_bytes())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report-root", type=Path, help="Parent directory for timestamped reports (for CI artifacts)")
    args = parser.parse_args()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    root = ROOT / "data" / "auth_real" / stamp
    output = (args.report_root or ROOT / "evaluation" / "reports" / "auth_real") / stamp
    output.mkdir(parents=True)
    (output / "scope.md").write_text("# Scope\n\nauth: User authorized real Docker authentication and role-based approval testing in ORBIT only.\n\nin_scope: Local orbit Compose project, loopback test API, isolated incident/auth databases and evidence in this repository.\n\nnetwork_profile: Loopback HTTP and local Docker socket; no remote repository writes.\n\nOne orders bad deployment, two investigations; reference applications reset healthy on exit. Caller manages stack startup/shutdown.\n")
    protected = [ROOT / "data" / f for f in ("orbit_real.db", "orbit_real.db-journal", "audit_real.jsonl", "ops_state.json", "auth.db")]
    source = [ROOT / f for f in ("orbit/auth.py", "orbit/api.py", "orbit/graph.py", "orbit/store.py", "orbit/real.py", "evaluation/auth_real.py", "evaluation/restart_real.py")]
    before, source_before = fingerprint(protected), fingerprint(source)
    report = dict(started_at=time.time(), checks=[], scenario_passed=False,
                  data_dir=str(root.relative_to(ROOT)), source_fingerprint=source_before,
                  docker_version=docker("version", "--format", "{{.Server.Version}}").strip())
    try:
        run(root, output, report)
    except Exception as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        report.update(finished_at=time.time(), existing_data_unchanged=before == fingerprint(protected),
                      tested_source_unchanged=source_before == fingerprint(source))
        report["passed"] = all(report.get(k) for k in ("scenario_passed", "cleanup_ok", "existing_data_unchanged", "tested_source_unchanged"))
        (output / "results.json").write_text(json.dumps(report, indent=2) + "\n")
        lines = ["# Real Docker authentication and role-based approvals", "", f"UTC run: {stamp}", "",
                 f"Overall: {'PASS' if report['passed'] else 'FAIL'}. Scope: [scope.md](scope.md).", "",
                 "One real bad deployment, two investigations, real HTTP sessions and Docker remediation. Targeted integration test; not a complete security audit.", "",
                 f"Existing data unchanged: {report['existing_data_unchanged']}. Tested source unchanged: {report['tested_source_unchanged']}. Healthy application cleanup: {report.get('cleanup_ok', False)}.", ""]
        lines += [f"- {'PASS' if c['passed'] else 'FAIL'}: {c['name']}" for c in report["checks"]]
        if report.get("error"):
            lines += ["", f"Error: {report['error']}"]
        (output / "report.md").write_text("\n".join(lines) + "\n")
        print(f"Report: {output / 'report.md'}", flush=True)
    if not report["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
