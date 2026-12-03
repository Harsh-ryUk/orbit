"""Opt-in real Docker/API restart test. Requires the orbit Compose stack running.

Run: python -m evaluation.restart_real
Uses fresh files under data/restart_recovery and writes timestamped evidence under evaluation/reports.
Only this test server has crash hooks; production endpoints and graph code are unchanged.
"""
import argparse
import hashlib
import importlib.metadata
import json
import os
import secrets
import socket
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import httpx

from orbit.real import COMPOSE, COMPOSE_PROJECT, ROOT, RealTarget

CRASH_EXIT = 86


def append(path, **event):
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(dict(t=time.time(), pid=os.getpid(), **event)) + "\n")
        f.flush()
        os.fsync(f.fileno())


def rows(path):
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def worker(args):
    # Importing orbit.api creates its default app; keep that unused app in simulator mode.
    os.environ["ORBIT_TARGET"] = "sim"
    os.environ["ORBIT_AUTH_DB"] = str(args.case_root / "auth.db")
    import uvicorn
    from fastapi import Depends
    from orbit.auth import AuthStore
    from orbit.api import create_app
    from orbit.graph import Orbit
    from orbit.store import Store

    root = args.case_root
    trace = root / "dispatches.jsonl"

    class RecordedTarget(RealTarget):
        def _dc(self, *command):
            append(trace, kind="docker_begin", command=list(command))
            super()._dc(*command)
            append(trace, kind="docker_end", command=list(command))

        def apply(self, action, **params):
            append(trace, kind="apply_begin", action=action, parameters=params)
            result = super().apply(action, **params)
            append(trace, kind="apply_end", action=action, result=result)
            if args.mode == "after_command":
                append(trace, kind="crash", point="after_command_before_result_commit")
                os._exit(CRASH_EXIT)
            return result

    target = RecordedTarget(state_path=root / "ops_state.json")
    target.epoch = json.loads((root / "case.json").read_text())["epoch"]
    orbit = Orbit(target, Store(root / "orbit.db", root / "audit.jsonl"))
    invoke, audit = orbit.graph.invoke, orbit.store.audit

    if args.mode == "after_collect":
        def interrupt(*a, **kw):
            result = invoke(*a, **kw, interrupt_after=["collect"])
            append(trace, kind="crash", point="after_collect_checkpoint")
            os._exit(CRASH_EXIT)
            return result
        orbit.graph.invoke = interrupt

    if args.mode == "after_result":
        def interrupt_audit(**event):
            if event.get("agent") == "executor":
                append(trace, kind="crash", point="after_result_commit_before_node_checkpoint")
                os._exit(CRASH_EXIT)
            return audit(**event)
        orbit.store.audit = interrupt_audit

    auth = AuthStore(root / "auth.db")
    app = create_app(orbit, auth=auth)

    @app.get("/_test/ready")
    def ready():
        return dict(pid=os.getpid(), mode=args.mode, target="real")

    @app.get("/api/_test/checkpoint/{id}", dependencies=[Depends(app.state.current_user)])
    def checkpoint(id: str):
        state = orbit.graph.get_state({"configurable": {"thread_id": id}})
        return dict(next=list(state.next), approval=state.values.get("approval"))

    try:
        uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
    finally:
        orbit.close()
        auth.close()
        target.http.close()


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True, timeout=60)


def snapshot(service="orders"):
    fmt = '{"id":"{{.Id}}","started_at":"{{.State.StartedAt}}","running":{{.State.Running}}}'
    container = subprocess.check_output([*COMPOSE, "ps", "-q", service], text=True, timeout=60).strip()
    return json.loads(docker("inspect", "--format", fmt, container))


def events(since, service="orders"):
    output = docker("events", "--since", str(int(since)), "--until", str(int(time.time()) + 1),
                    "--filter", "type=container", "--filter", f"label=com.docker.compose.project={COMPOSE_PROJECT}",
                    "--filter", f"label=com.docker.compose.service={service}", "--format", "{{json .}}")
    return [json.loads(line) for line in output.splitlines() if line.strip()]


