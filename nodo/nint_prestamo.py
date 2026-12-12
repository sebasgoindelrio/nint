"""Pago del trabajo de «prestar memoria» (modelo partido entre nodos). Solo en la red definitiva.

Decisión de Sebastian (12 dic 2026): quien presta memoria para auditar un modelo grande también cobra,
pero solo en la red definitiva (red.json "pago_partido": true). En el piloto todo sigue igual.

Reglas:
- Cada equipo que presta firma con la llave de su nodo un PAPEL DE PRÉSTAMO cuando empieza a prestar:
  {"tipo": "prestamo", "v": 1, "red", "clave_publica" (quien presta), "coordinador", "pesos_sha256",
   "memoria_gb" (lo que presta), "memoria_coordinador_gb" (lo que pone el coordinador), "desde", "hasta"
   (hora unix), "firma"}. Lo sube al buzón y entra en la época como un registro más.
- El coordinador sube sus respuestas como cualquier nodo, con "partido": true. Se comprueban igual que
  las demás (muestra, verificador sorteado o panel, multas): solo se paga trabajo comprobado.
- CUÁNTO cobra cada uno no lo dice nadie de los que cobran: sale de la ASIGNACIÓN que firma la red
  (el servidor que reparte el modelo, con la llave red.json "presta_firmante") al publicar presta.json:
  {"tipo": "asignacion_presta", "v": 1, "red", "coordinador", "pesos_sha256", "memorias": {clave: GB},
   "memoria_coordinador_gb", "desde", "hasta", "firma"}. Así ni quien presta puede decir que prestó más,
  ni el coordinador puede quitarle su parte a quien prestó.
- El papel de quien presta solo demuestra que estuvo prestando de verdad en ese periodo: sin papel no
  cobra (la red pudo asignarle memoria y que su equipo no llegara a encenderse).
- Cuando una respuesta partida es VÁLIDA, su U se reparte entre el coordinador y los que prestaron en
  proporción a la memoria asignada. No se crea NINT extra: es la misma U que cobraría un solo equipo;
  el resto de la división entera va al coordinador.
- Cuentan los papeles con firma válida de un nodo conocido (distinto del coordinador), del mismo
  coordinador y modelo, cuya ventana [desde, hasta] cubre la hora de la respuesta, y la asignación
  firmada por la red, del mismo coordinador y modelo, que también la cubra (si hay varias, la que empezó
  más tarde). La llave de la red solo puede mover el reparto DENTRO de una respuesta ya comprobada entre
  quienes participaron con papel: no puede crear NINT ni pagar a quien no prestó.
- Una multa (respuesta falsa) la paga solo el coordinador: él firmó la respuesta.
- Un papel deja de entrar en las épocas cuando caducó y ninguna respuesta abierta lo usa.
"""
import datetime as dt

from nint_nodo import firma_valida, firmar

VERSION = "prestamo-1"
MAX_GB = 4096        # nadie presta más de 4 TB en un papel (evita números absurdos)
MAX_VENTANA = 7 * 86400


def papel(clave, red: str, coordinador: str, pesos_sha256: str, memoria_gb: int, memoria_coordinador_gb: int,
          desde: int, hasta: int) -> dict:
    """Papel firmado por quien presta (clave = su llave Ed25519 del nodo)."""
    from cryptography.hazmat.primitives import serialization as ser
    pub = clave.public_key().public_bytes(ser.Encoding.Raw, ser.PublicFormat.Raw).hex()
    return firmar(clave, {"tipo": "prestamo", "v": 1, "red": red, "clave_publica": pub, "coordinador": coordinador,
                          "pesos_sha256": pesos_sha256, "memoria_gb": int(memoria_gb),
                          "memoria_coordinador_gb": int(memoria_coordinador_gb), "desde": int(desde), "hasta": int(hasta)})


def _hex(x, n=64) -> bool:
    return isinstance(x, str) and len(x) == n and all(c in "0123456789abcdef" for c in x)


def _entero(x, lo, hi) -> bool:
    return isinstance(x, int) and not isinstance(x, bool) and lo <= x <= hi


def papel_valido(p, red: str, nodos: dict) -> bool:
    return (isinstance(p, dict) and p.get("tipo") == "prestamo" and p.get("v") == 1 and p.get("red") == red
            and _hex(p.get("clave_publica")) and p["clave_publica"] in nodos and _hex(p.get("coordinador"))
            and p["coordinador"] != p["clave_publica"] and _hex(p.get("pesos_sha256"))
            and _entero(p.get("memoria_gb"), 1, MAX_GB) and _entero(p.get("memoria_coordinador_gb"), 0, MAX_GB)
            and _entero(p.get("desde"), 0, 2**40) and _entero(p.get("hasta"), 0, 2**40)
            and 0 < p["hasta"] - p["desde"] <= MAX_VENTANA and firma_valida(p, p["clave_publica"]))


def asignacion(clave, red: str, coordinador: str, pesos_sha256: str, memorias: dict, memoria_coordinador_gb: int,
               desde: int, hasta: int) -> dict:
    """Asignación firmada por la red (clave = llave «presta_firmante» del servidor que reparte el modelo)."""
    a = {"tipo": "asignacion_presta", "v": 1, "red": red, "coordinador": coordinador, "pesos_sha256": pesos_sha256,
         "memorias": {k: int(v) for k, v in sorted(memorias.items())},
         "memoria_coordinador_gb": int(memoria_coordinador_gb), "desde": int(desde), "hasta": int(hasta)}
    return firmar(clave, a)


