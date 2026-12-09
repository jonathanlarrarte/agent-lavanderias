# SpinPay — agente del dispositivo

Firmware para la Raspberry Pi Zero 2W que controla **1 o 2 máquinas** (lavadora/secadora) de una lavandería SpinPay.

## Cómo funciona
- Cada máquina es un **canal**: un relé y, si hay 2 máquinas, un botón.
- La pantalla muestra el **QR de la máquina**. El vecino lo escanea, elige el ciclo en la app y paga con su wallet.
- La API publica el pago por MQTT. El agente **enciende el relé de esa máquina durante todo el ciclo** (ej. 45 min) y luego lo apaga.
- Con 2 máquinas, el **botón 1 o 2** elige qué máquina se muestra en pantalla. El relé que se enciende es siempre el de la máquina pagada.
- Los estados de cada máquina (libre, en uso, sin conexión) llegan al panel y a la app en tiempo real.

## Pines (vista física, pantalla montada)
| Función | Pin | GPIO |
|---|---|---|
| Relé VCC / GND | 2 / 34 | 5V / GND |
| Relé canal 1 (IN1) | 37 | GPIO26 |
| Relé canal 2 (IN2) | 31 | GPIO6 |
| Botón máquina 1 | 32 | GPIO12 |
| Botón máquina 2 | 33 | GPIO13 |

Los botones van **entre el GPIO y GND** (pin 30, 34 o 39). Se usa el pull-up interno, así que no hace falta resistencia. Con 1 sola máquina no se cablean.

## Instalación (por SSH, como root)
```bash
apt-get install -y git
git clone https://github.com/jonathanlarrarte/agent-lavanderias.git /opt/spinpay-agent
cd /opt/spinpay-agent
./scripts/limpiar-agente-viejo.sh        # solo si tenía el agente anterior
./scripts/bootstrap-pi.sh --canales 2 --aligerar
```
- `--canales 1|2`: cantidad de máquinas.
- `--aligerar`: desactiva bluetooth, impresoras, avahi y tareas apt diarias, y limita los logs a 30 MB.
- `--portal`: instala el portal de WiFi (hotspot `SpinPay-Setup-…`), útil si el equipo se lleva a un sitio sin WiFi configurado.

Al arrancar, la pantalla muestra un **código de 6 dígitos por máquina**. En el panel: **Dispositivos → Vincular**, con el código, el tipo (lavadora/secadora) y el nombre. Con 2 máquinas aparecen dos códigos seguidos (máquina 1 y máquina 2).

## Operación
- Logs: `journalctl -u spinpay-agent -f`
- Reiniciar: `systemctl restart spinpay-agent`. **No reiniciar con un ciclo en curso**, porque el relé se apaga. Si pasa igual (corte de luz), al volver el agente registra `ciclo_interrumpido` con la sesión y los minutos que faltaban, para que el admin devuelva el saldo.
- Actualizar (sin ciclos en curso): `cd /opt/spinpay-agent && git pull && uv sync -q --no-dev && systemctl restart spinpay-agent`
- Volver a enrolar una máquina: `systemctl stop spinpay-agent && rm -rf /var/lib/spinpay-agent/canal2 && systemctl start spinpay-agent`.

## Consumo
La pantalla solo se redibuja cuando algo cambia (y cada 15 s durante un ciclo, para la cuenta regresiva). En reposo el agente casi no usa CPU: un latido MQTT cada 30 s por máquina.

## Desarrollo
```bash
docker build -t spinpay-agent .
docker run --network lavanderias_default -e API_BASE_URL=http://api-core:8000 -e MQTT_HOST=emqx \
  -e CANALES=2 -e SEGUNDOS_POR_MINUTO=1 -e DEVICE_DATA_DIR=/data spinpay-agent
uv run python scripts/render_preview.py preview/   # pantallas a PNG
```
Sin `DISPLAY_DRIVER=ili9341` ni `ACTUATOR_DRIVER=gpio`, pantalla y relés se imprimen en consola.
