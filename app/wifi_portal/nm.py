"""Wrapper fino sobre `nmcli` — no hay una librería Python de NetworkManager
mantenida que valga la pena sumar como dependencia. `nmcli` es estable entre
versiones y ya viene instalado en Raspberry Pi OS (usa NetworkManager desde
Bullseye/Bookworm, no más dhcpcd+wpa_supplicant a mano).

Confirmado contra hardware real: el modo AP del wifi chip del Zero 2W
funciona, `nmcli device wifi hotspot` levanta el hotspot bien — lo único
que no se podía asumir de la doc era la IP que terminaba usando (ver
get_hotspot_ip())."""

import subprocess

import structlog

logger = structlog.get_logger()

AP_INTERFACE = "wlan0"
AP_CONNECTION_NAME = "spinpay-setup"
# Fallback si get_hotspot_ip() no puede consultar la IP real — es el default
# histórico de NetworkManager para el método ipv4 "shared" (el que usa
# `nmcli device wifi hotspot` por abajo), NO el 192.168.4.1 de los tutoriales
# clásicos de hostapd+dnsmasq a mano. Encontrado real: con el 192.168.4.1
# hardcodeado en pantalla, el portal arrancaba bien pero esa IP no
# respondía nada — nunca se había confirmado la IP real contra NetworkManager
# en hardware físico hasta este caso.
FALLBACK_AP_IP = "10.42.0.1"


def _run(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["nmcli", *args], capture_output=True, text=True, check=check, timeout=30)


def is_connected() -> bool:
    """True si la Pi está conectada a una red (WiFi o cable), tenga o no
    salida a internet: "connected", "connected (site only)" o "connected
    (local only)". Si el WiFi está bien pero el proveedor de internet se cayó,
    prender el hotspot no ayuda (y desconectaría la red buena): el agente
    muestra "Sin conexión" y se reconecta solo cuando vuelve internet."""
    try:
        result = _run("-t", "-f", "STATE", "general", "status", check=False)
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return False
    return result.returncode == 0 and result.stdout.strip().startswith("connected")


def scan_networks() -> list[str]:
    """SSIDs visibles ahora mismo, para el <select> del portal. Nunca tira
    excepción — sin nmcli o sin resultados, devuelve lista vacía y el
    formulario igual permite escribir el SSID a mano."""
    try:
        _run("device", "wifi", "rescan", check=False)
        result = _run("-t", "-f", "SSID", "device", "wifi", "list", check=False)
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return []
    if result.returncode != 0:
        return []
    return sorted({line for line in result.stdout.splitlines() if line})


def start_hotspot(ssid: str, password: str) -> bool:
    try:
        result = _run(
            "device",
            "wifi",
            "hotspot",
            "ifname",
            AP_INTERFACE,
            "con-name",
            AP_CONNECTION_NAME,
            "ssid",
            ssid,
            "password",
            password,
            check=False,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError):
        logger.warning("hotspot_no_se_pudo_iniciar", motivo="nmcli no disponible o timeout")
        return False
    if result.returncode != 0:
        logger.warning("hotspot_no_se_pudo_iniciar", stderr=result.stderr.strip())
        return False
    return True


def get_hotspot_ip() -> str:
    """IP real asignada a `wlan0` después de `start_hotspot()` — nunca
    asumida. `nmcli -g IP4.ADDRESS device show wlan0` devuelve algo como
    `10.42.0.1/24` (puede traer más de una, separadas por `|`, si la
    interfaz tiene varias direcciones); se toma la primera y se le saca el
    `/24`. Si la consulta falla por lo que sea, cae a FALLBACK_AP_IP en vez
    de dejar la pantalla sin ningún valor."""
    try:
        result = _run("-g", "IP4.ADDRESS", "device", "show", AP_INTERFACE, check=False)
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return FALLBACK_AP_IP
    if result.returncode != 0 or not result.stdout.strip():
        return FALLBACK_AP_IP
    primera = result.stdout.strip().split("|")[0]
    return primera.split("/")[0] or FALLBACK_AP_IP


def stop_hotspot() -> None:
    _run("connection", "down", AP_CONNECTION_NAME, check=False)
    _run("connection", "delete", AP_CONNECTION_NAME, check=False)


def connect(ssid: str, password: str) -> tuple[bool, str]:
    """Intenta conectarse a `ssid`. Devuelve (ok, detalle) — detalle es el
    stderr/stdout de nmcli, se muestra en el portal si falla."""
    args = ["device", "wifi", "connect", ssid]
    if password:
        args += ["password", password]
    try:
        result = _run(*args, check=False)
    except subprocess.TimeoutExpired:
        return False, "Tiempo de espera agotado intentando conectar."
    except FileNotFoundError:
        return False, "nmcli no está disponible en este sistema."
    detail = (result.stdout + result.stderr).strip()
    return result.returncode == 0, detail
