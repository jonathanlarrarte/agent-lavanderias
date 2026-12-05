"""Entry point del device-agent. Ver docs/arquitectura-plataforma-pagos-qr.md
§1.2. Corre en modo consola (sin GPIO/pantalla real) hasta que llegue la Pi
Zero 2W — pensado para que display.py/actuators.py sean lo único que haya
que reemplazar cuando eso pase.

Identidad: si EMPRESA_ID/DEVICE_ID vienen seteados (modo manual, ver README),
se usan directo. Si no, se enrola con certificado X.509 (docs §6, ver
app/enrollment.py) — código de emparejamiento por pantalla + poll hasta que
un admin lo vincula. La identidad enrolada se persiste en DEVICE_DATA_DIR y
sobrevive reinicios.

Conexión MQTT: en modo manual va en plano (sin cert, no hay con qué hacer
mTLS). Con identidad enrolada (cert real firmado por la CA propia, §6) va
por mTLS contra el listener SSL de EMQX, verificando el server cert de EMQX
contra la misma CA.

TODO pendientes de una iteración futura (no bloquean probar el loop MQTT):
  - local_store.py (SQLite): cola de eventos offline + reconexión con backoff.
  - Generación real del QR (librería `qrcode`/`segno`) — hoy solo se imprime
    la checkout_url en texto.
"""

import asyncio

import structlog

from app import display
from app.config import settings
from app.enrollment import Identity, enroll_with_retry, tls_material
from app.mqtt_client import DeviceMQTTClient, run_heartbeat_loop
from app.state_machine import StateMachine

structlog.configure(
    processors=[structlog.processors.format_exc_info, structlog.processors.JSONRenderer()]
)
logger = structlog.get_logger()


async def _resolve_identity() -> tuple[Identity, bool]:
    """Devuelve (identity, es_manual)."""
    if settings.manual_empresa_id and settings.manual_device_id:
        logger.info("identidad_manual", device_id=settings.manual_device_id)
        identity = Identity(
            empresa_id=settings.manual_empresa_id, device_id=settings.manual_device_id
        )
        return identity, True
    identity = await enroll_with_retry(settings.api_base_url, settings.device_data_dir)
    return identity, False


async def main() -> None:
    render_task = asyncio.create_task(display.run_render_loop())

    identity, es_manual = await _resolve_identity()
    tls = None if es_manual else tls_material(settings.device_data_dir)
    # Máquina autoasistida: siempre tiene que haber un QR escaneable en
    # pantalla, sin depender de que nada externo dispare una sesión — ver
    # display.show_idle().
    display.set_storefront_url(f"{settings.checkout_web_base_url}/d/{identity.device_id}")

    mqtt = DeviceMQTTClient(empresa_id=identity.empresa_id, device_id=identity.device_id, tls=tls)
    state_machine = StateMachine(mqtt)

    mqtt.wire(
        on_session=state_machine.on_session_message,
        on_commands=state_machine.on_commands_message,
        on_license=state_machine.on_license_message,
    )

    await mqtt.connect()
    await state_machine.start()

    try:
        await run_heartbeat_loop(mqtt)
    finally:
        await mqtt.disconnect()
        render_task.cancel()


if __name__ == "__main__":
    asyncio.run(main())
