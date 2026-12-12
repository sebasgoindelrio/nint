"""Buzón público de la red de nodos NINT (HTTP, solo biblioteca estándar).

Para que cualquiera pueda unirse sin acceso al servidor: los nodos piden el alta, suben sus registros
firmados y descargan los de los demás. El buzón no puede falsificar nada: todo lo que guarda va
firmado por la clave del nodo, y cada nodo y cada firmante vuelve a comprobar las firmas.

  GET  /instalar.sh                  instalador de un nodo (y /archivos/<nombre> para sus ficheros)
  GET  /v1/red                       red, nodos aprobados (clave -> nombre), modelos y "nuevos_7d" (admitidos en 7 días)
  POST /v1/alta                      {"clave_publica","clase_hw","hora","firma"}  (firmado por esa clave)
  GET  /v1/alta/<clave>              {"estado": "aprobada" | "pendiente" | "desconocida"}; si aprobada, "orden" (número
                                     de nodo fundador: 1 = el primero) y "total"
  POST /v1/registros                 líneas JSON firmadas (respuestas y verificaciones) de nodos aprobados
  GET  /v1/registros/<nombre>/       ficheros de ese nodo con su tamaño
  GET  /v1/epocas                    épocas propuestas y sus ficheros (para los firmantes del comité)
  GET  /v1/epocas/<n>/<fichero>      un fichero de la época
  POST /v1/firmas/<n>                {"signer","signature"} de un miembro del comité (se comprueba aquí)
  GET  /v1/registros/<nombre>/<f>?desde=N   el fichero a partir del byte N
  POST /v1/reclamo                   {"tipo":"reclamo","nodo","cuenta","prueba"}: cuenta cosmos1… donde cobra
                                     un nodo admitido (firmada por su clave; se aplica en la época siguiente)
                                     o {"tipo":"reclamo2","nodo","llave","permiso","cuenta","prueba"}: código de reclamo
                                     de la app (llave de reclamo con permiso del nodo) que se pega en nint.ch/claim
  GET  /v1/reclamo/<clave>           {"estado": "hecho" (con "cuenta") | "pendiente" | "ninguno"}
  POST /v1/referido                  {"tipo":"referido","nodo","invitador","firma"}: qué nodo me invitó (una vez)
  GET  /v1/referido/<clave>          {"estado": "hecho" | "pendiente" | "ninguno", "invitador"}
  POST /v1/peticion                  retirar garantía {"tipo":"retiro","nodo","cantidad","hora","firma"} o ser
                                     validador {"tipo":"validador","nodo","pub_key","pop","hora","firma"} (nint_peticiones)
  GET  /v1/peticion/<clave>          {"retiro": {...} | null, "validador": {...} | null}: pendientes de entrar en una época
  POST /v1/escalada                  pedido o voto de escalada firmado por un nodo admitido (regla 8)
  GET  /v1/escaladas                 escaladas abiertas tras la última época liquidada (para votar)
  POST /v1/trabajo                   {"id","refund":cosmos1…,"minimo"}: un laboratorio registra un trabajo
  GET  /v1/trabajo/<id>?refund=cosmos1…   la caja (dirección sin clave) donde pagar ese trabajo
  GET  /v1/generador                 estado del generador de pruebas de las últimas épocas (faro + historia)
  POST /v1/tesoreria                 propuesta o voto de tesorería firmado por un nodo admitido
  GET  /v1/tesoreria                 propuestas que ya entraron en alguna época liquidada
  POST /v1/delegacion                {"tipo":"delegacion","node","delegado","hora","sig"}: quién vota por mí si no voto
  GET  /v1/delegacion/<clave>        {"estado": "hecho" | "pendiente" | "ninguno", "delegado"}
  GET  /v1/votaciones?nodo=<clave>   votaciones abiertas en palabras simples, recuento aproximado y mi voto
  GET  /v1/invitados/<clave>         {"total","segundo_nivel","entradas":[{"id","hora","trabajando","ultima_vez"}]}: quién entró
                                     con su código (sin claves) y si sigue trabajando
  GET  /v1/saldo/<clave>             NINT del nodo: saldo, recibido por su trabajo, depósito propio y de arranque
  GET  /v1/motor                     motor de inferencia activo, versiones candidatas y sus votaciones
  GET  /v1/hallazgos                 hallazgos más relevantes de las auditorías, en todos los idiomas del catálogo
                                     (nint_hallazgos.py; se recalcula al liquidar una época; conf "hallazgos_conf")
  POST /v1/traslado                  {"tipo":"traslado","clave_publica","equipo","hora","firma"}: este nodo funciona
                                     ahora en ese equipo (nint_copia); desde ahí solo se acepta su trabajo de ese equipo
  GET  /v1/traslado/<clave>          {"equipo","hora"} del último traslado (o "equipo": null)
  POST /v1/traspaso                  {"id","copia"}: copia cifrada de un nodo que espera a su equipo nuevo (1 hora)
  GET  /v1/traspaso/<id>             la entrega una sola vez y la borra

Uso: nint_buzon.py --conf /var/lib/nint-buzon/buzon.json
buzon.json: {"puerto", "red": red.json, "nodos": nodos.json, "modelos": modelos.json,
             "datos": dir propio, "fuentes": {"servidor": dir, "mac": dir}}
"""
import argparse, collections, datetime as dt, hashlib, json, re, ssl, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from nint_nodo import canon, firma_valida   # noqa: E402

MAX_CUERPO = 2 * 1024 * 1024
MAX_PENDIENTES = 2000
VOTACION_EPOCAS = 168      # = VotingEpochs de nint-cosmos/treasury_gov.go
ACTIVO_EPOCAS = 24         # un invitado «sigue trabajando» si recibió algo en las últimas 24 épocas (un día)
POR_MINUTO = 600           # peticiones por IP y minuto
HEX64 = re.compile(r"^[0-9a-f]{64}$")
EQUIPO_ID = re.compile(r"^[0-9a-f]{32}$")      # identificador al azar de una instalación (nint_copia)
TRASPASO_ID = re.compile(r"^[0-9a-f]{32}$")
TRASPASO_SEG = 3600                            # una copia para otro equipo espera como mucho 1 hora
PAPEL_RETRASO = 900                     # s: cuánto puede tardar en llegar un papel de préstamo ya firmado
NOMBRE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
DISTRIBUIDOS = {"instalar-nodo.sh", "instalar-nodo.ps1", "ciclo_nodo.py", "buzon.pem",
                "instalar-firmante.sh", "instalar-firmante.ps1", "nint_epoca.py", "nint_sorteo.py", "nint_firmante.py",
                "nint_firmante_red.py", "red.json", "nodos-inicio.json", "nint_nodo.py", "nint_enlace.py", "nint_policy_v2.py", "casos.json", "modelos.json",
                "ciclo-nodo.sh", "SHA256SUMS", "nint_escalada.py", "nint_emision.py", "nint_tesoreria.py", "nint_clientes.py", "nint_generador.py", "nint_generador_ia.py", "nint_motor.py",
                "nint_app.py", "nint_peticiones.py", "nint_puente_mac.py",
                "SHA256SUMS.firma", "nint_codigo_firmado.py"}
EPOCA_FICHEROS = {"export.json", "checkpoint.json", "registros.jsonl", "nodos.json", "modelos.json", "altas.jsonl", "reclamos.jsonl", "referidos.jsonl",
                  "peticiones.jsonl", "escaladas.jsonl", "pesos.json", "tesoreria.jsonl", "trabajos.jsonl", "incluidos.json", "pendientes.json", "retencion.json", "paquete.json", "LIQUIDADA"}
FICHERO = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}\.jsonl$")


def leer_json(p: Path, defecto=None):
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return defecto


_B32 = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"


def _polymod(v):
    g, c = [0x3b6a57b2, 0x26508e6d, 0x1ea119fa, 0x3d4233dd, 0x2a1462b3], 1
    for x in v:
        t = c >> 25
        c = ((c & 0x1ffffff) << 5) ^ x
        for i in range(5):
            if (t >> i) & 1:
                c ^= g[i]
    return c


