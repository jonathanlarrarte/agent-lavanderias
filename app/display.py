"""Pantalla del dispositivo (ILI9341 2,4", 240x320 vertical).

DISPLAY_DRIVER=ili9341 dibuja en la pantalla real (SPI desde userspace con
adafruit-circuitpython-rgb-display; NO instalar a la vez el dtoverlay
tft9341 de goodtft, pelean por el mismo SPI). Cualquier otro valor imprime
a consola (simulador).

Ahorro de CPU: los show_*() solo guardan QUÉ dibujar; run_render_loop()
redibuja únicamente cuando algo cambió, y durante un ciclo cada 15 s para
mover la cuenta regresiva. Nada de animaciones ni redibujado continuo (la
versión anterior redibujaba 2,5 veces por segundo y regeneraba el QR en
cada cuadro). El QR se genera una sola vez por URL.

Procesos sin el loop (app/wifi_portal) llaman push_once() tras un show_*().
"""

import asyncio
import functools
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field

import structlog
from dotenv import load_dotenv

load_dotenv()
logger = structlog.get_logger()

DISPLAY_DRIVER = os.environ.get("DISPLAY_DRIVER", "console")

# Pines confirmados contra el módulo real (LCDWIKI MPI2411): DC=GPIO22,
# RST=GPIO27, CS=CE0.
_DC_PIN = os.environ.get("DISPLAY_DC_PIN", "D22")
_RST_PIN = os.environ.get("DISPLAY_RST_PIN", "D27")
_CS_PIN = os.environ.get("DISPLAY_CS_PIN", "CE0")
_BAUDRATE = int(os.environ.get("DISPLAY_BAUDRATE", "24000000"))
_ROTATION = int(os.environ.get("DISPLAY_ROTATION", "0"))

# Paleta SpinPay (misma que la app y el panel).
NAVY = (14, 42, 59)
NAVY_2 = (22, 59, 80)
BLANCO = (255, 255, 255)
TEXTO_SUAVE = (201, 230, 238)
TENUE = (143, 179, 194)
CIAN = (59, 208, 227)
CIAN_2 = (31, 182, 201)
CORAL = (255, 122, 89)
VERDE = (34, 176, 125)
AMBAR = (242, 177, 52)
ROJO = (217, 45, 32)

_FONT_PATHS = {
    True: [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    ],
    False: [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    ],
}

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


@functools.lru_cache(maxsize=16)
def _font(size: int, negrita: bool = True):
    from PIL import ImageFont

    for path in _FONT_PATHS[negrita]:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default()


@functools.lru_cache(maxsize=4)
def _qr(url: str, lado: int):
    import qrcode

    img = qrcode.make(url, border=1, error_correction=qrcode.constants.ERROR_CORRECT_M)
    return img.convert("RGB").resize((lado, lado))


def _tamano() -> tuple[int, int]:
    assert _device is not None
    if _ROTATION in (90, 270):
        return _device.height, _device.width
    return _device.width, _device.height


# --------------------------------------------------------------- estado

ContentFn = Callable[[object, object, int, int], None]
_contenido: ContentFn | None = None
_refresco: float | None = None  # segundos entre redibujos; None = solo al cambiar
_cambio: asyncio.Event | None = None
_online = False


def _render(content: ContentFn, refresco: float | None = None) -> None:
    global _contenido, _refresco
    _contenido = content
    _refresco = refresco
    if _cambio is not None:
        _cambio.set()


def set_online(online: bool) -> None:
    global _online
    if online != _online:
        _online = online
        if _cambio is not None:
            _cambio.set()


def _componer_y_enviar() -> None:
    try:
        from PIL import Image, ImageDraw

        ancho, alto = _tamano()
        base = Image.new("RGB", (ancho, alto), NAVY)
        draw = ImageDraw.Draw(base)
        if _contenido is not None:
            _contenido(base, draw, ancho, alto)
        _device.image(base)  # type: ignore[union-attr]
    except Exception:
        logger.warning("error_dibujando_pantalla", exc_info=True)


def push_once() -> None:
    if _hardware_ok:
        _componer_y_enviar()


async def run_render_loop() -> None:
    global _cambio
    _cambio = asyncio.Event()
    if not _hardware_ok:
        return
    while True:
        _cambio.clear()
        _componer_y_enviar()
        try:
            await asyncio.wait_for(_cambio.wait(), timeout=_refresco)
        except TimeoutError:
            pass


# --------------------------------------------------------------- dibujo


