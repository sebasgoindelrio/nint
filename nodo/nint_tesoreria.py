"""Tesorería votada por los nodos (nint-cosmos/treasury_gov.go), lado de los nodos y del preparador.

La cuenta de tesorería no tiene clave privada: solo paga una propuesta que aprueban los nodos.
- propuesta firmada: "NINT:TESORERIA-PROPUESTA:1\\0" chain_id "\\0" id "\\0" cosmos1… "\\0" unint "\\0" motivo
- voto firmado:      "NINT:TESORERIA-VOTO:1\\0" chain_id "\\0" id "\\0" si|no
- propuesta de versión de software (motor de inferencia o app; no paga, la registra):
                     "NINT:SOFTWARE-PROPUESTA:1\\0" chain_id "\\0" id "\\0" motor|app "\\0" versión "\\0" sha256 "\\0" motivo
- delegación del voto (quien no vota cuenta con el voto de su delegado; "" la quita):
                     "NINT:DELEGACION:1\\0" chain_id "\\0" nodo "\\0" delegado "\\0" hora (segundos unix)
- propuesta de moneda de pago (no paga; admite la moneda en las cajas, o la retira con "-" delante):
                     "NINT:TESORERIA-MONEDA:1\\0" chain_id "\\0" id "\\0" denom "\\0" motivo
La cadena guarda propuestas y votos, decide al acabar la semana de votación (quórum 1/2, 2/3 sí,
al menos 3 votantes) y paga tras 3 días de espera. El preparador solo reenvía lo firmado.
"""
import re

from nint_escalada import firma_ok


DENOM = re.compile(r"^-?[a-zA-Z][a-zA-Z0-9/:._-]{2,127}$")


HUELLA = re.compile(r"^[0-9a-f]{64}$")


def mensaje_propuesta(chain_id: str, p: dict) -> bytes:
    if p.get("software"):   # versión de software (motor de inferencia o app), nint-cosmos/software_gov.go
        return (f"NINT:SOFTWARE-PROPUESTA:1\x00{chain_id}\x00{p['id']}\x00{p['software']}\x00"
                f"{p['software_version']}\x00{p['software_hash']}\x00{p['memo']}").encode()
    if p.get("generator"):   # versión nueva del generador de pruebas (se activa 24 épocas tras la espera)
        return (f"NINT:GENERADOR-PROPUESTA:1\x00{chain_id}\x00{p['id']}\x00{p['generator']}\x00"
                f"{p['generator_hash']}\x00{p.get('generator_origin', '')}\x00{p['memo']}").encode()
    if p.get("denom"):
        return f"NINT:TESORERIA-MONEDA:1\x00{chain_id}\x00{p['id']}\x00{p['denom']}\x00{p['memo']}".encode()
    if p.get("coin"):   # pago en otra moneda (lo cobrado en stablecoins de los laboratorios)
        return (f"NINT:TESORERIA-PAGO:1\x00{chain_id}\x00{p['id']}\x00{p['to']}\x00{int(p['amount_unint'])}\x00"
                f"{p['coin']}\x00{p['memo']}").encode()
    return f"NINT:TESORERIA-PROPUESTA:1\x00{chain_id}\x00{p['id']}\x00{p['to']}\x00{int(p['amount_unint'])}\x00{p['memo']}".encode()


def mensaje_voto(chain_id: str, id_: str, si: bool) -> bytes:
    return ("NINT:TESORERIA-VOTO:1\x00" + chain_id + "\x00" + id_ + "\x00" + ("si" if si else "no")).encode()


def propuesta_valida(p, chain_id: str) -> bool:
    try:
        if not (isinstance(p, dict) and isinstance(p["id"], str) and 0 < len(p["id"]) <= 64
                and isinstance(p["memo"], str) and len(p["memo"]) <= 280):
            return False
        if p.get("software"):
            return (p["software"] in ("motor", "app") and isinstance(p.get("software_version"), str)
                    and 0 < len(p["software_version"]) <= 64 and not p.get("denom") and not p.get("generator")
                    and isinstance(p.get("software_hash"), str) and bool(HUELLA.match(p["software_hash"]))
                    and firma_ok(p["node"], mensaje_propuesta(chain_id, p), p["sig"]))
        if p.get("generator"):
            return (isinstance(p["generator"], str) and len(p["generator"]) <= 64 and not p.get("denom")
                    and isinstance(p.get("generator_hash"), str) and bool(HUELLA.match(p["generator_hash"]))
                    and p.get("generator_origin") in ("humano", "maquina")
                    and firma_ok(p["node"], mensaje_propuesta(chain_id, p), p["sig"]))
        if p.get("denom"):
            return isinstance(p["denom"], str) and bool(DENOM.match(p["denom"])) and \
                firma_ok(p["node"], mensaje_propuesta(chain_id, p), p["sig"])
        return (isinstance(p["to"], str)
                and p["to"].startswith("cosmos1") and isinstance(p["amount_unint"], int) and p["amount_unint"] > 0
                and (not p.get("coin") or (isinstance(p["coin"], str) and not p["coin"].startswith("-") and bool(DENOM.match(p["coin"]))))
                and firma_ok(p["node"], mensaje_propuesta(chain_id, p), p["sig"]))
    except (KeyError, TypeError):
        return False


