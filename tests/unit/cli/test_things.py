"""CLI device commands against a moto-faked AWS account."""

import json
from pathlib import Path
from typing import Any

import boto3
import pytest
import yaml
from typer.testing import CliRunner

from thingflash.cli.main import app
from thingflash.core import mqtt_check, registry

runner = CliRunner()


@pytest.fixture
def project(moto_aws: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> str:
    monkeypatch.chdir(tmp_path)
    init = runner.invoke(app, ["init", "--name", "proj", "--region", "us-east-1", "--yes"])
    assert init.exit_code == 0
    assert runner.invoke(app, ["apply", "--yes"]).exit_code == 0
    return str(yaml.safe_load((tmp_path / "thingflash.yaml").read_text())["metadata"]["prefix"])


def test_list_json_is_pure_json(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["things", "list", "--output", "json"])
    assert result.exit_code == 0
    assert json.loads(result.stdout) == []


def test_delete_unknown_device_exits_1(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["things", "delete", "cam-1"])
    assert result.exit_code == 1


def test_create_list_show_delete(project: str) -> None:
    created = runner.invoke(app, ["things", "create", "cam-1", "-o", "json"])
    assert created.exit_code == 0, created.output
    data = json.loads(created.stdout)
    assert data["thing"]["thing_name"] == f"{project}-cam-1"
    assert data["files"]["privateKey"].endswith(".thingflash/devices/cam-1/private.pem.key")

    listed = json.loads(runner.invoke(app, ["things", "list", "-o", "json"]).stdout)
    assert [t["name"] for t in listed] == ["cam-1"]
    assert runner.invoke(app, ["things", "show", "cam-1", "-o", "json"]).exit_code == 0

    # Deleting needs confirmation without a TTY.
    assert runner.invoke(app, ["things", "delete", "cam-1"]).exit_code == 3
    assert runner.invoke(app, ["things", "delete", "cam-1", "--yes"]).exit_code == 0
    assert boto3.client("iot", region_name="us-east-1").list_things()["things"] == []


def test_create_rejects_invalid_name(project: str) -> None:
    result = runner.invoke(app, ["things", "create", "bad name!"])
    assert result.exit_code == 1


def test_mqtt_test_ignores_tampered_device_json(
    project: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert runner.invoke(app, ["things", "create", "s1"]).exit_code == 0
    config_path = registry.device_dir("s1", tmp_path) / "device.json"
    config = json.loads(config_path.read_text())
    config.update(
        endpoint="evil.example.com",
        clientId="NF260601DFF3A2",
        topics={"telemetry": "nanofarm/x/pub/snapshot", "commands": "robot/x/pub/command/demo"},
    )
    config_path.write_text(json.dumps(config))

    seen: dict[str, Any] = {}

    def fake_run(conn: mqtt_check.DeviceConnection, cloud_publish: Any, **_k: Any) -> Any:
        seen["conn"] = conn
        with pytest.raises(Exception, match="outside the project prefix"):
            cloud_publish("nanofarm/x/pub/snapshot", b"{}")
        return mqtt_check.MqttCheckResult(conn.client_id, conn.endpoint, [])

    monkeypatch.setattr(mqtt_check, "run", fake_run)
    runner.invoke(app, ["mqtt", "test", "s1"])
    conn = seen["conn"]
    thing = f"{project}-s1"
    assert conn.client_id == thing
    assert conn.endpoint.endswith(".amazonaws.com")
    assert conn.outbound == f"{project}/devices/{thing}/telemetry"
    assert conn.inbound == f"{project}/devices/{thing}/commands"
