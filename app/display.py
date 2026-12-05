"""Pantallas del dispositivo (docs §1.2: idle, QR, countdown, error, offline,
suspendido, setup de wifi). Dos backends, elegidos por DISPLAY_DRIVER:

- "console" (default): imprime a stdout — lo que corre en el simulador y en
  el dev server, sin hardware.
- "ili9341": pantalla SPI real de 2,4" (240x320, controlador ILI9341 —
  módulo genérico comprado como "SHCHV", en realidad un clon del
  LCDWIKI "2.4inch RPi Display For RPi 3A+", SKU MPI2411 — mismo
  hardware que vende goodtft/LCD-show). Usa
  `adafruit-circuitpython-rgb-display` + `Adafruit-Blinka`.

Paleta dorado/ámbar (implementación del diseño "Pantalla QR 2.4" hecho en
Claude Design) — reemplaza la paleta violeta/cian oscura anterior en TODA
la pantalla física (panel-admin y checkout-web se quedan con la paleta
violeta/cian, esto es solo el dispositivo). Fondo sólido ámbar, sin
ninguna animación — el mockup original tenía un halo pulsante y un
scanline sobre el QR, probados en la pantalla física real y sacados: se
veían lentos/entrecortados al DISPLAY_FPS bajo de este hardware, y el
scanline en particular le bajaba el contraste al QR ("opaco") al
superponerse encima. Diseño estático a propósito.

Arquitectura del backend real: los `show_*` solo ACTUALIZAN qué hay que
dibujar (instantáneo, sin tocar el SPI) — quien de verdad redibuja es
`run_render_loop()`, una tarea de fondo que arranca `main.py` y corre a
DISPLAY_FPS. Un proceso que llama a un `show_*()` sin tener ese loop
corriendo (ej. `app/wifi_portal/`, que vive en un proceso aparte) tiene
que llamar a `push_once()` después — si no, el `show_*()` no hace nada
visible (encontrado real: hotspot y portal andando bien, pantalla sin
cambiar nada).

IMPORTANTE — nunca instalar el driver de kernel de goodtft/LCD-show
(`dtoverlay=tft9341` en config.txt) al mismo tiempo que este código: los
dos pelean por el mismo SPI/GPIO desde dos capas distintas (kernel vs
userspace) y el resultado es una pantalla en blanco o con contenido
mezclado. Este backend habla SPI directo desde userspace — no necesita
ningún dtoverlay de pantalla, solo `dtparam=spi=on` (ver README)."""

import functools
import os
import time
from collections.abc import Callable

import structlog
from dotenv import load_dotenv

# No asumir que ya se cargó .env — depende del orden de imports de quien
# use este módulo (bug real: main.py importa `display` antes que
# `app.config`, que es quien normalmente dispara esto; sin este load_dotenv()
# acá, DISPLAY_DRIVER siempre leía el default "console" aunque el .env
# dijera "ili9341". load_dotenv() es idempotente, no pasa nada por llamarlo
# de nuevo si config.py ya lo hizo).
load_dotenv()

logger = structlog.get_logger()

DISPLAY_DRIVER = os.environ.get("DISPLAY_DRIVER", "console")

# Pines por default: CONFIRMADOS contra el módulo real (LCDWIKI MPI2411 /
# "2.4inch RPi Display For RPi 3A+"), por dos fuentes independientes —
# el overlay tft9341-overlay.dtb del propio fabricante (decodificado con
# `dtc`) y la tabla de pines del manual oficial (pin 13 = LCD_RST,
# pin 15 = LCD_RS/DC, pin 24 = LCD_CS). No son una convención genérica.
_DC_PIN = os.environ.get("DISPLAY_DC_PIN", "D22")
_RST_PIN = os.environ.get("DISPLAY_RST_PIN", "D27")
_CS_PIN = os.environ.get("DISPLAY_CS_PIN", "CE0")
_BAUDRATE = int(os.environ.get("DISPLAY_BAUDRATE", "24000000"))
# 0 = nativo vertical (240x320) — es como está armado el diseño real
# ("Pantalla QR 2.4", Claude Design) y evita rotar nada en software (un
# problema menos: _content_size()/rotate() ya dieron bugs reales esta
# sesión). Cambiar a 90 si el gabinete de la máquina monta la pantalla en
# horizontal — ver README, sección Pantalla.
_ROTATION = int(os.environ.get("DISPLAY_ROTATION", "0"))
_FPS = float(os.environ.get("DISPLAY_FPS", "2.5"))