def asignacion_valida(a, red: str, firmante: str) -> bool:
    return (isinstance(a, dict) and a.get("tipo") == "asignacion_presta" and a.get("v") == 1 and a.get("red") == red
            and _hex(firmante) and _hex(a.get("coordinador")) and _hex(a.get("pesos_sha256"))
            and isinstance(a.get("memorias"), dict) and 0 < len(a["memorias"]) <= 256
            and all(_hex(k) and k != a["coordinador"] and _entero(v, 1, MAX_GB) for k, v in a["memorias"].items())
            and _entero(a.get("memoria_coordinador_gb"), 0, MAX_GB)
            and _entero(a.get("desde"), 0, 2**40) and _entero(a.get("hasta"), 0, 2**40)
            and 0 < a["hasta"] - a["desde"] <= MAX_VENTANA and firma_valida(a, firmante))


def hora_unix(r: dict):
    try:
        return int(dt.datetime.strptime(r["hora"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc).timestamp())
    except (KeyError, TypeError, ValueError):
        return None


def papeles_de(r: dict, papeles: list) -> list:
    """Papeles (ya validados) que cuentan para la respuesta partida r: uno por clave, el más reciente."""
    t = hora_unix(r)
    if not r.get("partido") or t is None:
        return []
    mejor = {}
    for p in papeles:
        if (p["coordinador"] == r.get("clave_publica") and p["pesos_sha256"] == r.get("pesos_sha256")
                and p["desde"] <= t <= p["hasta"]):
            k = p["clave_publica"]
            if k not in mejor or (p["desde"], p["firma"]) > (mejor[k]["desde"], mejor[k]["firma"]):
                mejor[k] = p
    return [mejor[k] for k in sorted(mejor)]


def asignacion_de(r: dict, asignaciones: list):
    """Asignación (ya validada) de la red que cubre la respuesta r: la que empezó más tarde."""
    t = hora_unix(r)
    if t is None:
        return None
    ok = [a for a in asignaciones if a["coordinador"] == r.get("clave_publica")
          and a["pesos_sha256"] == r.get("pesos_sha256") and a["desde"] <= t <= a["hasta"]]
    return max(ok, key=lambda a: (a["desde"], a["firma"])) if ok else None


def pesos(r: dict, prestamos: dict) -> dict | None:
    """{clave: GB} para repartir la U de r, o None si no es una respuesta partida con asignación y papeles.
    prestamos = {"papeles": [...], "asignaciones": [...]} (ya validados)."""
    if not r.get("partido"):
        return None
    a = asignacion_de(r, prestamos.get("asignaciones", []))
    if a is None:
        return None
    con_papel = {p["clave_publica"] for p in papeles_de(r, prestamos.get("papeles", []))}
    w = {k: gb for k, gb in a["memorias"].items() if k in con_papel}
    if not w:
        return None
    w[r["clave_publica"]] = a["memoria_coordinador_gb"]
    return dict(sorted(w.items()))


def dividir(u: int, w: dict, coordinador: str) -> dict:
    """Reparte u (entero) en proporción a w; lo que sobra de la división entera, al coordinador."""
    total = sum(w.values())
    if total <= 0:
        return {coordinador: u}
    out = {k: u * v // total for k, v in w.items()}
    out[coordinador] = out.get(coordinador, 0) + u - sum(out.values())
    return {k: v for k, v in sorted(out.items()) if v > 0}


def validos(registros: list, red: str, nodos: dict, firmante: str | None) -> dict:
    """Papeles de quien presta y asignaciones de la red que valen en esta época. Sin firmante de la red
    (red.json "presta_firmante") no hay asignaciones válidas y nadie cobra por prestar."""
    return {"papeles": [p for p in registros if isinstance(p, dict) and p.get("tipo") == "prestamo"
                        and papel_valido(p, red, nodos)],
            "asignaciones": [a for a in registros if isinstance(a, dict) and a.get("tipo") == "asignacion_presta"
                             and firmante and asignacion_valida(a, red, firmante)]}


def papeles_cerrados(registros: list, abiertas_ids: set, idsha) -> set:
    """Ids de papeles y asignaciones que ya no vuelven: caducados (antes de la respuesta más nueva de la época) y que
    no usa ninguna respuesta partida todavía abierta (pendiente o retenida)."""
    resp = [r for r in registros if r.get("tipo") == "respuesta"]
    horas = [t for t in (hora_unix(r) for r in resp) if t is not None]
    if not horas:
        return set()
    corte = max(horas)
    pap = [p for p in registros if p.get("tipo") in ("prestamo", "asignacion_presta")]
    en_uso = set()
    for r in resp:
        if idsha(r) in abiertas_ids and r.get("partido"):
            t = hora_unix(r)
            for p in pap:
                if p.get("coordinador") == r.get("clave_publica") and isinstance(p.get("desde"), int) \
                        and isinstance(p.get("hasta"), int) and t is not None and p["desde"] <= t <= p["hasta"]:
                    en_uso.add(idsha(p))
    return {idsha(p) for p in pap if isinstance(p.get("hasta"), int) and p["hasta"] < corte and idsha(p) not in en_uso}
