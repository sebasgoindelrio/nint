"""Peticiones firmadas por un nodo que la época lleva a la cadena: retirar su garantía propia y pedir
(o dejar) ser validador. Red definitiva; en el piloto no llegan (la cadena las ignora sin open_validators
y sin depósito propio).

- "retiro"    -> resumen "deposit_withdrawals" (cadena/withdrawals.go): {"node", "amount", "time", "sig"}.
  Firma: "NINT:RETIRO:1\\0chain\\0nodo\\0cantidad\\0hora". cantidad en unint; 0 = toda la garantía propia.
- "validador" -> resumen "validator_requests" (cadena/validators.go): {"node", "pub_key", "pop", "time", "sig"}.
  Firma: "NINT:VALIDADOR:1\\0chain\\0nodo\\0pub_key\\0hora". pub_key = clave de consenso del servidor
  validador (hex, la da `nintred identidad` como pub_key_hex junto con pop); pub_key "" = dejar de serlo.

La firma la comprueba también la cadena; aquí se filtra lo inválido para no gastar sitio en la época, y
se deja una sola petición por nodo y tipo (la de hora más alta). La cadena aplica sus propias reglas
(garantía completa, 168 épocas, una por cuenta, contra repeticiones) y descarta lo que no las cumpla.
"""
import json, re
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

MAX_POR_EPOCA = 50
HEX64 = re.compile(r"[0-9a-f]{64}")
HEX128 = re.compile(r"[0-9a-f]{128}")


def mensaje_retiro(chain_id: str, nodo: str, cantidad: int, hora: int) -> bytes:
    return f"NINT:RETIRO:1\x00{chain_id}\x00{nodo}\x00{cantidad}\x00{hora}".encode()


def mensaje_validador(chain_id: str, nodo: str, pub_key: str, hora: int) -> bytes:
    return f"NINT:VALIDADOR:1\x00{chain_id}\x00{nodo}\x00{pub_key}\x00{hora}".encode()


def _entero(x) -> bool:
    return isinstance(x, int) and not isinstance(x, bool) and 0 <= x < 2**63


def _firma_ok(nodo: str, msg: bytes, firma: str) -> bool:
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(nodo)).verify(bytes.fromhex(firma), msg)
        return True
    except Exception:
        return False


def mensaje(p: dict, chain_id: str) -> bytes | None:
    if p.get("tipo") == "retiro":
        return mensaje_retiro(chain_id, p["nodo"], p["cantidad"], p["hora"])
    if p.get("tipo") == "validador":
        return mensaje_validador(chain_id, p["nodo"], p["pub_key"], p["hora"])
    return None


def valida(p, chain_id: str) -> bool:
    if not (isinstance(p, dict) and isinstance(p.get("nodo"), str) and HEX64.fullmatch(p["nodo"])
            and _entero(p.get("hora")) and p["hora"] > 0 and isinstance(p.get("firma"), str) and HEX128.fullmatch(p["firma"])):
        return False
    if p.get("tipo") == "retiro":
        if not _entero(p.get("cantidad")):
            return False
    elif p.get("tipo") == "validador":
        pub, pop = p.get("pub_key"), p.get("pop", "")
        if pub == "":
            if pop not in ("", None):
                return False
        elif not (isinstance(pub, str) and HEX64.fullmatch(pub) and isinstance(pop, str) and HEX128.fullmatch(pop)):
            return False
    else:
        return False
    return _firma_ok(p["nodo"], mensaje(p, chain_id), p["firma"])


CAMPOS = {"retiro": ("tipo", "nodo", "cantidad", "hora", "firma"),
          "validador": ("tipo", "nodo", "pub_key", "pop", "hora", "firma")}


def aplicar(base: dict, peticiones: list, chain_id: str | None) -> list:
    """Las peticiones que van en esta época: válidas, de nodos admitidos, una por nodo y tipo (la más nueva),
    como mucho MAX_POR_EPOCA, en orden determinista."""
    if not chain_id:
        return []
    mejor = {}
    for p in peticiones:
        if valida(p, chain_id) and p["nodo"] in base:
            p = {k: p.get(k, "") for k in CAMPOS[p["tipo"]]}
            k = (p["tipo"], p["nodo"])
            if k not in mejor or (p["hora"], p["firma"]) > (mejor[k]["hora"], mejor[k]["firma"]):
                mejor[k] = p
    return [mejor[k] for k in sorted(mejor)][:MAX_POR_EPOCA]


def liquidadas(epocas) -> dict:
    """(tipo, nodo) -> hora de su última petición ya liquidada, según las épocas cerradas. El coordinador no
    puede borrar en la carpeta del buzón (otro usuario), así que lo ya hecho se sabe por aquí."""
    out = {}
    for f in Path(epocas).glob("*/peticiones.jsonl") if epocas else ():
        if (f.parent / "LIQUIDADA").exists():
            for l in f.read_text().splitlines():
                if l.strip():
                    p = json.loads(l); k = (p["tipo"], p["nodo"])
                    out[k] = max(out.get(k, 0), p["hora"])
    return out


def pendientes(carpeta, epocas) -> list:
    """Las peticiones de la carpeta del buzón que todavía no están en una época liquidada."""
    hechas, out = liquidadas(epocas), []
    for f in sorted(Path(carpeta).glob("*.json")) if Path(carpeta).is_dir() else ():
        try:
            p = json.loads(f.read_text())
            if p["hora"] > hechas.get((p["tipo"], p["nodo"]), 0):
                out.append(p)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return out


def al_resumen(peticiones: list) -> dict:
    """Campos del resumen de la época que lee la cadena."""
    out = {}
    ret = [{"node": p["nodo"], "amount": p["cantidad"], "time": p["hora"], "sig": p["firma"]}
           for p in peticiones if p["tipo"] == "retiro"]
    val = [{"node": p["nodo"], "pub_key": p["pub_key"], "pop": p["pop"] or "", "time": p["hora"], "sig": p["firma"]}
           for p in peticiones if p["tipo"] == "validador"]
    if ret:
        out["deposit_withdrawals"] = ret
    if val:
        out["validator_requests"] = val
    return out


def firmar_retiro(clave, chain_id: str, nodo: str, cantidad: int, hora: int) -> dict:
    return {"tipo": "retiro", "nodo": nodo, "cantidad": int(cantidad), "hora": int(hora),
            "firma": clave.sign(mensaje_retiro(chain_id, nodo, int(cantidad), int(hora))).hex()}


def firmar_validador(clave, chain_id: str, nodo: str, pub_key: str, pop: str, hora: int) -> dict:
    return {"tipo": "validador", "nodo": nodo, "pub_key": pub_key, "pop": pop if pub_key else "", "hora": int(hora),
            "firma": clave.sign(mensaje_validador(chain_id, nodo, pub_key, int(hora))).hex()}
