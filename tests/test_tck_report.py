"""Pin the CI gate against Eclipse's zero-exit-on-failure launcher."""

import asyncio
import os
import runpy
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
from starlette.testclient import TestClient


def test_tck_external_connector_configuration() -> None:
    """Supply all launcher-required URLs so provider tests can actually start."""
    config = Path(__file__).resolve().parents[1] / "tck.properties"
    properties = dict(
        line.split("=", 1) for line in config.read_text().splitlines() if line and not line.startswith("#")
    )
    assert properties["dataspacetck.dsp.local.connector"] == "false"
    for suffix in (
        "agent.id",
        "http.url",
        "http.base.url",
        "negotiation.initiate.url",
        "transfer.initiate.url",
    ):
        assert properties[f"dataspacetck.dsp.connector.{suffix}"]
    assert properties["CAT_01_01_DATASETID"] == properties["CAT_01_02_DATASETID"]
    assert properties["CAT_01_03_DATASETID"] != properties["CAT_01_01_DATASETID"]


@pytest.mark.parametrize(
    ("report", "success"),
    [
        ("Passed tests: 12\nFailed tests: 0\nAll tests passed\nTest run complete", True),
        ("Passed tests: 12\nFailed tests: 1\nFailures:\nTest run complete", False),
        ("Passed tests: 0\nFailed tests: 0\nAll tests passed\nTest run complete", False),
        ("Passed tests: 12\nFailed tests: 0\nAll tests passed", False),
        ("Passed tests: 12\nFailed tests: 0\nFailures:\nTest run complete", False),
        ("Test run complete", False),
        ("", False),
    ],
)
def test_tck_report_exit_status(tmp_path: Path, report: str, success: bool) -> None:
    """A Docker exit code of zero alone cannot pass the TCK gate."""
    log = tmp_path / "validator.log"
    log.write_text(report, encoding="utf-8")
    checker = Path(__file__).resolve().parents[1] / "tools" / "check_tck_report.py"
    result = subprocess.run([sys.executable, str(checker), str(log)], capture_output=True, text=True, check=False)
    assert (result.returncode == 0) is success


@pytest.mark.parametrize(
    ("pull_status", "run_status", "failed", "success"),
    [(0, 0, 0, True), (0, 0, 1, False), (0, 7, 0, False), (7, 0, 0, False)],
)
def test_validate_target(tmp_path: Path, pull_status: int, run_status: int, failed: int, success: bool) -> None:
    """Exercise shell failure propagation and cleanup without a container daemon."""
    commands = tmp_path / "commands.log"
    scripts = {
        "docker": (
            '#!/bin/sh\necho "$1" >> "$COMMAND_LOG"\n'
            'case "$1" in\n'
            f"pull) exit {pull_status};;\n"
            'image) echo "test-digest";;\n'
            f"run) printf 'Passed tests: 1\\nFailed tests: {failed}\\nAll tests passed\\nTest run complete\\n'; "
            f"exit {run_status};;\n"
            "esac\n"
        ),
        "curl": "#!/bin/sh\nexit 0\n",
        "server-python": (
            '#!/bin/sh\nif [ "$1" = -c ]; then exit 0; fi\n'
            'if [ "$1" = tools/tck/server.py ]; then exec sleep 300; fi\n'
            f'exec {shlex.quote(sys.executable)} "$@"\n'
        ),
        "openssl": "#!/bin/sh\nexit 0\n",
        "keytool": "#!/bin/sh\nexit 0\n",
        "javac": "#!/bin/sh\nexit 0\n",
    }
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "tls.p12").touch()
    for name, content in scripts.items():
        script = tmp_path / name
        script.write_text(content, encoding="utf-8")
        script.chmod(0o755)
    result = subprocess.run(
        ["make", "validate", f"PYTHON={tmp_path / 'server-python'}", f"TCK_LOG_DIR={tmp_path / 'logs'}"],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "COMMAND_LOG": str(commands)},
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert (result.returncode == 0) is success, result.stdout + result.stderr
    calls = commands.read_text(encoding="utf-8").splitlines()
    assert calls[-1] == "rm"
    assert ("run" in calls) is (pull_status == 0)


def test_tck_fixtures_and_scenario_controls(tmp_path: Path) -> None:
    """Transfer scenarios receive real finalized state and controlled start timing."""
    harness = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools" / "tck" / "server.py"))
    app = asyncio.run(harness["prepare_app"](tmp_path))
    properties = dict(
        line.split("=", 1)
        for line in (tmp_path / "tck.properties").read_text().splitlines()
        if line and not line.startswith("#")
    )
    scenarios = harness["SCENARIOS"]
    assert len(set(scenarios)) == len(scenarios) == 18
    assert not any("_C:" in scenario for scenario in scenarios)
    for scenario in scenarios:
        key = scenario.replace(":", "_").replace("-", "_")
        if scenario.startswith("CN:"):
            assert properties[f"{key}_OFFERID"] == properties[f"{key}_DATASETID"] + "#offer"
        if scenario.startswith("TP:"):
            assert properties[f"{key}_AGREEMENTID"].startswith("urn:uuid:")
    # The TCK presents one session token, which negotiated the fixture agreement; only a
    # redacted copy of the generated configuration is published as a CI artifact.
    authorization = properties["dataspacetck.dsp.connector.http.headers.authorization"]
    assert authorization.startswith("Bearer ")
    assert authorization != "Bearer <redacted>"
    redacted = (tmp_path / "tck.properties.redacted").read_text()
    assert authorization not in redacted
    assert redacted == (tmp_path / "tck.properties").read_text().replace(authorization, "Bearer <redacted>")
    headers = {"Authorization": authorization}
    with TestClient(app) as client:
        assert client.post("/_tck/scenario/CN_C:01-01").status_code == 404
        assert client.get("/_tck/scenario/TP:03-01").status_code == 404
        assert client.post("/_tck/scenario/TP:03-01").status_code == 204
        message = {
            "@context": ["https://w3id.org/dspace/2025/1/context.jsonld"],
            "@type": "TransferRequestMessage",
            "consumerPid": "fixture-check",
            "agreementId": properties["TP_03_01_AGREEMENTID"],
            "format": properties["TP_03_01_FORMAT"],
            "callbackAddress": harness["CALLBACK"],
        }
        assert client.post("/dsp/2025-1/transfers/request", json=message).status_code == 401
        response = client.post("/dsp/2025-1/transfers/request", json=message, headers=headers)
        assert response.status_code == 201, response.text
        assert response.json()["state"] == "REQUESTED"
        message["consumerPid"] = "invalid-callback"
        message["callbackAddress"] = "http://localhost:8083"
        assert client.post("/dsp/2025-1/transfers/request", json=message, headers=headers).status_code == 400

    # Test-only control routes must never become part of the distributed server.
    from startup_prototype import create_prototype_app

    with TestClient(create_prototype_app()) as client:
        assert client.post("/_tck/scenario/TP:03-01").status_code == 404
