"""Pago de clientes en la cadena (nint-cosmos/client_tasks.go), lado del buzón y del preparador.

Un laboratorio registra un trabajo (id, cartera de devolución, cuántas respuestas verificadas hacen
falta) y paga a la caja del trabajo: una dirección sin clave privada, la misma que calcula la cadena,
    caja = bech32("cosmos", SHA-256("NINT-TAREA-1\\0" id "\\0" cartera)[:20]).
Puede pagar en USDC, NINT u otra moneda, desde cualquier cartera. El preparador abre el trabajo en la
cadena y, cuando hay suficientes respuestas válidas firmadas con "trabajo": id, lo da por hecho con
el peso (U) de cada nodo. La cadena reparte la caja: 80 % a esos nodos y 20 % a la tesorería votada.
Si vence (720 épocas) sin hacerse, la cadena devuelve todo al laboratorio.

Auditoría de un laboratorio (decisión 2026-12-04): el laboratorio no elige las pruebas; registra su
modelo completo ("modelo": nombre en Ollama, huellas de pesos/plantilla/sistema, plantilla y
arquitectura) y paga en stablecoin. Mientras el trabajo está abierto, el modelo entra en la lista de
modelos de la red (modelos_de_trabajos) y los nodos lo auditan con el generador de cada época, como a
cualquier otro. Cuenta toda respuesta válida a una prueba del generador hecha con esos pesos exactos;
con "minimo" de ellas, la cadena reparte la caja. Los nodos comprueban la arquitectura declarada al
descargar el modelo (si no cuadra, no lo auditan y el trabajo vence y se devuelve).
"""
import hashlib, re

PLAZO = 720
MAX_POR_EPOCA = 200
ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")
NOMBRE_MODELO = re.compile(r"^[A-Za-z0-9._:/-]{1,128}$")
_CH = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"


def _polymod(v):
    g = [0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3]
    c = 1
    for x in v:
        b = c >> 25
        c = (c & 0x1FFFFFF) << 5 ^ x
        for i in range(5):
            c ^= g[i] if (b >> i) & 1 else 0
    return c


def bech32(hrp: str, data: bytes) -> str:
    acc = bits = 0
    out = []
    for b in data:
        acc, bits = (acc << 8) | b, bits + 8
        while bits >= 5:
            bits -= 5
            out.append((acc >> bits) & 31)
    if bits:
        out.append((acc << (5 - bits)) & 31)
    e = [ord(x) >> 5 for x in hrp] + [0] + [ord(x) & 31 for x in hrp]
    pm = _polymod(e + out + [0] * 6) ^ 1
    return hrp + "1" + "".join(_CH[d] for d in out + [(pm >> 5 * (5 - i)) & 31 for i in range(6)])


def caja(id_: str, cartera: str) -> str:
    return bech32("cosmos", hashlib.sha256(("NINT-TAREA-1\x00" + id_ + "\x00" + cartera).encode()).digest()[:20])


def modelo_valido(m) -> bool:
    try:
        return (isinstance(m, dict) and bool(NOMBRE_MODELO.match(m["nombre"]))
                and all(isinstance(m[k], str) and HEX64.match(m[k]) for k in ("pesos_sha256", "plantilla_sha256", "sistema_sha256"))
                and isinstance(m["plantilla"], str) and "{p}" in m["plantilla"] and len(m["plantilla"]) <= 4000
                and isinstance(m["config"], dict) and all(isinstance(m["config"].get(k), int) and 0 < m["config"][k] < 10**7
                                                        for k in ("H", "L", "I", "V"))
                and isinstance(m.get("num_predict", 48), int) and 1 <= m.get("num_predict", 48) <= 512)
    except (KeyError, TypeError):
        return False


def registro_valido(t) -> bool:
    from nint_epoca import cuenta_valida
    return (isinstance(t, dict) and isinstance(t.get("id"), str) and bool(ID.match(t["id"]))
            and cuenta_valida(t.get("refund")) and isinstance(t.get("minimo"), int) and 1 <= t["minimo"] <= 100_000
            and ("modelo" not in t or modelo_valido(t["modelo"])))


def modelos_de_trabajos(estado: dict | None) -> list:
    """Modelos de laboratorio de los trabajos abiertos (se auditan mientras dure el trabajo)."""
    vistos, out = set(), []
    for tid in sorted((estado or {}).get("abiertos", {})):
        m = estado["abiertos"][tid].get("modelo")
        if m and m["pesos_sha256"] not in vistos:
            vistos.add(m["pesos_sha256"])
            out.append(dict(m, laboratorio=tid))
    return out


def procesar(n: int, previo: dict | None, registros: list, detalle: dict, registros_trabajo: list, canon_id) -> dict:
    """Trabajos de la época n (determinista). previo: estado del manifiesto anterior.
    registros: respuestas de la época; detalle: decisiones de liquidar; canon_id(r) -> id de respuesta.
    Devuelve {"estado": nuevo estado, "client_tasks": lo que aplica la cadena}."""
    estado = {"abiertos": {k: dict(v, hechos=dict(v["hechos"])) for k, v in (previo or {}).get("abiertos", {}).items()},
              "cerrados": list((previo or {}).get("cerrados", []))}
    cerrados = set(estado["cerrados"])
    tareas = []
    for t in sorted((t for t in registros_trabajo if registro_valido(t)), key=lambda t: t["id"]):
        if len(tareas) >= MAX_POR_EPOCA:
            break
        if t["id"] in estado["abiertos"] or t["id"] in cerrados:
            continue
        estado["abiertos"][t["id"]] = {"refund": t["refund"], "minimo": t["minimo"], "abierto": n, "hechos": {}, "validas": 0}
        if "modelo" in t:
            estado["abiertos"][t["id"]]["modelo"] = {k: t["modelo"][k] for k in
                                                     ("nombre", "pesos_sha256", "plantilla_sha256", "sistema_sha256",
                                                      "plantilla", "config", "num_predict") if k in t["modelo"]}
        tareas.append({"id": t["id"], "refund": t["refund"], "status": "open"})
    por_pesos = {}
    for tid in sorted(estado["abiertos"]):
        m = estado["abiertos"][tid].get("modelo")
        if m:
            por_pesos.setdefault(m["pesos_sha256"], []).append(tid)
    for r in registros:
        if r.get("tipo") != "respuesta":
            continue
        tids = [r["trabajo"]] if r.get("trabajo") in estado["abiertos"] else \
            (por_pesos.get(r.get("pesos_sha256"), []) if r.get("gen") else [])
        d = detalle.get(canon_id(r))
        if not d or d["decision"] != "valida":
            continue
        for tid in tids:
            if estado["abiertos"][tid]["abierto"] == n:
                continue   # el trabajo tiene que estar abierto en la cadena desde una época anterior
            e = estado["abiertos"][tid]
            e["hechos"][d["autor"]] = e["hechos"].get(d["autor"], 0) + d["u"]
            e["validas"] += 1
    for tid in sorted(estado["abiertos"]):
        e = estado["abiertos"][tid]
        if n >= e["abierto"] + PLAZO:          # vencido: la cadena devuelve el dinero sola
            del estado["abiertos"][tid]
            estado["cerrados"].append(tid)
        elif e["validas"] >= e["minimo"] and e["hechos"]:
            tareas.append({"id": tid, "refund": e["refund"], "status": "done", "workers": dict(sorted(e["hechos"].items()))})
            del estado["abiertos"][tid]
            estado["cerrados"].append(tid)
    estado["cerrados"] = sorted(set(estado["cerrados"]))
    return {"estado": estado, "client_tasks": tareas}
