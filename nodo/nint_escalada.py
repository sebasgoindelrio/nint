"""Escaladas (NINT_Verificacion v0.4.1 regla 8), lado de los nodos y del preparador de épocas.

Las mismas reglas que aplica la cadena (nint-cosmos/escalations.go), byte a byte:
- pedido firmado por un nodo:  "NINT:ESCALADA-PEDIDO:1\\0" chain_id "\\0" recibo "\\0" r_e
- voto firmado por un nodo:    "NINT:ESCALADA-VOTO:1\\0"  chain_id "\\0" recibo "\\0" acepta|rechaza "\\0" digest
- votan todas las cuentas con peso de voto salvo el productor; con más de 63, un comité de 63
  asientos sorteado con x_j = SHA-256("NINT-COMITE-1\\0" faro "\\0" recibo "\\0" intento_u64 j_u64) mod D_v;
- gana un lado con quórum (votó >= 1/2 del peso o de los asientos), >= 2/3 de lo votado y
  >= 3 votantes; tras 3 intentos sin ganador, se anula;
- un voto con firma falsa, sin derecho o sin asiento no cuenta; quien vota dos cosas distintas
  pierde los dos votos.
Los pesos son por cuenta (hex de 20 bytes) y los da la cadena (nintred pesos).
"""
import hashlib

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

ASIENTOS = 63
INTENTOS = 3


def mensaje_pedido(chain_id: str, recibo: str, r_e: int) -> bytes:
    return f"NINT:ESCALADA-PEDIDO:1\x00{chain_id}\x00{recibo}\x00{int(r_e)}".encode()


def mensaje_voto(chain_id: str, recibo: str, acepta: bool, digest: str) -> bytes:
    return ("NINT:ESCALADA-VOTO:1\x00" + chain_id + "\x00" + recibo + "\x00" +
            ("acepta" if acepta else "rechaza") + "\x00" + digest).encode()


def firma_ok(nodo: str, mensaje: bytes, firma: str) -> bool:
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(nodo)).verify(bytes.fromhex(firma), mensaje)
        return True
    except Exception:
        return False


def firmar(clave, mensaje: bytes) -> str:
    return clave.sign(mensaje).hex()


def asientos(faro: bytes, recibo: str, intento: int, pesos: dict) -> dict:
    """cuenta -> asientos del comité de un intento (pesos: cuenta hex -> peso)."""
    cuentas = sorted(pesos, key=bytes.fromhex)
    total = sum(pesos.values())
    sale = {}
    for j in range(ASIENTOS):
        msg = (b"NINT-COMITE-1\x00" + faro + b"\x00" + recibo.encode() + b"\x00" +
               intento.to_bytes(8, "big") + j.to_bytes(8, "big"))
        x = int.from_bytes(hashlib.sha256(msg).digest(), "big") % total
        for c in cuentas:
            if x < pesos[c]:
                sale[c] = sale.get(c, 0) + 1
                break
            x -= pesos[c]
    return sale


def recontar(chain_id: str, recibo: str, intento: int, votos: list, pesos: dict, cuenta_de, faro: bytes | None = None):
    """Resultado de un intento: valid | false | annulled | pending, y los votos que cuentan
    (cuenta -> acepta). pesos ya sin el productor. cuenta_de: nodo -> cuenta hex."""
    cuenta = dict(pesos)
    total = sum(pesos.values())
    if len(pesos) > ASIENTOS:
        if faro is None:
            raise ValueError("el comité de 63 necesita el faro de una época liquidada")
        cuenta, total = asientos(faro, recibo, intento, pesos), ASIENTOS
    votos_ok, malos = {}, set()
    for v in votos:
        c = cuenta_de(v["node"])
        if not cuenta.get(c) or not firma_ok(v["node"], mensaje_voto(chain_id, recibo, v["accept"], v["digest"]), v["sig"]):
            continue
        if c in votos_ok and votos_ok[c] != v["accept"]:
            malos.add(c)
        votos_ok[c] = v["accept"]
    for c in malos:
        del votos_ok[c]
    si = sum(cuenta[c] for c, a in votos_ok.items() if a)
    no = sum(cuenta[c] for c, a in votos_ok.items() if not a)
    votado, n = si + no, len(votos_ok)
    if n >= 3 and 2 * votado >= total and 3 * si >= 2 * votado:
        return "valid", votos_ok
    if n >= 3 and 2 * votado >= total and 3 * no >= 2 * votado:
        return "false", votos_ok
    if intento >= INTENTOS:
        return "annulled", votos_ok
    return "pending", votos_ok


def fianza(n_elegibles: int, r_e: int) -> int:
    return min(n_elegibles, ASIENTOS) * r_e


