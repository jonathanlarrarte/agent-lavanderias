#!/usr/bin/env bash
# Instalador del agente SpinPay en la Raspberry Pi (Zero 2W, Raspberry Pi OS
# Bookworm/Trixie). Se corre desde la carpeta del repo clonado:
#
#   sudo ./scripts/bootstrap-pi.sh [--aligerar] [--sin-portal]
#
#   (La segunda máquina se agrega desde el panel con el "+" del dispositivo.)
#   --sin-portal no instala el portal de WiFi. Por defecto se instala: si al
#                arrancar no hay una red WiFi conocida, la Pi crea el hotspot
#                SpinPay-Setup-XXXX para configurarla (solo corre al bootear,
#                no consume CPU después).
#   --aligerar   desactiva servicios que no usa (bluetooth, impresoras...) y
#                limita los logs, para dejar la CPU y la SD tranquilas.
set -euo pipefail
cd "$(dirname "$0")/.."
DIR="$(pwd)"

PORTAL=1; ALIGERAR=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --portal) PORTAL=1; shift ;;  # compatibilidad: ya es el default
    --sin-portal) PORTAL=0; shift ;;
    --aligerar) ALIGERAR=1; shift ;;
    *) echo "Opción desconocida: $1"; exit 1 ;;
  esac
done
[[ $EUID -eq 0 ]] || { echo "Correr con sudo (o como root)."; exit 1; }

API_HOST="spinpay-api.unyrealsoftapp.com"
APP_HOST="spinpay.unyrealsoftapp.com"
# MQTT va directo al servidor (DNS sin proxy de Cloudflare): el mTLS del
# broker necesita la conexión TCP de punta a punta.
MQTT_HOST="spinpay-mqtt.unyrealsoftapp.com"
DATA_DIR="/var/lib/spinpay-agent"

echo "==> Paquetes del sistema (git y la fuente de la pantalla)..."
apt-get update -qq
apt-get install -y -qq --no-install-recommends git curl fonts-dejavu-core >/dev/null

echo "==> uv y Python 3.12 (aislado del Python del sistema)..."
if ! command -v uv >/dev/null 2>&1; then
  curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin sh >/dev/null
fi
uv python install 3.12 >/dev/null

echo "==> Zona horaria (la pantalla muestra a qué hora termina el ciclo)..."
if [[ "$(timedatectl show -p Timezone --value 2>/dev/null)" =~ ^(Etc/UTC|UTC|)$ ]]; then
  timedatectl set-timezone America/Bogota && echo "    America/Bogota"
else
  echo "    $(timedatectl show -p Timezone --value)"
fi
timedatectl set-ntp true 2>/dev/null || true

echo "==> SPI para la pantalla..."
CONFIG=/boot/firmware/config.txt; [[ -f $CONFIG ]] || CONFIG=/boot/config.txt
REINICIAR=0
if ! grep -q "^dtparam=spi=on" "$CONFIG"; then
  echo "dtparam=spi=on" >> "$CONFIG"; REINICIAR=1
  echo "    SPI habilitado (requiere reiniciar)."
fi
# El agente maneja el CS de la pantalla (CE0/GPIO8) como GPIO propio: el
# kernel no debe reservarlo, si no la pantalla queda en blanco ("GPIO busy").
if ! grep -q "^dtoverlay=spi0-0cs" "$CONFIG"; then
  echo "dtoverlay=spi0-0cs" >> "$CONFIG"; REINICIAR=1
  echo "    CS de la pantalla liberado (dtoverlay=spi0-0cs, requiere reiniciar)."
fi
if grep -q "^dtoverlay=tft9341" "$CONFIG"; then
  echo "    AVISO: $CONFIG tiene dtoverlay=tft9341 (driver de kernel de la pantalla)."
  echo "    Choca con este agente: coméntalo y reinicia."
fi

echo "==> Dependencias del agente..."
EXTRAS=(); [[ $PORTAL -eq 1 ]] && EXTRAS=(--extra portal)
uv sync -q --no-dev --python 3.12 "${EXTRAS[@]}"

