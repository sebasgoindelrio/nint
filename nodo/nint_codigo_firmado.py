"""Código firmado de NINT: la red solo acepta programa nuevo si lo firmó la llave de código de NINT.

Por qué: hasta ahora los nodos se ponían al día con la lista de huellas SHA256SUMS del buzón. Esa lista
venía del mismo servidor que los ficheros, así que protegía de descargas rotas pero no de un servidor
tomado. Ahora SHA256SUMS va acompañada de SHA256SUMS.firma, firmada con una llave Ed25519 que NO está
en el servidor (vive en el equipo de quien publica). La parte pública va escrita aquí abajo, dentro de
las apps; un servidor tomado no puede fabricar una firma válida.

Formato de SHA256SUMS.firma (JSON):
    {"formato": "nint-codigo-1", "serie": <entero>, "fecha": "<ISO>", "sumas_sha256": "<hex>", "firma": "<base64>"}
La firma cubre el texto  b"NINT-CODIGO-1\\n<serie>\\n<sumas_sha256>\\n".
"serie" sube siempre (es la hora unix de la firma): el nodo guarda la última que aceptó y rechaza una
más vieja, para que nadie pueda volver a servir una versión antigua ya firmada (vuelta atrás).

Uso desde otros módulos:
    sumas = sumas_firmadas(bytes_sha256sums, bytes_firma, estado=Path(".../codigo-serie"))
    -> dict {fichero: sha256} si la firma vale, o lanza FirmaInvalida.

Uso a mano (equipo de quien publica):
    python3 nint_codigo_firmado.py crear-llave  [--llave RUTA]          una sola vez
    python3 nint_codigo_firmado.py firmar SHA256SUMS [--llave RUTA]     escribe SHA256SUMS.firma al lado
    python3 nint_codigo_firmado.py verificar SHA256SUMS [SHA256SUMS.firma]
"""
import argparse
import base64
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import sys
import time

FORMATO = "nint-codigo-1"
# Llaves públicas aceptadas (hex, 32 bytes). Más de una solo para cambiar de llave sin cortar la red.
LLAVES_PUBLICAS = (
    "d0f72fcacfe3c2ead5dd6936174b206074ae6e2cf7e5c38c9d4f995a3c5c1b91",
)
LLAVE_POR_DEFECTO = Path.home() / "Library" / "NINT-firma" / "codigo" / "llave-codigo.pem"


class FirmaInvalida(Exception):
    pass


def mensaje(serie: int, sumas_sha256: str) -> bytes:
    return f"NINT-CODIGO-1\n{int(serie)}\n{sumas_sha256}\n".encode()


def leer_sumas(datos: bytes) -> dict:
    """SHA256SUMS -> {fichero: sha256}. Igual que lo leían los nodos (dos columnas, la segunda el nombre)."""
    out = {}
    for linea in datos.decode().splitlines():
        p = linea.split()
        if len(p) >= 2 and len(p[0]) == 64:
            out[p[1].lstrip("*")] = p[0].lower()
    return out


# Ed25519 sin librerías (RFC 8032, solo verificar): por si el Python de quien construye no trae cryptography.
_P = 2 ** 255 - 19
_L = 2 ** 252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, _P - 2, _P) % _P
_I = pow(2, (_P - 1) // 4, _P)


def _xr(y, signo):
    x2 = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P) % _P
    if x2 == 0:
        return None if signo else 0
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P:
        x = x * _I % _P
    if (x * x - x2) % _P:
        return None
    if x & 1 != signo:
        x = _P - x
    return x


def _suma(a, b):
    x1, y1, z1, t1 = a; x2, y2, z2, t2 = b
    A = (y1 - x1) * (y2 - x2) % _P; B = (y1 + x1) * (y2 + x2) % _P
    C = 2 * t1 * t2 * _D % _P; Dd = 2 * z1 * z2 % _P
    E, F, G, H = B - A, Dd - C, Dd + C, B + A
    return (E * F % _P, G * H % _P, F * G % _P, E * H % _P)


