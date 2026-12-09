"""Configuración del agente. En la Pi la escribe scripts/bootstrap-pi.sh en
`.env` (no se versiona); en el simulador llega por variables de entorno."""

import os

from dotenv import load_dotenv

load_dotenv()


def _lista_int(valor: str) -> list[int]:
    return [int(x) for x in valor.replace(" ", "").split(",") if x]


class Settings:
    api_base_url: str = os.environ.get("API_BASE_URL", "https://spinpay-api.unyrealsoftapp.com")
    # El QR de cada máquina abre la app de arrendatarios en /m/{device_id}.
    app_web_base_url: str = os.environ.get("APP_WEB_BASE_URL", "https://spinpay.unyrealsoftapp.com")
    device_data_dir: str = os.environ.get("DEVICE_DATA_DIR", "/data/device")

    # 1 = una máquina (sin botones). 2 = dos máquinas: dos identidades
    # enroladas por separado, dos relés y un botón por canal (spec §2).
    canales: int = max(1, min(2, int(os.environ.get("CANALES", "1"))))
    # Pinout validado en hardware (spec §2): IN1 = GPIO26 (pin 37),
    # IN2 = GPIO6 (pin 31); botones GPIO12 (pin 32) y GPIO13 (pin 33).
    pines_rele: list[int] = _lista_int(os.environ.get("PINES_RELE", "26,6"))
    pines_boton: list[int] = _lista_int(os.environ.get("PINES_BOTON", "12,13"))
    # Tras tocar un botón, la pantalla vuelve a la máquina 1 pasado este
    # tiempo sin actividad (0 = se queda en la última elegida).
    volver_a_canal1_seg: int = int(os.environ.get("VOLVER_A_CANAL1_SEG", "90"))

    mqtt_host: str = os.environ.get("MQTT_HOST", "spinpay-mqtt.unyrealsoftapp.com")
    mqtt_port_tls: int = int(os.environ.get("MQTT_PORT_TLS", "8883"))

    heartbeat_interval_seg: int = int(os.environ.get("HEARTBEAT_INTERVAL_SEG", "30"))
    # Solo para pruebas en el simulador: 60 = un "minuto" del plan dura 60 s.
    segundos_por_minuto: float = float(os.environ.get("SEGUNDOS_POR_MINUTO", "60"))


settings = Settings()
