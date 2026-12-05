import asyncio
import json
import ssl
from pathlib import Path

import structlog
from gmqtt import Client as MQTTClient
from gmqtt import Message
from gmqtt.mqtt.constants import MQTTv311

from app import display
from app.config import settings

logger = structlog.get_logger()

_TOPIC_HEARTBEAT = "heartbeat"
_TOPIC_STATUS = "status"
_TOPIC_TELEMETRY = "telemetry"
_TOPIC_SESSIONS_FILTER = "sessions/+"
_TOPIC_COMMANDS = "commands"
_TOPIC_LICENSE = "license"


class DeviceMQTTClient:
    """Envoltorio fino sobre gmqtt: arma los topics de ESTE dispositivo
    (empresas/{empresa_id}/dispositivos/{device_id}/...) y expone
    publish_status/publish_telemetry para que state_machine no conozca el
    formato de topic. Los mensajes entrantes se despachan a los callbacks
    pasados en `wire(...)`."""

    def __init__(
        self,
        empresa_id: str,
        device_id: str,
        *,
        tls: tuple[Path, Path, Path] | None = None,
    ) -> None:
        """`tls`, si viene, es (cert, key, ca_cert) del enrolamiento (§6) —
        conecta por mTLS en `mqtt_port_tls`. Sin eso (modo manual) conecta
        en plano en `mqtt_port`, como antes."""
        self._device_id = device_id
        self._prefix = f"empresas/{empresa_id}/dispositivos/{device_id}"
        self._tls = tls
        will_message = Message(
            f"{self._prefix}/{_TOPIC_STATUS}",
            {"estado": "offline"},
            qos=1,
            retain=True,
        )
        client_id = settings.mqtt_client_id or f"device-{device_id}"
        self._client = MQTTClient(client_id, will_message=will_message)
        self._on_session = None
        self._on_commands = None
        self._on_license = None

    def wire(self, *, on_session, on_commands, on_license) -> None:
        self._on_session = on_session
        self._on_commands = on_commands
        self._on_license = on_license
        self._client.on_connect = self._on_connect
        self._client.on_message = self._on_message
        self._client.on_disconnect = self._on_disconnect

    async def connect(self) -> None:
        if self._tls is None:
            await self._client.connect(settings.mqtt_host, settings.mqtt_port, version=MQTTv311)
            return

        cert_path, key_path, ca_cert_path = self._tls
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.load_verify_locations(cafile=str(ca_cert_path))
        ctx.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
        await self._client.connect(
            settings.mqtt_host, settings.mqtt_port_tls, ssl=ctx, version=MQTTv311
        )

    async def disconnect(self) -> None:
        await self._client.disconnect()

    def _on_connect(self, client, flags, rc, properties) -> None:
        logger.info("mqtt_conectado", device_id=self._device_id)
        client.subscribe(f"{self._prefix}/{_TOPIC_SESSIONS_FILTER}", qos=1)
        client.subscribe(f"{self._prefix}/{_TOPIC_COMMANDS}", qos=1)
        client.subscribe(f"{self._prefix}/{_TOPIC_LICENSE}", qos=1)
        display.set_online(True)

    def _on_disconnect(self, client, packet, exc=None) -> None:
        logger.warning("mqtt_desconectado")
        display.set_online(False)

    async def _on_message(self, client, topic: str, payload: bytes, qos: int, properties) -> int:
        try:
            data = json.loads(payload.decode("utf-8")) if payload else {}
        except json.JSONDecodeError:
            logger.warning("payload_invalido", topic=topic)
            return 0

        suffix = topic[len(self._prefix) + 1 :]
        if suffix.startswith(f"{_TOPIC_SESSIONS_FILTER.split('/')[0]}/") and self._on_session:
            await self._on_session(data)
        elif suffix == _TOPIC_COMMANDS and self._on_commands:
            await self._on_commands(data)
        elif suffix == _TOPIC_LICENSE and self._on_license:
            await self._on_license(data)
        else:
            logger.warning("topic_sin_handler", topic=topic)
        return 0

    def publish_heartbeat(self) -> None:
        self._client.publish(f"{self._prefix}/{_TOPIC_HEARTBEAT}", b"", qos=0)

    def publish_status(self, estado: str) -> None:
        payload = json.dumps({"estado": estado}).encode("utf-8")
        self._client.publish(f"{self._prefix}/{_TOPIC_STATUS}", payload, qos=1, retain=True)

    def publish_telemetry(self, data: dict) -> None:
        self._client.publish(
            f"{self._prefix}/{_TOPIC_TELEMETRY}", json.dumps(data).encode("utf-8"), qos=1
        )


async def run_heartbeat_loop(mqtt: DeviceMQTTClient) -> None:
    while True:
        mqtt.publish_heartbeat()
        await asyncio.sleep(settings.heartbeat_interval_seg)
