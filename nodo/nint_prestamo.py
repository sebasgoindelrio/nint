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
- Cuando una respuesta partida es VÁLIDA, su U se reparte entre el coordinador y los que prestaron en
  proporción a la memoria (memoria_coordinador_gb y memoria_gb de cada papel). No se crea NINT extra:
  es la misma U que cobraría un solo equipo; el resto de la división entera va al coordinador.
- Cuentan los papeles con firma válida de un nodo conocido (distinto del coordinador), del mismo
  coordinador y modelo, cuya ventana [desde, hasta] cubre la hora de la respuesta. Si una clave tiene
  varios, vale el que empezó más tarde. La memoria del coordinador es la MENOR que digan los papeles
  usados: el coordinador no puede quedarse más de lo que aceptaron quienes prestan.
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


def pesos(r: dict, papeles: list) -> dict | None:
    """{clave: memoria} para repartir la U de r, o None si no es una respuesta partida con papeles."""
    usados = papeles_de(r, papeles)
    if not usados:
        return None
    w = {p["clave_publica"]: p["memoria_gb"] for p in usados}
    w[r["clave_publica"]] = min(p["memoria_coordinador_gb"] for p in usados)
    return dict(sorted(w.items()))


def dividir(u: int, w: dict, coordinador: str) -> dict:
    """Reparte u (entero) en proporción a w; lo que sobra de la división entera, al coordinador."""
    total = sum(w.values())
    if total <= 0:
        return {coordinador: u}
    out = {k: u * v // total for k, v in w.items()}
    out[coordinador] = out.get(coordinador, 0) + u - sum(out.values())
    return {k: v for k, v in sorted(out.items()) if v > 0}


def validos(registros: list, red: str, nodos: dict) -> list:
    return [p for p in registros if isinstance(p, dict) and p.get("tipo") == "prestamo" and papel_valido(p, red, nodos)]


def papeles_cerrados(registros: list, abiertas_ids: set, idsha) -> set:
    """Ids de papeles que ya no vuelven: caducados (antes de la respuesta más nueva de la época) y que
    no usa ninguna respuesta partida todavía abierta (pendiente o retenida)."""
    resp = [r for r in registros if r.get("tipo") == "respuesta"]
    horas = [t for t in (hora_unix(r) for r in resp) if t is not None]
    if not horas:
        return set()
    corte = max(horas)
    pap = [p for p in registros if p.get("tipo") == "prestamo"]
    en_uso = set()
    for r in resp:
        if idsha(r) in abiertas_ids and r.get("partido"):
            t = hora_unix(r)
            for p in pap:
                if p.get("coordinador") == r.get("clave_publica") and isinstance(p.get("desde"), int) \
                        and isinstance(p.get("hasta"), int) and t is not None and p["desde"] <= t <= p["hasta"]:
                    en_uso.add(idsha(p))
    return {idsha(p) for p in pap if isinstance(p.get("hasta"), int) and p["hasta"] < corte and idsha(p) not in en_uso}