def voto_valido(v, chain_id: str) -> bool:
    try:
        return (isinstance(v, dict) and isinstance(v["id"], str) and isinstance(v["yes"], bool)
                and firma_ok(v["node"], mensaje_voto(chain_id, v["id"], v["yes"]), v["sig"]))
    except (KeyError, TypeError):
        return False


def para_la_epoca(entradas: list, chain_id: str, resultados_prev: list) -> tuple[list, list]:
    """Propuestas y votos válidos que aún no fueron en ninguna época anterior (determinista)."""
    ya = set()
    for r in resultados_prev:
        for p in r.get("treasury_proposals", []):
            ya.add(("p", p["id"]))
        for v in r.get("treasury_votes", []):
            ya.add(("v", v["id"], v["node"]))
    props, votos = {}, {}
    for e in entradas:
        if e.get("tipo") == "propuesta_tesoreria":
            p = {k: e.get(k) for k in ("id", "node", "to", "amount_unint", "memo", "sig")}
            if e.get("coin"):   # pago en otra moneda: la cadena lo paga de esa moneda de la tesorería
                p["coin"] = e.get("coin")
            if e.get("software"):   # propuesta de versión de software: sin destino ni importe
                p = {"id": e.get("id"), "node": e.get("node"), "to": "", "amount_unint": 0, "memo": e.get("memo"),
                     "software": e.get("software"), "software_version": e.get("software_version"),
                     "software_hash": e.get("software_hash"), "sig": e.get("sig")}
            elif e.get("generator"):   # propuesta de versión del generador: sin destino ni importe
                p = {"id": e.get("id"), "node": e.get("node"), "to": "", "amount_unint": 0, "memo": e.get("memo"),
                     "generator": e.get("generator"), "generator_hash": e.get("generator_hash"),
                     "generator_origin": e.get("generator_origin"), "sig": e.get("sig")}
            elif e.get("denom"):   # propuesta de moneda: sin destino ni importe
                p = {"id": e.get("id"), "node": e.get("node"), "to": "", "amount_unint": 0, "memo": e.get("memo"),
                     "denom": e.get("denom"), "sig": e.get("sig")}
            if ("p", p["id"]) not in ya and propuesta_valida(p, chain_id):
                props.setdefault(p["id"], p)
        elif e.get("tipo") == "voto_tesoreria":
            v = {k: e.get(k) for k in ("id", "node", "yes", "sig")}
            if ("v", v["id"], v["node"]) not in ya and voto_valido(v, chain_id):
                votos.setdefault((v["id"], v["node"]), v)
    return [props[k] for k in sorted(props)][:20], [votos[k] for k in sorted(votos)]


def mensaje_delegacion(chain_id: str, node: str, delegado: str, hora: int) -> bytes:
    return f"NINT:DELEGACION:1\x00{chain_id}\x00{node}\x00{delegado}\x00{int(hora)}".encode()


def delegacion_valida(d, chain_id: str) -> bool:
    try:
        return (isinstance(d, dict) and isinstance(d["node"], str) and bool(HUELLA.match(d["node"]))
                and isinstance(d["delegate"], str) and (d["delegate"] == "" or bool(HUELLA.match(d["delegate"])))
                and d["delegate"] != d["node"] and isinstance(d["time"], int) and not isinstance(d["time"], bool)
                and 0 < d["time"] < 2 ** 53
                and firma_ok(d["node"], mensaje_delegacion(chain_id, d["node"], d["delegate"], d["time"]), d["sig"]))
    except (KeyError, TypeError):
        return False


def delegaciones_para_la_epoca(entradas: list, chain_id: str, resultados_prev: list) -> list:
    """La delegación más reciente de cada nodo, si es posterior a la última que ya fue a la cadena
    (la cadena vuelve a exigir hora mayor). Entrada del buzón: {"tipo":"delegacion","node","delegado","hora","sig"}."""
    ultima = {}
    for r in resultados_prev:
        for d in r.get("delegations", []):
            ultima[d["node"]] = max(ultima.get(d["node"], 0), d["time"])
    mejor = {}
    for e in entradas:
        if e.get("tipo") != "delegacion":
            continue
        d = {"node": e.get("node"), "delegate": e.get("delegado", e.get("delegate")), "time": e.get("hora", e.get("time")),
             "sig": e.get("sig")}
        if not delegacion_valida(d, chain_id) or d["time"] <= ultima.get(d["node"], 0):
            continue
        if d["node"] not in mejor or (d["time"], d["sig"]) > (mejor[d["node"]]["time"], mejor[d["node"]]["sig"]):
            mejor[d["node"]] = d
    return [mejor[k] for k in sorted(mejor)][:200]