def cuenta_nodo(nodo: str) -> str:
    """Cuenta derivada de un nodo sin cartera vinculada (NodeAccount en la cadena)."""
    return hashlib.sha256(b"NINT-NODO-CUENTA-1\x00" + nodo.encode()).hexdigest()[:40]


def procesar(n: int, previo: dict | None, detalle: dict, entradas: list, pesos: dict, chain_id: str,
             faro_prev: bytes | None, r_e_de) -> dict:
    """Escaladas de la época n. Determinista con las mismas entradas.
    previo: escaladas abiertas de la época anterior (recibo -> estado). detalle: decisiones de
    nint_sorteo.liquidar (con "disputa"). entradas: pedidos y votos firmados. pesos: salida de
    `nintred pesos` ({"cuentas": {cuenta: peso}, "nodos": {nodo: cuenta}}). r_e_de(d) -> r_e.
    Devuelve abiertas, requests, decisions (para la cadena), escaladas (recibos que dejan la
    liquidación normal), creditos (nodo -> U) y faltas ([(autor, u, completo)])."""
    abiertas = {k: dict(v, votos=list(v["votos"])) for k, v in (previo or {}).items()}
    nodos_cuenta = pesos.get("nodos", {})
    cuenta_de = lambda nodo: nodos_cuenta.get(nodo) or cuenta_nodo(nodo)
    pedidos = sorted((e for e in entradas if e.get("tipo") == "pedido_escalada"),
                     key=lambda e: (e.get("recibo", ""), e.get("clave_publica", ""), e.get("firma", "")))
    requests, escaladas = [], set()
    for rid in sorted(detalle):
        d = detalle[rid]
        if rid in abiertas:
            continue
        r_e = int(r_e_de(d))
        pedido = next((p for p in pedidos if p.get("recibo") == rid and p.get("clave_publica") != d["autor"]
                       and p.get("r_e") == r_e
                       and firma_ok(p.get("clave_publica", ""), mensaje_pedido(chain_id, rid, r_e), p.get("firma", ""))), None)
        if (d["decision"] == "pendiente" and d.get("disputa")) or pedido:
            abiertas[rid] = {"productor": d["autor"], "abierta": n, "u": d["u"], "completo": d["completo"],
                             "r_e": r_e, "votos": [], "pesos": None}
            escaladas.add(rid)
            if pedido:
                requests.append({"receipt": rid, "node": pedido["clave_publica"], "r_e": r_e, "sig": pedido["firma"]})
    for v in entradas:
        if v.get("tipo") != "voto_escalada" or v.get("recibo") not in abiertas:
            continue
        voto = {"node": v.get("clave_publica"), "accept": bool(v.get("acepta")), "digest": str(v.get("digest", "")),
                "sig": v.get("firma")}
        lista = abiertas[v["recibo"]]["votos"]
        if voto not in lista:
            lista.append(voto)
            lista.sort(key=lambda x: (x["node"] or "", x["accept"], x["digest"], x["sig"] or ""))
    decisions, creditos, faltas = [], {}, []
    for rid in sorted(abiertas):
        e = abiertas[rid]
        k = n - e["abierta"]
        if k < 1:
            continue
        if e["pesos"] is None:   # se fijan en la primera decisión, como en la cadena
            prod = cuenta_de(e["productor"])
            e["pesos"] = {c: w for c, w in sorted(pesos.get("cuentas", {}).items()) if c != prod}
        if e["pesos"]:
            resultado, cuentan = recontar(chain_id, rid, k, e["votos"], e["pesos"], cuenta_de, faro_prev)
        else:
            resultado, cuentan = ("annulled" if k >= INTENTOS else "pending"), {}
        decisions.append({"receipt": rid, "producer": e["productor"], "attempt": k, "faro_epoch": n - 1, "r_e": e["r_e"],
                          "votes": e["votos"], "outcome": resultado})
        if resultado == "pending":
            continue
        del abiertas[rid]
        if resultado == "valid":
            creditos[e["productor"]] = creditos.get(e["productor"], 0) + e["u"]
        elif resultado == "false":
            faltas.append((e["productor"], e["u"], e["completo"]))
        if resultado in ("valid", "false"):   # cobra como un asiento quien votó lo que salió
            pagados = set()
            for v in e["votos"]:
                c = cuenta_de(v["node"])
                if c in cuentan and cuentan[c] == (resultado == "valid") and c not in pagados:
                    pagados.add(c)
                    creditos[v["node"]] = creditos.get(v["node"], 0) + e["u"]
    return {"abiertas": abiertas, "requests": requests, "decisions": decisions, "escaladas": escaladas,
            "creditos": creditos, "faltas": faltas}
