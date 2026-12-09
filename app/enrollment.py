"""Enrolamiento con certificado X.509, UNA sola vez por Raspberry Pi:
genera su propio par de claves (la privada nunca sale de acá), pide un CSR
firmado a la plataforma, muestra el código de emparejamiento en pantalla y
hace poll hasta que un admin lo vincula desde el panel.

La Pi es un Device (canal 1). Si el admin le agrega una segunda máquina con
el "+" del panel, esa llega por MQTT (comando "config") como canal 2 — sin
otro código. `identity.json` guarda la lista de máquinas por canal."""

import asyncio
import json
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import structlog
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from app import display

logger = structlog.get_logger()

POLL_INTERVAL_SEG = 3


@dataclass
class Identity:
    empresa_id: str
    device_id: str  # el device de la Pi (canal 1): su certificado y su topic MQTT
    maquinas: list[dict] = field(default_factory=list)  # [{canal, device_id, tipo, codigo, nombre}]

    def __post_init__(self) -> None:
        if not self.maquinas:
            self.maquinas = [{"canal": 1, "device_id": self.device_id, "tipo": "lavadora"}]


class EnrollmentExpirado(Exception):
    """El código de emparejamiento venció antes de que un admin lo vinculara."""


def _paths(data_dir: str) -> dict[str, Path]:
    base = Path(data_dir)
    return {
        "base": base,
        "serial": base / "serial.txt",
        "identity": base / "identity.json",
        "key": base / "device-key.pem",
        "cert": base / "device-cert.pem",
        "ca_cert": base / "ca-cert.pem",
    }


def load_identity(data_dir: str) -> Identity | None:
    paths = _paths(data_dir)
    if not (paths["identity"].exists() and paths["cert"].exists() and paths["key"].exists()):
        return None
    data = json.loads(paths["identity"].read_text())
    return Identity(
        empresa_id=data["empresa_id"],
        device_id=data["device_id"],
        maquinas=data.get("maquinas") or [],
    )


def save_maquinas(data_dir: str, identity: Identity) -> None:
    _paths(data_dir)["identity"].write_text(json.dumps(identity.__dict__))


def tls_material(data_dir: str) -> tuple[Path, Path, Path] | None:
    """(cert, key, ca_cert) si el dispositivo tiene una identidad enrolada
    con certificado real; None en modo manual (sin cert, sin mTLS posible)."""
    paths = _paths(data_dir)
    if not (paths["cert"].exists() and paths["key"].exists() and paths["ca_cert"].exists()):
        return None
    return paths["cert"], paths["key"], paths["ca_cert"]


def _device_serial(data_dir: str) -> str:
    """En hardware real: serial de CPU de la Pi. En el simulador: un UUID
    generado una vez y persistido, para que sobreviva reinicios."""
    paths = _paths(data_dir)
    paths["base"].mkdir(parents=True, exist_ok=True)
    if paths["serial"].exists():
        return paths["serial"].read_text().strip()
    serial = str(uuid.uuid4())
    paths["serial"].write_text(serial)
    return serial


def _generate_csr(serial: str) -> tuple[rsa.RSAPrivateKey, str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    csr = (
        x509.CertificateSigningRequestBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, serial)]))
        .sign(key, hashes.SHA256())
    )
    return key, csr.public_bytes(serialization.Encoding.PEM).decode()


def _save_identity(
    data_dir: str, *, key: rsa.RSAPrivateKey, cert_pem: str, ca_cert_pem: str, identity: Identity
) -> None:
    paths = _paths(data_dir)
    paths["base"].mkdir(parents=True, exist_ok=True)
    paths["key"].write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    paths["key"].chmod(0o600)
    paths["cert"].write_text(cert_pem)
    paths["ca_cert"].write_text(ca_cert_pem)
    paths["identity"].write_text(json.dumps(identity.__dict__))


async def enroll(api_base_url: str, data_dir: str) -> Identity:
    """Idempotente: si ya hay una identidad persistida (de un boot previo),
    la devuelve directo sin pasar por el flujo de nuevo."""
    existing = load_identity(data_dir)
    if existing is not None:
        logger.info("identidad_existente", device_id=existing.device_id)
        return existing

    serial = _device_serial(data_dir)
    key, csr_pem = _generate_csr(serial)

    # http2=True + User-Agent propio — encontrado real: una Pi enrolándose
    # recibía 403 siempre, mientras que un curl de prueba directo al mismo
    # endpoint pasaba bien. La diferencia real (confirmada con los Firewall
    # Events de Cloudflare, no adivinada): hay una regla custom delante de
    # la API que bloquea pedidos que llegan por HTTP/1.1 — httpx habla
    # HTTP/1.1 por default, curl negocia HTTP/2 solo. El User-Agent propio
    # no era la causa (no hace daño dejarlo, por las dudas de otras reglas
    # anti-bot más genéricas), pero el fix real es este.
    headers = {"User-Agent": "spinpay-agent/2.0"}
    async with httpx.AsyncClient(base_url=api_base_url, timeout=10, headers=headers, http2=True) as client:
        resp = await client.post("/api/v1/enrollments", json={"device_serial": serial, "csr_pem": csr_pem})
        resp.raise_for_status()
        created = resp.json()
        enrollment_id = created["id"]

        display.show_pairing_code(created["codigo"])
        logger.info("esperando_vinculacion", codigo=created["codigo"], expira_at=created["expira_at"])

        while True:
            await asyncio.sleep(POLL_INTERVAL_SEG)
            try:
                poll = await client.get(f"/api/v1/enrollments/{enrollment_id}")
                poll.raise_for_status()
            except httpx.TransportError:
                # WiFi real: un hiccup de red durante el poll no puede tirar
                # abajo todo el proceso — se trata como "todavía no", no
                # como error fatal. Encontrado de verdad en la Pi.
                logger.debug("poll_fallo_por_red_reintentando")
                continue
            data = poll.json()
            estado = data["estado"]

            if estado == "emitido":
                identity = Identity(
                    empresa_id=data["empresa_id"],
                    device_id=data["device_id"],
                    maquinas=data.get("maquinas")
                    or [
                        {
                            "canal": 1,
                            "device_id": data["device_id"],
                            "tipo": data.get("tipo") or "lavadora",
                            "codigo": data.get("codigo"),
                            "nombre": data.get("nombre"),
                        }
                    ],
                )
                _save_identity(
                    data_dir,
                    key=key,
                    cert_pem=data["cert_pem"],
                    ca_cert_pem=data["ca_cert_pem"],
                    identity=identity,
                )
                logger.info(
                    "enrolamiento_completo",
                    device_id=identity.device_id,
                    empresa_id=identity.empresa_id,
                )
                return identity

            if estado == "expirado":
                raise EnrollmentExpirado(serial)

            logger.debug("esperando_admin", estado=estado)


async def enroll_with_retry(api_base_url: str, data_dir: str) -> Identity:
    """Si el código expira antes de que un admin lo vincule (15 min, ver
    api-core), simplemente se reintenta con un serial/CSR nuevos."""
    while True:
        try:
            return await enroll(api_base_url, data_dir)
        except EnrollmentExpirado:
            logger.warning("codigo_expirado_reintentando")
        except httpx.HTTPError:
            # Sin red todavía (boot recién encendido) o API caída: esperar
            # y reintentar, sin tumbar el proceso.
            logger.warning("enrolamiento_sin_red_reintentando", exc_info=True)
            await asyncio.sleep(10)
