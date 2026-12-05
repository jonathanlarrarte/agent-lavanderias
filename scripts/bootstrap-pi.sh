#!/usr/bin/env bash
# Instalador para la Pi real (no para el VPS — eso es docker-compose.yml).
# Deja todo listo para arrancar solo, sin tener que acordarse de env vars
# cada vez: instala uv+Python 3.12, habilita SPI, escribe device-agent/.env
# con los valores fijos de este deployment (VPS + modo hardware), y
# opcionalmente instala un servicio systemd que lo levanta en cada boot.
#
# Uso:
#   git clone https://github.com/jonathanlarrarte/redemption-QR.git
#   cd redemption-QR/device-agent
#   ./scripts/bootstrap-pi.sh

set -euo pipefail
cd "$(dirname "$0")/.."   # device-agent/, sea cual sea desde dónde se llame

# Distintos hosts a propósito: api/checkout van por Cloudflare (proxeados,
# TLS público normal), pero mqtt es DNS-only (sin proxy) porque el mTLS del
# broker necesita la conexión TCP directa contra el VPS — Cloudflare no
# proxea eso en el plan gratuito. Ver README §HTTPS real.
DEFAULT_API_HOST="playpay.unyrealsoftapp.com"
DEFAULT_CHECKOUT_HOST="pay.unyrealsoftapp.com"
DEFAULT_MQTT_HOST="mqtt.unyrealsoftapp.com"

if ! command -v uv >/dev/null 2>&1; then
  echo "==> Instalando uv..."
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$PATH"
fi
UV_BIN="$(command -v uv)"
echo "==> uv: $(uv --version) ($UV_BIN)"

echo "==> Instalando Python 3.12 (aislado del Python de sistema, no toca Bookworm)..."
uv python install 3.12

echo "==> Habilitando SPI si todavía no está (necesario para la pantalla)..."
SPI_RECIEN_HABILITADO=0
if ! grep -q "^dtparam=spi=on" /boot/firmware/config.txt 2>/dev/null; then
  echo "dtparam=spi=on" | sudo tee -a /boot/firmware/config.txt >/dev/null
  SPI_RECIEN_HABILITADO=1
  echo "    SPI habilitado — hace falta reiniciar para que tome efecto."
else
  echo "    SPI ya estaba habilitado."
fi

echo "==> Agregando a $USER a los grupos gpio/spi (para no necesitar sudo para correrlo)..."
sudo usermod -aG gpio,spi "$USER" || true

echo "==> Instalando dependencias del proyecto..."
uv sync

echo
echo "==> Configuración del deployment (queda guardada en device-agent/.env, no se versiona)"
read -rp "    Dominio de la API (login/HTTP) [$DEFAULT_API_HOST]: " api_host
api_host="${api_host:-$DEFAULT_API_HOST}"
read -rp "    Dominio de checkout-web (vidriera QR) [$DEFAULT_CHECKOUT_HOST]: " checkout_host
checkout_host="${checkout_host:-$DEFAULT_CHECKOUT_HOST}"
read -rp "    Dominio/IP de MQTT (mTLS, DNS-only) [$DEFAULT_MQTT_HOST]: " mqtt_host
mqtt_host="${mqtt_host:-$DEFAULT_MQTT_HOST}"

cat > .env <<EOF
DISPLAY_DRIVER=ili9341
ACTUATOR_DRIVER=gpio
MQTT_HOST=$mqtt_host
API_BASE_URL=https://$api_host
CHECKOUT_WEB_BASE_URL=https://$checkout_host
DEVICE_DATA_DIR=$(pwd)/data
EOF
echo "    Escrito device-agent/.env con MQTT_HOST=$mqtt_host API_BASE_URL=https://$api_host CHECKOUT_WEB_BASE_URL=https://$checkout_host"

echo
read -rp "==> ¿Instalar como servicios systemd (arrancan solos en cada boot)? [S/n] " instalar_systemd
if [[ "${instalar_systemd:-s}" =~ ^[sSyY] ]]; then
  DEVICE_AGENT_DIR="$(pwd)"

  # wifi-portal corre ANTES, como root (nmcli + bindear el puerto 80 lo
  # necesitan) — si ya hay wifi conocido, termina solo en unos segundos.
  sudo tee /etc/systemd/system/wifi-portal.service >/dev/null <<EOF