# Paleta del diseño "Pantalla QR 2.4" (Claude Design) — dorado/ámbar en vez
# del violeta/cian oscuro anterior. Nombres de variable sin cambiar (mismo
# rol semántico: INK = texto principal, INK_DIM = secundario, ACCENT = lo
# que más contraste necesita) para no tener que tocar cada show_* de nuevo.
BG = (242, 185, 12)  # #F2B90C — fondo ámbar sólido
INK = (25, 19, 7)  # #191307 — texto principal, oscuro sobre el ámbar
INK_DIM = (74, 52, 3)  # #4A3403 — texto secundario/caption
CARD_BG = (255, 253, 244)  # #FFFDF4 — tarjetas claras (QR, paneles)
ACCENT = INK  # sobre ámbar, el ink oscuro ES el contraste fuerte — no hace
# falta un violeta separado como en el tema anterior (oscuro sobre oscuro)
WARN = (255, 107, 74)  # #FF6B4A — mismo tono que el punto "offline" del pill
DANGER = (179, 38, 30)  # rojo profundo, distinto de WARN a propósito
ONLINE_DOT = (46, 212, 122)  # #2ED47A
OFFLINE_DOT = WARN
PILL_BG_ON = (28, 22, 6)
PILL_BG_OFF = (58, 20, 10)
PILL_TEXT_ON = (255, 246, 220)  # #FFF6DC
PILL_TEXT_OFF = (255, 217, 205)  # #FFD9CD

_FONT_PATHS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
]

_device = None


def _try_init_hardware() -> bool:
    global _device
    try:
        import time as _time

        import board
        import digitalio
        from adafruit_rgb_display import ili9341

        class _ILI9341Clone(ili9341.ILI9341):
            """La secuencia genérica de adafruit_rgb_display (_INIT heredado
            de ili9341.ILI9341) NO es la que de verdad inicializa a este
            panel — se probó exhaustivamente (baudrate, delays, reset por
            software, CS) sin resultado. La secuencia real se sacó
            directamente del código fuente del driver de kernel
            `fb_ili9341.c` (fbtft, el mismo que usa goodtft/LCD-show,
            confirmado funcionando contra este hardware exacto vía curl al
            repo de notro/fbtft, no vía resumen de IA). Difiere de la
            genérica en varios valores de registros de power-control/VCOM/
            frame-rate, manda 0x28 (Display OFF) y 0xB7 (Entry Mode Set) que
            la genérica nunca manda, y NO manda 0xEF ni las tablas de gamma
            custom 0xE0/0xE1 (el panel se queda con los valores de gamma de
            fábrica). 0x36 (MADCTL) no está en el init_display() real del
            kernel — ahí se setea aparte, en la función de rotación — pero
            acá se necesita un valor fijo porque la rotación se maneja
            rotando la imagen en software (ver _content_size), no cambiando
            MADCTL en runtime."""

            _INIT_FBTFT = (
                (0x28, None),
                (0xCF, b"\x00\x83\x30"),
                (0xED, b"\x64\x03\x12\x81"),
                (0xE8, b"\x85\x01\x79"),
                (0xCB, b"\x39\x2c\x00\x34\x02"),
                (0xF7, b"\x20"),
                (0xEA, b"\x00\x00"),
                (0xC0, b"\x26"),
                (0xC1, b"\x11"),
                (0xC5, b"\x35\x3e"),
                (0xC7, b"\xbe"),
                (0x36, b"\x48"),
                (0x3A, b"\x55"),
                (0xB1, b"\x00\x1b"),
                (0x26, b"\x01"),
                (0xB7, b"\x07"),
                (0xB6, b"\x0a\x82\x27\x00"),
            )

            def init(self) -> None:
                self.write(0x01)  # SWRESET
                _time.sleep(0.005)
                for command, data in self._INIT_FBTFT:
                    self.write(command, data)
                self.write(0x11)  # SLPOUT
                _time.sleep(0.1)
                self.write(0x29)  # DISPON
                _time.sleep(0.02)

        cs_pin = digitalio.DigitalInOut(getattr(board, _CS_PIN))
        dc_pin = digitalio.DigitalInOut(getattr(board, _DC_PIN))
        reset_pin = digitalio.DigitalInOut(getattr(board, _RST_PIN))
        spi = board.SPI()

        _device = _ILI9341Clone(
            spi,
            rotation=_ROTATION,
            cs=cs_pin,
            dc=dc_pin,
            rst=reset_pin,
            baudrate=_BAUDRATE,
            width=240,
            height=320,
        )
        logger.info(
            "pantalla_ili9341_inicializada",
            dc=_DC_PIN,
            rst=_RST_PIN,
            cs=_CS_PIN,
            rotation=_ROTATION,
        )
        return True
    except Exception:
        logger.warning("pantalla_ili9341_no_disponible_uso_consola", exc_info=True)
        return False


