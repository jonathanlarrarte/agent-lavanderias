"""Control del actuador (docs §1.1-1.2). Dos backends, elegidos por
ACTUATOR_DRIVER (mismo criterio que display.py — ver ahí el porqué del
fallback silencioso):

- "console" (default): imprime a stdout.
- "gpio": GPIO real vía `gpiozero` — un único relé, en un único pin
  (PULSE_PIN), que simula la línea de "coin-in"/crédito que espera
  CUALQUIER máquina coin-op (silla de masaje, garra, lo que sea). No hay
  forma de saber de antemano a qué tipo de máquina se va a conectar un
  dispositivo dado — el wiring físico siempre es el mismo: un relé, sus
  dos cables a lo que la máquina use como entrada de crédito. Es
  state_machine.py el que decide CUÁNTOS pulsos mandar según la
  modalidad, no este módulo (ver _run_active_session ahí)."""

import asyncio
import os

import structlog
from dotenv import load_dotenv

# No asumir que ya se cargó .env — depende del orden de imports de quien
# use este módulo. Hoy funciona por casualidad (state_machine.py importa
# actuators después de que app.config ya cargó el .env), pero es frágil —
# ver el mismo comentario en display.py, donde SÍ se manifestó el bug real.
load_dotenv()

logger = structlog.get_logger()

ACTUATOR_DRIVER = os.environ.get("ACTUATOR_DRIVER", "console")

# GPIO6 (pin físico 31) — a propósito FUERA del rango 1-26 que tapa
# físicamente el HAT de la pantalla (2.4" LCDWIKI, ver README): aunque
# electricamente esa pantalla solo usa 6 pines de esos 26 (DC/RST/CS/SPI),
# el resto queda inaccesible para un jumper — la placa los cubre a todos
# por igual. Los pines 27 en adelante sobresalen del borde de la pantalla y
# quedan libres de verdad. Antes este pin era GPIO23 (dentro del rango
# tapado) — nunca se hubiera podido cablear el relé ahí sin desarmar nada.
_PULSE_PIN = int(os.environ.get("PULSE_PIN", "6"))
_PULSE_SEG = float(os.environ.get("PULSE_SEG", "0.1"))
_PULSE_GAP_SEG = float(os.environ.get("PULSE_GAP_SEG", "0.1"))

_pulse_out = None


def _try_init_hardware() -> bool:
    global _pulse_out
    try:
        from gpiozero import OutputDevice

        # Probado real en una Pi: un módulo de relé físico quedaba siempre
        # activado apenas tenía alimentación, sin importar IN (ni el pin, ni
        # el backend de GPIO, ni la polaridad cambiaban eso — forzar el pin a
        # 0 y a 1 directo desde el kernel, sin Python de por medio, tampoco
        # lo movía) — diagnosticado como módulo defectuoso, no un problema de
        # polaridad. Default de gpiozero (active_high=True) a propósito:
        # no hay que asumir "activo en bajo" para el próximo módulo sin
        # evidencia real de que ese específico lo sea.
        _pulse_out = OutputDevice(_PULSE_PIN, initial_value=False)
        logger.info("actuador_gpio_inicializado", pulse_pin=_PULSE_PIN)
        return True
    except Exception:
        logger.warning("actuador_gpio_no_disponible_uso_consola", exc_info=True)
        return False


_hardware_ok = ACTUATOR_DRIVER == "gpio" and _try_init_hardware()


async def emit_pulses(
    cantidad: int, *, pulso_ms: int | None = None, pulso_gap_ms: int | None = None
) -> None:
    """`async` a propósito: en hardware real cada pulso necesita una
    duración mínima real para que la placa de la máquina lo detecte — un
    `time.sleep()` acá bloquearía el loop de asyncio (heartbeat, MQTT)
    mientras dura. `asyncio.sleep()` no lo bloquea.

    `pulso_ms`/`pulso_gap_ms` (en milisegundos, no segundos — así llegan de
    api-core, ver payload MQTT en state_machine.py) pisan el default local
    (`PULSE_SEG`/`PULSE_GAP_SEG` de este .env) SOLO para esta llamada —
    pensado para que cada dispositivo pueda tener su propio timing
    configurado desde el panel (distintas máquinas físicas toleran pulsos
    distintos), sin tener que tocar el .env de la Pi para cambiarlo."""
    pulse_seg = pulso_ms / 1000 if pulso_ms is not None else _PULSE_SEG
    gap_seg = pulso_gap_ms / 1000 if pulso_gap_ms is not None else _PULSE_GAP_SEG

    # Única confirmación real de que el relé se activó — antes no había
    # ningún log para el camino GPIO (a diferencia del print de consola),
    # así que no había forma de verificar por journalctl si el pulso pasó
    # de verdad o el código se quedó en otro lado antes de llegar acá.
    logger.info(
        "pulso_emitido", cantidad=cantidad, pulso_seg=pulse_seg, gap_seg=gap_seg, hardware=_hardware_ok
    )

    if not _hardware_ok:
        print(f"[actuador] emitiendo {cantidad} pulso(s) de crédito ({pulse_seg}s/{gap_seg}s)")
        # Mismo tiempo total que tomaría en hardware real — para que el
        # simulador siga representando cuánto tarda la mecánica de verdad.
        await asyncio.sleep(cantidad * (pulse_seg + gap_seg))
        return

    assert _pulse_out is not None
    for _ in range(cantidad):
        _pulse_out.on()
        await asyncio.sleep(pulse_seg)
        _pulse_out.off()
        await asyncio.sleep(gap_seg)