class Server:
    def __init__(self, root, timeline):
        from orbit.auth import AuthStore

        self.root, self.timeline, self.process, self.log = root, timeline, None, None
        self.client = httpx.Client()
        self.csrf = ""
        self.password = secrets.token_urlsafe(32)
        auth = AuthStore(root / "auth.db")
        try:
            auth.add_user("restart-real-test", self.password, "admin")
        finally:
            auth.close()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]

    def stop(self):
        if self.process is not None:
            if self.process.poll() is None:
                self.process.kill()
            self.process.wait(timeout=15)
            append(self.timeline, kind="server_stopped", server_pid=self.process.pid, exit_code=self.process.returncode)
            self.process = None
        if self.log is not None:
            self.log.close()
            self.log = None

    def start(self, mode="normal"):
        self.stop()
        self.log = (self.root / f"worker-{time.time_ns()}.log").open("w")
        self.process = subprocess.Popen([sys.executable, "-m", "evaluation.restart_real", "--worker", "--case-root",
                                         str(self.root), "--mode", mode, "--port", str(self.port)],
                                        cwd=ROOT, stdout=self.log, stderr=subprocess.STDOUT)
        end = time.monotonic() + 30
        while time.monotonic() < end:
            if self.process.poll() is not None:
                raise RuntimeError("test API exited during startup; inspect worker log")
            try:
                response = self.call("GET", "/_test/ready", timeout=2).json()
                if response["pid"] == self.process.pid:
                    append(self.timeline, kind="server_started", server_pid=response["pid"], mode=response["mode"], target=response["target"])
                    login = self.call("POST", "/api/auth/login", json=dict(username="restart-real-test", password=self.password))
                    login.raise_for_status()
                    self.csrf = login.json()["csrf_token"]
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.25)
        raise TimeoutError("test API did not become ready")

    def call(self, method, path, timeout=600, **kw):
        headers = kw.pop("headers", {})
        if method != "GET":
            headers = {"X-CSRF-Token": self.csrf, **headers}
        return self.client.request(method, f"http://127.0.0.1:{self.port}{path}", timeout=timeout, headers=headers, **kw)

    def json(self, method, path, **kw):
        response = self.call(method, path, **kw)
        response.raise_for_status()
        return response.json()

    def expect_crash(self, method, path, **kw):
        try:
            response = self.call(method, path, **kw)
        except httpx.TransportError:
            pass
        else:
            raise AssertionError(f"expected process exit, got HTTP {response.status_code}: {response.text[:200]}")
        code = self.process.wait(timeout=20)
        assert code == CRASH_EXIT, f"unexpected worker exit code {code}"


def wait(seconds, message):
    print(message, flush=True)
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        time.sleep(min(30, max(0, end - time.monotonic())))
        if time.monotonic() < end:
            print(f"  {end - time.monotonic():.0f}s remaining", flush=True)