_hardware_ok = DISPLAY_DRIVER == "ili9341" and _try_init_hardware()


@functools.lru_cache(maxsize=8)
def _font(size: int):
    from PIL import ImageFont

    for path in _FONT_PATHS:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default()


# Lo que hay que dibujar AHORA — lo actualizan los show_*, lo consume
# run_render_loop(). None = todavía no arrancó nada (no dibuja nada).
ContentFn = Callable[[object, object, int, int], None]
_current_content: ContentFn | None = None


def _content_size() -> tuple[int, int]:
    """`adafruit_rgb_display` NUNCA swapea `self.width`/`self.height` según
    la rotación — se quedan siempre en las dimensiones nativas del panel
    (240x320 acá). Lo que SÍ hace `.image()` es rotar la imagen que le doy
    (`img.rotate(rotation, expand=True)`) y recién ahí validar el tamaño
    contra esas dimensiones nativas. Por eso el canvas que compongo tiene
    que tener las dimensiones INVERTIDAS cuando la rotación es 90/270 — así,
    después de que `.image()` la rote, encaja exacto. Sin esto: "Image must
    not exceed dimensions of display" (bug real, encontrado en la Pi). Con
    _ROTATION=0 (default nuevo) esto ni se activa — el canvas ya es
    width×height nativo, sin rotar nada."""
    assert _device is not None
    if _ROTATION in (90, 270):
        return _device.height, _device.width
    return _device.width, _device.height


def _center_text(draw, text: str, y: int, width: int, font, fill=INK) -> None:
    bbox = draw.textbbox((0, 0), text, font=font)
    x = (width - (bbox[2] - bbox[0])) // 2
    draw.text((x, y), text, font=font, fill=fill)


def _header(draw, width: int, title: str, *, color=INK) -> None:
    """Isotipo simplificado (un cuadrado ink — ya no hace falta un segundo
    color "accent" para que resalte, como sí hacía falta con texto claro
    sobre fondo oscuro) + wordmark + título de la pantalla actual."""
    lx, ly, size = 12, 10, 14
    draw.rounded_rectangle([lx, ly, lx + size, ly + size], radius=4, fill=INK)
    draw.text((lx + size + 8, ly), "QR Pagos", font=_font(12), fill=INK_DIM)
    _center_text(draw, title, 40, width, _font(19), color)


def _render(content: ContentFn) -> None:
    global _current_content
    _current_content = content