def _partir(draw, texto: str, font, max_w: int) -> list[str]:
    """Parte `texto` en líneas que entran en `max_w` píxeles."""
    lineas: list[str] = []
    actual = ""
    for palabra in texto.split():
        prueba = f"{actual} {palabra}".strip()
        if draw.textbbox((0, 0), prueba, font=font)[2] <= max_w or not actual:
            actual = prueba
        else:
            lineas.append(actual)
            actual = palabra
    if actual:
        lineas.append(actual)
    return lineas


def _centrado(draw, texto: str, y: int, ancho: int, font, fill=BLANCO) -> None:
    w = draw.textbbox((0, 0), texto, font=font)[2]
    draw.text(((ancho - w) // 2, y), texto, font=font, fill=fill)


def _recortar(draw, texto: str, font, max_w: int) -> str:
    if draw.textbbox((0, 0), texto, font=font)[2] <= max_w:
        return texto
    while texto and draw.textbbox((0, 0), texto + "…", font=font)[2] > max_w:
        texto = texto[:-1]
    return texto + "…"


def _icono(draw, x: int, y: int, s: int, tipo: str) -> None:
    """Lavadora (agua cian) o secadora (calor coral), s = ancho en px."""
    acento = CORAL if tipo == "secadora" else CIAN
    h = int(s * 1.15)
    draw.rounded_rectangle([x, y, x + s, y + h], radius=max(3, s // 6), fill=BLANCO)
    draw.line([x + 2, y + h * 0.24, x + s - 2, y + h * 0.24], fill=(213, 227, 233), width=1)
    r = s * 0.06
    draw.ellipse([x + s * 0.14 - r, y + h * 0.12 - r, x + s * 0.14 + r, y + h * 0.12 + r], fill=acento)
    cx, cy, rr = x + s / 2, y + h * 0.62, s * 0.3
    draw.ellipse([cx - rr, cy - rr, cx + rr, cy + rr], fill=NAVY)
    ri = rr * 0.72
    draw.ellipse([cx - ri, cy - ri, cx + ri, cy + ri], fill=NAVY_2)
    if tipo == "secadora":
        for k in (-1, 0, 1):
            xx = cx + k * ri * 0.45
            draw.line([xx, cy - ri * 0.45, xx, cy + ri * 0.45], fill=acento, width=max(1, s // 14))
    else:
        draw.chord([cx - ri, cy - ri, cx + ri, cy + ri], 0, 180, fill=acento)


def _barra_superior(draw, ancho: int) -> None:
    draw.rounded_rectangle([12, 10, 30, 28], radius=5, fill=CIAN_2)
    draw.ellipse([16, 14, 26, 24], outline=NAVY, width=2)
    draw.text((37, 10), "SpinPay", font=_font(15), fill=BLANCO)
    color = VERDE if _online else CORAL
    texto = "En línea" if _online else "Sin conexión"
    f = _font(11, False)
    w = draw.textbbox((0, 0), texto, font=f)[2]
    draw.text((ancho - 12 - w, 13), texto, font=f, fill=TEXTO_SUAVE)
    draw.ellipse([ancho - 22 - w, 15, ancho - 15 - w, 22], fill=color)


@dataclass
class Pestana:
    canal: int
    tipo: str
    nombre: str
    estado: str  # "Libre" o "Fuera de servicio" (si no hay ciclo)
    fin_monotonic: float | None = None  # con ciclo: los minutos se calculan al dibujar
    total_seg: float = 0.0  # duración del ciclo, para la barra de progreso


def _texto_estado(p: "Pestana") -> str:
    if p.fin_monotonic is None:
        return p.estado
    return f"{max(1, round((p.fin_monotonic - time.monotonic()) / 60))} min"


def _refresco_de(pestanas: list["Pestana"]) -> float | None:
    return 15 if any(p.fin_monotonic for p in pestanas) else None


ALTO_PESTANAS = 70  # alto del bloque de estados con 2 máquinas


def _pestanas(draw, ancho: int, alto: int, pestanas: list[Pestana]) -> None:
    """Con 2 máquinas: abajo el estado de cada una. Si una está en uso, sus
    minutos van grandes con barra de progreso (no se eligen aquí: la app
    pregunta lavar o secar al escanear el QR)."""
    if len(pestanas) < 2:
        return
    y0, y1 = alto - ALTO_PESTANAS, alto - 6
    w = (ancho - 30) // 2
    for i, p in enumerate(pestanas):
        x0 = 10 + i * (w + 10)
        seca = p.tipo == "secadora"
        en_uso = p.fin_monotonic is not None
        color = CORAL if seca else CIAN_2
        draw.rounded_rectangle([x0, y0, x0 + w, y1], radius=12, fill=color if en_uso else NAVY_2)
        _icono(draw, x0 + 6, y0 + 7, 22, p.tipo)
        draw.text((x0 + 33, y0 + 9), "Secadora" if seca else "Lavadora", font=_font(12), fill=BLANCO)
        if en_uso:
            restante = max(0.0, p.fin_monotonic - time.monotonic())
            mins = max(1, int(restante // 60) + (1 if restante % 60 else 0))
            draw.text((x0 + 8, y0 + 31), f"{mins} min", font=_font(18), fill=BLANCO)
            frac = 1 - restante / p.total_seg if p.total_seg else 0
            bx0, bx1, by = x0 + 8, x0 + w - 8, y1 - 9
            draw.rounded_rectangle([bx0, by, bx1, by + 4], radius=2, fill=NAVY)
            draw.rounded_rectangle([bx0, by, bx0 + max(4, int((bx1 - bx0) * frac)), by + 4], radius=2, fill=BLANCO)
        else:
            libre = p.estado == "Libre"
            draw.ellipse([x0 + 9, y0 + 39, x0 + 17, y0 + 47], fill=VERDE if libre else AMBAR)
            draw.text((x0 + 22, y0 + 35), p.estado if libre else "No disponible", font=_font(13, False), fill=TEXTO_SUAVE)


def _centrado_en(draw, texto: str, x0: int, x1: int, y: int, font, fill) -> None:
    w = draw.textbbox((0, 0), texto, font=font)[2]
    draw.text((x0 + (x1 - x0 - w) // 2, y), texto, font=font, fill=fill)


def _cabecera_maquina(draw, ancho: int, tipo: str, nombre: str, sub: str) -> None:
    _icono(draw, 14, 42, 26, tipo)
    draw.text((50, 42), _recortar(draw, nombre, _font(16), ancho - 64), font=_font(16), fill=BLANCO)
    draw.text((50, 62), sub, font=_font(11, False), fill=TEXTO_SUAVE)


# --------------------------------------------------------------- pantallas


@dataclass
class Vista:
    canal: int
    tipo: str
    nombre: str
    codigo: str | None
    url: str
    pestanas: list[Pestana] = field(default_factory=list)
    sede: str | None = None  # ej. "Sede 2": va en el subtítulo


def show_maquina(v: Vista) -> None:
    """Máquina libre: QR que abre la app en /m/{device_id}."""
    if not _hardware_ok:
        estados = " | ".join(f"{p.tipo} {_texto_estado(p)}" for p in v.pestanas) if len(v.pestanas) > 1 else ""
        print(f"[pantalla] canal {v.canal} LIBRE ({v.tipo}: {v.nombre}) — QR {v.url}" + (f" — {estados}" if estados else ""))
        return

    def content(base, draw, ancho, alto):
        _barra_superior(draw, ancho)
        if len(v.pestanas) > 1:
            sub = f"{v.sede} · escanea, elige y paga" if v.sede else "Escanea, elige y paga en la app"
            _cabecera_maquina(draw, ancho, v.tipo, "Lavar o secar", _recortar(draw, sub, _font(11, False), ancho - 64))
        else:
            sub = f"{v.sede} · escanea y paga en la app" if v.sede else "Escanea y paga desde la app"
            _cabecera_maquina(draw, ancho, v.tipo, v.nombre, _recortar(draw, sub, _font(11, False), ancho - 64))
        abajo = ALTO_PESTANAS + 8 if len(v.pestanas) > 1 else 30
        lado = min(ancho - 64, alto - 92 - abajo - 22)
        x, y = (ancho - lado) // 2, 92
        draw.rounded_rectangle([x - 10, y - 10, x + lado + 10, y + lado + 10], radius=16, fill=BLANCO)
        base.paste(_qr(v.url, lado), (x, y))
        if v.codigo:
            _centrado(draw, f"Código {v.codigo}", y + lado + 16, ancho, _font(12), TEXTO_SUAVE)
        _pestanas(draw, ancho, alto, v.pestanas)

    _render(content, refresco=_refresco_de(v.pestanas))


def show_ciclo(v: Vista, fin_monotonic: float, total_seg: float, fin_reloj: str) -> None:
    """Ciclo en curso: anillo de progreso y minutos restantes."""
    if not _hardware_ok:
        print(f"[pantalla] canal {v.canal} EN USO — {total_seg / 60:.0f} min, termina {fin_reloj}")
        return

    def content(base, draw, ancho, alto):
        _barra_superior(draw, ancho)
        seca = v.tipo == "secadora"
        _cabecera_maquina(draw, ancho, v.tipo, v.nombre, "Secando" if seca else "Lavando")
        restante = max(0.0, fin_monotonic - time.monotonic())
        frac = 1 - restante / total_seg if total_seg else 1
        cx, cy, r = ancho // 2, 160, 62
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=NAVY_2, width=9)
        draw.arc(
            [cx - r, cy - r, cx + r, cy + r], -90, -90 + 360 * frac, fill=CORAL if seca else CIAN, width=9
        )
        mins = max(1, int(restante // 60) + (1 if restante % 60 else 0)) if restante else 0
        _centrado(draw, str(mins), cy - 30, ancho, _font(40), BLANCO)
        _centrado(draw, "min" if mins != 1 else "minuto", cy + 14, ancho, _font(12, False), TEXTO_SUAVE)
        _centrado(draw, f"Termina a las {fin_reloj}", cy + r + 14, ancho, _font(12, False), TEXTO_SUAVE)
        _pestanas(draw, ancho, alto, v.pestanas)

    _render(content, refresco=15)


def show_fuera_de_servicio(v: Vista, motivo: str) -> None:
    if not _hardware_ok:
        print(f"[pantalla] canal {v.canal} FUERA DE SERVICIO — {motivo}")
        return

    def content(base, draw, ancho, alto):
        _barra_superior(draw, ancho)
        _cabecera_maquina(draw, ancho, v.tipo, v.nombre, "No disponible")
        _centrado(draw, "Fuera de servicio", 140, ancho, _font(18), AMBAR)
        _centrado(draw, motivo, 168, ancho, _font(12, False), TEXTO_SUAVE)
        _pestanas(draw, ancho, alto, v.pestanas)

    _render(content, refresco=_refresco_de(v.pestanas))


def show_inicio(mensaje: str) -> None:
    if not _hardware_ok:
        print(f"[pantalla] {mensaje}")
        return

    def content(base, draw, ancho, alto):
        _barra_superior(draw, ancho)
        _icono(draw, ancho // 2 - 30, 100, 60, "lavadora")
        _centrado(draw, mensaje, 190, ancho, _font(14), BLANCO)

    _render(content)


def show_pairing_code(codigo: str) -> None:
    if not _hardware_ok:
        print(f"[pantalla] VINCULAR — código {codigo}")
        return

    def content(base, draw, ancho, alto):
        _barra_superior(draw, ancho)
        _centrado(draw, "Vincular dispositivo", 60, ancho, _font(16), BLANCO)
        draw.rounded_rectangle([20, 110, ancho - 20, 180], radius=16, fill=BLANCO)
        _centrado(draw, " ".join(codigo), 128, ancho, _font(30), NAVY)
        _centrado(draw, "Panel → Dispositivos → Vincular", 205, ancho, _font(11, False), TEXTO_SUAVE)
        _centrado(draw, "El código vence en 15 minutos", 225, ancho, _font(11, False), TENUE)

    _render(content)


def show_error(mensaje: str) -> None:
    if not _hardware_ok:
        print(f"[pantalla] ERROR: {mensaje}")
        return

    def content(base, draw, ancho, alto):
        _barra_superior(draw, ancho)
        _centrado(draw, "Error", 120, ancho, _font(18), ROJO)
        for k, linea in enumerate(_partir(draw, mensaje, _font(12, False), ancho - 24)[:5]):
            _centrado(draw, linea, 150 + k * 18, ancho, _font(12, False), BLANCO)

    _render(content)


def show_wifi_setup(ssid: str, password: str, ip: str, aviso: str | None = None) -> None:
    """Pantalla del portal de WiFi (app/wifi_portal, proceso aparte). `aviso`:
    por qué falló el último intento (ej. clave incorrecta), en rojo."""
    if not _hardware_ok:
        print(f"[pantalla] CONFIGURAR WIFI — red: {ssid} / contraseña: {password} / http://{ip}" + (f" — AVISO: {aviso}" if aviso else ""))
        return

    def content(base, draw, ancho, alto):
        _barra_superior(draw, ancho)
        _centrado(draw, "Configurar WiFi", 56, ancho, _font(17), BLANCO)
        _centrado(draw, "Conéctate a la red:", 96, ancho, _font(12, False), TEXTO_SUAVE)
        _centrado(draw, ssid, 116, ancho, _font(17), CIAN)
        _centrado(draw, f"Contraseña: {password}", 146, ancho, _font(12), BLANCO)
        if aviso:
            for k, linea in enumerate(_partir(draw, aviso, _font(11, False), ancho - 24)[:4]):
                _centrado(draw, linea, 176 + k * 16, ancho, _font(11, False), CORAL)
        _centrado(draw, "Luego abre en el navegador:", alto - 70, ancho, _font(11, False), TEXTO_SUAVE)
        _centrado(draw, f"http://{ip}", alto - 50, ancho, _font(15), BLANCO)

    _render(content)
