"""Portal cautivo de configuración de WiFi. Se sirve en `app/wifi_portal/__main__.py`
mientras el dispositivo está en modo hotspot (sin ninguna red conocida
disponible) — página única, mismo lenguaje visual que panel-admin (fondo
oscuro, glass cards, paleta purple/cyan) para que se sienta parte de la
misma marca.

No hay detección de portal cautivo específica por SO (eso necesitaría
DNS/iptables a medida — riesgo de romper networking en algo que no se pudo
probar en hardware real). El catch-all de abajo sirve el mismo formulario
en cualquier ruta, para que si el SO SÍ abre el navegador solo, caiga en la
página correcta sea cual sea la URL que haya pedido — pero el camino
garantizado es que el instructivo en la pantalla del dispositivo (ver
display.show_wifi_setup) le diga a la persona qué IP abrir a mano — la real
que devuelve nm.get_hotspot_ip(), no un valor fijo (ver docstring de esa
función para el porqué).

Importante sobre /connect: `wlan0` es la MISMA interfaz que sirve el
hotspot Y la que se reconecta a la red real — es un chip de una sola
antena (Zero 2W), no hay forma de tener las dos cosas a la vez. Apenas
nmcli empieza a asociarse a la red de destino, lo más probable es que el
hotspot caiga ANTES de que el celular reciba cualquier respuesta — así
que esta vista nunca promete un "Conectado ✓" (no hay forma de garantizar
que esa página llegue), solo confirma que el intento arrancó. La
confirmación real de si quedó conectado vive en la pantalla física del
dispositivo (display.show_error si falla; si funciona, wifi-portal
termina solo y arranca spinpay-agent, que muestra su propia pantalla)."""

import asyncio
import html

import structlog
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse

from app.wifi_portal import nm

logger = structlog.get_logger()

app = FastAPI(title="Configurar WiFi — SpinPay")
app.state.ultimo_uso = 0.0  # monotonic del último request (ver __main__)


@app.middleware("http")
async def _marcar_uso(request: Request, call_next):
    import time

    app.state.ultimo_uso = time.monotonic()
    return await call_next(request)

_STYLE = """
  body { margin:0; min-height:100vh; display:flex; align-items:center; justify-content:center;
         font-family:-apple-system,system-ui,'Segoe UI',sans-serif; background:#0a0b14; color:#eceafc; }
  .card { background:rgba(255,255,255,0.05); border:1px solid rgba(255,255,255,0.1);
          border-radius:18px; padding:28px; width:320px; box-shadow:0 10px 30px rgba(0,0,0,0.4); }
  .brand { display:flex; align-items:center; gap:10px; margin-bottom:20px; }
  .logo { width:26px; height:26px; border-radius:8px;
          background:linear-gradient(135deg,#a78bfa,#38bdf8); box-shadow:0 0 16px rgba(167,139,250,0.5); }
  h1 { font-size:17px; margin:0 0 4px; }
  p.sub { color:rgba(236,234,252,0.55); font-size:13px; margin:0 0 20px; line-height:1.4; }
  label { display:block; font-size:12.5px; margin-bottom:6px; color:rgba(236,234,252,0.6); }
  select, input { width:100%; box-sizing:border-box; padding:10px 12px; margin-bottom:16px;
          border-radius:10px; border:1px solid rgba(255,255,255,0.12); background:rgba(255,255,255,0.05);
          color:#eceafc; font-size:14px; }
  select:focus, input:focus { outline:none; border-color:#a78bfa; }
  button { width:100%; padding:12px; border-radius:10px; border:1px solid rgba(167,139,250,0.4);
           background:rgba(167,139,250,0.15); color:#a78bfa; font-weight:600; font-size:14px;
           cursor:pointer; }
  button:hover { background:rgba(167,139,250,0.25); }
  .error { color:#f87171; font-size:13px; margin:-8px 0 16px; }
  .ok h1 { color:#a78bfa; }
"""