def _mult(k, Q):
    R = (0, 1, 1, 0)
    while k:
        if k & 1:
            R = _suma(R, Q)
        Q = _suma(Q, Q); k >>= 1
    return R


def _punto(b: bytes):
    if len(b) != 32:
        return None
    y = int.from_bytes(b, "little"); signo = y >> 255; y &= (1 << 255) - 1
    if y >= _P:
        return None
    x = _xr(y, signo)
    return None if x is None else (x, y, 1, x * y % _P)


def _igual(a, b):
    return (a[0] * b[2] - b[0] * a[2]) % _P == 0 and (a[1] * b[2] - b[1] * a[2]) % _P == 0


_GY = 4 * pow(5, _P - 2, _P) % _P
_G = (_xr(_GY, 0), _GY, 1, _xr(_GY, 0) * _GY % _P)


def _verificar_puro(pub: bytes, firma: bytes, msg: bytes) -> bool:
    if len(pub) != 32 or len(firma) != 64:
        return False
    A, R = _punto(pub), _punto(firma[:32])
    s = int.from_bytes(firma[32:], "little")
    if A is None or R is None or s >= _L:
        return False
    h = int.from_bytes(hashlib.sha512(firma[:32] + pub + msg).digest(), "little") % _L
    return _igual(_mult(s, _G), _suma(R, _mult(h, A)))


def _verificar_firma(pub_hex: str, firma: bytes, msg: bytes) -> bool:
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError:
        return _verificar_puro(bytes.fromhex(pub_hex), firma, msg)
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(pub_hex)).verify(firma, msg)
        return True
    except (InvalidSignature, ValueError):
        return False


def comprobar(sumas: bytes, firma_json: bytes, llaves=None) -> int:
    """Devuelve la serie si SHA256SUMS y su firma valen; si no, lanza FirmaInvalida. No mira la vuelta atrás."""
    llaves = [k for k in (llaves or LLAVES_PUBLICAS) if len(k) == 64]
    if not llaves:
        raise FirmaInvalida("esta app no lleva llave pública de código")
    try:
        f = json.loads(firma_json)
        serie = int(f["serie"])
        firma = base64.b64decode(f["firma"], validate=True)
    except Exception as ex:
        raise FirmaInvalida(f"SHA256SUMS.firma ilegible: {ex}")
    if f.get("formato") != FORMATO:
        raise FirmaInvalida(f"formato desconocido: {f.get('formato')!r}")
    h = hashlib.sha256(sumas).hexdigest()
    if f.get("sumas_sha256") != h:
        raise FirmaInvalida("la firma es de otra lista de huellas")
    if not any(_verificar_firma(k, firma, mensaje(serie, h)) for k in llaves):
        raise FirmaInvalida("firma no válida")
    return serie


def sumas_firmadas(sumas: bytes, firma_json: bytes, estado: Path | None = None, llaves=None) -> dict:
    """{fichero: sha256} de un SHA256SUMS bien firmado y no más viejo que el último aceptado (estado).
    Guarda la serie nueva en `estado` (si se da). Lanza FirmaInvalida si algo no cuadra."""
    serie = comprobar(sumas, firma_json, llaves)
    if estado is not None:
        try:
            antes = int(Path(estado).read_text().split()[0])
        except Exception:
            antes = 0
        if serie < antes:
            raise FirmaInvalida(f"versión más vieja que la ya aceptada ({serie} < {antes})")
        if serie > antes:
            Path(estado).parent.mkdir(parents=True, exist_ok=True)
            tmp = Path(str(estado) + ".nuevo")
            tmp.write_text(str(serie))
            tmp.replace(estado)
    return leer_sumas(sumas)


