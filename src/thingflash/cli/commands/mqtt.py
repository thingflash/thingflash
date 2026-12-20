from __future__ import annotations

from pathlib import Path

import typer

from thingflash.aws import iot
from thingflash.cli import output
from thingflash.cli.common import ExitCode, ManifestOption, OutputFormat, OutputOption
from thingflash.core import executor, mqtt_check, naming, registry
from thingflash.core.errors import ThingFlashError
from thingflash.core.manifest import load_manifest

app = typer.Typer(no_args_is_help=True, help="Test MQTT connectivity of a device.")


@app.command("test", help="Connect as the device and send/receive test messages.")
def test(
    name: str = typer.Argument(..., help="Device name."),
    timeout: float = typer.Option(15.0, "--timeout", help="Seconds to wait for each step."),
    manifest_path: Path = ManifestOption,
    out: OutputFormat = OutputOption,
) -> None:
    thing = registry.get_thing(name)
    manifest = load_manifest(manifest_path)
    target = executor.connect(manifest)
    executor.verify_binding(manifest, target)
    executor.check_isolation(manifest, target)  # rules may have been added since apply

    # Recompute everything from the manifest and AWS; device.json is not trusted.
    prefix = manifest.prefix
    outbound, inbound = naming.split_topics(prefix, manifest.mqtt.topics, manifest.mqtt.subscribe)
    if not outbound or not inbound:
        raise ThingFlashError(
            "mqtt test needs one publish topic and one subscribe topic in thingflash.yaml.",
            code="NO_TEST_TOPICS",
        )
    endpoint = iot.describe_endpoint(target.session)
    conn = mqtt_check.DeviceConnection(
        endpoint=endpoint,
        client_id=thing.thing_name,
        outbound=outbound[0].replace(naming.THING_NAME_VAR, thing.thing_name),
        inbound=inbound[0].replace(naming.THING_NAME_VAR, thing.thing_name),
        cert_dir=registry.device_dir(name),
    )
    if out == OutputFormat.table:
        output.render_target(target, prefix)

    def cloud_publish(topic: str, payload: bytes) -> None:
        if not topic.startswith(f"{prefix}/"):
            raise ThingFlashError(f"Refusing to publish outside the project prefix: {topic}")
        iot.publish(target.session, endpoint, topic, payload)

    result = mqtt_check.run(conn, cloud_publish, timeout=timeout)
    output.render_mqtt_check(result, out)
    if not result.ok:
        raise typer.Exit(ExitCode.ERROR)
