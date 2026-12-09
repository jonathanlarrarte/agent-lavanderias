# agent-lavanderias

Firmware del dispositivo (Raspberry Pi Zero 2W) para `lavanderia-qr` — repo hermano del backend/panel/app, separado a propósito para que una Pi pueda clonar solo esto sin el resto de la plataforma.

**El plan de cambios y las decisiones de diseño viven en el otro repo:** [`lavanderias`](https://github.com/jonathanlarrarte/lavanderias), especialmente `docs/lavanderia-qr-spec.md` (pinout de hardware confirmado, modelo de 1 o 2 canales de relé, pulso = duración real del ciclo, botones físicos opcionales).

**Estado actual (2026-12):** copia tal cual del `device-agent/` de `plataforma-qr` en el momento del fork — todavía sin simplificar ni con los cambios nuevos (sigue con la lógica de pulso breve tipo "crédito", no la de sostener el relé toda la duración del ciclo). La implementación real todavía no arrancó.

**Hardware ya validado en una Pi real** (ver spec en el repo `lavanderias`): pantalla ILI9341, relé (polaridad activa normal, sin `active_high=False`), backend `lgpio` en vez de `RPi.GPIO`, enrolamiento con `http2=True` (necesario por una regla de Cloudflare delante de la API).
