"""No es parte del firmware — script de desarrollo para generar capturas
PNG de cada pantalla sin hardware real, simulando el objeto `_device` de
adafruit_rgb_display (solo expone .width/.height/.image()). Uso:
    uv run python scripts/render_preview.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from PIL import Image

from app import display

OUT_DIR = Path(__file__).parent / "preview_out"
OUT_DIR.mkdir(exist_ok=True)


class FakeDevice:
    """Replica width/height/rotation/image() de adafruit_rgb_display.rgb.Display
    de verdad (incluida la validación de tamaño) — una versión más simple
    que no rotara/validara como la real no hubiera agarrado el bug real de
    "Image must not exceed dimensions of display" que sí apareció en la Pi."""

    # Dimensiones NATIVAS del panel (lo que pasa display.py al constructor),
    # no las post-rotación — adafruit_rgb_display nunca las swapea solo.
    # rotation se lee de display._ROTATION (no hardcodeado) para que este
    # preview siempre coincida con DISPLAY_ROTATION real, sin importar cuál
    # sea el default del momento.
    width = 240
    height = 320
    rotation = display._ROTATION

    def __init__(self, name: str):
        self.name = name

    def image(self, img: Image.Image) -> None:
        # Guardamos el PNG antes de rotar (como lo vería una persona mirando
        # el panel ya montado en horizontal) pero igual replicamos la
        # rotación + validación real para no perder la detección del bug.
        img.save(OUT_DIR / f"{self.name}.png")
        rotated = img.rotate(self.rotation, expand=True) if self.rotation != 0 else img
        if rotated.width > self.width or rotated.height > self.height:
            raise ValueError(f"Image must not exceed dimensions of display ({self.width}x{self.height}).")


display._hardware_ok = True
display.set_storefront_url("http://mock-checkout.local/d/6be00700-7fdd-4a8f-ad58-ea3490c4144e")
display.set_online(True)

screens = [
    ("idle", lambda: display.show_idle()),
    ("qr", lambda: display.show_qr("https://mock-mp.local/sandbox/checkout/abc123")),
    ("countdown", lambda: display.show_countdown(7, 15)),
    ("error", lambda: display.show_error("no se pudo activar el relé")),
    ("offline", lambda: display.show_offline()),
    ("suspendido", lambda: display.show_suspendido()),
    ("pairing", lambda: display.show_pairing_code("482913")),
    ("wifi_setup", lambda: display.show_wifi_setup("QR-Setup-9F3A", "qrpagos1234", "10.42.0.1")),
]

for name, show_fn in screens:
    display._device = FakeDevice(name)
    show_fn()
    display._compose_and_push(0.4)
    print(f"  {name}.png")

print(f"Listo — ver {OUT_DIR}")
