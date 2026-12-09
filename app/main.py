"""SpinPay — agente del dispositivo (Raspberry Pi Zero 2W).

1. Enrola cada canal (1 o 2 máquinas, CANALES en .env) la primera vez:
   código en pantalla → el admin lo vincula en el panel eligiendo
   lavadora o secadora. La identidad queda en DEVICE_DATA_DIR/canalN.
2. Una conexión MQTT por máquina (mTLS): heartbeat cada 30 s, estado
   idle/active, y escucha los pagos (sessions/+).
3. Pago "pagado" → relé de ese canal encendido los minutos del ciclo.
4. Pantalla: QR de la máquina elegida (abre la app en /m/{device_id}).
   Con 2 máquinas, el botón 1 o 2 elige cuál se muestra; el pago siempre
   enciende el relé de la máquina pagada, sea cual sea la que esté en
   pantalla.
"""

import asyncio
import signal

import structlog

from app import display
from app.actuators import Botones, Reles
from app.canal import Canal
from app.config import settings
from app.enrollment import enroll_with_retry, tls_material
from app.mqtt_client import DeviceMQTTClient

structlog.configure(
    processors=[
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.format_exc_info,
        structlog.processors.JSONRenderer(),
    ]
)
logger = structlog.get_logger()


class Tablero:
    """Decide qué muestra la única pantalla."""

    def __init__(self) -> None:
        self.canales: list[Canal] = []
        self.elegido = 1
        self._volver: asyncio.TimerHandle | None = None

    def elegir(self, numero: int) -> None:
        if numero > len(self.canales):
            return
        logger.info("boton_presionado", canal=numero)
        self.elegido = numero
        self._programar_vuelta()
        self.refrescar()

    def _programar_vuelta(self) -> None:
        if self._volver:
            self._volver.cancel()
            self._volver = None
        if self.elegido != 1 and settings.volver_a_canal1_seg > 0:
            loop = asyncio.get_running_loop()
            self._volver = loop.call_later(settings.volver_a_canal1_seg, self.elegir, 1)

    def cambio(self, canal: Canal) -> None:
        # Al arrancar un ciclo se muestra esa máquina (confirma el pago).
        if canal.activo and canal.numero != self.elegido:
            self.elegido = canal.numero
            self._programar_vuelta()
        self.refrescar()

    def refrescar(self) -> None:
        if not self.canales:
            return
        c = self.canales[self.elegido - 1]
        display.set_online(c.online)
        pestanas = [
            display.Pestana(
                canal=x.numero,
                tipo=x.identidad.tipo,
                nombre=x.identidad.nombre or f"Máquina {x.numero}",
                estado="Fuera de servicio" if x.fuera_de_servicio else "Libre",
                activa=x.numero == self.elegido,
                fin_monotonic=x.fin_monotonic,
            )
            for x in self.canales
        ]
        vista = display.Vista(
            canal=c.numero,
            tipo=c.identidad.tipo,
            nombre=c.identidad.nombre or f"Máquina {c.numero}",
            codigo=c.identidad.codigo,
            url=f"{settings.app_web_base_url}/m/{c.identidad.device_id}",
            pestanas=pestanas,
        )
        if c.activo and c.fin_monotonic:
            display.show_ciclo(vista, c.fin_monotonic, c.total_seg, c.fin_reloj)
        elif c.fuera_de_servicio:
            display.show_fuera_de_servicio(vista, c.fuera_de_servicio)
        else:
            display.show_maquina(vista)


async def _heartbeats(canales: list[Canal]) -> None:
    while True:
        for c in canales:
            if c.mqtt:
                c.mqtt.publish_heartbeat()
        await asyncio.sleep(settings.heartbeat_interval_seg)


async def main() -> None:
    loop = asyncio.get_running_loop()
    render = asyncio.create_task(display.run_render_loop())
    display.show_inicio("Iniciando…")

    n = settings.canales
    reles = Reles(settings.pines_rele[:n])
    reles.apagar_todos()

    parada = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, parada.set)

    tablero = Tablero()
    for numero in range(1, n + 1):
        data_dir = f"{settings.device_data_dir}/canal{numero}"
        identidad = await enroll_with_retry(settings.api_base_url, data_dir, numero, n)
        canal = Canal(numero, identidad, reles, data_dir, tablero.cambio)
        tls = tls_material(data_dir)
        assert tls is not None, "identidad sin certificado"
        canal.mqtt = DeviceMQTTClient(
            empresa_id=identidad.empresa_id,
            device_id=identidad.device_id,
            tls=tls,
            on_message=canal.manejar,
            on_online=canal.set_online,
        )
        tablero.canales.append(canal)
        logger.info("canal_listo", canal=numero, device_id=identidad.device_id, tipo=identidad.tipo)

    display.show_inicio("Conectando…")
    for c in tablero.canales:
        assert c.mqtt is not None
        await c.mqtt.connect()
        c.mqtt.publish_status(c.estado_db())
    tablero.refrescar()

    botones = None
    if n > 1:
        botones = Botones(settings.pines_boton[:n], lambda c: loop.call_soon_threadsafe(tablero.elegir, c))

    latido = asyncio.create_task(_heartbeats(tablero.canales))
    await parada.wait()

    logger.info("deteniendo")
    latido.cancel()
    reles.apagar_todos()
    for c in tablero.canales:
        if c.mqtt:
            await c.mqtt.disconnect()
    render.cancel()
    del botones


if __name__ == "__main__":
    asyncio.run(main())
