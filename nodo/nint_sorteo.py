"""Liquidación de una época de nodos pasivos: muestra, decisión, pagos, multas y ociosos.

Lee las respuestas firmadas de todos los nodos y las verificaciones firmadas que hicieron los
demás, y produce el resumen de la época que la cadena aplica (credits, fines, idle). Cualquiera
con los mismos registros y el mismo faro obtiene exactamente el mismo resultado.

Reglas (NINT_Verificacion v0.4.1 reglas 1, 7 y 9, con v0.4.2 y v0.4.3):
- Trabajo: U de la regla 1 (enteros) con la configuración pública del modelo; el pago es U.
- Muestra: una respuesta entra si H("NINT-MUESTRA-1", faro, id) mod 10^6 < f x 10^6 (f = 0.05).
  Los nodos con depósito prestado están en muestreo completo: entran todas.
- Decisión de una respuesta de la muestra, con las verificaciones de nodos distintos del autor:
  * una RECHAZADA de un verificador de la MISMA clase de hardware -> falta: no cobra y multa
    X = 29 x U (muestra normal, v0.4.3; antes 21) o X_c = U (muestreo completo);
  * una ACEPTADA de la misma clase -> válida;
  * solo verificaciones de otra clase: ACEPTADA (con veredicto propio igual) -> válida;
    RECHAZADA o DISPUTA -> pendiente de desempate en la misma clase: ni cobra ni multa todavía;
  * sin verificaciones -> pendiente.
- Solo cuentan registros con firma válida de nodos conocidos.
- Respuestas fuera de la muestra: válidas.
- Ociosos: nodos con préstamo que no entregaron ninguna respuesta válida o pendiente en la época.
v0.4.3 (decisión de Sebastian, 2026-12-07), activa con min_clase >= 2 (la red definitiva usa 3):
- Quórum de clase: una clase de hardware con menos de min_clase nodos no decide nada. Sus respuestas
  entran todas en la muestra y quedan pendientes (no cobran ni se multan) hasta que la clase llegue.
- Verificador sorteado: en una clase con quórum solo decide la ACEPTADA del verificador asignado, el
  primero de los nodos de la clase (sin el autor) ordenados por H("NINT-VERIFICADOR-1", faro, id, clave)
  con el faro de la época en que la respuesta entró en la muestra; cada ESPERA épocas sin su veredicto
  pasa al siguiente. Solo multa la RECHAZADA de un verificador al que le tocó (el actual o uno anterior
  que se pasó de plazo). La RECHAZADA de cualquier otro nodo no multa ni retiene: quien la firmó puede
  pedir la escalada al comité pagando la fianza, y la pierde si el comité le quita la razón (ajuste de
  Sebastian, 2026-12-07, para que un rival no pueda multar a un honesto metiéndose sin que le toque).
  Las verificaciones de otra clase ya no deciden.
- Retención: mientras un nodo tenga alguna respuesta de la muestra pendiente, todas sus respuestas
  válidas quedan retenidas (no cobran) y pasan a las épocas siguientes hasta que no le quede ninguna.
- Multa X = 29 x U con muestra normal (antes 21).
Mismo dueño (feedback de Grok, punto 14; 2026-12-10), solo si se pasa el mapa `duenos`:
- Dueño de un nodo = la cuenta de cobro que eligió con su reclamo (nodos.json "cuenta", dato público y
  firmado); un nodo sin cuenta propia es dueño de sí mismo (su clave). Nunca IP ni datos de red.
- Nadie verifica a un nodo del mismo dueño: el sorteo solo elige entre nodos de la clase con otro dueño,
  y las verificaciones de nodos del mismo dueño no cuentan.
- Quórum por dueños: la clase decide una respuesta solo si tiene al menos min_clase dueños distintos
  (contando al del autor). Si no, la respuesta queda pendiente, igual que con una clase pequeña.
- Sin el mapa (duenos=None) todo es idéntico a antes: el piloto no cambia.
v0.5 (11 dic, red definitiva; activa con panel=True):
- Panel mixto: si la clase del autor no llega a min_clase (nodos o dueños), la respuesta ya no queda
  pendiente sin más: la revisan PANEL = 3 nodos de CUALQUIER clase, de dueños distintos entre sí y del
  autor, que puedan correr el modelo, sorteados con H("NINT-PANEL-1", faro, id, clave) y el faro de la
  época en que entró en la muestra. Revisan con el margen de tolerancia (umbral 1,2 del nodo).
  Cada ESPERA épocas sin veredicto se suman los PANEL siguientes del orden; cuenta un voto por dueño.
  * 2 ACEPTADAS -> válida.
  * 3 RECHAZADAS y ninguna ACEPTADA -> falta con multa (29 x U, o U en muestreo completo).
  * 2 RECHAZADAS en otro caso -> anulada: no cobra esa respuesta, sin multa.
  * si no hay al menos PANEL dueños posibles en toda la red, o faltan votos -> pendiente (retiene).
  Cuando la clase llega a min_clase dueños, vuelve sola a la revisión de la misma clase.
Uso: python3 nint_sorteo.py --faro HEX --nodos nodos.json --modelos modelos.json DIR... > resumen.json
  nodos.json: {"<clave_publica>": {"prestado": true|false}, ...}
"""
import argparse, hashlib, json, sys
from pathlib import Path