def bech32(hrp: str, datos: bytes) -> str:
    acc, bits, v = 0, 0, []
    for b in datos:
        acc, bits = (acc << 8) | b, bits + 8
        while bits >= 5:
            bits -= 5
            v.append((acc >> bits) & 31)
    if bits:
        v.append((acc << (5 - bits)) & 31)
    exp = [ord(x) >> 5 for x in hrp] + [0] + [ord(x) & 31 for x in hrp]
    pm = _polymod(exp + v + [0] * 6) ^ 1
    return hrp + "1" + "".join(_B32[d] for d in v + [(pm >> 5 * (5 - i)) & 31 for i in range(6)])


def bech32_bytes(c: str) -> bytes:
    v = [_B32.index(x) for x in c[c.rfind("1") + 1:-6]]
    acc, bits, out = 0, 0, bytearray()
    for d in v:
        acc, bits = (acc << 5) | d, bits + 5
        if bits >= 8:
            bits -= 8
            out.append((acc >> bits) & 255)
    return bytes(out)


def cuenta_de_nodo(nodo: str) -> str:
    """NodeAccount de la cadena (auditor_binding.go): cuenta derivada de la clave, sin clave privada."""
    return bech32("cosmos", hashlib.sha256(("NINT-NODO-CUENTA-1\x00" + nodo).encode()).digest()[:20])


def titulo(p: dict) -> dict:
    """Título en palabras simples de una propuesta (ES y EN) y su tipo."""
    motivo = (p.get("memo") or "").strip()
    if p.get("generator"):
        t = ("generador", f"Nueva versión del generador de pruebas: {p['generator']}", f"New test generator version: {p['generator']}")
    elif p.get("software") == "motor":
        t = ("motor", f"Nuevo motor de los nodos {p.get('software_version')}", f"New node engine {p.get('software_version')}")
    elif p.get("software"):
        t = ("app", f"Nueva versión de la app {p.get('software_version')}", f"New app version {p.get('software_version')}")
    elif p.get("denom"):
        d = p["denom"]
        t = ("moneda", f"Dejar de aceptar pagos en {d[1:]}" if d.startswith("-") else f"Aceptar pagos en {d}",
             f"Stop accepting payments in {d[1:]}" if d.startswith("-") else f"Accept payments in {d}")
    else:
        n = f"{int(p.get('amount_unint', 0)) / 1e6:g} {p.get('coin') or 'NINT'}"
        t = ("pago", f"Pagar {n} del fondo común", f"Pay {n} from the common fund")
    return {"tipo": t[0], "titulo_es": t[1], "titulo_en": t[2], "motivo": motivo}


