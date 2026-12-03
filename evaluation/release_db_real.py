"""Release acceptance for retention evidence and a real database-pool restart."""
import argparse
import json
import subprocess
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from orbit.agents import detect
from orbit.real import COMPOSE, COMPOSE_PROJECT, ROOT, RealTarget
from .restart_real import Server, rows, wait


def _mark_users_event_stream(stream, capture):
    """Observe a daemon-issued marker on the same stream as the restart events."""
    marker = f"orbit-db-event-probe-{uuid.uuid4().hex}"
    expected = f"exec_create: /bin/true {marker}"
    # Retry the harmless marker if the daemon had not yet subscribed the CLI.
    for _ in range(3):
        if stream.poll() is not None:
            raise RuntimeError("Docker event stream ended before its marker")
        subprocess.run([*COMPOSE, "exec", "-T", "users", "/bin/true", marker], check=True, timeout=10)
        deadline = time.monotonic() + 2
        while True:
            if stream.poll() is not None:
                raise RuntimeError("Docker event stream ended before its marker")
            complete_lines = capture.read_bytes().rpartition(b"\n")[0].splitlines()
            records = [json.loads(line) for line in complete_lines]
            for index, event in enumerate(records):
                if event.get("Action") == expected:
                    return records[:index + 1]
            if time.monotonic() >= deadline:
                break
            time.sleep(.05)
    raise TimeoutError("Docker did not deliver the users event-stream marker")


@contextmanager
def _capture_users_events(capture):
    """Capture one uninterrupted lifecycle stream bracketed by live Docker markers."""
    command = ["docker", "events", "--filter", "type=container",
               "--filter", f"label=com.docker.compose.project={COMPOSE_PROJECT}",
               "--filter", "label=com.docker.compose.service=users", "--format", "{{json .}}"]
    with capture.open("xb") as log:
        stream = subprocess.Popen(command, stdout=log)
        try:
            start = len(_mark_users_event_stream(stream, capture))
            yield lambda: _mark_users_event_stream(stream, capture)[start:-1]
        finally:
            stream.terminate()
            try:
                stream.wait(timeout=5)
            except subprocess.TimeoutExpired:
                stream.kill()
                stream.wait()


def run(output):
    root = ROOT / "data" / "release_db_real" / str(time.time_ns())
    root.mkdir(parents=True)
    target = RealTarget(state_path=root / "ops_state.json")
    server = Server(root, root / "timeline.jsonl")
    checks = []

    def check(name, condition, **details):
        checks.append(dict(name=name, passed=bool(condition), **details))
        print(f"{'PASS' if condition else 'FAIL'}: {name}", flush=True)
        assert condition, name

    result = dict(passed=False, checks=checks)
    try:
        target.reset()
        (root / "case.json").write_text(json.dumps(dict(epoch=target.epoch)))
        wait(150, "Collecting 150s of healthy real telemetry")
        target.inject("db_exhaustion", "users")
        deadline = time.monotonic() + 240
        hit = None
        while time.monotonic() < deadline:
            hit = detect(target)
            if hit and hit[0] == "users":
                break
            target.wait(5)
        check("real telemetry detected the users checkout failure", hit and hit[0] == "users", alert=hit)
        server.start()
        incident = server.json("POST", "/api/incidents", json=dict(service=hit[0], reason=hit[1]))
        path = f"/api/incidents/{incident['id']}"
        with _capture_users_events(root / "docker-events.jsonl") as collected_events:
            action_start = time.monotonic()
            outcome = server.json("POST", path + "/investigate")
            if outcome["status"] == "AWAITING_APPROVAL":
                action = outcome["actions"][-1]
                outcome = server.json("POST", path + "/remediation/approve", json=dict(approved=True, action_id=action["id"]))
            result["docker_events"] = collected_events()
        trace = outcome.get("trace_summary") or {}
        err = [s for s in trace.get("error_spans", []) if s["service"] == "users" and s["name"] == "db.pool.acquire"]
        check("Tempo preserved completed-owner retention on a failed local checkout",
              any(e.get("evidence", {}).get("kind") == "db.retention" for e in err), checkout_errors=err)
        check("real users pool recovered and passed verification", outcome["status"] == "CLOSED"
              and outcome["final_status"] == "RECOVERED", recovery=outcome.get("recovery"))
        dispatches = [e for e in rows(root / "dispatches.jsonl") if e["kind"] == "apply_begin"]
        check("only the users restart was dispatched", len(dispatches) == 1 and dispatches[0]["action"] == "restart_service"
              and dispatches[0]["parameters"] == {"service": "users"}, dispatches=dispatches)
        count = sum(e.get("Action") == "restart" for e in result["docker_events"])
        check("Docker independently confirms one users restart", count == 1, count=count)
        check("database investigation audit chain verifies", server.json("GET", "/api/audit/verify")["chain_ok"])
        result.update(passed=True, final_status=outcome["final_status"], dispatch_count=len(dispatches), elapsed_s=time.monotonic() - action_start)
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        server.stop()
        server.client.close()
        try:
            target.reset()
        except Exception as exc:
            result.update(passed=False, cleanup_error=str(exc))
        finally:
            target.http.close()
            with output.open("x") as file:
                json.dump(result, file, indent=2)
    return result["passed"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    raise SystemExit(0 if run(parser.parse_args().out) else 1)
