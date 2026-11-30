"""CI must retain fresh reports and fail when an integration scenario fails.

Only the costly Docker scenario is stubbed; real argument parsing, report writing,
fingerprinting and exit behavior are exercised without touching Docker.
"""
import importlib
import json

import pytest


@pytest.mark.parametrize("suite", ["auth_real", "restart_real"])
@pytest.mark.parametrize("outcome", ["pass", "failed_check", "exception"])
def test_ci_reports_are_isolated_and_failures_are_not_hidden(tmp_path, monkeypatch, suite, outcome):
    module = importlib.import_module(f"evaluation.{suite}")
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    output = checkout / "artifacts" / suite
    history = checkout / "evaluation" / "reports" / suite / "previous-run"
    history.mkdir(parents=True)
    historical_report = history / "results.json"
    historical_report.write_text('{"historical": true}\n')
    monkeypatch.setattr(module, "ROOT", checkout)
    monkeypatch.setattr(module, "docker", lambda *args: "test-docker")
    monkeypatch.setattr("sys.argv", [suite, "--report-root", str(output)])

    def scenario(*args, **kwargs):
        report = args[-1]  # both run(root, output, report) and run_case(name, root, report)
        passed = outcome == "pass"
        if suite == "auth_real":
            report.update(scenario_passed=passed, cleanup_ok=True)
            report["checks"].append(dict(name="scenario assertion", passed=passed))
        else:
            report["cases"].append(dict(name=args[0], passed=passed, cleanup_ok=True,
                                        checks=[dict(name="scenario assertion", passed=passed)]))
        if outcome == "exception":
            raise RuntimeError("scenario interrupted")

    monkeypatch.setattr(module, "run" if suite == "auth_real" else "run_case", scenario)
    if outcome == "pass":
        module.main()
    elif outcome == "failed_check":
        with pytest.raises(SystemExit) as error:
            module.main()
        assert error.value.code == 1
    else:
        with pytest.raises(RuntimeError, match="scenario interrupted"):
            module.main()

    reports = list(output.glob("*/results.json"))
    assert len(reports) == 1
    result = json.loads(reports[0].read_text())
    assert result["passed"] is (outcome == "pass")
    assert reports[0].with_name("report.md").exists()
    assert historical_report.read_text() == '{"historical": true}\n'
    assert not list(output.rglob("auth.db"))
