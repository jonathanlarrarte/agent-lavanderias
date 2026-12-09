"""Conexión MQTT (mTLS) de la Pi — una sola, aunque maneje 2 máquinas: los
mensajes de cada máquina llevan `canal` (1 o 2). Topics:
empresas/{empresa_id}/dispositivos/{device_id}/{heartbeat|status|telemetry}
(salida) y sessions/+ | commands | license (entrada)."""

import asyncio
import json
import ssl
from collections.abc import Awaitable, Callable
from pathlib import Path

import structlog
from gmqtt import Client as MQTTClient
from gmqtt import Message
from gmqtt.mqtt.constants import MQTTv311

from app.config import settings

logger = structlog.get_logger()

Handler = Callable[[str, dict], Awaitable[None]]


class DeviceMQTTClient:
    def __init__(
        self,
        *,
        empresa_id: str,
        device_id: str,
        tls: tuple[Path, Path, Path],
        on_message: Handler,
        on_online: Callable[[bool], None],
    ) -> None:
        self._device_id = device_id
        self._prefix = f"empresas/{empresa_id}/dispositivos/{device_id}"
        self._tls = tls
        self._handler = on_message
        self._on_online = on_online
        will = Message(f"{self._prefix}/status", {"estado": "offline"}, qos=1, retain=True)
        self._client = MQTTClient(f"device-{device_id}", will_message=will)
        # Reintentos sin fin: el WiFi de un cuarto de lavado se cae seguido
        # y la máquina tiene que volver sola, sin reiniciar el servicio.
        self._client.set_config({"reconnect_retries": 10**9, "reconnect_delay": 5})
        self._client.on_connect = self._conectado
        self._client.on_disconnect = self._desconectado
        self._client.on_message = self._mensaje
        self._estados: dict[int, str] = {}  # último estado por canal

    async def connect(self) -> None:
        cert, key, ca = self._tls
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.load_verify_locations(cafile=str(ca))
        ctx.load_cert_chain(certfile=str(cert), keyfile=str(key))
        # La primera conexión también reintenta (al bootear puede no haber
        # red todavía); después gmqtt se encarga de reconectar.
        while True:
            try:
                await self._client.connect(
                    settings.mqtt_host, settings.mqtt_port_tls, ssl=ctx, version=MQTTv311
                )
                return
            except Exception:  # noqa: BLE001 — cualquier fallo de red: reintentar
                logger.warning("mqtt_conexion_fallida_reintentando", device_id=self._device_id)
                await asyncio.sleep(10)

    async def disconnect(self) -> None:
        await self._client.disconnect()

    def _conectado(self, client, flags, rc, properties) -> None:
        logger.info("mqtt_conectado", device_id=self._device_id)
        for sufijo in ("sessions/+", "commands", "license"):
            client.subscribe(f"{self._prefix}/{sufijo}", qos=1)
        if self._estados:
            self._enviar_estados()
        self._on_online(True)

    def _desconectado(self, client, packet, exc=None) -> None:
        logger.warning("mqtt_desconectado", device_id=self._device_id)
        self._on_online(False)

    async def _mensaje(self, client, topic: str, payload: bytes, qos: int, properties) -> int:
        try:
            data = json.loads(payload.decode("utf-8")) if payload else {}
        except (json.JSONDecodeError, UnicodeDecodeError):
            logger.warning("payload_invalido", topic=topic)
            return 0
        sufijo = topic[len(self._prefix) + 1 :]
        try:
            await self._handler(sufijo, data if isinstance(data, dict) else {})
        except Exception:
            logger.exception("error_procesando_mensaje", topic=topic)
        return 0

    def publish_heartbeat(self) -> None:
        if self._client.is_connected:
            self._client.publish(f"{self._prefix}/heartbeat", b"", qos=0)

    def publish_status(self, estado: str, canal: int = 1) -> None:
        # Si no hay conexión, se guarda y se manda apenas vuelva (así el
        # panel no queda con "active" si el ciclo terminó sin red).
        self._estados[canal] = estado
        if self._client.is_connected:
            self._enviar_estados()

    def olvidar_canal(self, canal: int) -> None:
        self._estados.pop(canal, None)

    def _enviar_estados(self) -> None:
        # Un solo mensaje retenido con el estado de cada máquina: reemplaza
        # al LWT "offline" y un retenido por canal se pisaría con el otro.
        payload = json.dumps({"estados": {str(c): e for c, e in self._estados.items()}}).encode()
        self._client.publish(f"{self._prefix}/status", payload, qos=1, retain=True)

    def publish_telemetry(self, data: dict) -> None:
        if self._client.is_connected:
            self._client.publish(f"{self._prefix}/telemetry", json.dumps(data).encode(), qos=1)
