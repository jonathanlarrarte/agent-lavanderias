"""Relés (uno por canal) y botones físicos.

ACTUATOR_DRIVER=gpio usa gpiozero con el backend lgpio (validado en la Pi
real); cualquier otro valor imprime a consola (simulador).

El relé es el interruptor de marcha de la máquina: queda ACTIVADO durante
todo el ciclo pagado y se apaga al terminar (spec §3.2). Polaridad normal
(active_high=True, default de gpiozero) — confirmada con el módulo real.

Los botones usan el pull-up interno: un botón sin cablear nunca se
"presiona", así que con 1 sola máquina no hace falta hacer nada.
"""

import os
from collections.abc import Callable

import structlog
from dotenv import load_dotenv

load_dotenv()
logger = structlog.get_logger()

ACTUATOR_DRIVER = os.environ.get("ACTUATOR_DRIVER", "console")


class Reles:
    def __init__(self, pines: list[int]) -> None:
        self._pines = pines
        self._salidas: dict[int, object] = {}
        self._hardware = False
        if ACTUATOR_DRIVER != "gpio":
            return
        try:
            from gpiozero import OutputDevice

            for canal, pin in enumerate(pines, start=1):
                # initial_value=False: al arrancar (o reiniciar) el relé
                # siempre queda apagado — nunca arranca una máquina sola.
                self._salidas[canal] = OutputDevice(pin, initial_value=False)
            self._hardware = True
            logger.info("reles_gpio_listos", pines=pines)
        except Exception:
            logger.warning("reles_gpio_no_disponibles_uso_consola", exc_info=True)

    def encender(self, canal: int) -> None:
        logger.info("rele_encendido", canal=canal, pin=self._pines[canal - 1])
        if self._hardware:
            self._salidas[canal].on()  # type: ignore[attr-defined]
        else:
            print(f"[rele] canal {canal} ENCENDIDO")

    def apagar(self, canal: int) -> None:
        logger.info("rele_apagado", canal=canal, pin=self._pines[canal - 1])
        if self._hardware:
            self._salidas[canal].off()  # type: ignore[attr-defined]
        else:
            print(f"[rele] canal {canal} APAGADO")

    def apagar_todos(self) -> None:
        for canal in self._salidas:
            self.apagar(canal)


class Botones:
    """Un botón por canal. `al_presionar(canal)` se llama desde el hilo de
    gpiozero: quien lo use tiene que pasarlo al loop de asyncio con
    loop.call_soon_threadsafe (ver main.py)."""

    def __init__(self, pines: list[int], al_presionar: Callable[[int], None]) -> None:
        self._botones: list[object] = []
        if ACTUATOR_DRIVER != "gpio":
            return
        try:
            from gpiozero import Button

            for canal, pin in enumerate(pines, start=1):
                # bounce_time: los pulsadores mecánicos rebotan unos ms.
                boton = Button(pin, pull_up=True, bounce_time=0.08)
                boton.when_pressed = lambda c=canal: al_presionar(c)
                self._botones.append(boton)
            logger.info("botones_gpio_listos", pines=pines)
        except Exception:
            logger.warning("botones_gpio_no_disponibles", exc_info=True)
