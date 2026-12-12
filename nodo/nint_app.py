"""Lo que enseñan y piden las apps NINT (Windows y Mac) con la clave del nodo. Formatos v1 del 10 dic 2026
(voto-reclamo-fundador/FORMATOS.md). Escribe una línea JSON por orden; nunca guarda llaves de dinero.

  fundador                  {"orden": N, "total": M} si el nodo está aprobado
  codigo                    {"codigo": "NINT1-…", "estado": {...}}: código de reclamo (determinista, sin dirección)
  votaciones                lista de votaciones abiertas, con mi voto y mi delegado
  votar --id X --voto si|no firma y envía el voto
  delegar --a CLAVE         delega el voto (CLAVE vacía = quitar la delegación)
  validador --ip IP         pide ser validador con el servidor del kit (lee http://IP/identidad.json);
                            también --pub HEX --pop HEX si se copian a mano (nint_peticiones, red definitiva)
  dejar-validador           deja de ser validador
  retirar [--cantidad N]    retira la garantía propia (N en unint; sin N, toda); llega a los 7 días
  peticiones                retiradas y peticiones de validador pendientes de entrar en una época
Uso: nint_app.py --config nodo.json --url https://nint.ch ORDEN
"""
import argparse, base64, hashlib, json, ssl, sys, time, urllib.error, urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from nint_nodo import cargar_clave, publica   # noqa: E402
from cryptography.hazmat.primitives import serialization   # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey   # noqa: E402

try:
    import certifi
    CTX = ssl.create_default_context(cafile=certifi.where())
except ImportError:
    CTX = ssl.create_default_context()


def pedir(url, datos: bytes | None = None, timeout=60):
    req = urllib.request.Request(url, datos, {"Content-Type": "application/json"} if datos is not None else {})
    for intento in range(4):
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=CTX if url.startswith("https") else None) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code != 429 or intento == 3:
                raise
            time.sleep(10 * (intento + 1))


def privada_bytes(clave: Ed25519PrivateKey) -> bytes:
    return clave.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())


def codigo_reclamo(clave: Ed25519PrivateKey, chain_id: str) -> str:
    nodo_pub = bytes.fromhex(publica(clave))
    semilla = hashlib.sha256(b"NINT:RECLAMO-SEMILLA:1\x00" + chain_id.encode() + b"\x00" + privada_bytes(clave)).digest()
    llave_hex = publica(Ed25519PrivateKey.from_private_bytes(semilla))
    permiso = clave.sign(("NINT:RECLAMO-PERMISO:1\x00" + chain_id + "\x00" + nodo_pub.hex() + "\x00" + llave_hex).encode())
    return "NINT1-" + base64.urlsafe_b64encode(nodo_pub + semilla + permiso).decode().rstrip("=")


def firma_voto(clave, chain_id: str, id_: str, si: bool) -> str:
    return clave.sign(("NINT:TESORERIA-VOTO:1\x00" + chain_id + "\x00" + id_ + "\x00" + ("si" if si else "no")).encode()).hex()


