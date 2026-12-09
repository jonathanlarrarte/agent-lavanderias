"""Una máquina (canal de relé) del dispositivo.

Cuando api-core publica `sessions/{id}` con estado "pagado", el relé de
ESTE canal se enciende y queda encendido los minutos del ciclo (spec §3.2);
al terminar se apaga y el canal vuelve a "idle".

Reinicios a mitad de ciclo: no se retoma nada (política operativa: no
reiniciar con ciclos activos). Al arrancar un ciclo se escribe
activo.flag; si al iniciar el proceso el archivo sigue ahí, el ciclo se
cortó: se loguea `ciclo_interrumpido` y se avisa por telemetría para que el
admin sepa a quién compensar.
"""

import asyncio
import json
import time
from collections.abc import Callable
from pathlib import Path

import structlog

from app.actuators import Reles
from app.config import settings
from app.enrollment import Identity
from app.mqtt_client import DeviceMQTTClient

logger = structlog.get_logger()


class Canal:
    def __init__(
        self,
        numero: int,
        identidad: Identity,
        reles: Reles,
        data_dir: str,
        al_cambiar: Callable[["Canal"], None],
    ) -> None:
        self.numero = numero
        self.identidad = identidad
        self._reles = reles
        self._flag = Path(data_dir) / "activo.flag"
        self._al_cambiar = al_cambiar
        self.mqtt: DeviceMQTTClient | None = None
        self.online = False
        self.licencia_activa = True
        self.desactivado = False
        self.fin_monotonic: float | None = None
        self.total_seg = 0.0
        self.fin_reloj = ""
        self._session_id: str | None = None
        self._vistas: list[str] = []  # últimas sesiones, contra reentregas QoS 1
        self._tarea: asyncio.Task | None = None
        self._interrumpido = self._leer_flag()

    # ------------------------------------------------------------ estado
    @property
    def activo(self) -> bool:
        return self.fin_monotonic is not None

    @property
    def fuera_de_servicio(self) -> str | None:
        if not self.licencia_activa:
            return "Servicio suspendido"
        if self.desactivado:
            return "Desactivada por el administrador"
        return None

    def estado_db(self) -> str:
        """Valores del enum device_status de la base."""
        if self.activo:
            return "active"
        if not self.licencia_activa:
            return "suspendido"
        if self.desactivado:
            return "maintenance"
        return "idle"

    def set_online(self, online: bool) -> None:
        self.online = online
        if online and self._interrumpido and self.mqtt:
            self.mqtt.publish_telemetry({"tipo": "ciclo_interrumpido", **self._interrumpido})
            self._interrumpido = None
        self._al_cambiar(self)

    def _publicar_estado(self) -> None:
        if self.mqtt:
            self.mqtt.publish_status(self.estado_db())

    # ------------------------------------------------------------ mensajes
    async def manejar(self, sufijo: str, data: dict) -> None:
        if sufijo.startswith("sessions/"):
            await self._sesion(sufijo.split("/", 1)[1], data)
        elif sufijo == "commands":
            accion = data.get("accion")
            if accion == "config":
                self._actualizar_config(data)
                return
            if accion not in ("activar", "desactivar"):
                logger.warning("comando_desconocido", canal=self.numero, accion=accion)
                return
            self.desactivado = accion == "desactivar"
            self._publicar_estado()
            self._al_cambiar(self)
        elif sufijo == "license":
            self.licencia_activa = data.get("estado") == "activo"
            self._publicar_estado()
            self._al_cambiar(self)

    def _actualizar_config(self, data: dict) -> None:
        """Tipo/código/nombre cambiados desde el panel: se guardan en
        identity.json y se redibuja la pantalla."""
        if data.get("tipo") in ("lavadora", "secadora"):
            self.identidad.tipo = data["tipo"]
        for campo in ("codigo", "nombre"):
            if data.get(campo):
                setattr(self.identidad, campo, data[campo])
        try:
            archivo = self._flag.parent / "identity.json"
            archivo.write_text(json.dumps(self.identidad.__dict__))
        except OSError:
            logger.warning("no_se_pudo_guardar_config", canal=self.numero)
        logger.info("config_actualizada", canal=self.numero, tipo=self.identidad.tipo)
        self._al_cambiar(self)

    async def _sesion(self, session_id: str, data: dict) -> None:
        if data.get("estado") not in ("pagado", "paid"):
            return
        if session_id in self._vistas:
            logger.info("sesion_repetida_ignorada", canal=self.numero, session_id=session_id)
            return
        self._vistas = (self._vistas + [session_id])[-20:]
        if self.activo:
            # No debería pasar (la API no cobra una máquina ocupada). Queda
            # registrado para que el admin devuelva el saldo.
            logger.error("sesion_con_maquina_ocupada", canal=self.numero, session_id=session_id)
            if self.mqtt:
                self.mqtt.publish_telemetry({"tipo": "sesion_rechazada_ocupada", "session_id": session_id})
            return
        if self.fuera_de_servicio:
            # Ya se cobró: se respeta el pago aunque la máquina figure fuera
            # de servicio localmente (la API ya validó la disponibilidad).
            logger.warning("sesion_con_maquina_fuera_de_servicio", canal=self.numero)
        minutos = max(1, int(data.get("valor") or 0))
        self._tarea = asyncio.create_task(self._ciclo(session_id, minutos))

    async def _ciclo(self, session_id: str, minutos: int) -> None:
        total = minutos * settings.segundos_por_minuto
        self._session_id = session_id
        self.total_seg = total
        self.fin_monotonic = time.monotonic() + total
        self.fin_reloj = time.strftime("%H:%M", time.localtime(time.time() + total))
        self._escribir_flag(session_id, minutos)
        self._reles.encender(self.numero)
        logger.info("ciclo_iniciado", canal=self.numero, session_id=session_id, minutos=minutos)
        self._publicar_estado()
        self._al_cambiar(self)
        try:
            await asyncio.sleep(total)
        except asyncio.CancelledError:
            # Servicio detenido a mitad de ciclo: relé apagado y el flag se
            # QUEDA, para avisar el corte al volver a arrancar.
            self._reles.apagar(self.numero)
            logger.error("ciclo_cortado_por_apagado", canal=self.numero, session_id=session_id)
            raise
        self._reles.apagar(self.numero)
        self.fin_monotonic = None
        self._session_id = None
        self._flag.unlink(missing_ok=True)
        logger.info("ciclo_terminado", canal=self.numero, session_id=session_id)
        if self.mqtt:
            self.mqtt.publish_telemetry(
                {"tipo": "ciclo_terminado", "session_id": session_id, "minutos": minutos}
            )
        self._publicar_estado()
        self._al_cambiar(self)

    # ------------------------------------------------------------ flag
    def _escribir_flag(self, session_id: str, minutos: int) -> None:
        try:
            self._flag.write_text(
                json.dumps({"session_id": session_id, "minutos": minutos, "inicio": time.time()})
            )
        except OSError:
            logger.warning("no_se_pudo_escribir_flag", canal=self.numero)

    def _leer_flag(self) -> dict | None:
        if not self._flag.exists():
            return None
        try:
            data = json.loads(self._flag.read_text())
            transcurrido = (time.time() - float(data.get("inicio", 0))) / 60
            data["minutos_restantes_estimados"] = max(0, round(data.get("minutos", 0) - transcurrido))
        except (OSError, ValueError):
            data = {}
        self._flag.unlink(missing_ok=True)
        logger.error("ciclo_interrumpido", canal=self.numero, **data)
        return data