def run_case(name, root, report, uncertain=False):
    from orbit.agents import detect

    root.mkdir(parents=True)
    target = RealTarget(state_path=root / "ops_state.json")
    timeline = root / "timeline.jsonl"
    server = Server(root, timeline)
    result = dict(name=name, passed=False, checks=[], started_at=time.time())
    report["cases"].append(result)

    def check(name, condition, **details):
        result["checks"].append(dict(name=name, passed=bool(condition), **details))
        assert condition, name
        print(f"PASS: {name}", flush=True)

    try:
        print(f"\n{name}: resetting the orbit reference applications", flush=True)
        target.reset()
        (root / "case.json").write_text(json.dumps(dict(epoch=target.epoch)))
        wait(150, "Collecting 150s of healthy real telemetry")
        target.inject("memory_leak" if uncertain else "bad_deploy", "orders")
        print("Fault injected; waiting for sustained detector alert", flush=True)
        end, hit = time.monotonic() + 240, None
        while time.monotonic() < end:
            hit = detect(target)
            if hit:
                break
            time.sleep(5)
        check("real telemetry detected incident", bool(hit), alert=hit)
        server.start("after_command" if uncertain else "after_collect")
        inc = server.json("POST", "/api/incidents", json=dict(service=hit[0], reason=hit[1]))
        id = inc["id"]
        path = f"/api/incidents/{id}"
        result["incident_id"] = id

        if not uncertain:
            server.expect_crash("POST", path + "/investigate")
            server.start()
            checkpoint = server.json("GET", f"/api/_test/checkpoint/{id}")
            check("investigation checkpoint survived abrupt process exit", checkpoint["next"] == ["timeline"], checkpoint=checkpoint)
            pending = server.json("POST", path + "/resume")
            check("real rollback requires human approval", pending["status"] == "AWAITING_APPROVAL"
                  and pending["actions"][-1]["action_type"] == "rollback_deployment", rca=pending["rca"])
            before = snapshot()
            server.start("after_result")  # SIGKILL of a process with a pending approval.
            restored = server.json("POST", path + "/resume")
            check("pending approval survived SIGKILL without dispatch", restored == pending and snapshot() == before
                  and not any(e["kind"] == "apply_begin" for e in rows(root / "dispatches.jsonl")), container=before)
            action_start = time.time()
            server.expect_crash("POST", path + "/remediation/approve", json=dict(approved=True, action_id=restored["actions"][-1]["id"]))
            with closing(sqlite3.connect(root / "orbit.db")) as db:
                saved = json.loads(db.execute("select data from incidents where id=?", (id,)).fetchone()[0])
            check("real command result committed before graph checkpoint", saved["actions"][-1]["execution_status"] == "success")
            server.start()
            recovered = server.json("POST", path + "/resume")
            check("saved rollback result resumed to telemetry-verified recovery", recovered["status"] == "CLOSED"
                  and recovered["final_status"] == "RECOVERED", recovery=recovered["recovery"])
            check("one approval record after restart", len(recovered["approvals"]) == 1)
        else:
            action_start = time.time()
            # This fault normally auto-restarts; handle a policy-gated restart without bypassing the gate.
            try:
                response = server.call("POST", path + "/investigate")
            except httpx.TransportError:
                server.process.wait(timeout=20)
                check("crash occurred after real restart command", server.process.returncode == CRASH_EXIT)
            else:
                response.raise_for_status()
                pending = response.json()
                check("restart is awaiting policy approval", pending["status"] == "AWAITING_APPROVAL")
                server.expect_crash("POST", path + "/remediation/approve", json=dict(approved=True, action_id=pending["actions"][-1]["id"]))
            server.start()
            recovered = server.json("POST", path + "/resume")
            if os.environ.get("ORBIT_RELEASE_ACCEPTANCE") == "1":
                facts = [group.get("evidence", {}) for group in recovered.get("log_signatures", [])
                         if group["service"] == "orders" and group.get("is_new")]
                check("Loki retained local completed-owner heap evidence",
                      any(fact.get("kind") == "heap.retention" for fact in facts), facts=facts)
            check("uncertain real execution escalated instead of replayed", recovered["status"] == "ESCALATED"
                  and recovered["actions"][-1]["execution_status"] == "unknown", reason=recovered.get("escalation_reason"))

        server.start()
        final = server.json("POST", path + "/resume")
        check("terminal incident is unchanged after another SIGKILL", final == recovered)
        check("duplicate approval rejected", server.call("POST", path + "/remediation/approve", json=dict(approved=True, action_id=final["actions"][-1]["id"])).status_code == 409)
        check("complete audit history verifies after process restarts", server.json("GET", "/api/audit/verify")["chain_ok"])
        dispatches = rows(root / "dispatches.jsonl")
        begins = [e for e in dispatches if e["kind"] == "apply_begin"]
        ends = [e for e in dispatches if e["kind"] == "apply_end"]
        check("exactly one actual remediation dispatch", len(begins) == len(ends) == 1 and ends[0]["result"]["ok"], dispatches=begins)
        docker_events = events(action_start)
        expected = "restart" if uncertain else "create"
        count = sum(e.get("Action") == expected for e in docker_events)
        check("Docker lifecycle independently confirms one remediation", count == 1, event=expected, count=count)
        result.update(passed=True, final_status=final["final_status"], dispatch_count=len(begins),
                      docker_events=docker_events, final_container=snapshot(), mttr_s=final.get("mttr_s"))
    except Exception as e:
        result["error"] = f"{type(e).__name__}: {e}"
        raise
    finally:
        server.stop()
        server.client.close()
        print("Restoring healthy orbit reference applications", flush=True)
        cleanup = RealTarget(state_path=root / "ops_state.json")
        try:
            cleanup.reset()
            result["cleanup_ok"] = True
        except Exception as e:
            result.update(cleanup_ok=False, cleanup_error=str(e))
        finally:
            cleanup.http.close()
            target.http.close()
        result["finished_at"] = time.time()


