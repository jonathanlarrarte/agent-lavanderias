# SpinPay — agente del dispositivo

Firmware para la Raspberry Pi Zero 2W que controla **1 o 2 máquinas** (lavadora/secadora) de una lavandería SpinPay.

## Cómo funciona
- Se vincula **un solo dispositivo** (un código). Es la máquina del **canal 1**. Si la Pi también controla otra máquina, se agrega en el panel con el botón **"+"** del dispositivo: queda como **canal 2**, sin otro código.
- Cada canal es un relé y un botón: canal 1 → relé IN1 y botón 1, canal 2 → relé IN2 y botón 2.
- La pantalla muestra el **QR de la máquina**. El vecino lo escanea, elige el ciclo en la app y paga con su wallet.
- La API publica el pago por MQTT. El agente **enciende el relé de esa máquina durante todo el ciclo** (ej. 45 min) y luego lo apaga.
- Con 2 máquinas la pantalla muestra **dos pestañas** abajo (ej. Lavadora / Secadora) y el QR de la elegida. El **botón 1 o 2** cambia de máquina; tras 90 s vuelve a la 1. El relé que se enciende es siempre el de la máquina pagada.
- Cada máquina tiene sus **ciclos** (ej. lavado 30 min, lavado 60 min, secado 15 min), que el admin crea en el panel. El vecino elige uno y la wallet descuenta su precio.
- Los estados de cada máquina (libre, en uso, sin conexión) llegan al panel y a la app en tiempo real.

## Pines (vista física, pantalla montada)
| Función | Pin | GPIO |
|---|---|---|
| Relé VCC / GND | 4 (o 2) / 34 | 5V / GND |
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
./scripts/bootstrap-pi.sh --aligerar
```
- `--aligerar`: desactiva bluetooth, impresoras y tareas apt diarias, y limita los logs a 30 MB.
- `--sin-portal`: no instala el portal de WiFi (por defecto sí se instala).

## WiFi y sin internet
- Al arrancar, si en 45 s no conecta a ninguna red conocida, la Pi crea el hotspot **`SpinPay-Setup-XXXX`** (clave `spinpay1234`) y muestra en pantalla la IP a abrir (normalmente `http://10.42.0.1`). Desde el celular se elige la red del local y su clave. La página del celular puede quedarse en "Conectando…": la confirmación sale en la pantalla de la Pi.
- Si nadie usa el hotspot en 5 minutos, lo apaga, vuelve a probar las redes conocidas y, si no aparecen, lo prende otra vez. Así, si se va la luz y el router tarda más que la Pi en volver, no queda atascada en modo configuración.
- Si el WiFi conecta pero no hay internet, no se prende el hotspot: la pantalla muestra "Sin conexión", un ciclo en curso sigue hasta terminar y el agente se reconecta solo. Pagar sí necesita internet (la wallet está en el servidor).
- El portal solo corre al arrancar; después no consume CPU.

Al arrancar, la pantalla muestra **un código de 6 dígitos**. En el panel: **Dispositivos → Vincular**, con el código, el tipo (lavadora/secadora) y el nombre de la máquina 1. Para la segunda máquina: botón **"+"** en la tarjeta del dispositivo → tipo y nombre. La Pi la recibe al instante por MQTT (no hace falta reiniciar). Luego se crean los ciclos de cada máquina.

## Operación
- Logs: `journalctl -u spinpay-agent -f`
- Reiniciar: `systemctl restart spinpay-agent`. **No reiniciar con un ciclo en curso**, porque el relé se apaga. Si pasa igual (corte de luz), al volver el agente registra `ciclo_interrumpido` con la sesión y los minutos que faltaban, para que el admin devuelva el saldo.
- Actualizar (sin ciclos en curso): `cd /opt/spinpay-agent && git pull && uv sync -q --no-dev && systemctl restart spinpay-agent`
- Volver a enrolar la Pi: `systemctl stop spinpay-agent && rm -f /var/lib/spinpay-agent/identity.json && systemctl start spinpay-agent` (la segunda máquina se borra o agrega desde el panel, no aquí).

## Consumo
La pantalla solo se redibuja cuando algo cambia (y cada 15 s durante un ciclo, para la cuenta regresiva). En reposo el agente casi no usa CPU: un latido MQTT cada 30 s (uno solo para las dos máquinas).

## Desarrollo
```bash
docker build -t spinpay-agent .
docker run --network lavanderias_default -e API_BASE_URL=http://api-core:8000 -e MQTT_HOST=emqx \
  -e SEGUNDOS_POR_MINUTO=1 -e DEVICE_DATA_DIR=/data spinpay-agent
uv run python scripts/render_preview.py preview/   # pantallas a PNG
```
Sin `DISPLAY_DRIVER=ili9341` ni `ACTUATOR_DRIVER=gpio`, pantalla y relés se imprimen en consola.