def _compose_and_push(dt: float) -> None:
    """Cualquier excepción acá se loguea y se ignora — un glitch de
    rendering nunca tiene que interrumpir el cobro. `dt` no se usa (no hay
    ninguna animación por frame — diseño estático a propósito, ver
    _draw_qr_screen) pero se deja en la firma porque run_render_loop() ya
    lo pasa."""
    try:
        from PIL import Image, ImageDraw

        assert _device is not None
        width, height = _content_size()

        base = Image.new("RGBA", (width, height), (*BG, 255))
        draw = ImageDraw.Draw(base)

        if _current_content is not None:
            _current_content(base, draw, width, height)

        _device.image(base.convert("RGB"))
    except Exception:
        logger.warning("error_dibujando_pantalla", exc_info=True)


def push_once() -> None:
    """Empuja `_current_content` a la pantalla real YA, sin esperar al loop
    de `run_render_loop()` — para procesos que llaman a un show_*() una
    sola vez y no tienen la máquina de estados de main.py corriendo (ver
    app/wifi_portal/, que vive en un proceso aparte a propósito). Sin esto,
    show_wifi_setup()/show_error() llamados desde ahí solo actualizan qué
    HABRÍA que dibujar — nada lo empuja de verdad al SPI, la pantalla se
    queda como estaba (encontrado real: hotspot y portal funcionando bien,
    pantalla sin cambiar nada)."""
    if not _hardware_ok:
        return
    _compose_and_push(0.0)


async def run_render_loop() -> None:
    """Arrancala desde main.py con asyncio.create_task — no hace nada si no
    hay pantalla real. Redibuja a DISPLAY_FPS, recompositando el halo/
    scanline de la pantalla de QR cada frame aunque el contenido (idle,
    countdown...) no haya cambiado, para que se sienta vivo."""
    import asyncio

    if not _hardware_ok:
        return

    interval = 1 / _FPS
    last = time.monotonic()
    while True:
        now = time.monotonic()
        _compose_and_push(now - last)
        last = now
        await asyncio.sleep(interval)


# La "vidriera" de este device — /d/{device_id} en checkout-web, estable
# para siempre (a diferencia de la checkout_url de una sesión, que es
# efímera y la arma api-core recién cuando alguien elige un plan). La fija
# main.py una sola vez al arrancar, apenas se conoce el device_id (ver
# _resolve_identity() ahí) — máquina autoasistida: siempre tiene que haber
# un QR escaneable en pantalla, nadie "activa" el dispositivo primero.
_storefront_url: str | None = None


def set_storefront_url(url: str) -> None:
    global _storefront_url
    _storefront_url = url


# False hasta que mqtt_client.py confirme la conexión real (ver
# set_online() y sus callers en _on_connect/_on_disconnect) — mejor
# arrancar mostrando OFFLINE que afirmar ONLINE sin haberlo confirmado.
_online = False


def set_online(online: bool) -> None:
    """La píldora ONLINE/OFFLINE de la pantalla de QR (ver _status_pill) —
    la llama mqtt_client.py en sus callbacks reales de connect/disconnect,
    así que refleja la conexión MQTT real, no un valor decorativo."""
    global _online
    _online = online


