#!/usr/bin/env bash
# Quita el agente viejo (device-agent / wifi-portal de plataforma-qr) antes
# de instalar el nuevo. Muestra qué va a borrar y pide confirmación.
#   sudo ./scripts/limpiar-agente-viejo.sh
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "Correr con sudo (o como root)."; exit 1; }

UNITS=(device-agent.service wifi-portal.service)
DIRS=()
for u in "${UNITS[@]}"; do
  f="/etc/systemd/system/$u"
  [[ -f $f ]] || continue
  d=$(sed -n 's/^WorkingDirectory=//p' "$f" | head -1)
  [[ -n $d && -d $d ]] && DIRS+=("$d")
done
# Carpeta de identidad vieja (certificado del sistema anterior).
for d in "${DIRS[@]}"; do
  if [[ -f $d/.env ]]; then
    dd=$(sed -n 's/^DEVICE_DATA_DIR=//p' "$d/.env" | head -1)
    [[ -n $dd && -d $dd ]] && DIRS+=("$dd")
  fi
done
# El repo viejo completo (device-agent vivía dentro de redemption-QR/).
for d in "${DIRS[@]}"; do
  padre=$(dirname "$d")
  [[ -d $padre/.git && $(basename "$d") == device-agent ]] && DIRS+=("$padre")
done
mapfile -t DIRS < <(printf '%s\n' "${DIRS[@]}" | grep -v '^$' | sort -u || true)
# Nunca borrar carpetas del sistema ni un home completo.
for d in "${DIRS[@]}"; do
  case "$d" in
    /|/root|/home|/home/*[!/]|/opt|/usr*|/etc*|/var|/boot*)
      [[ "$d" == /home/*/* ]] || { echo "Ruta sospechosa, no la borro: $d"; exit 1; } ;;
  esac
done

echo "Se va a:"
for u in "${UNITS[@]}"; do [[ -f /etc/systemd/system/$u ]] && echo "  - detener y quitar el servicio $u"; done
for d in "${DIRS[@]}"; do echo "  - borrar la carpeta $d"; done
[[ ${#DIRS[@]} -eq 0 ]] && echo "  (no se encontraron carpetas del agente viejo)"
read -rp "¿Continuar? [s/N] " r
[[ "$r" =~ ^[sSyY] ]] || { echo "Cancelado."; exit 0; }

for u in "${UNITS[@]}"; do
  systemctl disable --now -q "$u" 2>/dev/null || true
  rm -f "/etc/systemd/system/$u"
done
systemctl daemon-reload
for d in "${DIRS[@]}"; do rm -rf -- "$d"; done
echo "Agente viejo eliminado."
