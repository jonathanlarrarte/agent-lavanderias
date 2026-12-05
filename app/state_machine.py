"""Máquina de estados de una sesión, en el dispositivo (docs §1.2):

IDLE -> AWAITING_PAYMENT -> PAID -> ACTIVE -> COMPLETED -> IDLE
                                             \\-> EXPIRED -> IDLE
SUSPENDIDO se superpone a IDLE (licencia vencida, no genera sesiones).

Máquina autoasistida (§ diseño real, no la versión "operador dispara la
sesión" de una iteración anterior): este device NUNCA espera que algo
externo lo active — display.show_idle() muestra siempre un QR fijo hacia
la "vidriera" pública del device en checkout-web (GET /devices/{id}/
storefront), y el cliente elige el plan y arranca el pago desde ahí (POST
/devices/{id}/checkout, sin API key — ver README). Este módulo solo
reacciona a lo que le llega por MQTT en el topic `sessions/+`, publicado
por api-core cuando ese endpoint (o el autenticado POST /sessions, para
integraciones externas) crea la sesión.
"""

import asyncio
import enum

import structlog

from app import actuators, display
from app.mqtt_client import DeviceMQTTClient

logger = structlog.get_logger()


class Estado(str, enum.Enum):
    """Debe coincidir con el enum `device_status` de la DB (alembic 0001):
    idle/active/offline/maintenance/suspendido. "awaiting_payment" existe
    como pantalla (ver display.show_qr) pero NO es un estado persistido —
    para la DB, un dispositivo esperando pago sigue "idle"."""

    idle = "idle"
    active = "active"
    maintenance = "maintenance"
    suspendido = "suspendido"


class StateMachine:
    def __init__(self, mqtt: DeviceMQTTClient) -> None:
        self._mqtt = mqtt
        self._estado = Estado.idle
        self._licencia_activa = True
        self._active_task: asyncio.Task | None = None

    async def start(self) -> None:
        display.show_idle()
        await self._publish_status()

    async def on_session_message(self, payload: dict) -> None:
        if not self._licencia_activa:
            logger.info("sesion_ignorada_licencia_suspendida")
            return
        if self._estado == Estado.active:
            logger.info("sesion_ignorada_ya_activo")
            return

        estado_sesion = payload.get("estado")

        if estado_sesion == "pendiente":
            # Pantalla cambia, pero para la DB el device sigue "idle" — no
            # hay slot para "awaiting_payment" en devices.estado.
            display.show_qr(payload.get("checkout_url", "(sin checkout_url)"))
            return

        if estado_sesion in ("paid", "pagado"):
            modalidad = payload.get("modalidad", "tiempo")
            valor = int(payload.get("valor", 10))
            # None = usar el default local del device (ver actuators.py) —
            # api-core manda esto solo si el device tiene un timing propio
            # configurado (pulso_ms/pulso_gap_ms en su ficha del panel).
            pulso_ms = payload.get("pulso_ms")
            pulso_gap_ms = payload.get("pulso_gap_ms")
            self._active_task = asyncio.create_task(
                self._run_active_session(modalidad, valor, pulso_ms, pulso_gap_ms)
            )
            return

        if estado_sesion == "expirado":
            self._estado = Estado.idle
            display.show_idle()
            await self._publish_status()
            return

        logger.warning("estado_sesion_desconocido", estado=estado_sesion)

    async def on_commands_message(self, payload: dict) -> None:
        accion = payload.get("accion")
        if accion == "desactivar":
            self._estado = Estado.maintenance
            display.show_error("desactivado por el operador")
        elif accion == "activar":
            self._estado = Estado.idle
            display.show_idle()
        else:
            logger.warning("comando_desconocido", accion=accion)
            return
        await self._publish_status()

    async def on_license_message(self, payload: dict) -> None:
        self._licencia_activa = payload.get("estado") == "activo"
        if not self._licencia_activa:
            self._estado = Estado.suspendido
            display.show_suspendido()
        else:
            self._estado = Estado.idle
            display.show_idle()
        await self._publish_status()

    async def _run_active_session(
        self,
        modalidad: str,
        valor: int,
        pulso_ms: int | None = None,
        pulso_gap_ms: int | None = None,
    ) -> None:
        self._estado = Estado.active
        await self._publish_status()

        # Mismo mecanismo sin importar el tipo de máquina (silla o garra) —
        # nunca se sabe de antemano a cuál se va a conectar un device dado,
        # así que el actuador siempre hace lo mismo: emitir pulsos de
        # crédito (ver actuators.py). "intentos" manda un pulso por cada
        # intento comprado (1 crédito = 1 intento, 1:1). "tiempo" manda UN
        # solo pulso — la máquina arranca con ese crédito y usa su PROPIO
        # temporizador interno para cuánto dura (configurado en la máquina
        # misma, no algo que controle la Pi) — mismo patrón que cualquier
        # equipo coin-op real.
        cantidad = valor if modalidad == "intentos" else 1
        await actuators.emit_pulses(cantidad, pulso_ms=pulso_ms, pulso_gap_ms=pulso_gap_ms)

        if modalidad == "tiempo":
            # Puramente visual acá en más — el pulso ya arrancó la sesión
            # en la máquina, esta cuenta regresiva es una estimación en
            # pantalla para el cliente, no controla nada del actuador.
            # `valor` llega en MINUTOS (así lo carga el panel — campo
            # "Minutos" en mi-empresa/companies, y así lo muestra
            # checkout-web, "X minuto(s)") — convertir a segundos acá es
            # necesario porque la cuenta regresiva tiquetea de a 1 segundo
            # real (antes faltaba esta conversión: un plan de "30" se leía
            # como 30 segundos literales en vez de 30 minutos, 60 veces
            # más rápido de lo esperado).
            total_seg = valor * 60
            for restante in range(total_seg, 0, -1):
                display.show_countdown(restante, total_seg)
                await asyncio.sleep(1)

        self._mqtt.publish_telemetry({"tipo": "activacion", "modalidad": modalidad, "valor": valor})

        self._estado = Estado.idle
        display.show_idle()
        await self._publish_status()

    async def _publish_status(self) -> None:
        self._mqtt.publish_status(self._estado.value)
