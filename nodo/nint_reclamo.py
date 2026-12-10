"""Código de reclamo de un nodo (reclamo v2) y firma de la cuenta en la web. Referencia para las apps.

La app calcula, con la clave del nodo, un código que NO lleva dirección ni llaves de dinero:
  semilla = SHA256("NINT:RECLAMO-SEMILLA:1\\0" chain_id "\\0" + 32 bytes privados del nodo)  -> llave de reclamo
  permiso = firma del nodo sobre "NINT:RECLAMO-PERMISO:1\\0" chain_id "\\0" nodo "\\0" llave
  código  = "NINT1-" + base64url sin relleno (pública del nodo 32 B | semilla 32 B | permiso 64 B)
La persona lo pega en nint.ch/claim junto a su dirección cosmos1… (Keplr); el navegador firma la
dirección con la llave de reclamo ("NINT:RECLAMO-CUENTA:1\\0" chain_id "\\0" nodo "\\0" cuenta) y envía
{"tipo":"reclamo2","nodo","llave","permiso","cuenta","prueba"} a POST /v1/reclamo. Una vez por nodo.
"""
import base64, hashlib

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

PREFIJO = "NINT1-"


def _crudo_pub(k) -> bytes:
    return k.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def mensaje_permiso(chain_id: str, nodo: str, llave: str) -> bytes:
    return ("NINT:RECLAMO-PERMISO:1\x00" + chain_id + "\x00" + nodo + "\x00" + llave).encode()


def mensaje_cuenta(chain_id: str, nodo: str, cuenta: str) -> bytes:
    return ("NINT:RECLAMO-CUENTA:1\x00" + chain_id + "\x00" + nodo + "\x00" + cuenta).encode()


def codigo_reclamo(clave_nodo: Ed25519PrivateKey, chain_id: str) -> str:
    priv = clave_nodo.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    nodo_pub = _crudo_pub(clave_nodo)
    semilla = hashlib.sha256(("NINT:RECLAMO-SEMILLA:1\x00" + chain_id + "\x00").encode() + priv).digest()
    llave = _crudo_pub(Ed25519PrivateKey.from_private_bytes(semilla)).hex()
    permiso = clave_nodo.sign(mensaje_permiso(chain_id, nodo_pub.hex(), llave))
    return PREFIJO + base64.urlsafe_b64encode(nodo_pub + semilla + permiso).decode().rstrip("=")


def abrir_codigo(codigo: str) -> tuple[str, Ed25519PrivateKey, str]:
    """-> (nodo hex, llave de reclamo, permiso hex). ValueError si no es un código válido."""
    codigo = "".join(codigo.split())
    if not codigo.startswith(PREFIJO):
        raise ValueError("no es un código de reclamo de NINT")
    crudo = base64.urlsafe_b64decode(codigo[len(PREFIJO):] + "==")
    if len(crudo) != 128:
        raise ValueError("el código está incompleto")
    return crudo[:32].hex(), Ed25519PrivateKey.from_private_bytes(crudo[32:64]), crudo[64:].hex()


def reclamo_para_cuenta(codigo: str, cuenta: str, chain_id: str) -> dict:
    """Lo que hace la web: firma la cuenta con la llave de reclamo y arma el POST /v1/reclamo."""
    nodo, llave, permiso = abrir_codigo(codigo)
    return {"tipo": "reclamo2", "nodo": nodo, "llave": _crudo_pub(llave).hex(), "permiso": permiso, "cuenta": cuenta,
            "prueba": llave.sign(mensaje_cuenta(chain_id, nodo, cuenta)).hex()}