from nint_nodo import firma_valida   # Ed25519 sobre el JSON canónico sin "firma"

F_MUESTRA = 50_000          # f = 0.05 en millonésimas
MULTA_NORMAL, MULTA_COMPLETO = 29, 1
ESPERA = 24                 # épocas sin veredicto del verificador asignado antes de pasar al siguiente
PANEL = 3                   # v0.5: revisores de un panel mixto (clase con menos de min_clase dueños)


def canon(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def h(*partes) -> int:
    return int.from_bytes(hashlib.sha256("\x00".join(partes).encode()).digest(), "big")


def unidades(cfg: dict, p_tokens: int, g_tokens: int) -> int:
    """U de la regla 1, con enteros."""
    H, L, V, I = cfg["H"], cfg["L"], cfg["V"], cfg["I"]
    T = p_tokens + g_tokens - 1
    nlin = L * (4 * H * H + 2 * H * I)
    return (2 * nlin * T + 2 * L * H * T * (T + 1) + 2 * H * V * g_tokens) // 10**6


def p_tokens_de(fila: dict, plantilla: str) -> int:
    """Tokens del prompt: el contado por el motor si viene; si no, una estimación determinista."""
    if isinstance(fila.get("p_tokens"), int) and fila["p_tokens"] > 0:
        return fila["p_tokens"]
    return max(1, len(plantilla.format(p=fila["prompt"]).encode()) // 4)


def en_muestra(faro: str, rid: str) -> bool:
    return h("NINT-MUESTRA-1", faro, rid) % 10**6 < F_MUESTRA


def clase_base(c) -> str:
    """Las 3 clases de equipo de la red (acordado 10 dic): apple-metal, nvidia-cuda y cpu. La versión del
    motor no crea clases: la fija la red (motor_huella). Acepta también los nombres largos antiguos
    (p. ej. "darwin-arm64-metal-ollama0.13.0"), así nodos viejos y nuevos caen en la misma clase."""
    c = str(c or "").lower()
    if "metal" in c:
        return "apple-metal"
    if "vulkan" in c:
        return "gpu-vulkan"      # 11 dic: tarjetas gráficas por Vulkan (Windows: NVIDIA, AMD, Intel)
    if "cuda" in c:
        return "nvidia-cuda"
    return "cpu" if c else ""


def clases_de(nodos: dict, respuestas: list, verificaciones: list) -> dict:
    """Clase de hardware -> nodos conocidos que la usan (la del alta, si viene, y las vistas en sus registros)."""
    cl = {}
    for k, d in nodos.items():
        if isinstance(d, dict) and d.get("clase_hw"):
            cl.setdefault(clase_base(d["clase_hw"]), set()).add(k)
    for r in list(respuestas) + list(verificaciones):
        k, c = r.get("clave_publica"), r.get("clase_hw")
        if k in nodos and isinstance(c, str) and c:
            cl.setdefault(clase_base(c), set()).add(k)
    return cl


def capaces(m: dict, nodos: dict, respuestas, verificaciones) -> set:
    """Nodos que pueden verificar el modelo m. Un modelo con "min_ram_gb" solo lo verifican los nodos que
    declaran al menos esa RAM ("ram_gb" en el alta o en sus registros firmados) o que ya publicaron
    respuestas con ese modelo (lo corren). Sin "min_ram_gb", todos."""
    minimo = m.get("min_ram_gb") or 0
    if not minimo:
        return set(nodos)
    ram = {}
    for k, d in nodos.items():
        if isinstance(d, dict) and isinstance(d.get("ram_gb"), (int, float)):
            ram[k] = d["ram_gb"]
    corren = set()
    for r in list(respuestas) + list(verificaciones):
        k = r.get("clave_publica")
        if k in nodos and isinstance(r.get("ram_gb"), (int, float)):
            ram[k] = max(ram.get(k, 0), r["ram_gb"])
        if k in nodos and r.get("tipo") == "respuesta" and r.get("modelo") == m.get("nombre"):
            corren.add(k)
    return {k for k, v in ram.items() if v >= minimo} | corren


def duenos_de(nodos: dict) -> dict:
    """Mapa clave -> cuenta de cobro elegida con el reclamo (nodos.json). Es el punto de conexión para la
    red definitiva: liquidar(..., duenos=duenos_de(nodos))."""
    return {k: d["cuenta"] for k, d in nodos.items() if isinstance(d, dict) and isinstance(d.get("cuenta"), str) and d["cuenta"]}


def asignado(faro: str, rid: str, elegibles: list, intento: int):
    """Verificador asignado a una respuesta: los elegibles ordenados por el faro; intento = cuántas veces
    se agotó la espera."""
    if not elegibles:
        return None
    orden = sorted(elegibles, key=lambda k: (h("NINT-VERIFICADOR-1", faro, rid, k), k))
    return orden[intento % len(orden)]


def liquidar(respuestas: list, verificaciones: list, faro: str, nodos: dict, modelos: dict, forzadas=frozenset(),
             min_clase: int = 1, epoca: int = 0, origen=None, retenidas=frozenset(), duenos=None,
             panel: bool = False, prestamos=None) -> dict:
    """forzadas: respuestas que quedaron pendientes en la muestra de una época anterior: siguen en la
    muestra aunque el faro nuevo no las elija (si no, bastaría esperar a otra época para librarse).
    min_clase >= 2 activa la v0.4.3; origen: id -> [época, faro] en que entró en la muestra;
    retenidas: respuestas válidas retenidas en épocas anteriores (v0.4.3);
    duenos: clave -> cuenta de cobro (ver duenos_de); None = sin regla de mismo dueño;
    panel: v0.5, una clase sin quórum se revisa con un panel mixto de 3 (ver arriba);
    prestamos: papeles y asignaciones de préstamo ya validados (nint_prestamo.validos), solo en la red definitiva: la U de
    una respuesta partida válida se reparte entre coordinador y prestadores. None = sin reparto (piloto)."""
    origen = dict(origen or {})
    v043 = min_clase >= 2
    dueno = (lambda k: duenos.get(k) or k) if duenos is not None else (lambda k: k)
    por_id = {}
    for r in respuestas:
        if r.get("tipo") == "respuesta" and r.get("clave_publica") in nodos and r.get("modelo") in modelos:
            if not firma_valida(r, r["clave_publica"]):
                continue
            por_id[hashlib.sha256(canon(r)).hexdigest()] = r   # mismo id que usan los verificadores
    verifs = {}
    for v in verificaciones:
        if v.get("tipo") == "verificacion" and v.get("clave_publica") in nodos and firma_valida(v, v["clave_publica"]):
            verifs.setdefault(v.get("respuesta_sha256"), []).append(v)
    clases = clases_de(nodos, por_id.values(), [v for vs in verifs.values() for v in vs]) if v043 else {}
    todas_v = [v for vs in verifs.values() for v in vs]
    cap = {n: capaces(m, nodos, por_id.values(), todas_v) for n, m in modelos.items()} if v043 else {}

    credits, fines, estado, activos = {}, {}, {}, set()
    for rid in sorted(por_id):
        r = por_id[rid]
        autor, m = r["clave_publica"], modelos[r["modelo"]]
        u = unidades(m["config"], p_tokens_de(r, m["plantilla"]), len(r.get("tokens", [])))
        completo = bool(nodos[autor].get("prestado"))
        clase = clase_base(r.get("clase_hw"))
        if v043 and duenos is not None:   # quórum por dueños distintos, no por nodos
            quorum = len({dueno(k) for k in clases.get(clase, ())} | {dueno(autor)}) >= min_clase
        else:
            quorum = len(clases.get(clase, ())) >= min_clase if v043 else True
        muestra = completo or rid in forzadas or en_muestra(faro, rid) or not quorum
        if rid in retenidas:   # ya decidida válida en su época: solo espera a que se libere el nodo
            muestra = False
        decision, verificador = "valida", None
        vs = [v for v in verifs.get(rid, []) if v.get("clave_publica") != autor and v.get("clave_publica") in nodos
              and dueno(v.get("clave_publica")) != dueno(autor)]
        misma = [v for v in vs if clase_base(v.get("clase_hw")) == clase]
        if muestra and not v043:
            if any(v["resultado"] == "RECHAZADA" for v in misma):
                decision = "falta"
            elif any(v["resultado"] == "ACEPTADA" for v in misma):
                decision = "valida"
            elif any(v["resultado"] == "ACEPTADA" for v in vs) and not any(v["resultado"] != "ACEPTADA" for v in vs):
                decision = "valida"
            else:
                decision = "pendiente"
        elif muestra:
            ep0, faro0 = origen.get(rid) or [epoca, faro]
            origen[rid] = [ep0, faro0]
            if not quorum and panel:
                todos = set().union(*clases.values()) if clases else set()
                candidatos = sorted(k for k in todos if k != autor and dueno(k) != dueno(autor) and k in cap[r["modelo"]])
                orden, vistos = [], set()
                for k in sorted(candidatos, key=lambda k: (h("NINT-PANEL-1", faro0, rid, k), k)):
                    if dueno(k) not in vistos:   # un solo nodo por dueño en el panel
                        vistos.add(dueno(k))
                        orden.append(k)
                if len(orden) < PANEL:
                    decision = "pendiente"
                else:
                    intento = max(0, epoca - ep0) // ESPERA
                    tocados = orden[:min(len(orden), PANEL * (intento + 1))]
                    verificador = orden[:PANEL] if intento == 0 else tocados[-PANEL:]
                    votos = {}
                    for v in vs:
                        k = v["clave_publica"]
                        if k in tocados:
                            # un voto por nodo: un rechazo suyo pesa más que una aceptación suya
                            votos[k] = "RECHAZADA" if votos.get(k) == "RECHAZADA" else v.get("resultado")
                    si = sum(1 for x in votos.values() if x == "ACEPTADA")
                    no = sum(1 for x in votos.values() if x == "RECHAZADA")
                    if si >= 2:
                        decision = "valida"
                    elif no >= PANEL and si == 0:
                        decision = "falta"
                    elif no >= 2:
                        decision = "anulada"
                    else:
                        decision = "pendiente"
            elif not quorum:
                decision = "pendiente"
            else:
                elegibles = sorted(k for k in clases.get(clase, ()) if k != autor and dueno(k) != dueno(autor)
                                   and k in cap[r["modelo"]])   # solo quien puede correr el modelo
                intento = max(0, epoca - ep0) // ESPERA
                verificador = asignado(faro0, rid, elegibles, intento)
                # deciden solo los verificadores a los que ya les tocó (el actual y los anteriores que
                # se pasaron de plazo); los rechazos de los demás no multan: van al comité con fianza
                tocados = {asignado(faro0, rid, elegibles, i) for i in range(min(intento, len(elegibles) - 1) + 1)}
                suyos = [v for v in misma if v["clave_publica"] in tocados]
                if any(v["resultado"] == "RECHAZADA" for v in suyos):
                    decision = "falta"
                elif any(v["resultado"] == "ACEPTADA" for v in suyos):
                    decision = "valida"
                else:
                    decision = "pendiente"
        if v043:   # solo el veredicto sorteado abre escalada sola; un rechazo ajeno necesita pedido con fianza
            disputa = False
        else:
            disputa = muestra and any(v.get("resultado") != "ACEPTADA" for v in verifs.get(rid, [])
                                      if v.get("clave_publica") != autor and dueno(v.get("clave_publica")) != dueno(autor))
        estado[rid] = {"autor": autor, "u": u, "muestra": muestra, "completo": completo, "decision": decision, "disputa": disputa}
        if verificador:
            estado[rid]["verificador"] = verificador
        if prestamos is not None:
            import nint_prestamo as pr
            w = pr.pesos(r, prestamos)
            if w:
                estado[rid]["reparto"] = w
    if v043:   # retención: un nodo con muestra pendiente no cobra nada hasta que se decida
        con_pendiente = {e["autor"] for e in estado.values() if e["decision"] == "pendiente" and e["muestra"]}
        for e in estado.values():
            if e["decision"] == "valida" and e["autor"] in con_pendiente:
                e["decision"] = "retenida"
    for rid, e in estado.items():
        autor, u = e["autor"], e["u"]
        if e["decision"] == "valida":
            for k, x in repartir(e).items():
                credits[k] = credits.get(k, 0) + x
                activos.add(k)
        elif e["decision"] == "falta":
            fines[autor] = fines.get(autor, 0) + u * (MULTA_COMPLETO if e["completo"] else MULTA_NORMAL)
        if e["decision"] in ("valida", "pendiente", "retenida"):
            activos.add(autor)
    idle = sorted(n for n, d in nodos.items() if d.get("prestado") and n not in activos)
    resumen = {"credits": dict(sorted(credits.items())), "fines": dict(sorted(fines.items())), "idle": idle}
    cuenta = {k: sum(1 for e in estado.values() if e["decision"] == k)
              for k in ("valida", "pendiente", "falta") + (("retenida",) if v043 else ()) + (("anulada",) if panel else ())}
    pend = {rid for rid, e in estado.items() if e["decision"] == "pendiente"}
    return {"faro": faro, "resumen": resumen, "cuenta": cuenta,
            "en_muestra": sum(e["muestra"] for e in estado.values()), "respuestas": len(estado), "detalle": estado,
            "origen": {rid: origen[rid] for rid in sorted(pend) if rid in origen},
            "retenidas": sorted(rid for rid, e in estado.items() if e["decision"] == "retenida"),
            "asignaciones": {rid: e["verificador"] for rid, e in sorted(estado.items())
                             if e["decision"] == "pendiente" and e.get("verificador")}}


def repartir(e: dict) -> dict:
    """Quién cobra la U de una respuesta válida: el autor, o autor y prestadores si fue partida."""
    if e.get("reparto"):
        import nint_prestamo as pr
        return pr.dividir(e["u"], e["reparto"], e["autor"])
    return {e["autor"]: e["u"]}


def leer(dirs):
    filas = []
    for d in dirs:
        for f in sorted(Path(d).rglob("*.jsonl")):
            for linea in f.read_text(encoding="utf-8").splitlines():
                if linea.strip():
                    try:
                        filas.append(json.loads(linea))
                    except json.JSONDecodeError:
                        pass
    return filas


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--faro", required=True)
    ap.add_argument("--nodos", required=True)
    ap.add_argument("--modelos", required=True)
    ap.add_argument("--detalle", action="store_true")
    ap.add_argument("--mismo-dueno", action="store_true", help="aplica la regla de mismo dueño con las cuentas de nodos.json")
    ap.add_argument("dirs", nargs="+")
    a = ap.parse_args()
    filas = leer(a.dirs)
    mods = {m["nombre"]: m for m in json.loads(Path(a.modelos).read_text())["modelos"]}
    nodos = json.loads(Path(a.nodos).read_text())
    out = liquidar([f for f in filas if f.get("tipo") == "respuesta"], [f for f in filas if f.get("tipo") == "verificacion"],
                   a.faro, nodos, mods, duenos=duenos_de(nodos) if a.mismo_dueno else None)
    if not a.detalle:
        out.pop("detalle")
    json.dump(out, sys.stdout, indent=1, ensure_ascii=False)
    print()
