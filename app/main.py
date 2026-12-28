"""SpinPay — agente de la Raspberry Pi (Zero 2W).

1. La primera vez se enrola: código en pantalla → el admin lo vincula en el
   panel (tipo y nombre de la máquina). Identidad en DEVICE_DATA_DIR.
2. Una conexión MQTT (mTLS) para toda la Pi: heartbeat cada 30 s, estado
   de cada máquina, y los pagos (sessions/+), que traen `canal`.
3. Máquinas: canal 1 = la vinculada; canal 2 = la que el admin agrega con
   el "+" del panel (llega por el comando "config", sin otro código).
4. Pago → relé de ESE canal encendido los minutos del ciclo elegido.
5. Pantalla: un solo QR por Pi (abre la app en /m/{device_id del canal 1});
   la app pregunta "¿Lavar o secar?" y muestra los ciclos de la elegida.
   Con 2 máquinas, abajo va el estado de cada una (libre / minutos). Sin
   botones físicos.
"""

import asyncio
import signal

import structlog

from app import display
from app.actuators import Reles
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


# Segundos que se ve la cuenta regresiva grande al arrancar un ciclo (2 máquinas).
DESTACADA_SEG = 20


class Pi:
    def __init__(self, identidad: Identity, reles: Reles) -> None:
        self.identidad = identidad
        self._reles = reles
        self.canales: dict[int, Canal] = {}
        self._destacada: int | None = None  # canal con la cuenta grande en pantalla
        self._sesiones_destacadas: list[str] = []  # una sola vez por pago
        self.mqtt: DeviceMQTTClient | None = None
        self.online = False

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
    def cambio(self, canal: Canal) -> None:
        # Al arrancar un ciclo, la cuenta regresiva grande de esa máquina se
        # ve DESTACADA_SEG como confirmación; después vuelve el QR (con 2
        # máquinas hace falta para pagar la otra) y los minutos abajo.
        sesion = getattr(canal, "_session_id", None)
        if canal.activo and sesion and sesion not in self._sesiones_destacadas:
            self._sesiones_destacadas = (self._sesiones_destacadas + [sesion])[-10:]
            self._destacada = canal.numero
            loop = asyncio.get_running_loop()
            loop.call_later(DESTACADA_SEG, self._fin_destacada, canal.numero)
        elif not canal.activo and self._destacada == canal.numero:
            self._destacada = None
        self.refrescar()

    def _fin_destacada(self, numero: int) -> None:
        if self._destacada == numero:
            self._destacada = None
            self.refrescar()

    def refrescar(self) -> None:
        """Un solo QR por Pi (el de la máquina del canal 1): la app pregunta
        si lavar o secar. Con 2 máquinas, abajo va el estado de cada una."""
        c = self.canales.get(1)
        if c is None:
            return
        display.set_online(self.online)
        maquinas = sorted(self.canales.values(), key=lambda m: m.numero)
        pestanas = [
            display.Pestana(
                canal=x.numero,
                tipo=x.tipo,
                nombre=x.nombre,
                estado="Fuera de servicio" if x.fuera_de_servicio else "Libre",
                fin_monotonic=x.fin_monotonic if x.activo else None,
                total_seg=x.total_seg,
            )
            for x in maquinas
        ]
        vista = display.Vista(
            canal=c.numero,
            tipo=c.tipo,
            nombre=c.nombre,
            codigo=c.info.get("codigo"),
            url=f"{settings.app_web_base_url}/m/{c.info.get('device_id')}",
            pestanas=pestanas,
            sede=c.info.get("sede"),
        )
        d = self.canales.get(self._destacada) if self._destacada else None
        if len(maquinas) > 1 and d is not None and d.activo and d.fin_monotonic:
            vd = display.Vista(
                canal=d.numero, tipo=d.tipo, nombre=d.nombre, codigo=d.info.get("codigo"),
                url=vista.url, pestanas=pestanas,
            )
            display.show_ciclo(vd, d.fin_monotonic, d.total_seg, d.fin_reloj)
        elif len(maquinas) > 1:
            # El QR siempre visible: si una está en uso, la otra se puede pagar.
            display.show_maquina(vista)
        elif c.activo and c.fin_monotonic:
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


    latido = asyncio.create_task(_heartbeat(pi))
    await parada.wait()

    logger.info("deteniendo")
    latido.cancel()
    reles.apagar_todos()
    await pi.mqtt.disconnect()
    render.cancel()


if __name__ == "__main__":
    asyncio.run(main())
