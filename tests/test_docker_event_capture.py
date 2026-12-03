"""The database test must count Docker's events across the whole measured window."""
import json

import pytest

from evaluation import release_db_real


class EventProcess:
    def __init__(self, output, exit_code=None):
        self.output = output
        self.exit_code = exit_code

    def write(self, action):
        self.output.write((json.dumps({"Action": action}) + "\n").encode())
        self.output.flush()

    def poll(self):
        return self.exit_code

    def terminate(self):
        self.exit_code = 0

    def wait(self, timeout):
        return self.exit_code


def test_live_docker_window_keeps_duplicate_restarts_and_excludes_older_events(tmp_path, monkeypatch):
    def start(command, stdout):
        assert "--until" not in command and "--since" not in command
        assert "label=com.docker.compose.service=users" in command
        stream = EventProcess(stdout)
        stream.write("restart")
        return stream

    def marker(command, **kwargs):
        with capture.open("ab") as output:
            EventProcess(output).write(f"exec_create: /bin/true {command[-1]}")

    capture = tmp_path / "events.jsonl"
    monkeypatch.setattr(release_db_real.subprocess, "Popen", start)
    monkeypatch.setattr(release_db_real.subprocess, "run", marker)
    with release_db_real._capture_users_events(capture) as collected_events:
        with capture.open("ab") as output:
            for action in ("die", "start", "restart", "restart"):
                EventProcess(output).write(action)
        assert [e["Action"] for e in collected_events()] == ["die", "start", "restart", "restart"]


def test_docker_stream_disconnection_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setattr(release_db_real.subprocess, "Popen", lambda command, stdout: EventProcess(stdout, exit_code=1))
    with pytest.raises(RuntimeError, match="stream ended"):
        with release_db_real._capture_users_events(tmp_path / "events.jsonl"):
            pytest.fail("investigation ran without an active Docker event stream")
