# SpinPay — agente del dispositivo

Firmware para la Raspberry Pi Zero 2W que controla **1 o 2 máquinas** (lavadora/secadora) de una lavandería SpinPay.

## Cómo funciona
- Se vincula **un solo dispositivo** (un código). Es la máquina del **canal 1**. Si la Pi también controla otra máquina, se agrega en el panel con el botón **"+"** del dispositivo: queda como **canal 2**, sin otro código.
- Cada canal es un relé: canal 1 → IN1, canal 2 → IN2. No hay botones físicos.
- La pantalla muestra **un solo QR por Pi**. El vecino lo escanea; si la Pi tiene 2 máquinas, la app pregunta **"¿Lavar o secar?"** (con las dos máquinas animadas), luego muestra los ciclos de la elegida y cobra de la wallet.
- La API publica el pago por MQTT. El agente **enciende el relé de esa máquina durante todo el ciclo** (ej. 45 min) y luego lo apaga.
- Con 2 máquinas, abajo del QR se ve el estado de cada una (Libre / 23 min). El QR sigue visible aunque una esté en uso, para poder pagar la otra.
- Cada máquina tiene sus **ciclos** (ej. lavado 30 min, lavado 60 min, secado 15 min), que el admin crea en el panel. El vecino elige uno y la wallet descuenta su precio.
- Los estados de cada máquina (libre, en uso, sin conexión) llegan al panel y a la app en tiempo real.

## Pines (vista física, pantalla montada)
| Función | Pin | GPIO |
|---|---|---|
| Relé VCC / GND | 4 (o 2) / 34 | 5V / GND |
| Relé canal 1 (IN1) | 37 | GPIO26 |
| Relé canal 2 (IN2) | 31 | GPIO6 |

Con 1 sola máquina solo se cablea IN1.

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
- Si la contraseña está mal, el hotspot vuelve al instante y la pantalla dice por qué falló; el perfil con la clave mala se borra.
- Si el WiFi se pierde **después** de arrancar (cambiaron la clave o el router) por más de 3 min, el vigía (`spinpay-wifi-vigia`) prende el hotspot sin reiniciar la Pi. Con un ciclo en curso espera a que termine. Revisa la red una vez por minuto: no carga la CPU.
- Logs: `journalctl -u spinpay-wifi -u spinpay-wifi-vigia -b`.

Al arrancar, la pantalla muestra **un código de 6 dígitos**. En el panel: **Dispositivos → Vincular**, con el código, el tipo (lavadora/secadora) y el nombre de la máquina 1. Para la segunda máquina: botón **"+"** en la tarjeta del dispositivo → tipo y nombre. La Pi la recibe al instante por MQTT (no hace falta reiniciar). Luego se crean los ciclos de cada máquina.

## Operación
- Logs: `journalctl -u spinpay-agent -f`
- Reiniciar: `systemctl restart spinpay-agent`. **No reiniciar con un ciclo en curso**, porque el relé se apaga. Si pasa igual (corte de luz), al volver el agente registra `ciclo_interrumpido` con la sesión y los minutos que faltaban, para que el admin devuelva el saldo.
- Actualizar (sin ciclos en curso): `cd /opt/spinpay-agent && git pull && uv sync -q --no-dev && systemctl restart spinpay-agent`
- Volver a enrolar la Pi: `systemctl stop spinpay-agent && rm -f /var/lib/spinpay-agent/identity.json && systemctl start spinpay-agent` (la segunda máquina se borra o agrega desde el panel, no aquí).

## Girar la pantalla
Si la pantalla quedó al revés: `sed -i '/^DISPLAY_ROTATION=/d' /opt/spinpay-agent/.env && echo DISPLAY_ROTATION=180 >> /opt/spinpay-agent/.env && systemctl restart spinpay-agent` (vuelve con `0`). El instalador conserva este valor.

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
