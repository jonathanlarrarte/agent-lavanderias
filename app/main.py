"""SpinPay — agente de la Raspberry Pi (Zero 2W).

1. La primera vez se enrola: código en pantalla → el admin lo vincula en el
   panel (tipo y nombre de la máquina). Identidad en DEVICE_DATA_DIR.
2. Una conexión MQTT (mTLS) para toda la Pi: heartbeat cada 30 s, estado
   de cada máquina, y los pagos (sessions/+), que traen `canal`.
3. Máquinas: canal 1 = la vinculada; canal 2 = la que el admin agrega con
   el "+" del panel (llega por el comando "config", sin otro código).
4. Pago → relé de ESE canal encendido los minutos del ciclo elegido.
5. Pantalla: QR de la máquina elegida (abre la app en /m/{device_id}). Con
   2 máquinas, el botón 1 (GPIO12) muestra la del canal 1 y el botón 2
   (GPIO13) la del canal 2; abajo, una pestaña por máquina.
"""

import asyncio
import signal

import structlog

from app import display
from app.actuators import Botones, Reles
from app.canal import Canal
from app.config import settings
from app.enrollment import Identity, enroll_with_retry, save_maquinas, tls_material
from app.mqtt_client import DeviceMQTTClient

structlog.configure(
    processors=[
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.format_exc_info,
        structlog.processors.JSONRenderer(),
    ]
)
logger = structlog.get_logger()


class Pi:
    def __init__(self, identidad: Identity, reles: Reles) -> None:
        self.identidad = identidad
        self._reles = reles
        self.canales: dict[int, Canal] = {}
        self.mqtt: DeviceMQTTClient | None = None
        self.online = False
        self.elegido = 1
        self._volver: asyncio.TimerHandle | None = None

    # ------------------------------------------------------------ máquinas
    def aplicar_maquinas(self, maquinas: list[dict]) -> None:
        nuevas = {int(m.get("canal", 1)): m for m in maquinas if int(m.get("canal", 1)) in (1, 2)}
        if 1 not in nuevas:  # la Pi siempre es la máquina del canal 1
            nuevas[1] = {"canal": 1, "device_id": self.identidad.device_id, "tipo": "lavadora"}
        for numero in list(self.canales):
            if numero not in nuevas:
                logger.info("maquina_quitada", canal=numero)
                self.canales.pop(numero).detener()
                if self.mqtt:
                    self.mqtt.olvidar_canal(numero)
        for numero, info in sorted(nuevas.items()):
            if numero in self.canales:
                self.canales[numero].info = info
            else:
                c = Canal(numero, info, self._reles, settings.device_data_dir, self.cambio)
                c.mqtt = self.mqtt
                c.online = self.online
                self.canales[numero] = c
                logger.info("maquina_agregada", canal=numero, tipo=c.tipo, nombre=c.nombre)
                if self.online:
                    c.set_online(True)
        if self.elegido not in self.canales:
            self.elegido = 1
        self.refrescar()

    # ------------------------------------------------------------ MQTT
    async def mensaje(self, sufijo: str, data: dict) -> None:
        if sufijo == "commands" and data.get("accion") == "config":
            self.identidad.maquinas = list(data.get("maquinas") or [])
            try:
                save_maquinas(settings.device_data_dir, self.identidad)
            except OSError:
                logger.warning("no_se_pudo_guardar_config")
            self.aplicar_maquinas(self.identidad.maquinas)
            return
        canal = self.canales.get(int(data.get("canal") or 1))
        if canal is None:
            logger.warning("mensaje_para_canal_inexistente", sufijo=sufijo, canal=data.get("canal"))
            return
        await canal.manejar(sufijo, data)

    def set_online(self, online: bool) -> None:
        self.online = online
        for c in self.canales.values():
            c.set_online(online)
        self.refrescar()

    # ------------------------------------------------------------ pantalla
    def elegir(self, numero: int) -> None:
        if numero not in self.canales:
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
        c = self.canales.get(self.elegido)
        if c is None:
            return
        display.set_online(self.online)
        pestanas = [
            display.Pestana(
                canal=x.numero,
                tipo=x.tipo,
                nombre=x.nombre,
                estado="Fuera de servicio" if x.fuera_de_servicio else "Libre",
                activa=x.numero == self.elegido,
                fin_monotonic=x.fin_monotonic,
            )
            for x in sorted(self.canales.values(), key=lambda m: m.numero)
        ]
        vista = display.Vista(
            canal=c.numero,
            tipo=c.tipo,
            nombre=c.nombre,
            codigo=c.info.get("codigo"),
            url=f"{settings.app_web_base_url}/m/{c.info.get('device_id')}",
            pestanas=pestanas,
        )
        if c.activo and c.fin_monotonic:
            display.show_ciclo(vista, c.fin_monotonic, c.total_seg, c.fin_reloj)
        elif c.fuera_de_servicio:
            display.show_fuera_de_servicio(vista, c.fuera_de_servicio)
        else:
            display.show_maquina(vista)


async def _heartbeat(pi: Pi) -> None:
    while True:
        if pi.mqtt:
            pi.mqtt.publish_heartbeat()
        await asyncio.sleep(settings.heartbeat_interval_seg)


async def main() -> None:
    loop = asyncio.get_running_loop()
    render = asyncio.create_task(display.run_render_loop())
    display.show_inicio("Iniciando…")

    # Los dos relés siempre inicializados y APAGADOS, haya 1 o 2 máquinas.
    reles = Reles(settings.pines_rele[:2])
    reles.apagar_todos()

    parada = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, parada.set)

    identidad = await enroll_with_retry(settings.api_base_url, settings.device_data_dir)
    tls = tls_material(settings.device_data_dir)
    assert tls is not None, "identidad sin certificado"

    pi = Pi(identidad, reles)
    pi.mqtt = DeviceMQTTClient(
        empresa_id=identidad.empresa_id,
        device_id=identidad.device_id,
        tls=tls,
        on_message=pi.mensaje,
        on_online=pi.set_online,
    )
    pi.aplicar_maquinas(identidad.maquinas)
    logger.info("pi_lista", device_id=identidad.device_id, maquinas=len(pi.canales))

    display.show_inicio("Conectando…")
    await pi.mqtt.connect()
    for c in pi.canales.values():
        pi.mqtt.publish_status(c.estado_db(), canal=c.numero)
    pi.refrescar()

    # Botones siempre activos (pull-up): si no hay 2da máquina, el 2 no hace nada.
    botones = Botones(settings.pines_boton[:2], lambda n: loop.call_soon_threadsafe(pi.elegir, n))

    latido = asyncio.create_task(_heartbeat(pi))
    await parada.wait()

    logger.info("deteniendo")
    latido.cancel()
    reles.apagar_todos()
    await pi.mqtt.disconnect()
    render.cancel()
    del botones


if __name__ == "__main__":
    asyncio.run(main())
