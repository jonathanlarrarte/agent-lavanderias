"""Entry point standalone (`python -m app.wifi_portal`, systemd
`wifi-portal.service` — corre ANTES que device-agent, ver README). No forma
parte del loop asyncio del firmware principal a propósito: gestionar la red
es una responsabilidad aparte de cobrar/conectar MQTT.

1. Si ya hay wifi conocido y conectado (o se conecta solo en los primeros
   segundos, ej. después de un reboot), no hace nada y termina — el
   servicio queda "listo" (exit 0) y device-agent.service arranca normal.
2. Si no, prende un hotspot + muestra las instrucciones en la pantalla
   física + sirve el portal hasta que alguien complete el formulario y la
   conexión real funcione.
"""

import asyncio
import time

import structlog
import uvicorn

from app.wifi_portal import nm
from app.wifi_portal.server import app

structlog.configure(
    processors=[structlog.processors.format_exc_info, structlog.processors.JSONRenderer()]
)
logger = structlog.get_logger()

GRACE_SECONDS = 45
AP_SSID_PREFIX = "QR-Setup-"
AP_PASSWORD = "qrpagos1234"  # ver README — cambiar acá si hace falta más seguridad
# nmcli device wifi hotspot puede fallar de forma transitoria — el chip wifi
# todavía soltando el modo cliente, un scan en curso, etc. — encontrado real
# probando en una red nueva: la primera llamada falló y, como el código no
# reintentaba NI tocaba la pantalla al fallar, el dispositivo quedó con la
# pantalla en blanco (nunca se había dibujado nada todavía) sin ningún
# indicio visible de qué pasó.
HOTSPOT_RETRIES = 3
HOTSPOT_RETRY_WAIT_SEG = 5


def _device_suffix() -> str:
    try:
        with open("/sys/class/net/wlan0/address") as f:
            mac = f.read().strip()
        return mac.replace(":", "")[-4:].upper()
    except OSError:
        return "0000"


async def _serve_portal() -> None:
    config = uvicorn.Config(app, host="0.0.0.0", port=80, log_level="warning")
    server = uvicorn.Server(config)
    app.state.server = server
    await server.serve()


def main() -> None:
    logger.info("esperando_wifi_conocido", timeout_seg=GRACE_SECONDS)
    deadline = time.monotonic() + GRACE_SECONDS
    while time.monotonic() < deadline:
        if nm.is_connected():
            logger.info("wifi_ya_conectado")
            return
        time.sleep(3)

    from app import display

    ssid = f"{AP_SSID_PREFIX}{_device_suffix()}"
    logger.info("sin_wifi_conocido_prendiendo_hotspot", ssid=ssid)

    hotspot_ok = False
    for intento in range(1, HOTSPOT_RETRIES + 1):
        if nm.start_hotspot(ssid, AP_PASSWORD):
            hotspot_ok = True
            break
        logger.warning("hotspot_fallo_reintentando", intento=intento, de=HOTSPOT_RETRIES)
        if intento < HOTSPOT_RETRIES:
            time.sleep(HOTSPOT_RETRY_WAIT_SEG)

    if not hotspot_ok:
        logger.error("no_se_pudo_prender_hotspot_tras_reintentos")
        try:
            display.show_error("No se pudo crear la red de configuración — reiniciá el equipo")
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

    logger.info("portal_sirviendo", url=f"http://{ip}", ssid=ssid, password=AP_PASSWORD)
    asyncio.run(_serve_portal())

    logger.info("portal_cerrado_apagando_hotspot")
    nm.stop_hotspot()


if __name__ == "__main__":
    main()