[Unit]
Description=Portal de configuración de WiFi (hotspot si hace falta)
After=NetworkManager.service
Wants=NetworkManager.service
Before=device-agent.service

[Service]
Type=oneshot
WorkingDirectory=$DEVICE_AGENT_DIR
ExecStart=$UV_BIN run python -m app.wifi_portal
RemainAfterExit=no

[Install]
WantedBy=multi-user.target
EOF

  sudo tee /etc/systemd/system/device-agent.service >/dev/null <<EOF
[Unit]
Description=Firmware del dispositivo QR (device-agent)
After=wifi-portal.service network-online.target
Requires=wifi-portal.service
Wants=network-online.target

[Service]
Type=simple
User=$USER
WorkingDirectory=$DEVICE_AGENT_DIR
ExecStart=$UV_BIN run python -m app.main
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

  sudo systemctl daemon-reload
  sudo systemctl enable wifi-portal.service device-agent.service
  echo "    Servicios instalados y habilitados. Arrancarlos: sudo systemctl start wifi-portal device-agent"
  echo "    Ver logs en vivo: sudo journalctl -u wifi-portal -u device-agent -f"
fi

echo
read -rp "==> ¿Instalar Tailscale (para poder entrar por SSH a este equipo desde cualquier red, sin abrir puertos ni IP pública)? [S/n] " instalar_tailscale
if [[ "${instalar_tailscale:-s}" =~ ^[sSyY] ]]; then
  if ! command -v tailscale >/dev/null 2>&1; then
    echo "==> Instalando Tailscale..."
    curl -fsSL https://tailscale.com/install.sh | sh
  else
    echo "    Tailscale ya estaba instalado ($(tailscale version | head -1))."
  fi

  default_ts_hostname="qr-pagos-$(hostname)"
  read -rp "    Nombre para este equipo en tu tailnet [$default_ts_hostname]: " ts_hostname
  ts_hostname="${ts_hostname:-$default_ts_hostname}"

  echo "    Arrancando Tailscale — va a imprimir un link de login, abrilo una sola vez desde"
  echo "    el celular o la notebook (con la cuenta de Tailscale que uses para administrar esto):"
  sudo tailscale up --hostname="$ts_hostname"
  echo "    Listo. Una vez autenticado, se accede igual que siempre (mismo usuario/clave SSH"
  echo "    de hoy) pero por el nombre de Tailscale en vez de la IP/mDNS local:"
  echo "      ssh $USER@$ts_hostname"
  echo "    (anda desde cualquier dispositivo logueado en la misma cuenta de Tailscale, sin"
  echo "    importar en qué red esté conectado este equipo ni si tiene IP pública)."
  echo "    Opcional: 'sudo tailscale up --ssh' además habilita el SSH propio de Tailscale"
  echo "    (autenticación por tu cuenta de Tailscale, sin depender de claves SSH)."
fi

echo
echo "Listo. Antes de dar por bueno el arranque:"
if [ "$SPI_RECIEN_HABILITADO" = "1" ]; then
  echo "  1. Reiniciá para que el SPI tome efecto: sudo reboot"
fi
echo "  - Revisá/ajustá los pines en el README (DISPLAY_DC_PIN, DISPLAY_RST_PIN, PULSE_PIN, etc.)"
echo "    contra el wiring real del módulo — los defaults son una convención común, todavía no"
echo "    confirmada contra este hardware puntual."
echo "  - Si el dispositivo no tiene wifi todavía, va a levantar un hotspot 'QR-Setup-XXXX' — ver"
echo "    README para la contraseña y cómo terminar la configuración desde el celular."
if [[ ! "${instalar_systemd:-s}" =~ ^[sSyY] ]]; then
  echo "  - Para correrlo a mano: uv run python -m app.wifi_portal (una vez) y después"
  echo "    uv run python -m app.main (ya leen device-agent/.env solos)"
fi
