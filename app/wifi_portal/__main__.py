"""Entry point standalone (`python -m app.wifi_portal`, systemd
`spinpay-wifi.service` — corre ANTES que spinpay-agent, ver README). No forma
parte del loop asyncio del firmware principal a propósito: gestionar la red
es una responsabilidad aparte de cobrar/conectar MQTT.

1. Si ya hay wifi conocido y conectado (o se conecta solo en los primeros
   segundos, ej. después de un reboot), no hace nada y termina — el
   servicio queda "listo" (exit 0) y spinpay-agent.service arranca normal.
2. Si no, prende un hotspot + muestra las instrucciones en la pantalla
   física + sirve el portal hasta que alguien complete el formulario y la
   conexión real funcione.
3. Si nadie usa el portal en HOTSPOT_MAX_SEG (ej. se fue la luz y el router
   tardó más que la Pi en volver), apaga el hotspot, vuelve a probar las
   redes conocidas y, si siguen sin aparecer, prende el hotspot otra vez.
   Así una Pi ya configurada nunca queda atascada en modo configuración.
"""

import asyncio
import time

import structlog
import uvicorn

from app.wifi_portal import nm
from app.wifi_portal.server import app

structlog.configure(processors=[structlog.processors.format_exc_info, structlog.processors.JSONRenderer()])
logger = structlog.get_logger()

GRACE_SECONDS = 45
AP_SSID_PREFIX = "SpinPay-Setup-"
AP_PASSWORD = "spinpay1234"  # red temporal solo durante la configuración
# nmcli device wifi hotspot puede fallar de forma transitoria — el chip wifi
# todavía soltando el modo cliente, un scan en curso, etc. — encontrado real
# probando en una red nueva: la primera llamada falló y, como el código no
# reintentaba NI tocaba la pantalla al fallar, el dispositivo quedó con la
# pantalla en blanco (nunca se había dibujado nada todavía) sin ningún
# indicio visible de qué pasó.
HOTSPOT_RETRIES = 3
HOTSPOT_RETRY_WAIT_SEG = 5
# Hotspot sin uso durante este tiempo → probar de nuevo las redes conocidas.
HOTSPOT_MAX_SEG = 5 * 60


def _device_suffix() -> str:
    try:
        with open("/sys/class/net/wlan0/address") as f:
            mac = f.read().strip()
        return mac.replace(":", "")[-4:].upper()
    except OSError:
        return "0000"


async def _serve_portal() -> bool:
    """Sirve el portal. True si se configuró una red (el form cerró el
    server); False si pasó HOTSPOT_MAX_SEG sin que nadie lo usara."""
    config = uvicorn.Config(app, host="0.0.0.0", port=80, log_level="warning")
    server = uvicorn.Server(config)
    app.state.server = server
    app.state.ultimo_uso = time.monotonic()
    app.state.configurado = False
    tarea = asyncio.create_task(server.serve())
    while not tarea.done():
        await asyncio.sleep(5)
        if app.state.configurado:
            break
        if time.monotonic() - app.state.ultimo_uso > HOTSPOT_MAX_SEG:
            server.should_exit = True
            break
    await tarea
    return bool(app.state.configurado)


def _pantalla_inicio(mensaje: str) -> None:
    try:
        from app import display

        display.show_inicio(mensaje)
        display.push_once()
    except Exception:
        logger.warning("no_se_pudo_mostrar_pantalla_de_inicio", exc_info=True)


def _esperar_red_conocida(segundos: float) -> bool:
    deadline = time.monotonic() + segundos
    while time.monotonic() < deadline:
        if nm.is_connected():
            return True
        time.sleep(3)
    return False


def _prender_hotspot(ssid: str) -> bool:
    for intento in range(1, HOTSPOT_RETRIES + 1):
        if nm.start_hotspot(ssid, AP_PASSWORD):
            return True
        logger.warning("hotspot_fallo_reintentando", intento=intento, de=HOTSPOT_RETRIES)
        if intento < HOTSPOT_RETRIES:
            time.sleep(HOTSPOT_RETRY_WAIT_SEG)
    return False


def main() -> None:
    logger.info("esperando_wifi_conocido", timeout_seg=GRACE_SECONDS)
    if not nm.is_connected():
        _pantalla_inicio("Buscando WiFi…")
    if _esperar_red_conocida(GRACE_SECONDS):
        logger.info("wifi_ya_conectado")
        return

    from app import display

    ssid = f"{AP_SSID_PREFIX}{_device_suffix()}"
    while True:
        logger.info("sin_wifi_conocido_prendiendo_hotspot", ssid=ssid)
        if not _prender_hotspot(ssid):
            logger.error("no_se_pudo_prender_hotspot_tras_reintentos")
            try:
                display.show_error("No se pudo crear la red de configuración — reinicia el equipo")
                display.push_once()
            except Exception:
                logger.warning("no_se_pudo_mostrar_pantalla_de_error", exc_info=True)
            return

        ip = nm.get_hotspot_ip()
        try:
            display.show_wifi_setup(ssid, AP_PASSWORD, ip)
            display.push_once()
        except Exception:
            logger.warning("no_se_pudo_mostrar_pantalla_de_setup", exc_info=True)

        logger.info("portal_sirviendo", url=f"http://{ip}", ssid=ssid)
        configurado = asyncio.run(_serve_portal())
        if configurado:
            logger.info("portal_cerrado_red_configurada")
            nm.stop_hotspot()
            return

        # Nadie lo usó: quizá la red de siempre ya volvió.
        logger.info("hotspot_sin_uso_probando_redes_conocidas")
        nm.stop_hotspot()
        _pantalla_inicio("Buscando WiFi…")
        if _esperar_red_conocida(GRACE_SECONDS):
            logger.info("wifi_conocido_volvio")
            return


if __name__ == "__main__":
    main()