def bajar_sumas_firmadas(url: str, estado: Path | None = None, pedir=None, timeout: int = 30) -> dict:
    """Baja SHA256SUMS y SHA256SUMS.firma del buzón y devuelve las huellas solo si la firma vale."""
    if pedir is None:
        import urllib.request
        pedir = lambda u: urllib.request.urlopen(u, timeout=timeout).read()
    url = url.rstrip("/")
    sumas = pedir(url + "/archivos/SHA256SUMS")
    try:
        firma = pedir(url + "/archivos/SHA256SUMS.firma")
    except Exception as ex:
        raise FirmaInvalida(f"el buzón no publica SHA256SUMS.firma ({ex})")
    return sumas_firmadas(sumas, firma, estado)


# ---------------------------------------------------------------- lado de quien publica (no va en los nodos)

def crear_llave(ruta: Path) -> str:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    if ruta.exists():
        raise SystemExit(f"ya existe {ruta}: no se pisa una llave")
    ruta.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(ruta.parent, 0o700)
    k = Ed25519PrivateKey.generate()
    pem = k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    fd = os.open(ruta, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(pem)
    return llave_publica(ruta)


def llave_publica(ruta: Path) -> str:
    from cryptography.hazmat.primitives import serialization
    k = serialization.load_pem_private_key(Path(ruta).read_bytes(), password=None)
    return k.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()


def firmar(sumas_path: Path, ruta_llave: Path, serie: int | None = None) -> Path:
    from cryptography.hazmat.primitives import serialization
    k = serialization.load_pem_private_key(Path(ruta_llave).read_bytes(), password=None)
    datos = Path(sumas_path).read_bytes()
    leer = leer_sumas(datos)
    if not leer:
        raise SystemExit("SHA256SUMS vacío o ilegible")
    h = hashlib.sha256(datos).hexdigest()
    serie = int(serie or time.time())
    f = {"formato": FORMATO, "serie": serie,
         "fecha": dt.datetime.fromtimestamp(serie, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
         "sumas_sha256": h, "firma": base64.b64encode(k.sign(mensaje(serie, h))).decode()}
    salida = Path(str(sumas_path) + ".firma")
    salida.write_text(json.dumps(f, indent=1) + "\n")
    pub = llave_publica(ruta_llave)
    comprobar(datos, salida.read_bytes(), [pub])
    return salida


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="orden", required=True)
    c = sub.add_parser("crear-llave"); c.add_argument("--llave", type=Path, default=LLAVE_POR_DEFECTO)
    p = sub.add_parser("publica"); p.add_argument("--llave", type=Path, default=LLAVE_POR_DEFECTO)
    f = sub.add_parser("firmar"); f.add_argument("sumas", type=Path); f.add_argument("--llave", type=Path, default=LLAVE_POR_DEFECTO)
    v = sub.add_parser("verificar"); v.add_argument("sumas", type=Path); v.add_argument("firma", type=Path, nargs="?")
    v.add_argument("--estado", type=Path, help="fichero con la última serie aceptada (no se acepta una más vieja)")
    a = ap.parse_args()
    if a.orden == "crear-llave":
        print(json.dumps({"llave": str(a.llave), "publica": crear_llave(a.llave)}))
    elif a.orden == "publica":
        print(llave_publica(a.llave))
    elif a.orden == "firmar":
        s = firmar(a.sumas, a.llave)
        print(json.dumps({"firma": str(s), "serie": json.loads(s.read_text())["serie"]}))
    else:
        firma = a.firma or Path(str(a.sumas) + ".firma")
        try:
            serie = comprobar(a.sumas.read_bytes(), firma.read_bytes())
            if a.estado:
                sumas_firmadas(a.sumas.read_bytes(), firma.read_bytes(), a.estado)
        except FirmaInvalida as ex:
            print(json.dumps({"ok": False, "motivo": str(ex)}, ensure_ascii=False)); sys.exit(1)
        print(json.dumps({"ok": True, "serie": serie}))


if __name__ == "__main__":
    main()
