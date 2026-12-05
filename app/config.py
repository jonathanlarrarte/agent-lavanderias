import os

from dotenv import load_dotenv

# Mismo criterio que api-core (pydantic-settings con env_file=".env"): en la
# Pi real, bootstrap-pi.sh escribe device-agent/.env con los valores fijos
# de este deployment (VPS, modo hardware) para no tener que pasarlos a mano
# en cada arranque. En Docker (simulador) no existe ese archivo — no rompe
# nada, load_dotenv() no hace nada si no lo encuentra.
load_dotenv()


class Settings:
    # Modo manual (legado, atajo para probar rápido sin pasar por el
    # enrolamiento real): si estas dos vienen seteadas, se usan directo.
    # Si no, se usa el enrolamiento con certificado X.509 (docs §6) vía
    # app/enrollment.py.
    manual_empresa_id: str | None = os.environ.get("EMPRESA_ID") or None
    manual_device_id: str | None = os.environ.get("DEVICE_ID") or None

    api_base_url: str = os.environ.get("API_BASE_URL", "http://api-core:8000")
    device_data_dir: str = os.environ.get("DEVICE_DATA_DIR", "/data/device")
    # Base pública de checkout-web — arma la "vidriera" fija que este device
    # muestra en pantalla mientras está idle (ver app/display.py). A
    # diferencia de la checkout_url de una sesión (efímera, la arma
    # api-core), esta URL es estable: /d/{device_id} nunca cambia.
    checkout_web_base_url: str = os.environ.get("CHECKOUT_WEB_BASE_URL", "http://localhost:3001")

    mqtt_host: str = os.environ.get("MQTT_HOST", "emqx")
    mqtt_port: int = int(os.environ.get("MQTT_PORT_PLAIN", "1883"))
    mqtt_port_tls: int = int(os.environ.get("MQTT_PORT_TLS", "8883"))
    mqtt_client_id: str = os.environ.get("MQTT_CLIENT_ID", "")

    heartbeat_interval_seg: int = int(os.environ.get("HEARTBEAT_INTERVAL_SEG", "30"))


settings = Settings()