def firma_delegacion(clave, chain_id: str, nodo: str, delegado: str, hora: int) -> str:
    # v1.1: la hora deja volver a delegar en la misma persona después de quitarla (firma distinta)
    return clave.sign(("NINT:DELEGACION:1\x00" + chain_id + "\x00" + nodo + "\x00" + delegado + "\x00"
                       + str(hora)).encode()).hex()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", type=Path, required=True)
    ap.add_argument("--url", required=True)
    ap.add_argument("orden", choices=("fundador", "codigo", "votaciones", "votar", "delegar", "validador",
                                      "dejar-validador", "retirar", "peticiones"))
    ap.add_argument("--id"); ap.add_argument("--voto", choices=("si", "no")); ap.add_argument("--a", default=None)
    ap.add_argument("--ip"); ap.add_argument("--pub"); ap.add_argument("--pop")
    ap.add_argument("--cantidad", type=int, default=0)
    a = ap.parse_args()
    cfg = json.loads(a.config.read_text())
    d = (a.config.parent / cfg.get("dir", "datos")).resolve()
    if not (d / "clave.pem").exists():                 # la app aún no creó la llave del nodo
        print(json.dumps({"error": "sin_clave"})); return
    clave = cargar_clave(d / "clave.pem")
    mia, url = publica(clave), a.url.rstrip("/")
    out = {}
    try:
        if a.orden == "fundador":
            r = json.loads(pedir(f"{url}/v1/alta/{mia}"))
            out = {k: r[k] for k in ("orden", "total") if k in r}
        elif a.orden == "codigo":
            cid = json.loads(pedir(url + "/v1/red"))["chain_id"]
            out = {"codigo": codigo_reclamo(clave, cid)}
            try:
                out["estado"] = json.loads(pedir(f"{url}/v1/reclamo/{mia}"))
            except Exception:
                pass
        elif a.orden == "votaciones":
            out = json.loads(pedir(f"{url}/v1/votaciones?nodo={mia}"))
        elif a.orden == "votar":
            if not a.id or not a.voto:
                sys.exit("faltan --id y --voto")
            cid = json.loads(pedir(url + "/v1/red"))["chain_id"]
            fila = {"tipo": "voto_tesoreria", "id": a.id, "node": mia, "yes": a.voto == "si",
                    "sig": firma_voto(clave, cid, a.id, a.voto == "si")}
            out = json.loads(pedir(url + "/v1/tesoreria", json.dumps(fila).encode()) or b"{}")
        elif a.orden == "delegar":
            delegado = (a.a or "").strip().lower()
            if delegado and (len(delegado) != 64 or any(c not in "0123456789abcdef" for c in delegado)):
                sys.exit("--a tiene que ser la clave de 64 caracteres del nodo (o vacía para quitar la delegación)")
            cid = json.loads(pedir(url + "/v1/red"))["chain_id"]
            hora = int(time.time())
            fila = {"tipo": "delegacion", "node": mia, "delegado": delegado, "hora": hora,
                    "sig": firma_delegacion(clave, cid, mia, delegado, hora)}
            out = json.loads(pedir(url + "/v1/delegacion", json.dumps(fila).encode()) or b"{}")
        elif a.orden in ("validador", "dejar-validador", "retirar"):
            import nint_peticiones as pt
            cid = json.loads(pedir(url + "/v1/red"))["chain_id"]
            hora = int(time.time())
            # La cadena y el buzón solo aceptan una petición más nueva que la anterior del
            # mismo tipo: si hubo otra en este mismo segundo (o el reloj va atrás), un segundo más.
            try:
                previa = json.loads(pedir(f"{url}/v1/peticion/{mia}")).get(
                    "retiro" if a.orden == "retirar" else "validador") or {}
                hora = max(hora, int(previa.get("hora", 0)) + 1)
            except Exception:
                pass
            if a.orden == "retirar":
                if a.cantidad < 0:
                    sys.exit("--cantidad no puede ser negativa")
                fila = pt.firmar_retiro(clave, cid, mia, a.cantidad, hora)
            elif a.orden == "dejar-validador":
                fila = pt.firmar_validador(clave, cid, mia, "", "", hora)
            else:
                pub, pop = (a.pub or "").strip().lower(), (a.pop or "").strip().lower()
                if a.ip and not pub:
                    ip = a.ip.strip()
                    if not all(c.isalnum() or c in ".:-[]" for c in ip):
                        sys.exit("--ip no válida")
                    ident = json.loads(pedir(f"http://{ip}/identidad.json", timeout=20))
                    pub, pop = ident.get("pub_key_hex", ""), ident.get("pop", "")
                fila = pt.firmar_validador(clave, cid, mia, pub, pop, hora)
                if not pt.valida(fila, cid):
                    sys.exit("la clave del servidor validador no es válida (pub_key_hex y pop de `nintred identidad`)")
            out = json.loads(pedir(url + "/v1/peticion", json.dumps(fila).encode()) or b"{}")
            if a.orden == "validador":
                out["pub_key"] = fila["pub_key"]
        elif a.orden == "peticiones":
            out = json.loads(pedir(f"{url}/v1/peticion/{mia}"))
    except urllib.error.HTTPError as e:
        out = {"error": e.code, "detalle": e.read().decode(errors="replace")[:300]}
    except (urllib.error.URLError, OSError) as e:
        out = {"error": "red", "detalle": str(e)[:300]}
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()