class Buzon:
    def __init__(self, conf: dict):
        self.conf = conf
        self.datos = Path(conf["datos"])
        (self.datos / "publico").mkdir(parents=True, exist_ok=True, mode=0o755)
        (self.datos / "altas").mkdir(parents=True, exist_ok=True)
        (self.datos / "reclamos").mkdir(parents=True, exist_ok=True, mode=0o755)
        (self.datos / "referidos").mkdir(parents=True, exist_ok=True, mode=0o755)
        (self.datos / "peticiones").mkdir(parents=True, exist_ok=True, mode=0o755)
        (self.datos / "escaladas").mkdir(parents=True, exist_ok=True, mode=0o755)
        (self.datos / "tesoreria").mkdir(parents=True, exist_ok=True, mode=0o755)
        (self.datos / "trabajos").mkdir(parents=True, exist_ok=True, mode=0o755)
        (self.datos / "traslados").mkdir(parents=True, exist_ok=True, mode=0o755)
        (self.datos / "traspasos").mkdir(parents=True, exist_ok=True, mode=0o700)
        self.traslados = {}
        for f in (self.datos / "traslados").glob("*.json"):
            t = leer_json(f, {}) or {}
            if HEX64.match(f.stem) and t.get("equipo"):
                self.traslados[f.stem] = t
        self.cerrojo = threading.Lock()
        self._cerrojo_hallazgos = threading.Lock()
        self.vistos = set()
        for f in (self.datos / "publico").rglob("*.jsonl"):
            for l in f.read_text(encoding="utf-8").splitlines():
                if l.strip():
                    self.vistos.add(hashlib.sha256(l.strip().encode()).hexdigest())
        self.peticiones = collections.defaultdict(collections.deque)

    # La lista de nodos se relee en cada petición: aprobar un nodo no exige reiniciar.
    def red(self) -> dict:
        red = leer_json(Path(self.conf["red"]), {})
        nodos = leer_json(Path(self.conf["nodos"]), {})
        nombres = red.get("nodes", {})
        return {"network": red.get("network"), "chain_id": red.get("chain_id"),
                "nodos": {k: nombres.get(k, k[:16]) for k in sorted(nodos)},
                "modelos": leer_json(Path(self.conf["modelos"]), {}).get("modelos", []),
                "modelos_laboratorio": self.modelos_laboratorio(), "nuevos_7d": self.nuevos_7d(),
                **({"pago_partido": True} if red.get("pago_partido") is True else {})}

    def modelos_laboratorio(self) -> list:
        """Modelos de laboratorios con trabajo abierto en la última época liquidada (se auditan enteros)."""
        ep = self.epocas()
        if ep is None:
            return []
        hechas = sorted((int(x.name) for x in ep.iterdir() if x.name.isdigit() and (x / "LIQUIDADA").exists()))
        if not hechas:
            return []
        import nint_clientes as cl
        m = leer_json(ep / str(hechas[-1]) / "export.json", {}).get("epochs", [{}])[-1].get("manifest", {})
        return cl.modelos_de_trabajos(m.get("trabajos"))

    def epocas(self) -> Path | None:
        return Path(self.conf["epocas"]) if self.conf.get("epocas") else None

    def firma(self, n: str, cuerpo: bytes) -> tuple[int, dict]:
        import nint_epoca as E
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        ep = self.epocas()
        if ep is None or not n.isdigit() or not (ep / n / "checkpoint.json").is_file():
            return 404, {"error": "época desconocida"}
        try:
            f = json.loads(cuerpo)
            if f["signer"] not in leer_json(Path(self.conf["red"]), {}).get("committee", []):
                return 403, {"error": "no es del comité"}
            cp = json.loads((ep / n / "checkpoint.json").read_text())
            Ed25519PublicKey.from_public_bytes(bytes.fromhex(f["signer"])).verify(bytes.fromhex(f["signature"]), E.DOMINIO + E.canonical(cp))
        except Exception:
            return 400, {"error": "firma no válida"}
        d = self.datos / "firmas" / n
        d.mkdir(parents=True, exist_ok=True, mode=0o755)
        (d / f"firma-{f['signer'][:16]}.json").write_text(json.dumps({"signer": f["signer"], "signature": f["signature"]}))
        return 200, {"estado": "guardada"}

    def carpeta(self, nombre: str) -> Path | None:
        if nombre in self.conf.get("fuentes", {}):
            return Path(self.conf["fuentes"][nombre])
        if NOMBRE.match(nombre):
            return self.datos / "publico" / nombre
        return None

    def limitar(self, ip: str) -> bool:
        ahora, q = time.time(), self.peticiones[ip]
        while q and q[0] < ahora - 60:
            q.popleft()
        q.append(ahora)
        return len(q) > POR_MINUTO

    def alta(self, d: dict) -> tuple[int, dict]:
        k = str(d.get("clave_publica", ""))
        if not HEX64.match(k) or not firma_valida(d, k) or d.get("tipo") != "alta":
            return 400, {"error": "alta mal firmada"}
        if k in self.red()["nodos"]:
            return 200, {"estado": "aprobada"}
        f = self.datos / "altas" / f"{k}.json"
        with self.cerrojo:
            if not f.exists():
                if sum(1 for _ in (self.datos / "altas").glob("*.json")) >= MAX_PENDIENTES:
                    return 503, {"error": "demasiadas altas pendientes"}
                f.write_text(json.dumps({k2: d[k2] for k2 in ("tipo", "clave_publica", "clase_hw", "hora", "firma") if k2 in d}))
        return 200, {"estado": "pendiente"}

    def reclamo(self, d: dict) -> tuple[int, dict]:
        import nint_epoca as E
        if not E.reclamo_valido(d, self.red()["chain_id"]):
            return 400, {"error": "reclamo mal firmado o cuenta no válida"}
        nodos = leer_json(Path(self.conf["nodos"]), {})
        if d["nodo"] not in nodos:
            return 403, {"error": "el nodo todavía no está admitido"}
        if "cuenta" in nodos[d["nodo"]]:
            return 200, {"estado": "hecho", "cuenta": nodos[d["nodo"]]["cuenta"]}
        with self.cerrojo:
            (self.datos / "reclamos" / f"{d['nodo']}.json").write_text(
                json.dumps({k: d[k] for k in E.CAMPOS_RECLAMO[d["tipo"]]}))
        return 200, {"estado": "pendiente"}

    def referido(self, d: dict) -> tuple[int, dict]:
        """"Me invitó X", firmado por el nodo. Se guarda aunque el nodo aún no esté aprobado (se pide en la
        instalación); entra en la primera época en que los dos nodos están en la lista. No se puede cambiar."""
        import nint_epoca as E
        if not E.referido_valido(d, self.red()["chain_id"]):
            return 400, {"error": "referido mal firmado"}
        if d["invitador"] not in self.red()["nodos"]:
            return 404, {"error": "no hay ningún nodo con esa clave en la red"}
        nodos = leer_json(Path(self.conf["nodos"]), {})
        if "invitado_por" in nodos.get(d["nodo"], {}):
            return 200, {"estado": "hecho", "invitador": nodos[d["nodo"]]["invitado_por"]}
        f = self.datos / "referidos" / f"{d['nodo']}.json"
        with self.cerrojo:
            if f.exists():
                return 200, dict(self.estado_referido(d["nodo"]))
            if len(list((self.datos / "referidos").glob("*.json"))) >= 10000:
                return 503, {"error": "demasiados referidos pendientes"}
            f.write_text(json.dumps({k: d[k] for k in ("tipo", "nodo", "invitador", "firma")}))
        return 200, {"estado": "pendiente", "invitador": d["invitador"]}

    def estado_referido(self, k: str) -> dict:
        if not HEX64.match(k):
            return {"estado": "ninguno"}
        nodos = leer_json(Path(self.conf["nodos"]), {})
        if "invitado_por" in nodos.get(k, {}):
            return {"estado": "hecho", "invitador": nodos[k]["invitado_por"]}
        f = self.datos / "referidos" / f"{k}.json"
        if f.exists():
            return {"estado": "pendiente", "invitador": leer_json(f, {}).get("invitador")}
        return {"estado": "ninguno"}

    def peticion(self, d: dict) -> tuple[int, dict]:
        """Retirar la garantía propia o pedir (dejar) ser validador, firmado por el nodo. Solo nodos admitidos.
        Se guarda una por nodo y tipo (la de hora más alta) hasta que entra en una época; decide la cadena."""
        import nint_peticiones as pt
        if not pt.valida(d, self.red()["chain_id"]):
            return 400, {"error": "petición mal firmada o incompleta"}
        if d["nodo"] not in leer_json(Path(self.conf["nodos"]), {}):
            return 403, {"error": "el nodo todavía no está admitido"}
        p = {k: d.get(k, "") for k in pt.CAMPOS[d["tipo"]]}
        f = self.datos / "peticiones" / f"{d['tipo']}-{d['nodo']}.json"
        with self.cerrojo:
            viejo = leer_json(f, None)
            if isinstance(viejo, dict) and viejo.get("hora", 0) >= p["hora"]:
                return 200, {"estado": "pendiente", "peticion": viejo}
            if not f.exists() and len(list((self.datos / "peticiones").glob("*.json"))) >= 10000:
                return 503, {"error": "demasiadas peticiones pendientes"}
            f.write_text(json.dumps(p))
        return 200, {"estado": "pendiente", "peticion": p}

    def estado_peticion(self, k: str) -> dict:
        if not HEX64.match(k):
            return {"retiro": None, "validador": None}
        return {t: leer_json(self.datos / "peticiones" / f"{t}-{k}.json", None) for t in ("retiro", "validador")}

    def escalada(self, d: dict) -> tuple[int, dict]:
        import nint_escalada as es
        cid, k, rec = self.red()["chain_id"], d.get("clave_publica"), d.get("recibo")
        if not (isinstance(k, str) and HEX64.match(k) and isinstance(rec, str) and HEX64.match(rec)):
            return 400, {"error": "falta la clave o el recibo"}
        if k not in leer_json(Path(self.conf["nodos"]), {}):
            return 403, {"error": "el nodo todavía no está admitido"}
        if d.get("tipo") == "voto_escalada":
            ok = isinstance(d.get("digest"), str) and len(d["digest"]) <= 128 and \
                es.firma_ok(k, es.mensaje_voto(cid, rec, bool(d.get("acepta")), d["digest"]), str(d.get("firma", "")))
            campos = ("tipo", "clave_publica", "recibo", "acepta", "digest", "firma")
        elif d.get("tipo") == "pedido_escalada":
            ok = isinstance(d.get("r_e"), int) and d["r_e"] > 0 and \
                es.firma_ok(k, es.mensaje_pedido(cid, rec, d["r_e"]), str(d.get("firma", "")))
            campos = ("tipo", "clave_publica", "recibo", "r_e", "firma")
        else:
            return 400, {"error": "tipo desconocido"}
        if not ok:
            return 400, {"error": "firma no válida"}
        fila = {c: d[c] for c in campos}
        carpeta = self.datos / "escaladas"
        with self.cerrojo:
            if sum(1 for _ in carpeta.glob("*.json")) >= 20 * MAX_PENDIENTES:
                return 503, {"error": "demasiadas escaladas pendientes"}
            (carpeta / f"{hashlib.sha256(canon(fila)).hexdigest()}.json").write_text(json.dumps(fila))
        return 200, {"estado": "guardado"}

    def tesoreria(self, d: dict) -> tuple[int, dict]:
        import nint_tesoreria as te
        cid = self.red()["chain_id"]
        if d.get("node") not in leer_json(Path(self.conf["nodos"]), {}):
            return 403, {"error": "el nodo todavía no está admitido"}
        if d.get("tipo") == "propuesta_tesoreria":
            fila = {k: d.get(k) for k in ("tipo", "id", "node", "to", "amount_unint", "memo", "sig")}
            if d.get("coin"):    # pago en otra moneda de la tesorería (stablecoins de los laboratorios)
                fila["coin"] = d["coin"]
            if d.get("denom"):   # propuesta de moneda de pago
                fila.update(to="", amount_unint=0, denom=d["denom"])
            if d.get("software"):   # propuesta de versión de software (motor o app)
                fila.update(to="", amount_unint=0, software=d["software"], software_version=d.get("software_version"),
                            software_hash=d.get("software_hash"))
            if d.get("generator"):   # propuesta de versión del generador
                fila.update(to="", amount_unint=0, generator=d["generator"], generator_hash=d.get("generator_hash"),
                            generator_origin=d.get("generator_origin"))
            ok = te.propuesta_valida(fila, cid)
        elif d.get("tipo") == "voto_tesoreria":
            fila = {k: d.get(k) for k in ("tipo", "id", "node", "yes", "sig")}
            ok = te.voto_valido(fila, cid)
        else:
            return 400, {"error": "tipo desconocido"}
        if not ok:
            return 400, {"error": "firma o datos no válidos"}
        carpeta = self.datos / "tesoreria"
        with self.cerrojo:
            if sum(1 for _ in carpeta.glob("*.json")) >= 20 * MAX_PENDIENTES:
                return 503, {"error": "demasiadas entradas pendientes"}
            (carpeta / f"{hashlib.sha256(canon(fila)).hexdigest()}.json").write_text(json.dumps(fila, ensure_ascii=False))
        return 200, {"estado": "guardado"}

    def trabajo(self, d: dict) -> tuple[int, dict]:
        import nint_clientes as cl
        fila = {k: d.get(k) for k in ("id", "refund", "minimo")}
        if d.get("modelo") is not None:   # auditoría del modelo completo de un laboratorio
            fila["modelo"] = d["modelo"]
        if not cl.registro_valido(fila):
            return 400, {"error": "id (letras, números, - o _), refund cosmos1…, minimo (1-100000) y, si va, un modelo "
                                  "con nombre, pesos/plantilla/sistema_sha256, plantilla con {p} y config H, L, I, V"}
        f = self.datos / "trabajos" / f"{fila['id']}.json"
        with self.cerrojo:
            if f.exists():
                return 409, {"error": "ese id ya está registrado"}
            if sum(1 for _ in f.parent.glob("*.json")) >= 20 * MAX_PENDIENTES:
                return 503, {"error": "demasiados trabajos pendientes"}
            f.write_text(json.dumps(fila))
        return 200, {"estado": "registrado", "caja": cl.caja(fila["id"], fila["refund"]),
                     "nota": "paga a la caja desde cualquier cartera; si no se hace en 30 días, se devuelve"}

    def propuestas(self) -> dict:
        ep = self.epocas()
        hechas = sorted((int(x.name) for x in ep.iterdir() if x.name.isdigit() and (x / "LIQUIDADA").exists())) if ep else []
        res = leer_json(ep / str(hechas[-1]) / "export.json", {}).get("result", {}).get("epochs", []) if hechas else []
        props, votos = {}, {}
        for r in res:
            for p in r.get("treasury_proposals", []):
                props.setdefault(p["id"], dict({k: p[k] for k in ("to", "amount_unint", "coin", "memo", "node", "denom", "generator",
                                                                 "generator_hash", "software", "software_version",
                                                                 "software_hash") if k in p}, epoca=r["epoch"]))
            for v in r.get("treasury_votes", []):
                votos.setdefault(v["id"], {"si": 0, "no": 0})["si" if v["yes"] else "no"] += 1
        return {"chain_id": self.red()["chain_id"], "propuestas": props, "votos_por_nodo": votos,
                "nota": "lo que cuenta es el peso de voto; la cadena decide al acabar la semana"}

    def motor(self) -> dict:
        """Para el ciclo de los nodos (nint_motor.py): el motor activo de la red (lo escribe el coordinador
        desde la cadena en motor.json), las versiones candidatas (manifiestos del vigía) y las votaciones
        de motor en curso. Nada de esto hay que creérselo: el nodo comprueba el sha256 de lo que baja y
        la cadena solo cuenta votos firmados."""
        import nint_motor as mo
        info = leer_json(Path(self.conf["motor"]), {}) if self.conf.get("motor") else {}
        cands = []
        d = Path(self.conf["motores"]) if self.conf.get("motores") else None
        if d and d.is_dir():
            for f in sorted(d.glob("*.json"))[-20:]:
                m = leer_json(f)
                if mo.manifiesto_valido(m):
                    cands.append(m)
        registradas = {x.get("hash") for x in info.get("motores", [])}
        ultima = info.get("epoca", 0)
        props = {}
        for i, p in self.propuestas()["propuestas"].items():
            if p.get("software") == "motor":
                estado = "registrada" if p["software_hash"] in registradas else \
                    ("voting" if ultima < p["epoca"] + VOTACION_EPOCAS else "cerrada")
                props[i] = {"huella": p["software_hash"], "version": p["software_version"], "epoca": p["epoca"], "estado": estado}
        return {"chain_id": self.red()["chain_id"], "epoca": ultima, "activo": info.get("activo"),
                "candidatos": cands, "propuestas": props}

    def escaladas_abiertas(self) -> dict:
        ep = self.epocas()
        hechas = sorted((int(x.name) for x in ep.iterdir() if x.name.isdigit() and (x / "LIQUIDADA").exists())) if ep else []
        if not hechas:
            return {"chain_id": self.red()["chain_id"], "epoca": 0, "abiertas": {}}
        m = leer_json(ep / str(hechas[-1]) / "export.json", {}).get("epochs", [{}])[-1].get("manifest", {})
        abiertas = {r: {k: e.get(k) for k in ("productor", "abierta", "r_e")}
                    for r, e in m.get("escaladas", {}).get("abiertas", {}).items()}
        return {"chain_id": self.red()["chain_id"], "epoca": hechas[-1], "abiertas": abiertas}

    def generador(self) -> dict:
        """Estado del generador de pruebas que dejan certificado las dos últimas épocas liquidadas."""
        ep = self.epocas()
        hechas = sorted((int(x.name) for x in ep.iterdir() if x.name.isdigit() and (x / "LIQUIDADA").exists())) if ep else []
        bloques, version, huella = {}, None, None
        epocas = leer_json(ep / str(hechas[-1]) / "export.json", {}).get("epochs", []) if hechas else []
        import hashlib, nint_generador as g
        for x in epocas[-2:]:
            b = x.get("manifest", {}).get("generador")
            if b:
                rec = b["estado"].get("receta") or g.RECETA_BASE
                try:   # versiones ia-*: su huella incluye nint_generador_ia.py
                    import nint_generador_ia as gi
                    h = gi.para(rec).huella(rec)
                except ImportError:
                    h = g.huella(rec)
                bloques[str(b["epoca_siguiente"])] = {"estado": b["estado"], "faro": b["faro"], "huella": h}
                version, huella = rec["version"], h
        if not bloques and self.conf.get("generador") and (epocas or not hechas):   # primera época con generador
            # (también en una red recién lanzada, sin épocas liquidadas: la época 1 parte del estado inicial)
            n, red = (hechas[-1] + 1, epocas[-1]["manifest"]["network"]) if epocas else (1, self.red()["network"])
            bloques[str(n)] = {"estado": g.estado_inicial(), "huella": g.huella(),
                               "faro": hashlib.sha256(f"NINT-GEN-INICIO-1|{red}|{n}".encode()).hexdigest()}
            version, huella = g.VERSION, g.huella()
        return {"chain_id": self.red()["chain_id"], "version": version, "huella": huella, "bloques": bloques}

    # --- Hallazgos públicos (web y app) ------------------------------------------------------------
    def hallazgos(self) -> dict:
        """Lo calcula nint_hallazgos.py solo con las épocas nuevas; se guarda hasta la siguiente liquidada
        o hasta que cambie la configuración (qué modelos se publican, criterio, estudios destacados)."""
        import nint_hallazgos as nh
        ep = self.epocas()
        ruta_conf = Path(self.conf["hallazgos_conf"]) if self.conf.get("hallazgos_conf") else None
        conf = leer_json(ruta_conf, {}) if ruta_conf else {}
        hechas = self.liquidadas()
        clave = (hechas[-1] if hechas else 0, ruta_conf.stat().st_mtime if ruta_conf and ruta_conf.exists() else 0)
        with self._cerrojo_hallazgos:
            cache = getattr(self, "_hallazgos", None)
            if cache and cache[0] == clave:
                return cache[1]
            vacio = nh.publicar(nh.estado_vacio(), conf)
            if ep is None or not hechas:
                return vacio
            try:
                est = nh.actualizar(ep, Path(self.conf["datos"]) / "hallazgos-estado.json")
                out = nh.publicar(est, conf)
            except Exception as exc:   # un dato raro no tumba el buzón: se reintenta en la siguiente petición
                sys.stderr.write(f"hallazgos: {type(exc).__name__}: {exc}\n")
                return (cache or (None, vacio))[1]
            self._hallazgos = (clave, out)
            return out

    # --- Número de nodo fundador -------------------------------------------------------------------
    def liquidadas(self) -> list:
        ep = self.epocas()
        return sorted((int(x.name) for x in ep.iterdir() if x.name.isdigit() and (x / "LIQUIDADA").exists())) if ep else []

    def orden_alta(self) -> dict:
        """clave -> número de nodo fundador. Los del génesis primero (en el orden de red.json), después
        los admitidos época a época (por la hora de su alta y la clave). Se recalcula al liquidar una época."""
        hechas = self.liquidadas()
        cache = getattr(self, "_orden", None)
        if cache and cache[0] == (hechas[-1] if hechas else 0):
            return cache[1]
        ep, orden, altas_hora, entrada = self.epocas(), {}, [], {}
        # Orden de los del génesis (empatan en la época 1): "orden_fundadores" de buzon.json (claves), si
        # está; si no, el de "nodes" en red.json.
        nombres = list(self.conf.get("orden_fundadores") or leer_json(Path(self.conf["red"]), {}).get("nodes", {}))
        for n in hechas:
            lista = leer_json(ep / str(n) / "nodos.json", {}) or {}
            nuevas = [k for k in lista if k not in orden]
            if not nuevas:
                continue
            horas = {}
            f = ep / str(n) / "altas.jsonl"
            if f.exists():
                for l in f.read_text(encoding="utf-8").splitlines():
                    try:
                        al = json.loads(l)
                        horas[al["clave_publica"]] = str(al.get("hora", ""))
                    except (ValueError, KeyError, TypeError):
                        pass
            pos = lambda k: (nombres.index(k) if k in nombres else len(nombres), horas.get(k, ""), k)
            for k in sorted(nuevas, key=pos):
                orden[k] = len(orden) + 1
            try:
                hora = (ep / str(n) / "LIQUIDADA").stat().st_mtime
            except OSError:
                hora = 0
            for k in nuevas:
                entrada[k] = hora
            if n != hechas[0]:   # los del génesis no cuentan como nuevos
                altas_hora.extend([hora] * len(nuevas))
        for k in sorted(k for k in leer_json(Path(self.conf["nodos"]), {}) if k not in orden):   # aún sin época liquidada
            orden[k] = len(orden) + 1
        self._orden = (hechas[-1] if hechas else 0, orden)
        self._altas_hora, self._entrada = altas_hora, entrada
        return orden

    def invitados(self, k: str) -> tuple[int, dict]:
        """Quién entró con el código de este nodo, sin claves: total, segundo nivel y, de cada invitado directo
        (del más reciente al más antiguo, 50 como mucho), la hora (redondeada a la hora) a la que entró, si
        sigue trabajando (recibió algo en las últimas ACTIVO_EPOCAS épocas liquidadas) y la última vez que
        recibió algo. La red no sabe si alguien desinstaló la app: solo ve que su nodo deja de trabajar."""
        if not HEX64.match(k) or k not in self.red()["nodos"]:
            return 404, {"error": "ese nodo no está en la red"}
        self.orden_alta()
        nodos = leer_json(Path(self.conf["nodos"]), {})
        directos = [x for x, v in nodos.items() if isinstance(v, dict) and v.get("invitado_por") == k]
        segundo = sum(1 for v in nodos.values() if isinstance(v, dict) and v.get("invitado_por") in directos)
        ultima = self.ultima_epoca_con_trabajo(set(directos))
        hechas = self.liquidadas()
        desde = (hechas[-1] - ACTIVO_EPOCAS + 1) if hechas else 0
        fmt = lambda h: dt.datetime.fromtimestamp(h - h % 3600, dt.timezone.utc).strftime("%Y-%m-%dT%H:00:00Z")
        entradas = []
        for x in sorted(directos, key=lambda x: self._entrada.get(x, 0), reverse=True)[:50]:
            n = ultima.get(x)
            # "id": señal fija de ese invitado para que la web le ponga un apodo; no deja sacar su clave
            entradas.append({"id": hashlib.sha256(f"invitado:{k}:{x}".encode()).hexdigest()[:12],
                             "hora": fmt(self._entrada.get(x, 0)), "trabajando": n is not None and n >= desde,
                             "ultima_vez": fmt(self.hora_de_epoca(n)) if n is not None else None})
        return 200, {"total": len(directos), "segundo_nivel": segundo, "entradas": entradas}

    def ultima_epoca_con_trabajo(self, claves: set) -> dict:
        """clave -> última época liquidada en la que recibió algo por su trabajo (solo las claves pedidas)."""
        out = {}
        for r in self.resultados():
            n = r.get("epoch")
            if not isinstance(n, int):
                continue
            for c, v in (r.get("credits") or {}).items():
                if c in claves and int(v) > 0 and n > out.get(c, -1):
                    out[c] = n
        return out

    def hora_de_epoca(self, n: int) -> float:
        """Cuándo se liquidó la época n (la marca LIQUIDADA); 0 si no se sabe."""
        try:
            return (self.epocas() / str(n) / "LIQUIDADA").stat().st_mtime
        except (OSError, TypeError):
            return 0

    def nuevos_7d(self) -> int:
        """Nodos admitidos en épocas liquidadas en los últimos 7 días (sin contar los del génesis)."""
        if self.epocas() is None:
            return 0
        self.orden_alta()
        return sum(1 for h in getattr(self, "_altas_hora", []) if h >= time.time() - 7 * 86400)

    def estado_alta(self, k: str) -> dict:
        if k in self.red()["nodos"]:
            orden = self.orden_alta()
            nodos = leer_json(Path(self.conf["nodos"]), {})
            invitados = sum(1 for v in nodos.values() if isinstance(v, dict) and v.get("invitado_por") == k)
            return {"estado": "aprobada", "invitados": invitados,
                    **({"orden": orden[k], "total": len(orden)} if k in orden else {})}
        return {"estado": "pendiente" if HEX64.match(k) and (self.datos / "altas" / f"{k}.json").exists() else "desconocida"}

    # --- Delegación y votaciones --------------------------------------------------------------------
    def resultados(self) -> list:
        hechas = self.liquidadas()
        return leer_json(self.epocas() / str(hechas[-1]) / "export.json", {}).get("result", {}).get("epochs", []) if hechas else []

    def delegaciones_en_cadena(self, res: list | None = None) -> dict:
        """nodo -> {"delegado", "time"} según lo que ya entró en épocas liquidadas (la más reciente)."""
        out = {}
        for r in (self.resultados() if res is None else res):
            for d in r.get("delegations", []):
                if d["time"] > out.get(d["node"], {}).get("time", 0):
                    out[d["node"]] = {"delegado": d["delegate"], "time": d["time"]}
        return out

    def delegacion(self, d: dict) -> tuple[int, dict]:
        import nint_tesoreria as te
        cid, nodos = self.red()["chain_id"], self.red()["nodos"]
        x = {"node": d.get("node"), "delegate": d.get("delegado"), "time": d.get("hora"), "sig": d.get("sig")}
        if not te.delegacion_valida(x, cid):
            return 400, {"error": "delegación mal firmada (node, delegado de 64 hex o \"\", hora en segundos, sig)"}
        if x["node"] not in nodos:
            return 403, {"error": "el nodo todavía no está admitido"}
        if x["delegate"] and x["delegate"] not in nodos:
            return 404, {"error": "no hay ningún nodo con esa clave en la red"}
        if abs(x["time"] - time.time()) > 86400:
            return 400, {"error": "la hora no cuadra con la de ahora"}
        f = self.datos / "tesoreria" / f"delegacion-{x['node']}.json"
        with self.cerrojo:
            prev = leer_json(f, {}) or {}
            if prev.get("hora", 0) >= x["time"]:
                return 409, {"error": "ya hay una delegación más reciente"}
            f.write_text(json.dumps({"tipo": "delegacion", "node": x["node"], "delegado": x["delegate"],
                                     "hora": x["time"], "sig": x["sig"]}))
        return 200, {"estado": "pendiente", "delegado": x["delegate"] or None}

    def estado_delegacion(self, k: str) -> dict:
        if not HEX64.match(k):
            return {"estado": "ninguno"}
        hecha = self.delegaciones_en_cadena().get(k)
        f = leer_json(self.datos / "tesoreria" / f"delegacion-{k}.json", {}) or {}
        if f and f.get("hora", 0) > (hecha or {}).get("time", 0):
            return {"estado": "pendiente", "delegado": f.get("delegado") or None}
        if hecha and hecha["delegado"]:
            return {"estado": "hecho", "delegado": hecha["delegado"]}
        return {"estado": "ninguno", "delegado": None}

    def pesos_voto(self) -> tuple[dict, dict, bool]:
        """(cuenta -> peso, nodo -> cuenta, exacto). De `nintred pesos` si el coordinador lo deja
        (conf "pesos" o pesos.json de la última época); si no, un voto por nodo (aproximado)."""
        hechas = self.liquidadas()
        for f in ([Path(self.conf["pesos"])] if self.conf.get("pesos") else []) + \
                 ([self.epocas() / str(hechas[-1]) / "pesos.json"] if hechas else []):
            p = leer_json(f)
            if isinstance(p, dict) and p.get("cuentas"):
                return p["cuentas"], p.get("nodos", {}), True
        nodos = self.red()["nodos"]
        return {k: 1 for k in nodos}, {k: k for k in nodos}, False

    def votaciones(self, yo: str) -> dict:
        import datetime as _dt
        res = self.resultados()
        ultima = self.liquidadas()[-1] if self.liquidadas() else 0
        props = self.propuestas()["propuestas"]
        votos = {}
        for r in res:
            for v in r.get("treasury_votes", []):
                votos.setdefault(v["id"], {}).setdefault(v["node"], v["yes"])
        # votos aún sin época (los que acaban de llegar al buzón)
        import nint_tesoreria as te
        cid = self.red()["chain_id"]
        for f in (self.datos / "tesoreria").glob("*.json"):
            e = leer_json(f, {}) or {}
            if e.get("tipo") == "voto_tesoreria" and te.voto_valido({k: e.get(k) for k in ("id", "node", "yes", "sig")}, cid):
                votos.setdefault(e["id"], {}).setdefault(e["node"], e["yes"])
        pesos, cuenta_de, exacto = self.pesos_voto()
        delegs = {k: v["delegado"] for k, v in self.delegaciones_en_cadena(res).items() if v["delegado"]}
        cuenta = lambda n: cuenta_de.get(n, n)
        total = sum(pesos.values()) or 1
        tope = total * 21 // 100
        lista = []
        for i, p in sorted(props.items(), key=lambda x: -x[1]["epoca"]):
            cierra = p["epoca"] + VOTACION_EPOCAS
            if ultima >= cierra:
                continue
            directos = {cuenta(n): y for n, y in votos.get(i, {}).items()}
            si = sum(pesos.get(c, 0) for c, y in directos.items() if y)
            no = sum(pesos.get(c, 0) for c, y in directos.items() if not y)
            llevado = {}
            for n, dl in sorted(delegs.items()):
                c, cd = cuenta(n), cuenta(dl)
                if c in directos or cd not in directos or c == cd:
                    continue
                w = min(pesos.get(c, 0), tope - min(llevado.get(cd, 0), tope))
                llevado[cd] = llevado.get(cd, 0) + w
                si, no = (si + w, no) if directos[cd] else (si, no + w)
            mi = votos.get(i, {}).get(yo)
            via = mi is None and yo in delegs and delegs[yo] in votos.get(i, {})
            lista.append({"id": i, **titulo(p), "abre": p["epoca"], "cierra": cierra,
                          "cierra_hora": (_dt.datetime.now(_dt.timezone.utc) + _dt.timedelta(hours=cierra - ultima)).strftime("%Y-%m-%dT%H:00Z"),
                          "si_pct": round(100 * si / total, 1), "no_pct": round(100 * no / total, 1),
                          "participacion_pct": round(100 * (si + no) / total, 1),
                          "mi_voto": mi if mi is not None else (votos[i][delegs[yo]] if via else None), "via_delegado": via})
        mio = self.estado_delegacion(yo) if HEX64.match(yo) else {}
        return {"chain_id": cid, "epoca": ultima, "exacto": exacto,
                "mi_peso": pesos.get(cuenta(yo), 0) if HEX64.match(yo) else 0,
                "mi_delegado": mio.get("delegado"), "mi_invitador": self.estado_referido(yo).get("invitador") or "",
                "votaciones": lista,
                "reglas": "aprobada con participación >= 50 %, al menos 3 votantes y 2/3 de sí; tu voto directo manda sobre tu delegación"}

    # --- Saldo del nodo (lo que la app enseña como «NINT recibidos») ------------------------------------
    def _abci(self, path: str, data: bytes) -> bytes:
        import base64, urllib.request
        cuerpo = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "abci_query",
                             "params": {"path": path, "data": data.hex()}}).encode()
        req = urllib.request.Request(self.conf["rpc"], data=cuerpo, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as r:
            res = json.load(r)["result"]["response"]
        if res.get("code"):
            raise ValueError(res.get("log"))
        return base64.b64decode(res.get("value") or "")

    def _saldo_banco(self, cuenta: str) -> int:
        def campo(n, t):
            t = t.encode()
            return bytes((n << 3 | 2, len(t))) + t
        raw = self._abci("/cosmos.bank.v1beta1.Query/Balance", campo(1, cuenta) + campo(2, "unint"))
        def campos(b):
            i = 0
            while i < len(b):
                tag, i = b[i], i + 1
                ln, sh = 0, 0
                while True:
                    x, i = b[i], i + 1
                    ln |= (x & 127) << sh; sh += 7
                    if x < 128:
                        break
                yield tag >> 3, b[i:i + ln]; i += ln
        coin = dict(campos(dict(campos(raw)).get(1, b"")))
        return int(coin.get(2, b"0") or b"0")

    def _guardado(self, clave: bytes) -> bytes:
        return self._abci("/store/nint/key", clave)

    def saldo(self, k: str) -> tuple[int, dict]:
        if not HEX64.match(k):
            return 400, {"error": "clave no válida"}
        if k not in self.red()["nodos"]:
            return 404, {"error": "ese nodo no está en la red"}
        cache = getattr(self, "_saldos", {})
        if k in cache and cache[k][0] > time.time() - 60:
            return 200, cache[k][1]
        nodos = leer_json(Path(self.conf["nodos"]), {})
        cuenta = nodos.get(k, {}).get("cuenta") or (self.conf.get("cuentas_genesis") or {}).get(k) or cuenta_de_nodo(k)
        recibido = 0
        for r in self.resultados():
            recibido += int((r.get("credits") or {}).get(k, 0)) - int((r.get("fines") or {}).get(k, 0))
        out = {"cuenta": cuenta, "reclamada": bool(nodos.get(k, {}).get("cuenta")), "decimales": 6,
               "epoca": self.liquidadas()[-1] if self.liquidadas() else 0, "recibido_unint": max(0, recibido)}
        if self.conf.get("rpc"):
            try:
                a = bech32_bytes(cuenta)
                out["saldo_unint"] = self._saldo_banco(cuenta)
                v = self._guardado(bytes([15]) + a)
                propio = int.from_bytes(v, "big") if len(v) == 8 else 0
                v = self._guardado(bytes([11]) + a)
                arranque = None
                if len(v) == 25:
                    dado, devuelto, multas = (int.from_bytes(v[i:i + 8], "big") for i in (0, 8, 16))
                    propio += max(0, devuelto - multas)
                    arranque = {"adelantado_unint": dado, "cubierto_unint": min(devuelto, dado), "falta_unint": max(0, dado - devuelto)}
                out.update(deposito_propio_unint=propio, deposito_arranque=arranque)
            except Exception as e:   # la cadena no responde: se da al menos lo recibido según las épocas
                out["aviso"] = f"cadena no disponible: {type(e).__name__}"
        cache[k] = (time.time(), out)
        self._saldos = cache
        return 200, out

    def estado_reclamo(self, k: str) -> dict:
        c = leer_json(Path(self.conf["nodos"]), {}).get(k, {}).get("cuenta") if HEX64.match(k) else None
        if c:
            return {"estado": "hecho", "cuenta": c}
        return {"estado": "pendiente" if HEX64.match(k) and (self.datos / "reclamos" / f"{k}.json").exists() else "ninguno"}

    def papel_de_prestamo(self, r: dict, red: dict, ahora: float | None = None) -> bool:
        """Un papel de préstamo (nint_prestamo.py) solo entra si la red paga el modelo partido y coincide con
        el reparto publicado ahora: quien firma tiene de verdad un trozo de ese coordinador y ese modelo, no
        declara más memoria de la asignada y la ventana ni es de antes ni pasa del plazo. Cuánto cobra lo
        dice la asignación de la red, no este papel."""
        if red.get("pago_partido") is not True:
            return False
        import time
        import nint_prestamo as pr
        import nint_presta as P
        if not pr.papel_valido(r, red["network"], red["nodos"]):
            return False
        o = leer_json(Path(self.conf.get("presta_publico", "/var/www/nint-descargas/presta.json")), {})
        que = P.datos_papel(o, r["clave_publica"])
        ahora = ahora or time.time()
        return (que is not None and all(r[k] == que[k] for k in ("coordinador", "pesos_sha256", "memoria_coordinador_gb"))
                and r["memoria_gb"] <= que["memoria_gb"] and r["hasta"] <= que["hasta"]
                and ahora - PAPEL_RETRASO <= r["desde"] <= ahora + 120)

    def asignacion_de_la_red(self, r: dict, red: dict) -> bool:
        """Quién prestó cuánto a quién, firmado por la red (red.json "presta_firmante")."""
        if red.get("pago_partido") is not True:
            return False
        import nint_prestamo as pr
        firmante = leer_json(Path(self.conf["red"]), {}).get("presta_firmante")
        return (bool(firmante) and pr.asignacion_valida(r, red["network"], firmante) and r["coordinador"] in red["nodos"]
                and all(k in red["nodos"] for k in r["memorias"]))

    # ---- traslado de un nodo a otro equipo (nint_copia): nunca dos equipos con la misma llave
    def traslado(self, d: dict) -> tuple[int, dict]:
        k, eq, hora = str(d.get("clave_publica", "")), str(d.get("equipo", "")), str(d.get("hora", ""))
        if d.get("tipo") != "traslado" or not HEX64.match(k) or not EQUIPO_ID.match(eq) or not firma_valida(d, k):
            return 400, {"error": "traslado mal firmado"}
        try:
            t = dt.datetime.strptime(hora, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc).timestamp()
        except ValueError:
            return 400, {"error": "hora no válida"}
        if abs(t - time.time()) > 86400:
            return 400, {"error": "la hora no cuadra con la de ahora"}
        if k not in self.red()["nodos"]:
            return 403, {"error": "el nodo todavía no está admitido"}
        with self.cerrojo:
            prev = self.traslados.get(k) or {}
            if prev.get("equipo") == eq:
                return 200, {"estado": "hecho", "equipo": eq, "hora": prev.get("hora")}
            if prev.get("hora", "") >= hora:
                return 409, {"error": "ya hay un traslado más reciente"}
            fila = {k2: d[k2] for k2 in ("tipo", "clave_publica", "equipo", "hora", "firma")}
            (self.datos / "traslados" / f"{k}.json").write_text(json.dumps(fila))
            self.traslados[k] = fila
        return 200, {"estado": "hecho", "equipo": eq, "hora": hora}

    def estado_traslado(self, k: str) -> dict:
        t = self.traslados.get(k) or {}
        return {"equipo": t.get("equipo"), "hora": t.get("hora")}

    def traspaso(self, d: dict) -> tuple[int, dict]:
        i, copia = str(d.get("id", "")), d.get("copia")
        if not TRASPASO_ID.match(i) or not isinstance(copia, dict) or copia.get("formato") != "nint-copia-nodo" \
                or len(json.dumps(copia)) > 8192 or not HEX64.match(str(copia.get("clave_publica", ""))):
            return 400, {"error": "traspaso no válido"}
        if copia["clave_publica"] not in self.red()["nodos"]:
            return 403, {"error": "el nodo todavía no está admitido"}
        carpeta = self.datos / "traspasos"
        with self.cerrojo:
            for f in carpeta.glob("*.json"):            # los caducados se borran aquí
                if f.stat().st_mtime < time.time() - TRASPASO_SEG:
                    f.unlink(missing_ok=True)
            if sum(1 for _ in carpeta.glob("*.json")) >= 500:
                return 503, {"error": "demasiados traspasos pendientes"}
            if (carpeta / f"{i}.json").exists():
                return 409, {"error": "ese id ya existe"}
            (carpeta / f"{i}.json").write_text(json.dumps(copia))
        caduca = dt.datetime.fromtimestamp(time.time() + TRASPASO_SEG, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return 200, {"estado": "esperando", "caduca": caduca}

    def recoger_traspaso(self, i: str) -> tuple[int, dict]:
        if not TRASPASO_ID.match(i):
            return 404, {"error": "no existe"}
        f = self.datos / "traspasos" / f"{i}.json"
        with self.cerrojo:
            if not f.exists():
                return 404, {"error": "no existe o ya se recogió"}
            viejo = f.stat().st_mtime < time.time() - TRASPASO_SEG
            copia = leer_json(f, None)
            f.unlink(missing_ok=True)                  # una sola vez
        if viejo or not isinstance(copia, dict):
            return 410, {"error": "caducado"}
        return 200, {"copia": copia}

    def registros(self, cuerpo: bytes, equipo: str = "") -> tuple[int, dict]:
        red = self.red()
        nodos = red["nodos"]
        ok, malos, repetidos, otro_equipo = 0, 0, 0, 0
        hoy = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
        lineas = []
        for l in cuerpo.decode("utf-8", "replace").splitlines():
            l = l.strip()
            if not l:
                continue
            try:
                r = json.loads(l)
            except ValueError:
                malos += 1; continue
            k = r.get("clave_publica") if isinstance(r, dict) else None
            if isinstance(r, dict) and r.get("tipo") == "asignacion_presta":   # la firma la red, no un nodo
                if not self.asignacion_de_la_red(r, red):
                    malos += 1; continue
                k = "asignaciones"
            elif k not in nodos or r.get("tipo") not in ("respuesta", "verificacion", "prestamo") or not firma_valida(r, k):
                malos += 1; continue
            elif r["tipo"] == "prestamo" and not self.papel_de_prestamo(r, red):
                malos += 1; continue
            if k in self.traslados and self.traslados[k].get("equipo") != equipo:
                otro_equipo += 1; continue           # este nodo ya funciona en otro equipo
            linea = json.dumps(r, ensure_ascii=False)
            h = hashlib.sha256(linea.encode()).hexdigest()
            if h in self.vistos:
                repetidos += 1; continue
            lineas.append((k, h, linea))
        with self.cerrojo:
            for k, h, linea in lineas:
                if h in self.vistos:
                    repetidos += 1; continue
                d = self.datos / "publico" / k[:16]
                d.mkdir(exist_ok=True, mode=0o755)
                with (d / f"{hoy}.jsonl").open("a", encoding="utf-8") as fh:
                    fh.write(linea + "\n")
                self.vistos.add(h); ok += 1
        if otro_equipo and not (ok or malos or repetidos):
            return 409, {"error": "este nodo funciona ahora en otro equipo", "trasladado": True}
        return 200, {"guardados": ok, "rechazados": malos, "repetidos": repetidos, "otro_equipo": otro_equipo}


def manejador(b: Buzon):
    class H(BaseHTTPRequestHandler):
        server_version = "nint-buzon/1"
        timeout = 30   # un cliente lento no retiene el hilo

        def setup(self):
            # Con TLS, el saludo se hace aquí (en el hilo de la conexión, con límite de tiempo) y no al aceptar.
            self.request.settimeout(self.timeout)
            if isinstance(self.request, ssl.SSLSocket):
                self.request.do_handshake()
            super().setup()

        def responder(self, codigo, obj=None, crudo: bytes | None = None):
            datos = crudo if crudo is not None else json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(codigo)
            self.send_header("Content-Type", "application/octet-stream" if crudo is not None else "application/json")
            self.send_header("Content-Length", str(len(datos)))
            self.end_headers()
            self.wfile.write(datos)

        def log_message(self, fmt, *args):
            sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))

        def do_GET(self):
            if b.limitar(ip_cliente(self)):
                return self.responder(429, {"error": "demasiadas peticiones"})
            u = urlparse(self.path)
            partes = [p for p in u.path.split("/") if p]
            atajos = {"instalar.sh": "instalar-nodo.sh", "instalar.ps1": "instalar-nodo.ps1",
                      "instalar-firmante.sh": "instalar-firmante.sh", "instalar-firmante.ps1": "instalar-firmante.ps1"}
            if (len(partes) == 1 and partes[0] in atajos) or (len(partes) == 2 and partes[0] == "archivos"):
                nombre = atajos.get(partes[0], partes[-1])
                carpeta = Path(b.conf.get("archivos", "/nonexistent"))
                if nombre in DISTRIBUIDOS and (carpeta / nombre).is_file():
                    return self.responder(200, crudo=(carpeta / nombre).read_bytes())
                return self.responder(404, {"error": "no existe"})
            if partes == ["v1", "red"]:
                return self.responder(200, b.red())
            if partes[:2] == ["v1", "epocas"] and b.epocas() is not None:
                ep = b.epocas()
                if len(partes) == 2:
                    nums = sorted((int(x.name) for x in ep.iterdir() if x.name.isdigit()))[-50:]
                    return self.responder(200, {str(n): sorted(f.name for f in (ep / str(n)).iterdir() if f.name in EPOCA_FICHEROS) for n in nums})
                if len(partes) == 4 and partes[2].isdigit() and partes[3] in EPOCA_FICHEROS and (ep / partes[2] / partes[3]).is_file():
                    return self.responder(200, crudo=(ep / partes[2] / partes[3]).read_bytes())
                return self.responder(404, {"error": "no existe"})
            if len(partes) == 3 and partes[:2] == ["v1", "alta"]:
                return self.responder(200, b.estado_alta(partes[2]))
            if len(partes) == 3 and partes[:2] == ["v1", "traslado"]:
                return self.responder(200, b.estado_traslado(partes[2]))
            if len(partes) == 3 and partes[:2] == ["v1", "traspaso"]:
                return self.responder(*b.recoger_traspaso(partes[2]))
            if len(partes) == 3 and partes[:2] == ["v1", "delegacion"]:
                return self.responder(200, b.estado_delegacion(partes[2]))
            if len(partes) == 3 and partes[:2] == ["v1", "invitados"]:
                return self.responder(*b.invitados(partes[2]))
            if len(partes) == 3 and partes[:2] == ["v1", "saldo"]:
                return self.responder(*b.saldo(partes[2]))
            if partes == ["v1", "votaciones"]:
                return self.responder(200, b.votaciones((parse_qs(u.query).get("nodo") or [""])[0]))
            if len(partes) == 3 and partes[:2] == ["v1", "reclamo"]:
                return self.responder(200, b.estado_reclamo(partes[2]))
            if len(partes) == 3 and partes[:2] == ["v1", "referido"]:
                return self.responder(200, b.estado_referido(partes[2]))
            if len(partes) == 3 and partes[:2] == ["v1", "peticion"]:
                return self.responder(200, b.estado_peticion(partes[2]))
            if partes == ["v1", "escaladas"]:
                return self.responder(200, b.escaladas_abiertas())
            if partes == ["v1", "motor"]:
                return self.responder(200, b.motor())
            if partes == ["v1", "generador"]:
                return self.responder(200, b.generador())
            if partes == ["v1", "hallazgos"]:
                return self.responder(200, b.hallazgos())
            if len(partes) == 3 and partes[:2] == ["v1", "trabajo"]:
                import nint_clientes as cl
                refund = (parse_qs(u.query).get("refund") or [""])[0]
                return self.responder(200, {"id": partes[2], "caja": cl.caja(partes[2], refund)}) if cl.registro_valido(
                    {"id": partes[2], "refund": refund, "minimo": 1}) else self.responder(400, {"error": "id o refund no válidos"})
            if partes == ["v1", "tesoreria"]:
                return self.responder(200, b.propuestas())
            if len(partes) in (3, 4) and partes[:2] == ["v1", "registros"]:
                d = b.carpeta(partes[2])
                if d is None or not d.is_dir():
                    return self.responder(404, {"error": "no existe"})
                if len(partes) == 3:
                    return self.responder(200, {f.name: f.stat().st_size for f in sorted(d.glob("*.jsonl")) if FICHERO.match(f.name)})
                if not FICHERO.match(partes[3]) or not (d / partes[3]).is_file():
                    return self.responder(404, {"error": "no existe"})
                desde = int((parse_qs(u.query).get("desde") or ["0"])[0] or 0)
                with (d / partes[3]).open("rb") as fh:
                    fh.seek(max(0, desde))
                    return self.responder(200, crudo=fh.read(8 * 1024 * 1024))
            self.responder(404, {"error": "ruta desconocida"})

        def do_POST(self):
            if b.limitar(ip_cliente(self)):
                return self.responder(429, {"error": "demasiadas peticiones"})
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0 or n > MAX_CUERPO:
                return self.responder(413, {"error": "cuerpo vacío o demasiado grande"})
            cuerpo = self.rfile.read(n)
            if self.path == "/v1/alta":
                try:
                    d = json.loads(cuerpo)
                except ValueError:
                    return self.responder(400, {"error": "JSON no válido"})
                return self.responder(*b.alta(d if isinstance(d, dict) else {}))
            if self.path == "/v1/reclamo":
                try:
                    d = json.loads(cuerpo)
                except ValueError:
                    return self.responder(400, {"error": "JSON no válido"})
                return self.responder(*b.reclamo(d if isinstance(d, dict) else {}))
            if self.path == "/v1/referido":
                try:
                    d = json.loads(cuerpo)
                except ValueError:
                    return self.responder(400, {"error": "JSON no válido"})
                return self.responder(*b.referido(d if isinstance(d, dict) else {}))
            if self.path == "/v1/peticion":
                try:
                    d = json.loads(cuerpo)
                except ValueError:
                    return self.responder(400, {"error": "JSON no válido"})
                return self.responder(*b.peticion(d if isinstance(d, dict) else {}))
            if self.path == "/v1/trabajo":
                try:
                    d = json.loads(cuerpo)
                except ValueError:
                    return self.responder(400, {"error": "JSON no válido"})
                return self.responder(*b.trabajo(d if isinstance(d, dict) else {}))
            if self.path == "/v1/tesoreria":
                try:
                    d = json.loads(cuerpo)
                except ValueError:
                    return self.responder(400, {"error": "JSON no válido"})
                return self.responder(*b.tesoreria(d if isinstance(d, dict) else {}))
            if self.path == "/v1/delegacion":
                try:
                    d = json.loads(cuerpo)
                except ValueError:
                    return self.responder(400, {"error": "JSON no válido"})
                return self.responder(*b.delegacion(d if isinstance(d, dict) else {}))
            if self.path == "/v1/escalada":
                try:
                    d = json.loads(cuerpo)
                except ValueError:
                    return self.responder(400, {"error": "JSON no válido"})
                return self.responder(*b.escalada(d if isinstance(d, dict) else {}))
            if self.path.startswith("/v1/firmas/"):
                return self.responder(*b.firma(self.path[len("/v1/firmas/"):], cuerpo))
            if self.path in ("/v1/traslado", "/v1/traspaso"):
                try:
                    d = json.loads(cuerpo)
                except ValueError:
                    return self.responder(400, {"error": "JSON no válido"})
                d = d if isinstance(d, dict) else {}
                return self.responder(*(b.traslado(d) if self.path == "/v1/traslado" else b.traspaso(d)))
            if self.path == "/v1/registros":
                return self.responder(*b.registros(cuerpo, self.headers.get("X-NINT-Equipo", "")))
            self.responder(404, {"error": "ruta desconocida"})
    return H


