# agent-lavanderias

Firmware SpinPay para Raspberry Pi Zero 2W. Ver README.md (instalación, pines, operación). El backend, el panel y la app están en el repo hermano [`lavanderias`](https://github.com/jonathanlarrarte/lavanderias); las decisiones de diseño, en `docs/lavanderia-qr-spec.md` de ese repo.

**Estado (2026-12): v2 implementada y probada E2E contra el servidor** (un solo enrolamiento por Pi; la 2da máquina se agrega con "+" en el panel y llega por el comando MQTT `config`; mTLS; pago desde la app → relé del canal correcto; reinicio a mitad de ciclo). Un solo QR por Pi: la app (/m/{id}) pregunta lavar o secar con el campo `grupo`; sin botones físicos. Falta validar en la Pi real con el relé de 2 canales.

Hardware ya validado en una Pi real: pantalla ILI9341 (secuencia de init de fbtft, en display.py), relé con polaridad normal, backend `lgpio`, enrolamiento con `http2=True` (regla de Cloudflare delante de la API).

Diseño: una identidad (`identity.json`, con la lista `maquinas` por canal). La API enruta los mensajes de la 2da máquina al tópico de la Pi con `"canal": 2`; el estado se publica retenido como `{"estados": {"1": …, "2": …}}`.

Reglas:
- No reiniciar el servicio con un ciclo activo (el relé es el interruptor de marcha).
- La pantalla redibuja solo ante cambios: no agregar animaciones ni loops a FPS fijo (Pi Zero, CPU limitada).
- Probar con `docker run` en la red `lavanderias_default` (ver README) antes de tocar la Pi.
