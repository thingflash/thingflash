from __future__ import annotations

import contextlib
import json
import queue
import secrets
import ssl
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import paho.mqtt.client as mqtt
from paho.mqtt.enums import CallbackAPIVersion

_SUBACK_FAILURE = 0x80
_SETTLE_S = 1.0  # time for AWS to drop the connection after a denied publish


@dataclass
class Step:
    name: str
    ok: bool
    detail: str


@dataclass
class MqttCheckResult:
    client_id: str
    endpoint: str
    steps: list[Step] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return bool(self.steps) and all(s.ok for s in self.steps)


@dataclass(frozen=True)
class DeviceConnection:
    endpoint: str
    client_id: str
    outbound: str  # topic the device publishes to
    inbound: str  # topic the device subscribes to
    cert_dir: Path
    port: int = 8883


def run(
    conn: DeviceConnection,
    cloud_publish: Callable[[str, bytes], None],
    *,
    timeout: float = 15.0,
) -> MqttCheckResult:
    result = MqttCheckResult(client_id=conn.client_id, endpoint=conn.endpoint)
    inbox: queue.Queue[tuple[str, bytes]] = queue.Queue()
    connected = threading.Event()
    subscribed = threading.Event()
    state: dict[str, Any] = {}

    client = mqtt.Client(CallbackAPIVersion.VERSION2, client_id=conn.client_id)
    client.tls_set(
        ca_certs=str(conn.cert_dir / "AmazonRootCA1.pem"),
        certfile=str(conn.cert_dir / "certificate.pem.crt"),
        keyfile=str(conn.cert_dir / "private.pem.key"),
        tls_version=ssl.PROTOCOL_TLS_CLIENT,
    )

    def on_connect(_c: Any, _u: Any, _f: Any, reason: Any, _p: Any) -> None:
        state["connect_reason"] = str(reason)
        if not reason.is_failure:
            connected.set()

    def on_subscribe(_c: Any, _u: Any, _mid: Any, reasons: Any, _p: Any) -> None:
        state["suback"] = [int(getattr(r, "value", r)) for r in reasons]
        subscribed.set()

    def on_message(_c: Any, _u: Any, msg: Any) -> None:
        inbox.put((msg.topic, bytes(msg.payload)))

    def on_disconnect(_c: Any, _u: Any, _f: Any, reason: Any, _p: Any) -> None:
        state["disconnect_reason"] = str(reason)

    client.on_connect = on_connect
    client.on_subscribe = on_subscribe
    client.on_message = on_message
    client.on_disconnect = on_disconnect

    try:
        client.connect(conn.endpoint, conn.port, keepalive=30)
    except (OSError, ssl.SSLError) as exc:
        result.steps.append(Step("connect", False, f"TLS/TCP connection failed: {exc}"))
        return result
    client.loop_start()
    try:
        if not connected.wait(timeout):
            why = state.get("connect_reason") or state.get("disconnect_reason") or "timeout"
            result.steps.append(Step("connect", False, f"rejected by AWS IoT ({why})"))
            return result
        result.steps.append(Step("connect", True, f"connected as {conn.client_id}"))

        client.subscribe(conn.inbound, qos=1)
        suback = state.get("suback", []) if subscribed.wait(timeout) else []
        sub_ok = len(suback) == 1 and suback[0] < _SUBACK_FAILURE
        result.steps.append(
            Step("subscribe", sub_ok, conn.inbound if sub_ok else f"denied ({suback})")
        )
        if not sub_ok:
            return result

        payload = json.dumps({"thingflash": "mqtt-test", "nonce": secrets.token_hex(4)})
        info = client.publish(conn.outbound, payload, qos=1)
        with contextlib.suppress(RuntimeError, ValueError):  # raised if never sent
            info.wait_for_publish(timeout)
        time.sleep(_SETTLE_S)
        pub_ok = info.is_published() and client.is_connected()
        detail = (
            f"PUBACK for {conn.outbound}"
            if pub_ok
            else f"publish denied ({state.get('disconnect_reason', 'no PUBACK')})"
        )
        result.steps.append(Step("device -> cloud", pub_ok, detail))
        if not pub_ok:
            return result

        nonce = secrets.token_hex(4)
        command = json.dumps({"thingflash": "mqtt-test-command", "nonce": nonce}).encode()
        try:
            cloud_publish(conn.inbound, command)
        except Exception as exc:  # noqa: BLE001 - reported as a failed step
            result.steps.append(Step("cloud -> device", False, f"cloud publish failed: {exc}"))
            return result
        got = wait_for(inbox, conn.inbound, nonce.encode(), timeout)
        detail = f"received on {conn.inbound}" if got else "command not received"
        result.steps.append(Step("cloud -> device", got, detail))
        return result
    finally:
        client.disconnect()
        client.loop_stop()


def wait_for(
    inbox: queue.Queue[tuple[str, bytes]], topic: str, token: bytes, timeout: float
) -> bool:
    deadline = time.monotonic() + timeout
    while (remaining := deadline - time.monotonic()) > 0:
        try:
            got_topic, payload = inbox.get(timeout=remaining)
        except queue.Empty:
            return False
        if got_topic == topic and token in payload:
            return True
    return False