echo "==> Configuración (.env)..."
mkdir -p "$DATA_DIR"; chmod 700 "$DATA_DIR"
# Se conserva la rotación de pantalla si ya estaba puesta (0 o 180).
ROTACION=$(sed -n 's/^DISPLAY_ROTATION=//p' .env 2>/dev/null | head -1)
cat > .env <<ENV
DISPLAY_DRIVER=ili9341
ACTUATOR_DRIVER=gpio
API_BASE_URL=https://$API_HOST
APP_WEB_BASE_URL=https://$APP_HOST
MQTT_HOST=$MQTT_HOST
DEVICE_DATA_DIR=$DATA_DIR
DISPLAY_ROTATION=${ROTACION:-0}
ENV
echo "    datos en $DATA_DIR"

echo "==> Servicio systemd..."
# Se llama directo al Python del venv (no `uv run`): arranca más rápido y
# no revisa dependencias en cada inicio.
cat > /etc/systemd/system/spinpay-agent.service <<UNIT
[Unit]
Description=SpinPay - agente del dispositivo
After=network-online.target
Wants=network-online.target
$( [[ $PORTAL -eq 1 ]] && echo "After=spinpay-wifi.service" )

[Service]
Type=simple
WorkingDirectory=$DIR
ExecStart=$DIR/.venv/bin/python -m app.main
Environment=PYTHONUNBUFFERED=1
Restart=always
RestartSec=5
# Al detener: SIGTERM, el agente apaga los relés antes de salir.
TimeoutStopSec=15

[Install]
WantedBy=multi-user.target
UNIT
if [[ $PORTAL -eq 1 ]]; then
  cat > /etc/systemd/system/spinpay-wifi.service <<UNIT
[Unit]
Description=SpinPay - portal de configuración de WiFi (solo si no hay red)
After=NetworkManager.service
Wants=NetworkManager.service
Before=spinpay-agent.service

[Service]
Type=oneshot
# El hotspot puede quedar esperando a que alguien configure la red: sin
# límite de tiempo (el agente arranca cuando el portal termina).
TimeoutStartSec=infinity
WorkingDirectory=$DIR
ExecStart=$DIR/.venv/bin/python -m app.wifi_portal

[Install]
WantedBy=multi-user.target
UNIT
  # Vigía: si después de arrancar se pierde el WiFi por más de 3 min (y no
  # hay ciclo en curso), vuelve a prender el hotspot sin reiniciar la Pi.
  cat > /etc/systemd/system/spinpay-wifi-vigia.service <<UNIT
[Unit]
Description=SpinPay - vigía del WiFi (prende el hotspot si se pierde la red)
After=spinpay-wifi.service spinpay-agent.service NetworkManager.service

[Service]
Type=simple
WorkingDirectory=$DIR
ExecStart=$DIR/.venv/bin/python -m app.wifi_portal --vigia
Environment=PYTHONUNBUFFERED=1
Restart=always
RestartSec=30
Nice=10

[Install]
WantedBy=multi-user.target
UNIT
  systemctl enable -q spinpay-wifi.service spinpay-wifi-vigia.service
else
  systemctl disable -q --now spinpay-wifi.service spinpay-wifi-vigia.service 2>/dev/null || true
  rm -f /etc/systemd/system/spinpay-wifi.service /etc/systemd/system/spinpay-wifi-vigia.service
fi
systemctl daemon-reload
systemctl enable -q spinpay-agent.service

if [[ $ALIGERAR -eq 1 ]]; then
  echo "==> Aligerando el sistema..."
  for s in bluetooth.service hciuart.service ModemManager.service triggerhappy.service \
           cups.service cups-browsed.service \
           apt-daily.timer apt-daily-upgrade.timer man-db.timer e2scrub_all.timer; do
    if systemctl list-unit-files "$s" >/dev/null 2>&1 && systemctl is-enabled "$s" >/dev/null 2>&1; then
      systemctl disable --now -q "$s" 2>/dev/null && echo "    desactivado $s"
    fi
  done
  # Logs en RAM-friendly: tope de 30 MB para no gastar la SD.
  mkdir -p /etc/systemd/journald.conf.d
  printf '[Journal]\nSystemMaxUse=30M\nRuntimeMaxUse=15M\n' > /etc/systemd/journald.conf.d/spinpay.conf
  systemctl restart systemd-journald
fi

echo
if [[ $REINICIAR -eq 1 ]]; then
  echo "Listo. Reinicia para activar SPI:  sudo reboot"
else
  systemctl restart spinpay-agent.service
  [[ $PORTAL -eq 1 ]] && systemctl restart spinpay-wifi-vigia.service
  echo "Listo. Agente corriendo. Ver la pantalla y los logs con:"
fi
echo "  journalctl -u spinpay-agent -f"
