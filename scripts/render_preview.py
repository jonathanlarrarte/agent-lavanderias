"""Dibuja las pantallas a PNG sin hardware: uv run python scripts/render_preview.py salida/"""

import sys
import time
from pathlib import Path

from app import display

salida = Path(sys.argv[1] if len(sys.argv) > 1 else "preview")
salida.mkdir(parents=True, exist_ok=True)


class _Falsa:
    width, height = 240, 320
    ultima = None

    def image(self, img):
        self.ultima = img


falsa = _Falsa()
display._device = falsa
display._hardware_ok = True

url = "https://spinpay.unyrealsoftapp.com/m/0b2e4ae5-635a-436b-906a-529d28f642de"
p1 = display.Pestana(1, "lavadora", "Lavadora Torre 1", "Libre", True)
p2 = display.Pestana(2, "secadora", "Secadora Torre 1", "", False, fin_monotonic=time.monotonic() + 23 * 60)
pantallas = {
    "1-una-maquina": lambda: display.show_maquina(
        display.Vista(1, "lavadora", "Lavadora Torre 1", "LV-0001", url)
    ),
    "2-dos-maquinas": lambda: display.show_maquina(
        display.Vista(1, "lavadora", "Lavadora Torre 1", "LV-0001", url, [p1, p2])
    ),
    "3-ciclo": lambda: display.show_ciclo(
        display.Vista(
            2,
            "secadora",
            "Secadora Torre 1",
            "SC-0002",
            url,
            [
                display.Pestana(1, "lavadora", "Lavadora Torre 1", "Libre", False),
                display.Pestana(2, "secadora", "Secadora Torre 1", "", True, time.monotonic() + 23 * 60),
            ],
        ),
        time.monotonic() + 23 * 60,
        40 * 60,
        "14:35",
    ),
    "4-vincular": lambda: display.show_pairing_code("482913", 2, 2),
    "5-fuera-servicio": lambda: display.show_fuera_de_servicio(
        display.Vista(1, "lavadora", "Lavadora Torre 1", "LV-0001", url), "Desactivada por el administrador"
    ),
    "6-wifi": lambda: display.show_wifi_setup("SpinPay-Setup-1A2B", "spinpay1234", "10.42.0.1"),
}
display.set_online(True)
for nombre, fn in pantallas.items():
    fn()
    display.push_once()
    falsa.ultima.save(salida / f"{nombre}.png")
    print("ok", nombre)