def _page(networks: list[str], error: str | None = None) -> str:
    # Escapado: el nombre de una red vecina lo elige cualquiera y no puede
    # inyectar HTML/JS en el formulario.
    options = "".join(
        f'<option value="{html.escape(ssid, quote=True)}">{html.escape(ssid)}</option>' for ssid in networks
    )
    error_html = f'<p class="error">{html.escape(error)}</p>' if error else ""
    return f"""<!doctype html>
<html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Configurar WiFi</title><style>{_STYLE}</style></head>
<body><div class="card">
  <div class="brand"><div class="logo"></div><b>SpinPay</b></div>
  <h1>Conectar el dispositivo</h1>
  <p class="sub">Elige la red WiFi del local (o escribe el nombre) y pon la contraseña.</p>
  {error_html}
  <form method="post" action="/connect">
    <label for="ssid_select">Redes visibles</label>
    <select id="ssid_select" onchange="document.getElementById('ssid').value=this.value">
      <option value="">Elegir de la lista...</option>
      {options}
    </select>
    <label for="ssid">Nombre de la red (SSID)</label>
    <input type="text" name="ssid" id="ssid" required>
    <label for="password">Contraseña</label>
    <input type="password" name="password">
    <button type="submit">Conectar</button>
  </form>
</div></body></html>"""


_CONNECTING_HTML = f"""<!doctype html>
<html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Configurar WiFi</title><style>{_STYLE}</style></head>
<body><div class="card ok">
  <div class="brand"><div class="logo"></div><b>SpinPay</b></div>
  <h1>Conectando…</h1>
  <p class="sub">El dispositivo está probando la red. Esta página puede quedarse así, fallar o
  cerrarse sola — es esperable, el equipo corta su propia red de configuración apenas arranca a
  conectarse a la tuya. Mirá la pantalla del dispositivo en unos segundos para confirmar si
  quedó conectado.</p>
</div></body></html>"""


@app.get("/", response_class=HTMLResponse)
async def index() -> str:
    return _page(nm.scan_networks())


@app.post("/connect", response_class=HTMLResponse)
async def connect(request: Request, ssid: str = Form(...), password: str = Form("")) -> HTMLResponse:
    async def _attempt() -> None:
        # Medio segundo para que esta respuesta alcance a salir por el
        # hotspot antes de que nm.connect lo baje (ver docstring del módulo).
        await asyncio.sleep(0.5)
        try:
            from app import display

            display.show_inicio(f"Conectando a {ssid}…")
            display.push_once()
        except Exception:
            logger.warning("no_se_pudo_mostrar_pantalla", exc_info=True)
        ok, detail = await asyncio.to_thread(nm.connect, ssid, password)
        if ok:
            logger.info("conexion_real_exitosa", ssid=ssid)
            request.app.state.configurado = True
            server = getattr(request.app.state, "server", None)
            if server is not None:
                server.should_exit = True
            return
        # Falló (clave mala, red fuera de alcance…): el hotspot se bajó para
        # intentar, así que se vuelve a prender YA para que la persona pueda
        # reintentar, y la pantalla dice por qué falló.
        logger.warning("conexion_real_fallo", ssid=ssid, detail=detail)
        ap = getattr(request.app.state, "ap", None)
        ip = nm.FALLBACK_AP_IP
        if ap is not None:
            await asyncio.to_thread(nm.start_hotspot, ap[0], ap[1])
            ip = await asyncio.to_thread(nm.get_hotspot_ip)
        import time

        request.app.state.ultimo_uso = time.monotonic()
        clave_mala = any(t in (detail or "").lower() for t in ("secrets", "password", "psk", "802-11-wireless-security"))
        motivo = "la contraseña no es correcta" if clave_mala else "no se encontró la red o no respondió"
        try:
            from app import display

            if ap is not None:
                display.show_wifi_setup(ap[0], ap[1], ip, aviso=f'No se pudo conectar a "{ssid}": {motivo}. Conéctate de nuevo y reintenta.')
            else:
                display.show_error(f'No se pudo conectar a "{ssid}": {motivo}.')
            display.push_once()
        except Exception:
            logger.warning("no_se_pudo_mostrar_pantalla_de_error", exc_info=True)

    asyncio.create_task(_attempt())
    return HTMLResponse(_CONNECTING_HTML)


@app.get("/{_path:path}", response_class=HTMLResponse)
async def catch_all(_path: str) -> str:
    """Cualquier otra ruta (lo que pidan los checks de portal cautivo del
    SO) devuelve el mismo formulario — no hay nada más servido acá."""
    return _page(nm.scan_networks())