def fingerprint(paths):
    return {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths if p.exists()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report-root", type=Path, help="Parent directory for timestamped reports (for CI artifacts)")
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--case-root", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--mode", default="normal", choices=["normal", "after_collect", "after_result", "after_command"], help=argparse.SUPPRESS)
    parser.add_argument("--port", type=int, default=0, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        worker(args)
        return
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    run_root = ROOT / "data" / "restart_recovery" / stamp
    output = (args.report_root or ROOT / "evaluation" / "reports" / "restart_recovery_real") / stamp
    output.mkdir(parents=True)
    protected = [ROOT / "data" / f for f in ("orbit_real.db", "orbit_real.db-journal", "audit_real.jsonl", "ops_state.json", "auth.db")]
    before = fingerprint(protected)
    report = dict(started_at=time.time(), cases=[], data_dir=str(run_root.relative_to(ROOT)),
                  docker_version=docker("version", "--format", "{{.Server.Version}}").strip(),
                  versions={p: importlib.metadata.version(p) for p in ("langgraph", "langgraph-checkpoint-sqlite")},
                  source_fingerprint=fingerprint([ROOT / f for f in ("orbit/graph.py", "orbit/store.py", "orbit/api.py", "orbit/real.py", "evaluation/restart_real.py")]))
    try:
        for name, directory, uncertain in (("pending_approval_and_committed_result", "approved", False),
                                            ("uncertain_command_outcome", "uncertain", True)):
            try:
                run_case(name, run_root / directory, report, uncertain=uncertain)
            except Exception as exc:
                if os.environ.get("ORBIT_RELEASE_ACCEPTANCE") != "1":
                    raise
                print(f"FAIL {name}: {exc}", flush=True)
    finally:
        report.update(finished_at=time.time(), existing_data_unchanged=before == fingerprint(protected))
        report["passed"] = len(report["cases"]) == 2 and all(c["passed"] and c.get("cleanup_ok") for c in report["cases"]) and report["existing_data_unchanged"]
        (output / "results.json").write_text(json.dumps(report, indent=2) + "\n")
        lines = ["# Real Docker restart recovery", "", f"UTC run: {stamp}", "",
                 "Real containers, telemetry, HTTP API subprocesses and abrupt exits. Two targeted development scenarios, one run each; not a held-out accuracy benchmark.", "",
                 f"Overall: {'PASS' if report['passed'] else 'FAIL'}. Existing application database, audit and operations-state files unchanged: {report['existing_data_unchanged']}.", ""]
        for case in report["cases"]:
            lines += [f"## {case['name']}", "", f"Result: {'PASS' if case['passed'] else 'FAIL'}; final status: {case.get('final_status', '-')}; remediation dispatches: {case.get('dispatch_count', '-')}", ""]
            lines += [f"- {'PASS' if c['passed'] else 'FAIL'}: {c['name']}" for c in case["checks"]]
            if case.get("error"):
                lines += [f"- Error: {case['error']}"]
            lines += [f"- Healthy-stack cleanup: {case.get('cleanup_ok')}", ""]
            for filename in ("dispatches.jsonl", "timeline.jsonl"):
                source = run_root / ("uncertain" if case["name"] == "uncertain_command_outcome" else "approved") / filename
                if source.exists():
                    (output / f"{case['name']}_{filename}").write_bytes(source.read_bytes())
        (output / "report.md").write_text("\n".join(lines) + "\n")
        print(f"\nReport: {output / 'report.md'}", flush=True)
    if not report["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