def ip_cliente(h) -> str:
    """Detrás de Caddy (en esta misma máquina) la IP real viene en X-Forwarded-For."""
    ip = h.client_address[0]
    if ip == "127.0.0.1" and h.headers.get("X-Forwarded-For"):
        return h.headers["X-Forwarded-For"].split(",")[-1].strip()
    return ip


def servidor(b: Buzon, escucha: str, puerto: int, tls: dict | None):
    srv = ThreadingHTTPServer((escucha, puerto), manejador(b))
    srv.daemon_threads = True
    if tls:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        # Solo TLS 1.2 con ECDHE y AES-GCM/ChaCha20: el curl de macOS (LibreSSL) falla con el TLS 1.3 por
        # defecto de OpenSSL 3.5 (grupos poscuánticos), y lo que va dentro está firmado igualmente.
        ctx.minimum_version = ctx.maximum_version = ssl.TLSVersion.TLSv1_2
        ctx.set_ciphers("ECDHE+AESGCM:ECDHE+CHACHA20")
        ctx.load_cert_chain(tls["cert"], tls["clave"])
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True, do_handshake_on_connect=False)
    return srv


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--conf", required=True)
    a = ap.parse_args()
    conf = json.loads(Path(a.conf).read_text())
    b = Buzon(conf)
    # "escuchas": varias entradas a la vez (p. ej. la de Caddy en 127.0.0.1 y la antigua con clave fija).
    escuchas = conf.get("escuchas") or [{"escucha": conf.get("escucha", "0.0.0.0"), "puerto": conf.get("puerto", 8740), "tls": conf.get("tls")}]
    srvs = [servidor(b, e["escucha"], int(e["puerto"]), e.get("tls")) for e in escuchas]
    for srv in srvs[1:]:
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    srvs[0].serve_forever()


if __name__ == "__main__":
    main()