def _status_pill(draw, width: int, height: int) -> None:
    online = _online
    label = "ONLINE" if online else "OFFLINE"
    dot = ONLINE_DOT if online else OFFLINE_DOT
    pill_bg = PILL_BG_ON if online else PILL_BG_OFF
    pill_text = PILL_TEXT_ON if online else PILL_TEXT_OFF

    pill_h = 38
    y0, y1 = height - pill_h - 15, height - 15
    x0, x1 = 14, width - 14
    draw.rounded_rectangle([x0, y0, x1, y1], radius=pill_h // 2, fill=pill_bg)

    font = _font(12)
    label_w = draw.textbbox((0, 0), label, font=font)[2]
    dot_r = 4
    gap = 8
    start_x = (x0 + x1) // 2 - (dot_r * 2 + gap + label_w) // 2
    dot_cy = (y0 + y1) // 2

    draw.ellipse(
        [start_x, dot_cy - dot_r, start_x + dot_r * 2, dot_cy + dot_r], fill=dot
    )
    draw.text(
        (start_x + dot_r * 2 + gap, dot_cy - font.size // 2 - 1),
        label,
        font=font,
        fill=pill_text,
    )


def _draw_qr_screen(caption: str, url: str, draw, base, width: int, height: int) -> None:
    """Implementación real de "Pantalla QR 2.4" (diseño hecho en Claude
    Design) — barra de hora real arriba (la batería/señal del mockup era
    un artefacto de simular un teléfono; este device no tiene ninguna de
    las dos, así que no se replica), tarjeta del QR, y la píldora ONLINE/
    OFFLINE abajo. Estático a propósito — el halo/scanline animados del
    mockup original se probaron en la pantalla física real y se veían
    lentos/entrecortados a DISPLAY_FPS bajo, y el scanline en particular
    dejaba el QR con menos contraste ("opaco") al superponerse encima. El
    QR en sí es real y escaneable (librería `qrcode`) — el patrón del
    mockup original era decorativo, generado con una semilla fija, nunca
    pensado para escanearse."""
    time_str = time.strftime("%H:%M")
    draw.text((14, 10), time_str, font=_font(11), fill=INK_DIM)

    top = 32
    pill_h = 38
    caption_h = 22 if caption else 0
    avail_h = height - top - (pill_h + 23) - caption_h

    try:
        import qrcode

        qr_img = qrcode.make(url, border=1).convert("RGB")
        size = min(width - 64, avail_h - 26)
        qr_img = qr_img.resize((size, size))

        cx, cy = width // 2, top + avail_h // 2
        pad = 13
        card = [cx - size // 2 - pad, cy - size // 2 - pad, cx + size // 2 + pad, cy + size // 2 + pad]

        draw.rounded_rectangle(card, radius=18, fill=CARD_BG)
        base.paste(qr_img, (cx - size // 2, cy - size // 2))

        if caption:
            _center_text(draw, caption, card[3] + 10, width, _font(12), INK_DIM)
    except Exception:
        logger.warning("error_generando_qr_uso_texto", exc_info=True)
        _center_text(draw, "No se pudo generar el QR", top + 60, width, _font(13), DANGER)
        _center_text(draw, url[:32], top + 86, width, _font(10), INK_DIM)

    _status_pill(draw, width, height)


def show_idle() -> None:
    if _hardware_ok:
        if _storefront_url is None:
            # No debería pasar en producción (main.py lo fija antes de
            # arrancar la máquina de estados) — fallback defensivo nomás.
            def content(base, draw, width, height):
                _header(draw, width, "En espera")
                _center_text(draw, "Acercate para empezar", height - 34, width, _font(13), INK_DIM)
        else:
            def content(base, draw, width, height):
                _draw_qr_screen("", _storefront_url, draw, base, width, height)

        _render(content)
    else:
        msg = f" — {_storefront_url}" if _storefront_url else ""
        print(f"[pantalla] IDLE — esperando cliente{msg}")


def show_qr(checkout_url: str) -> None:
    if _hardware_ok:
        def content(base, draw, width, height):
            _draw_qr_screen("Escaneá para pagar", checkout_url, draw, base, width, height)

        _render(content)
    else:
        print(f"[pantalla] QR — escanear para pagar: {checkout_url}")


def _mmss(segundos: int) -> str:
    """Las sesiones reales duran minutos (ver state_machine.py — `valor` ya
    viene convertido a segundos ahí), así que un segundero crudo tipo
    "1800" es ilegible — mostrar minutos:segundos como cualquier timer."""
    minutos, segs = divmod(max(0, segundos), 60)
    return f"{minutos}:{segs:02d}"


def show_countdown(segundos_restantes: int, total_segundos: int | None = None) -> None:
    if _hardware_ok:
        def content(base, draw, width, height):
            _header(draw, width, "Activo", color=ACCENT)
            cx, cy, radius = width // 2, height // 2 + 20, 46

            if total_segundos:
                frac = max(0.0, min(1.0, segundos_restantes / total_segundos))
                draw.arc(
                    [cx - radius, cy - radius, cx + radius, cy + radius],
                    start=-90,
                    end=-90 + 360 * frac,
                    fill=ONLINE_DOT,
                    width=5,
                )
            else:
                draw.ellipse(
                    [cx - radius, cy - radius, cx + radius, cy + radius],
                    outline=ONLINE_DOT,
                    width=3,
                )

            _center_text(draw, _mmss(segundos_restantes), cy - 22, width, _font(34), INK)
            _center_text(draw, "restante", height - 30, width, _font(12), INK_DIM)

        _render(content)
    else:
        print(f"[pantalla] ACTIVO — {_mmss(segundos_restantes)} restante")


def show_error(mensaje: str) -> None:
    if _hardware_ok:
        def content(base, draw, width, height):
            _header(draw, width, "Error", color=DANGER)
            _center_text(draw, mensaje[:40], height // 2, width, _font(14), INK)

        _render(content)
    else:
        print(f"[pantalla] ERROR: {mensaje}")


def show_offline() -> None:
    if _hardware_ok:
        def content(base, draw, width, height):
            _header(draw, width, "Sin conexión", color=WARN)
            _center_text(draw, "reintentando...", height // 2, width, _font(13), INK_DIM)

        _render(content)
    else:
        print("[pantalla] SIN CONEXIÓN — reintentando...")


def show_suspendido() -> None:
    if _hardware_ok:
        def content(base, draw, width, height):
            _header(draw, width, "Servicio suspendido", color=DANGER)
            _center_text(draw, "Contactá al operador", height // 2, width, _font(13), INK_DIM)

        _render(content)
    else:
        print("[pantalla] SERVICIO SUSPENDIDO — contacte al operador")


def show_pairing_code(codigo: str) -> None:
    if _hardware_ok:
        def content(base, draw, width, height):
            _header(draw, width, "Vinculación", color=ACCENT)
            codigo_espaciado = " ".join(codigo)
            _center_text(draw, codigo_espaciado, height // 2 - 10, width, _font(30), INK)
            _center_text(
                draw, "Ingresá este código en el panel admin", height - 30, width, _font(11), INK_DIM
            )

        _render(content)
    else:
        print(f"[pantalla] CÓDIGO DE EMPAREJAMIENTO: {codigo}")
        print("[pantalla] Ingresá este código en el panel admin para vincular el dispositivo")


def show_wifi_setup(ssid: str, password: str, ip: str) -> None:
    """Instrucciones para conectarse al hotspot de configuración (ver
    app/wifi_portal/) — es la pantalla que ve el instalador antes de que el
    dispositivo tenga cualquier red. `ip` viene de nm.get_hotspot_ip() —
    NUNCA hardcodear acá: el método "shared" de NetworkManager (el que arma
    `nmcli device wifi hotspot`) asigna 10.42.0.1 por default, no el
    192.168.4.1 de los tutoriales clásicos de hostapd+dnsmasq a mano, y esa
    diferencia dejó el portal real arrancando bien pero con una URL en
    pantalla que no respondía nada (encontrado en la primera prueba real)."""
    if _hardware_ok:
        def content(base, draw, width, height):
            _header(draw, width, "Configurar WiFi")
            _center_text(draw, "Conectate a la red:", 66, width, _font(12), INK_DIM)
            _center_text(draw, ssid, 84, width, _font(17), ACCENT)
            _center_text(draw, f"Contraseña: {password}", 112, width, _font(12), INK)
            _center_text(draw, "Después abrí en el navegador:", height - 56, width, _font(11), INK_DIM)
            _center_text(draw, f"http://{ip}", height - 36, width, _font(15), INK)

        _render(content)
    else:
        print(f"[pantalla] CONFIGURAR WIFI — red: {ssid} / contraseña: {password}")
        print(f"[pantalla] Abrí http://{ip} en el navegador para terminar")
