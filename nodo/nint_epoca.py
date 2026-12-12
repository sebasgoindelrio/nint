"""Cierre de una época de nodos pasivos para la cadena: preparar, verificar y firmar, juntar.

1. preparar  (cualquiera): reúne las respuestas y verificaciones firmadas, ejecuta la liquidación
   (nint_sorteo.py) y escribe la carpeta de la época: registros.jsonl, nodos.json, export.json,
   checkpoint.json. El export encadena con la época anterior (la cadena exige continuidad).
2. firmar    (cada miembro del comité, en su equipo): vuelve a calcular la liquidación desde los
   registros, comprueba que coincide byte a byte con el export y el checkpoint, y solo entonces
   firma el checkpoint con su clave (pide la contraseña si la clave la tiene). Escribe firma-<clave>.json.
3. juntar    (cualquiera): une las firmas en paquete.json, listo para nintsettle.

El faro de la época es, por ahora, H("NINT-FARO-PRUEBA-1", tip anterior, época); se sustituirá por
el faro con retardo (vdf_v0.1) antes de abrir la red.
Uso:
  nint_epoca.py preparar --red NOMBRE --anterior DIR|- --nodos nodos.json --modelos modelos.json --salida DIR REGISTROS...
  nint_epoca.py firmar --epoca DIR --anterior DIR|- --clave CLAVE.pem --nodos MIS-NODOS.json --modelos MIS-MODELOS.json
Cada época solo paga registros que no entraron en épocas anteriores (incluidos.json acumula los ids);
quien firma usa SU copia de la época anterior, no la que le pasan, para que nadie cobre dos veces.
  nint_epoca.py juntar --epoca DIR
"""
import argparse, getpass, hashlib, json, os, re, sys
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

import nint_sorteo as s

ASSET = "nint-test-credit-v1"
DOMINIO = b"NINT:CHECKPOINT:1\0"


def canonical(v) -> bytes:   # idéntico a nint_signed_epoch.canonical (lo que firma el kit)
    return json.dumps(v, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def faro_prueba(tip: str, epoca: int) -> str:
    """Faro de las primeras épocas de prueba (predecible); solo se acepta antes de 'vdf_desde'."""
    return sha(f"NINT-FARO-PRUEBA-1\x00{tip}\x00{epoca}".encode())


# ---------- faro con retardo (NINT_Retardo_Sorteo v0.2, con compromiso y revelación) ----------
# y = H("NINT-Y-1", tip anterior, registros, secreto revelado). El secreto lo comprometió quien prepara
# en la época anterior (antes de ver los registros) y nadie más lo conoce hasta ahora; el retardo T
# impide además probar muchas variantes a tiempo. faro = H("NINT-FARO-2", salida del VDF).
G_FORMA = bytes([8]) + bytes(99)


def valor_y(tip_prev: str, registros_sha: str, secreto: str) -> str:
    return sha(f"NINT-Y-1\x00{tip_prev}\x00{registros_sha}\x00{secreto}".encode())


def calcular_vdf(y: str, T: int) -> dict:
    import chiavdf
    out = chiavdf.prove(hashlib.sha256(b"NINT-VDF-1\x00" + bytes.fromhex(y)).digest(), G_FORMA, 1024, T, "")
    return {"T": T, "salida": out[:100].hex(), "prueba": out[100:].hex()}


def vdf_valido(y: str, vdf: dict) -> bool:
    import chiavdf
    reto = hashlib.sha256(b"NINT-VDF-1\x00" + bytes.fromhex(y)).digest()
    try:
        return bool(chiavdf.verify_wesolowski(chiavdf.create_discriminant(reto, 1024), G_FORMA,
                                              bytes.fromhex(vdf["salida"]), bytes.fromhex(vdf["prueba"]), int(vdf["T"])))
    except Exception:
        return False


def faro_de(vdf: dict) -> str:
    return sha(b"NINT-FARO-2\x00" + bytes.fromhex(vdf["salida"]))


def construir(red: str, anterior: dict | None, registros: list, nodos: dict, modelos: dict, sorteo: dict | None = None,
              forzadas=frozenset(), reclamos=(), emision: dict | None = None, hora: int | None = None,
              escaladas: dict | None = None, tesoreria: dict | None = None, trabajos: list | None = None,
              generador: bool = False, receta_siguiente: dict | None = None, motor: dict | None = None,
              corta: bool = False, referidos=(), textos_ia: dict | None = None, min_clase: int = 1, retencion: dict | None = None,
              comite: dict | None = None, pago_partido: bool = False, presta_firmante: str | None = None,
              peticiones=()):
    """Determinista: mismos registros, época anterior y sorteo -> mismo export y checkpoint.
    sorteo = {"secreto": hex revelado, "compromiso_siguiente": H(secreto siguiente), "vdf": {T, salida, prueba}}
    (None solo para las épocas de prueba antiguas, con faro predecible).
    escaladas = {"entradas": pedidos y votos firmados, "pesos": salida de `nintred pesos`, "chain_id"}
    (None: sin escaladas, como la red de prueba).
    min_clase >= 2 activa la v0.4.3 (quórum de clase, verificador sorteado, retención); retencion =
    {"origen", "retenidas", "asignaciones"} de la época anterior.
    comite = {"committee": [claves], "threshold": n} ("comite_nuevo" de red.json): cambio del comité que
    entra en la primera época que aún no lo lleve; la certifica el comité actual y vale desde la siguiente.
    peticiones: retiradas de garantía y peticiones de validador firmadas (nint_peticiones.aplicar); la cadena
    las aplica con sus reglas (red definitiva).
    pago_partido (red definitiva, red.json "pago_partido"): la U de las respuestas de modelo partido se
    reparte con quienes prestaron memoria según la asignación firmada por la red (presta_firmante, red.json
    "presta_firmante") y los papeles de quienes prestaron (nint_prestamo.py)."""
    retencion = retencion or {}
    prestamos = None
    if pago_partido:   # antes de los filtros de motor y generador, que solo miran respuestas y verificaciones
        import nint_prestamo as pr
        prestamos = pr.validos(registros, red, nodos, presta_firmante)
    retenidas = frozenset(retencion.get("retenidas", []))
    abiertas = frozenset(forzadas) | retenidas
    epocas_prev = anterior["epochs"] if anterior else []
    resultados_prev = anterior["result"]["epochs"] if anterior else []
    tip_prev = anterior["result"]["chain_tip"] if anterior else "genesis"
    n = len(epocas_prev) + 1
    ids = sorted(sha(s.canon(r)) for r in registros)
    registros_sha = sha(canonical(ids))
    extra = {}
    if sorteo is None:
        faro = faro_prueba(tip_prev, n)
    else:
        faro = faro_de(sorteo["vdf"])
        extra = {"sorteo": {"secreto": sorteo["secreto"], "compromiso_siguiente": sorteo["compromiso_siguiente"],
                            "y": valor_y(tip_prev, registros_sha, sorteo["secreto"]), "vdf": sorteo["vdf"]}}
    extra_motor = {}
    if motor is not None:   # motor de inferencia de la época: solo cuentan registros hechos con él
        if not (isinstance(motor, dict) and isinstance(motor.get("version"), str) and isinstance(motor.get("huella"), str)
                and len(motor["huella"]) == 64):
            raise ValueError("motor de la época no válido")
        extra_motor = {"motor": {"version": motor["version"], "huella": motor["huella"]}}
        registros = [r for r in registros if sha(s.canon(r)) in abiertas or motor_admitido(r, motor, epocas_prev)]
    mods = {m["nombre"]: m for m in modelos["modelos"]}
    if trabajos is not None:   # modelos de laboratorio con trabajo abierto: se auditan como los demás
        import nint_clientes as cl
        for m in cl.modelos_de_trabajos((epocas_prev[-1]["manifest"] if epocas_prev else {}).get("trabajos")):
            if all(x["pesos_sha256"] != m["pesos_sha256"] for x in mods.values()):
                mods.setdefault(m["nombre"], m)
    gen = None
    if generador:   # pruebas del generador de la época, no casos fijos (nint_generador.py)
        gen = bloques_generador(red, n, epocas_prev)
        registros = [r for r in registros if r.get("tipo") != "respuesta" or sha(s.canon(r)) in abiertas
                     or respuesta_generada(r, gen) is not None]   # las pendientes ya se comprobaron al entrar
        registros = sin_repetidas(registros, abiertas)
    liq = s.liquidar([r for r in registros if r.get("tipo") == "respuesta"],
                     [r for r in registros if r.get("tipo") == "verificacion"], faro, nodos, mods, forzadas,
                     min_clase, n, retencion.get("origen"), retenidas, prestamos=prestamos)
    resumen = liq["resumen"]
    extra_em, extra_esc, esc = {}, {}, {"creditos": {}, "faltas": []}
    if escaladas is not None:   # regla 8: los recibos en disputa o pedidos pasan a escalada
        import nint_escalada as es
        ultimo = epocas_prev[-1]["manifest"] if epocas_prev else {}
        faro_prev = bytes.fromhex(faro_de(ultimo["sorteo"]["vdf"])) if "sorteo" in ultimo else None
        if emision:
            previo_em = estado_emision_previo(emision, hora, epocas_prev)
            u_total = sum(d["u"] for d in liq["detalle"].values())
            r_e_de = lambda d: emision_mod().pago_estimado(previo_em, hora, d["u"], u_total, int(emision.get("tau_bps", 700)))
        else:
            r_e_de = lambda d: d["u"]
        esc = es.procesar(n, ultimo.get("escaladas", {}).get("abiertas"), liq["detalle"], escaladas["entradas"],
                          escaladas["pesos"], escaladas["chain_id"], faro_prev, r_e_de)
        for rid in esc["escaladas"]:
            liq["detalle"][rid]["decision"] = "escalada"
        if not emision:
            resumen["credits"], resumen["fines"] = resumen_u(liq["detalle"], esc["creditos"], esc["faltas"])
        extra_esc = {"escaladas": {"abiertas": esc["abiertas"]}}
        if esc["requests"]:
            resumen["escalation_requests"] = esc["requests"]
        if esc["decisions"]:
            resumen["escalation_decisions"] = esc["decisions"]
    if emision:   # calendario de emisión v0.7.4: el pago en unint sale de los tramos, no de U
        resumen["credits"], resumen["fines"], estado = pagos_emision(emision, hora, epocas_prev, liq["detalle"],
                                                                     esc["creditos"], esc["faltas"])
        extra_em = {"emision": {"params": emision, "hora": hora, "estado": estado}}
    extra_tr = {}
    if trabajos is not None:   # pagos de clientes: cajas por trabajo, 80 % nodos / 20 % tesorería
        import nint_clientes as cl
        ultimo_m = epocas_prev[-1]["manifest"] if epocas_prev else {}
        tr = cl.procesar(n, ultimo_m.get("trabajos"), registros, liq["detalle"], trabajos, lambda r: sha(s.canon(r)))
        extra_tr = {"trabajos": tr["estado"]}
        if tr["client_tasks"]:
            resumen["client_tasks"] = tr["client_tasks"]
    if tesoreria is not None:   # tesorería votada: se reenvía lo firmado; decide la cadena
        import nint_tesoreria as te
        props, votos = te.para_la_epoca(tesoreria["entradas"], tesoreria["chain_id"], resultados_prev)
        if props:
            resumen["treasury_proposals"] = props
        if votos:
            resumen["treasury_votes"] = votos
        delegs = te.delegaciones_para_la_epoca(tesoreria["entradas"], tesoreria["chain_id"], resultados_prev)
        if delegs:
            resumen["delegations"] = delegs
    extra_gen = {}
    if gen is not None:   # automejora: la historia de esta época fija las pruebas de la siguiente
        extra_gen = {"generador": avanzar_generador(gen, n, faro, registros, liq["detalle"], liq["cuenta"], receta_siguiente,
                                                   textos_ia)}
    if reclamos:   # la cadena pasa a la cuenta elegida lo cobrado y lo que se cobre después
        resumen["claims"] = [dict({"node": r["nodo"], "account": r["cuenta"], "proof": r["prueba"]},
                                  **({"claim_key": r["llave"], "permit": r["permiso"]} if r.get("tipo") == "reclamo2" else {}))
                             for r in reclamos]
    if comite:   # cambio de comité: una sola vez (las épocas siguientes ya lo traen en su historia)
        cu = {"committee": list(comite["committee"]), "threshold": int(comite["threshold"])}
        if not (2 <= cu["threshold"] <= len(cu["committee"]) <= 21 and len(set(cu["committee"])) == len(cu["committee"])
                and all(isinstance(k, str) and re.fullmatch(r"[0-9a-f]{64}", k) for k in cu["committee"])):
            raise ValueError("comite_nuevo no válido")
        if all(r.get("committee_update") != cu for r in resultados_prev):
            resumen["committee_update"] = cu
    if peticiones:   # retirar garantía propia y pedir/dejar ser validador: decide la cadena
        import nint_peticiones as pt
        resumen.update(pt.al_resumen(list(peticiones)))
    if referidos:   # la cadena registra al invitador (antes del pago de esta época)
        resumen["referrals"] = [{"node": r["nodo"], "inviter": r["invitador"], "sig": r["firma"]} for r in referidos]
    liq["pendientes"] = sorted(rid for rid, e in liq["detalle"].items() if e["decision"] == "pendiente")
    liq["retencion"] = {"origen": liq["origen"], "retenidas": liq["retenidas"], "asignaciones": liq["asignaciones"]}
    extra_ret = {"retencion_sha256": sha(canonical(liq["retencion"])), "min_clase": min_clase} if min_clase >= 2 else {}
    manifest = {"epoch": n, "network": red, "previous": tip_prev, "asset_id": ASSET,
                "credit_cap": sum(resumen["credits"].values()), "faro": faro,
                "registros_sha256": registros_sha, "nodos_sha256": sha(canonical(nodos)),
                "modelos_sha256": sha(canonical(modelos)), "pendientes_sha256": sha(canonical(liq["pendientes"])), **extra, **extra_em, **extra_esc, **extra_tr, **extra_gen, **extra_motor, **extra_ret}
    tip = sha(canonical({"previous": tip_prev, "manifest": manifest, "summary": resumen}))
    export = {"epochs": epocas_prev + [{"manifest": manifest}],
              "result": {"chain_tip": tip, "epochs": resultados_prev + [{"epoch": n, "history_sha256": tip, **resumen}]}}
    checkpoint = {"network": red, "height": n, "tip": tip,
                  "export_sha256": sha(canonical(para_liquidar(export) if corta else export))}
    return export, checkpoint, liq


def historia_valida(export: dict, checkpoint: dict) -> bool:
    """El export entero cuadra con el checkpoint firmado: cada época encadena con la anterior por su
    tip (sha de previous + manifest + resumen) y el último tip es el del checkpoint. Así la historia
    queda atada a las firmas aunque a la cadena solo se mande la última época."""
    try:
        eps, res = export["epochs"], export["result"]["epochs"]
        if len(eps) != len(res) or not eps or len(eps) != checkpoint["height"]:
            return False
        prev = eps[0]["manifest"]["previous"]
        for e, r in zip(eps, res):
            m = e["manifest"]
            resumen = {k: v for k, v in r.items() if k not in ("epoch", "history_sha256")}
            tip = sha(canonical({"previous": prev, "manifest": m, "summary": resumen}))
            if m["previous"] != prev or r["history_sha256"] != tip or r["epoch"] != m["epoch"]:
                return False
            prev = tip
        return prev == checkpoint["tip"] == export["result"]["chain_tip"] and \
            checkpoint["export_sha256"] in (sha(canonical(export)), sha(canonical(para_liquidar(export))))
    except (KeyError, TypeError, IndexError):
        return False


def para_liquidar(export: dict) -> dict:
    """Lo que se manda a la cadena con liquidación corta: solo la última época. La cadena solo mira
    esa, y la continuidad la da 'previous' (= tip liquidado). Así el paquete no crece con la historia."""
    return {"epochs": export["epochs"][-1:],
            "result": {"chain_tip": export["result"]["chain_tip"], "epochs": export["result"]["epochs"][-1:]}}


def motor_admitido(r: dict, motor: dict, epocas_prev: list) -> bool:
    """Un registro cuenta si se hizo con el motor de la época o con el de la época anterior (gracia de
    una época para lo que llega tarde). Si la anterior no fijaba motor, valen también los registros sin
    motor (los de antes del cambio)."""
    if r.get("tipo") not in ("respuesta", "verificacion"):
        return True
    previo = (epocas_prev[-1]["manifest"].get("motor") if epocas_prev else None)
    validas = {motor["huella"]} | ({previo["huella"]} if previo else set())
    h = r.get("motor_huella")
    return h in validas or (h is None and previo is None)


def motor_propuesto(export: dict):
    """El motor que declara la época (el firmante lo toma tal cual: la cadena rechaza la época si no
    es el motor activo para ella)."""
    return export["epochs"][-1]["manifest"].get("motor")


def receta_propuesta(export: dict):
    """La receta del generador que el preparador puso para la época siguiente. El firmante la toma
    tal cual: la cadena rechazará la época siguiente si no es la versión activa (o la última humana)."""
    b = export["epochs"][-1]["manifest"].get("generador")
    if not b:
        return None
    rec = b["estado"].get("receta")
    usada = b.get("version")
    return rec if rec and rec.get("version") != usada else None


def textos_propuestos(export: dict):
    """Textos del atacante con IA que el preparador puso para la época siguiente (versión ia-*). El firmante
    no corre el atacante: los toma tal cual y avanzar() solo admite los de formato válido."""
    return (export["epochs"][-1]["manifest"].get("generador") or {}).get("textos_ia")


def _gen_mod():
    """nint_generador_ia sabe usar las dos clases de receta; sin ese archivo, solo el generador fijo."""
    try:
        import nint_generador_ia as gi
        return gi
    except ImportError:
        import nint_generador as g
        return g


def bloques_generador(red: str, n: int, epocas_prev: list) -> dict:
    """Épocas de generación admitidas en la época n -> (estado, faro). Valen las dos últimas, por si una
    respuesta llega una época tarde. La primera época con generador parte del estado inicial."""
    import nint_generador as g
    gi = _gen_mod()
    inicio = lambda e: (g.estado_inicial(), sha(f"NINT-GEN-INICIO-1|{red}|{e}".encode()))
    bloques = {}
    for x in epocas_prev[-2:]:
        b = x["manifest"].get("generador")
        if b and gi.receta_valida(b["estado"].get("receta") or g.RECETA_BASE):
            bloques[b["epoca_siguiente"]] = (b["estado"], b["faro"])
            e = x["manifest"]["epoch"]
            if e not in bloques and (e == 1 or "generador" not in epocas_prev[e - 2]["manifest"]):
                bloques[e] = inicio(e)   # primera época con generador: partió del estado inicial
    if n not in bloques:
        bloques[n] = inicio(n)
    return {e: bloques[e] for e in bloques if e >= n - 1}


def sin_repetidas(registros: list, abiertas) -> list:
    """v0.5: sin número fijo de pruebas por nodo, una misma prueba (mismo nodo, modelo, época del generador
    y texto) solo cuenta una vez: repetir una respuesta guardada no es trabajo. Se queda la que ya estaba
    abierta y, si no, la de menor sha (igual para todos los firmantes)."""
    clave = lambda r: (r.get("clave_publica"), r.get("modelo"), (r.get("gen") or {}).get("epoca"),
                       sha((r.get("prompt") or "").encode()))
    resp = [r for r in registros if r.get("tipo") == "respuesta" and r.get("gen")]
    vistos, fuera = set(), set()
    for r in sorted(resp, key=lambda r: (sha(s.canon(r)) not in abiertas, sha(s.canon(r)))):
        if clave(r) in vistos:
            fuera.add(id(r))
        vistos.add(clave(r))
    return [r for r in registros if id(r) not in fuera]


def respuesta_generada(r: dict, gen: dict):
    """El caso del generador al que responde r, o None si no salió del generador de su época."""
    import nint_generador as g
    ep = (r.get("gen") or {}).get("epoca")
    if ep not in gen:
        return None
    estado, faro = gen[ep]
    rec = estado.get("receta") or g.RECETA_BASE
    if g.receta_valida(rec):   # generador fijo: igual que siempre
        if g.comprobar(r, estado, faro, ep) is not None:
            return None
        return g.caso(estado, g.semilla(faro, ep), r["gen"]["i"])
    gi = _gen_mod()
    if gi is g or not gi.receta_valida(rec) or gi.comprobar(r, estado, faro, ep) is not None:
        return None
    return gi.caso_de(estado, faro, ep, r["gen"]["i"])


def avanzar_generador(gen: dict, n: int, faro: str, registros: list, detalle: dict, cuenta: dict,
                      receta_siguiente: dict | None, textos_ia: dict | None = None) -> dict:
    import nint_generador as g
    gi = _gen_mod()
    resultados = []
    for r in registros:
        if r.get("tipo") != "respuesta" or detalle.get(sha(s.canon(r)), {}).get("decision") != "valida":
            continue
        c = respuesta_generada(r, gen)
        if c is None:   # pendiente de una época anterior, fuera de la ventana: ya contó entonces
            continue
        resultados.append({"estrategias": c["estrategias"], "familia": c["familia"], "idioma": c["idioma"], "k": c["k"],
                           "tipo": c["tipo"], "veredicto": r.get("veredicto"),
                           "casi": g.casi_fallo(c, r.get("respuesta", ""), r.get("veredicto")),
                           **({"componentes": c["componentes"]} if "componentes" in c else {}),
                           **({"origen": c["origen"], "linea": c["linea"]} if "origen" in c else {})})
    receta = gen[n][0].get("receta") or g.RECETA_BASE   # la versión que sacó las pruebas de esta época
    if receta_siguiente is not None and not gi.receta_valida(receta_siguiente):
        raise ValueError("receta del generador no válida")
    auditoria = (cuenta.get("valida", 0) + cuenta.get("falta", 0), cuenta.get("valida", 0))
    if gi is g or not (gi.es_ia(receta) or gi.es_ia(receta_siguiente)):   # generador fijo: igual que siempre
        return {"version": receta["version"], "huella": g.huella(receta),
                "estado": g.avanzar(gen[n][0], resultados, n, auditoria, faro, receta_siguiente),
                "faro": faro, "epoca_siguiente": n + 1}
    estado = gi.avanzar(gen[n][0], resultados, n, auditoria, faro, receta_siguiente, textos_ia)
    bloque = {"version": receta["version"], "huella": gi.huella(receta), "estado": estado, "faro": faro,
              "epoca_siguiente": n + 1}
    if textos_ia and gi.es_ia(estado.get("receta")):
        bloque["textos_ia"] = gi.textos_limpios(textos_ia, estado["receta"]["max_textos"])
    return bloque


def emision_mod():
    import nint_emision as em
    return em


def estado_emision_previo(params: dict, hora, epocas_prev: list) -> dict:
    em = emision_mod()
    if not isinstance(hora, int):
        raise ValueError("una época con calendario de emisión necesita su hora")
    previo = next((x["manifest"]["emision"]["estado"] for x in reversed(epocas_prev) if "emision" in x["manifest"]), None)
    if previo is None:
        previo = em.estado_inicial(int(params["tope_1_nint"]) * 10**6, int(params.get("inicio_hora", hora)),
                                   int(params.get("n_1_href", 100_000)))
    return previo


def resumen_u(detalle: dict, extra_creditos: dict, extra_faltas: list):
    """Pagos en U y multas (como nint_sorteo.liquidar) más lo que decidieron las escaladas."""
    credits, fines = {}, {}
    for d in detalle.values():
        if d["decision"] == "valida":
            for k, x in s.repartir(d).items():
                credits[k] = credits.get(k, 0) + x
        elif d["decision"] == "falta":
            fines[d["autor"]] = fines.get(d["autor"], 0) + d["u"] * (s.MULTA_COMPLETO if d["completo"] else s.MULTA_NORMAL)
    for nodo, u in extra_creditos.items():
        credits[nodo] = credits.get(nodo, 0) + u
    for autor, u, completo in extra_faltas:
        fines[autor] = fines.get(autor, 0) + u * (s.MULTA_COMPLETO if completo else s.MULTA_NORMAL)
    return dict(sorted(credits.items())), dict(sorted(fines.items()))


def pagos_emision(params: dict, hora: int, epocas_prev: list, detalle: dict, extra_validos=None, extra_faltas=()):
    """Pagos y multas de la época con las reglas 1 a 9 de la emisión v0.7.4 (nint_emision.py).
    extra_validos / extra_faltas: lo que decidieron las escaladas en esta época."""
    em = emision_mod()
    previo = estado_emision_previo(params, hora, epocas_prev)
    validos, faltas = {}, []
    for rid in sorted(detalle):
        d = detalle[rid]
        if d["decision"] == "valida":
            for k, x in s.repartir(d).items():   # partida: también cobran quienes prestaron memoria
                validos[k] = validos.get(k, 0) + x
        elif d["decision"] == "falta":
            faltas.append(d)
    for nodo, u in sorted((extra_validos or {}).items()):
        validos[nodo] = validos.get(nodo, 0) + u
    faltas += [{"autor": a, "u": u, "completo": c} for a, u, c in extra_faltas]
    u_faltas = sum(d["u"] for d in faltas)
    pagos, estado = em.pagar(previo, hora, validos, u_faltas)
    multas = {}
    for d in faltas:   # X = 29 x r_e (muestra normal, v0.4.3) o X_c = r_e (muestreo completo)
        r = em.pago_estimado(previo, hora, d["u"], sum(validos.values()) + u_faltas, int(params.get("tau_bps", 700)))
        multas[d["autor"]] = multas.get(d["autor"], 0) + r * (s.MULTA_COMPLETO if d["completo"] else s.MULTA_NORMAL)
    return pagos, dict(sorted(multas.items())), estado


def hora_actual(params: dict) -> int:
    import datetime as dt, time
    import nint_emision as em
    t0 = dt.datetime.fromisoformat(params["arranque"].replace("Z", "+00:00")).timestamp()
    return em.hora_de(int(time.time()), int(t0))


def comprobar_sorteo(export: dict, anterior: dict | None, registros: list, red_conf: dict) -> dict | None:
    """Lo que comprueba quien firma: secreto = compromiso anterior, y bien calculado, T suficiente,
    prueba del VDF válida. Devuelve el sorteo (o None si la época es de prueba y aún se permite)."""
    m = export["epochs"][-1]["manifest"]
    n = m["epoch"]
    if "sorteo" not in m:
        if n >= red_conf.get("vdf_desde", 1):
            raise ValueError("la época no trae faro con retardo")
        return None
    so = m["sorteo"]
    prev = anterior["epochs"][-1]["manifest"] if anterior else None
    if prev and "sorteo" in prev and sha(bytes.fromhex(so["secreto"])) != prev["sorteo"]["compromiso_siguiente"]:
        raise ValueError("el secreto revelado no es el comprometido en la época anterior")
    tip_prev = anterior["result"]["chain_tip"] if anterior else "genesis"
    if so["y"] != valor_y(tip_prev, sha(canonical(sorted(sha(s.canon(r)) for r in registros))), so["secreto"]):
        raise ValueError("y no corresponde a los registros y al secreto")
    if int(so["vdf"]["T"]) < int(red_conf.get("vdf_T", 0)):
        raise ValueError("retardo demasiado corto")
    if not vdf_valido(so["y"], so["vdf"]):
        raise ValueError("prueba del retardo no válida")
    return {"secreto": so["secreto"], "compromiso_siguiente": so["compromiso_siguiente"], "vdf": so["vdf"]}


def cargar_clave(path: Path) -> Ed25519PrivateKey:
    pem = path.read_bytes()
    try:
        k = serialization.load_pem_private_key(pem, None)
    except TypeError:
        k = serialization.load_pem_private_key(pem, getpass.getpass("Contraseña de la clave: ").encode())
    if not isinstance(k, Ed25519PrivateKey):
        sys.exit("se requiere una clave Ed25519")
    return k


def publica_hex(k: Ed25519PrivateKey) -> str:
    return k.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()


def leer_anterior(arg: str):
    """(export anterior, ids ya cerrados, respuestas pendientes, retención v0.4.3) de la carpeta de la
    época anterior, o (None, set(), set(), {}) para la primera."""
    if arg == "-":
        return None, set(), set(), {}
    d = Path(arg)
    export = json.loads((d / "export.json").read_text())
    pend = set(json.loads((d / "pendientes.json").read_text())) if (d / "pendientes.json").exists() else set()
    m = export["epochs"][-1]["manifest"]
    if "pendientes_sha256" in m and sha(canonical(sorted(pend))) != m["pendientes_sha256"]:
        raise SystemExit("NO FIRMO: pendientes.json de la época anterior no coincide con su manifiesto")
    ret = json.loads((d / "retencion.json").read_text()) if (d / "retencion.json").exists() else {}
    if "retencion_sha256" in m and sha(canonical(ret)) != m["retencion_sha256"]:
        raise SystemExit("NO FIRMO: retencion.json de la época anterior no coincide con su manifiesto")
    return export, set(json.loads((d / "incluidos.json").read_text())), pend, ret


def seleccionar(registros: list, ya: set) -> list:
    """Registros de esta época: los no cerrados todavía (incluidas respuestas que siguen pendientes),
    y solo las verificaciones de respuestas que están en la época."""
    rs = nuevos(registros, ya)
    ids = {sha(s.canon(r)) for r in rs if r.get("tipo") == "respuesta"}
    return [r for r in rs if r.get("tipo") != "verificacion" or r.get("respuesta_sha256") in ids]


def cerrados(registros: list, liq: dict) -> set:
    """Ids que ya no vuelven: respuestas decididas (válidas o falta) y sus verificaciones, y los papeles
    de préstamo caducados que ya no usa ninguna respuesta abierta (nint_prestamo.papeles_cerrados)."""
    pend = set(liq["pendientes"]) | set(liq.get("retenidas", []))
    ids = {sha(s.canon(r)) for r in registros
           if (r.get("tipo") == "respuesta" and sha(s.canon(r)) not in pend)
           or (r.get("tipo") == "verificacion" and r.get("respuesta_sha256") not in pend)}
    if any(r.get("tipo") in ("prestamo", "asignacion_presta") for r in registros):
        import nint_prestamo as pr
        ids |= pr.papeles_cerrados(registros, pend, lambda r: sha(s.canon(r)))
    return ids


MAX_ALTAS_EPOCA = 50


def alta_valida(al) -> bool:
    import re
    from nint_nodo import firma_valida
    k = al.get("clave_publica") if isinstance(al, dict) else None
    return al.get("tipo") == "alta" and isinstance(k, str) and re.fullmatch(r"[0-9a-f]{64}", k) is not None \
        and firma_valida(al, k)


def lista_base(anterior_arg: str, nodos_propios: str) -> dict:
    """Lista de nodos vigente: la de la época anterior (firmada), o la propia para la primera."""
    if anterior_arg != "-" and (Path(anterior_arg) / "nodos.json").exists():
        return json.loads((Path(anterior_arg) / "nodos.json").read_text())
    return json.loads(Path(nodos_propios).read_text())


def admitir(base: dict, altas: list) -> tuple[dict, list]:
    """Alta abierta (sin KYC): entra cualquier clave con un alta firmada por ella misma, con depósito
    prestado (revisión completa). Como mucho MAX_ALTAS_EPOCA por época, en orden de clave."""
    nuevas = {}
    for al in altas:
        if alta_valida(al) and al["clave_publica"] not in base:
            nuevas.setdefault(al["clave_publica"], al)
    elegidas = [nuevas[k] for k in sorted(nuevas)[:MAX_ALTAS_EPOCA]]
    return dict(base, **{al["clave_publica"]: {"prestado": True} for al in elegidas}), elegidas


_B32 = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"


def _polymod(v):
    g, c = [0x3b6a57b2, 0x26508e6d, 0x1ea119fa, 0x3d4233dd, 0x2a1462b3], 1
    for x in v:
        b = c >> 25
        c = (c & 0x1ffffff) << 5 ^ x
        for i in range(5):
            c ^= g[i] if (b >> i) & 1 else 0
    return c


def cuenta_valida(c) -> bool:
    """Dirección cosmos1… de 20 bytes, en minúsculas y con la suma de control bech32 correcta."""
    if not isinstance(c, str) or c != c.lower() or not c.startswith("cosmos1") or len(c) != 45:
        return False
    hrp, datos = "cosmos", c[7:]
    if any(ch not in _B32 for ch in datos):
        return False
    v = [_B32.index(ch) for ch in datos]
    return _polymod([ord(x) >> 5 for x in hrp] + [0] + [ord(x) & 31 for x in hrp] + v) == 1


def mensaje_reclamo(chain_id: str, nodo: str, cuenta: str) -> bytes:
    # El mismo mensaje que comprueba la cadena (bindingMessage en auditor_binding.go).
    return ("NINT:AUDITOR-ACCOUNT:1\x00" + chain_id + "\x00" + nodo + "\x00" + cuenta).encode()


def mensaje_permiso_reclamo(chain_id: str, nodo: str, llave: str) -> bytes:
    # Reclamo v2 (permissionMessage en auditor_binding.go): el nodo autoriza una "llave de reclamo"
    # derivada de su clave. El código de reclamo de la app lleva esa llave y este permiso, sin dirección.
    return ("NINT:RECLAMO-PERMISO:1\x00" + chain_id + "\x00" + nodo + "\x00" + llave).encode()


def mensaje_cuenta_reclamo(chain_id: str, nodo: str, cuenta: str) -> bytes:
    # Reclamo v2: la llave de reclamo firma la cuenta elegida (en el navegador, en nint.ch/claim).
    return ("NINT:RECLAMO-CUENTA:1\x00" + chain_id + "\x00" + nodo + "\x00" + cuenta).encode()


CAMPOS_RECLAMO = {"reclamo": ("tipo", "nodo", "cuenta", "prueba"),
                  "reclamo2": ("tipo", "nodo", "llave", "permiso", "cuenta", "prueba")}


def reclamo_valido(r, chain_id: str) -> bool:
    import re
    if isinstance(r, dict) and r.get("tipo") == "reclamo2":
        try:
            if not (re.fullmatch(r"[0-9a-f]{64}", r["nodo"]) and re.fullmatch(r"[0-9a-f]{64}", r["llave"])
                    and r["llave"] != r["nodo"] and cuenta_valida(r["cuenta"])
                    and re.fullmatch(r"[0-9a-f]{128}", r["permiso"]) and re.fullmatch(r"[0-9a-f]{128}", r["prueba"])):
                return False
            Ed25519PublicKey.from_public_bytes(bytes.fromhex(r["nodo"])).verify(
                bytes.fromhex(r["permiso"]), mensaje_permiso_reclamo(chain_id, r["nodo"], r["llave"]))
            Ed25519PublicKey.from_public_bytes(bytes.fromhex(r["llave"])).verify(
                bytes.fromhex(r["prueba"]), mensaje_cuenta_reclamo(chain_id, r["nodo"], r["cuenta"]))
            return True
        except Exception:
            return False
    try:
        if not (isinstance(r, dict) and r.get("tipo") == "reclamo" and re.fullmatch(r"[0-9a-f]{64}", r["nodo"])
                and cuenta_valida(r["cuenta"]) and re.fullmatch(r"[0-9a-f]{128}", r["prueba"])):
            return False
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(r["nodo"])).verify(
            bytes.fromhex(r["prueba"]), mensaje_reclamo(chain_id, r["nodo"], r["cuenta"]))
        return True
    except Exception:
        return False


def aplicar_reclamos(base: dict, reclamos: list, chain_id: str | None) -> tuple[dict, list]:
    """Un nodo que entró por alta abierta elige, una sola vez, la cuenta donde cobra (firmándola con su
    clave). Solo nodos ya admitidos y sin cuenta; como mucho MAX_ALTAS_EPOCA por época."""
    if not chain_id:
        return dict(base), []
    elegidos = {}
    for r in sorted(reclamos, key=canonical):
        if reclamo_valido(r, chain_id) and r["nodo"] in base and "cuenta" not in base[r["nodo"]]:
            elegidos.setdefault(r["nodo"], {k: r[k] for k in CAMPOS_RECLAMO[r["tipo"]]})
    aceptados = [elegidos[k] for k in sorted(elegidos)[:MAX_ALTAS_EPOCA]]
    nodos = dict(base)
    for r in aceptados:
        nodos[r["nodo"]] = dict(nodos[r["nodo"]], cuenta=r["cuenta"])
    return nodos, aceptados


def mensaje_referido(chain_id: str, nodo: str, invitador: str) -> bytes:
    # El mismo mensaje que comprueba la cadena (referralMessage en referrals.go).
    return ("NINT:REFERIDO:1\x00" + chain_id + "\x00" + nodo + "\x00" + invitador).encode()


def referido_valido(r, chain_id: str) -> bool:
    import re
    try:
        if not (isinstance(r, dict) and r.get("tipo") == "referido" and re.fullmatch(r"[0-9a-f]{64}", r["nodo"])
                and re.fullmatch(r"[0-9a-f]{64}", r["invitador"]) and r["nodo"] != r["invitador"]
                and re.fullmatch(r"[0-9a-f]{128}", r["firma"])):
            return False
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(r["nodo"])).verify(
            bytes.fromhex(r["firma"]), mensaje_referido(chain_id, r["nodo"], r["invitador"]))
        return True
    except Exception:
        return False


def aplicar_referidos(base: dict, referidos: list, chain_id: str | None) -> tuple[dict, list]:
    """Un nodo dice, una sola vez y firmando con su clave, qué nodo lo invitó. Solo entre nodos ya
    admitidos; como mucho MAX_ALTAS_EPOCA por época. La cadena lo descarta si el invitado ya cobró."""
    if not chain_id:
        return dict(base), []
    elegidos = {}
    for r in sorted(referidos, key=canonical):
        if referido_valido(r, chain_id) and r["nodo"] in base and r["invitador"] in base \
                and "invitado_por" not in base[r["nodo"]]:
            elegidos.setdefault(r["nodo"], {k: r[k] for k in ("tipo", "nodo", "invitador", "firma")})
    aceptados = [elegidos[k] for k in sorted(elegidos)[:MAX_ALTAS_EPOCA]]
    nodos = dict(base)
    for r in aceptados:
        nodos[r["nodo"]] = dict(nodos[r["nodo"]], invitado_por=r["invitador"])
    return nodos, aceptados


def leer_carpeta(carpeta) -> list:
    out = []
    if carpeta and Path(carpeta).is_dir():
        for f in sorted(Path(carpeta).glob("*.json")):
            try:
                out.append(json.loads(f.read_text()))
            except ValueError:
                pass
    return out


def leer_jsonl(p: Path) -> list:
    return [json.loads(l) for l in p.read_text().splitlines() if l.strip()] if p.exists() else []


def comprobar_lista(propuesta: dict, base: dict, altas: list) -> None:
    for k, v in base.items():
        if propuesta.get(k) != v:
            raise ValueError("la propuesta cambia o quita un nodo que ya estaba")
    nuevas = {k for k in propuesta if k not in base}
    justificadas = {al["clave_publica"] for al in altas if alta_valida(al)}
    if not nuevas <= justificadas:
        raise ValueError("la propuesta añade nodos sin alta firmada")
    if any(propuesta[k] != {"prestado": True} for k in nuevas):
        raise ValueError("un nodo nuevo no entra con depósito prestado")
    if len(nuevas) > MAX_ALTAS_EPOCA:
        raise ValueError("demasiadas altas en una época")


def nuevos(registros: list, ya: set) -> list:
    unicos = {sha(s.canon(r)): r for r in registros}
    return [unicos[k] for k in sorted(unicos) if k not in ya]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("preparar")
    p.add_argument("--red", required=True); p.add_argument("--anterior", required=True)
    p.add_argument("--nodos", required=True); p.add_argument("--modelos", required=True)
    p.add_argument("--salida", required=True); p.add_argument("registros", nargs="+")
    p.add_argument("--secreto", help="fichero hex con el secreto comprometido en la época anterior (se revela ahora)")
    p.add_argument("--secreto-siguiente", help="fichero hex con el secreto nuevo (solo se publica su hash)")
    p.add_argument("--vdf-T", type=int, default=0, help="pasos del retardo; 0 = faro de prueba antiguo")
    p.add_argument("--altas", help="carpeta con altas firmadas (*.json) de nodos que piden entrar")
    p.add_argument("--reclamos", help="carpeta con reclamos firmados (*.json): cuenta donde cobra cada nodo")
    p.add_argument("--chain-id", help="chain_id de la cadena (lo firma cada reclamo)")
    p.add_argument("--referidos", help="carpeta con referidos firmados (*.json): qué nodo invitó a cada nodo")
    p.add_argument("--peticiones", help="carpeta con retiradas de garantía y peticiones de validador firmadas (*.json)")
    p.add_argument("--red-conf", help="red.json: con \"emision\", la época paga con el calendario v0.7.4")
    p.add_argument("--escaladas", help="carpeta con pedidos y votos de escalada firmados (*.json)")
    p.add_argument("--pesos", help="salida de `nintred pesos` (pesos de voto de la cadena)")
    p.add_argument("--tesoreria", help="carpeta con propuestas y votos de tesorería firmados (*.json)")
    p.add_argument("--trabajos", help="carpeta con trabajos de clientes registrados (*.json)")
    p.add_argument("--receta-siguiente", help="receta del generador activa en la cadena para la época siguiente (JSON)")
    p.add_argument("--motor", help="motor de inferencia activo en la época, {version, huella} (JSON)")
    p.add_argument("--textos-ia", help="textos del atacante con IA para la época siguiente (JSON de nint_atacante.py)")
    f = sub.add_parser("firmar"); f.add_argument("--epoca", required=True); f.add_argument("--anterior", required=True); f.add_argument("--clave", required=True)
    f.add_argument("--nodos", required=True); f.add_argument("--modelos", required=True)
    f.add_argument("--red-conf", help="red.json del firmante (vdf_T mínimo, vdf_desde)")
    j = sub.add_parser("juntar"); j.add_argument("--epoca", required=True); j.add_argument("--minimo", type=int, default=2)
    a = ap.parse_args()

    if a.cmd == "preparar":
        anterior, ya, pend, ret = leer_anterior(a.anterior)
        registros = s.leer(a.registros)
        desde = (json.loads(Path(a.red_conf).read_text()) if a.red_conf else {}).get("registros_desde")
        if desde:   # red relanzada: el trabajo de antes de su génesis no se paga en ella (se filtra antes de
            # seleccionar, para que no queden verificaciones de respuestas de antes, que el firmante rechaza)
            # (los papeles y asignaciones de préstamo no llevan "hora": ya van firmados para esta red)
            registros = [r for r in registros if r.get("tipo") in ("prestamo", "asignacion_presta")
                         or str(r.get("hora", "")) >= desde]
        registros = seleccionar(registros, ya)
        modelos = json.loads(Path(a.modelos).read_text())
        altas = leer_carpeta(a.altas)
        con_cuenta, reclamos = aplicar_reclamos(lista_base(a.anterior, a.nodos), leer_carpeta(a.reclamos), a.chain_id)
        con_cuenta, referidos = aplicar_referidos(con_cuenta, leer_carpeta(a.referidos), a.chain_id)
        peticiones = leer_carpeta(a.peticiones)
        if peticiones:
            import nint_peticiones as pt
            peticiones = pt.aplicar(con_cuenta, peticiones, a.chain_id)
        nodos, admitidas = admitir(con_cuenta, altas)
        sorteo = None
        if a.vdf_T:
            secreto = Path(a.secreto).read_text().strip()
            siguiente = Path(a.secreto_siguiente).read_text().strip()
            tip_prev = anterior["result"]["chain_tip"] if anterior else "genesis"
            y = valor_y(tip_prev, sha(canonical(sorted(sha(s.canon(r)) for r in registros))), secreto)
            sorteo = {"secreto": secreto, "compromiso_siguiente": sha(bytes.fromhex(siguiente)), "vdf": calcular_vdf(y, a.vdf_T)}
        red_conf = json.loads(Path(a.red_conf).read_text()) if a.red_conf else {}
        emision = red_conf.get("emision")
        escaladas = None
        if red_conf.get("escaladas"):
            if not a.pesos:
                sys.exit("con escaladas hace falta --pesos (nintred pesos)")
            abiertas = (anterior["epochs"][-1]["manifest"].get("escaladas", {}).get("abiertas", {}) if anterior else {})
            utiles = set(abiertas) | {sha(s.canon(r)) for r in registros if r.get("tipo") == "respuesta"}
            escaladas = {"entradas": [e for e in leer_carpeta(a.escaladas) if e.get("recibo") in utiles],
                         "pesos": json.loads(Path(a.pesos).read_text()),
                         "chain_id": red_conf.get("chain_id") or a.chain_id}
        tesoreria = None
        if red_conf.get("tesoreria_votada"):
            tesoreria = {"entradas": leer_carpeta(a.tesoreria), "chain_id": red_conf.get("chain_id") or a.chain_id}
        trabajos = leer_carpeta(a.trabajos) if red_conf.get("pagos_clientes") else None
        if trabajos is not None and anterior:   # solo los que aún no están en el estado
            st = anterior["epochs"][-1]["manifest"].get("trabajos", {})
            vistos = set(st.get("abiertos", {})) | set(st.get("cerrados", []))
            trabajos = [t for t in trabajos if t.get("id") not in vistos]
        export, checkpoint, liq = construir(a.red, anterior, registros, nodos, modelos, sorteo, pend, reclamos,
                                            emision, hora_actual(emision) if emision else None, escaladas, tesoreria, trabajos,
                                            bool(red_conf.get("generador")),
                                            json.loads(Path(a.receta_siguiente).read_text()) if a.receta_siguiente else None,
                                            json.loads(Path(a.motor).read_text()) if a.motor else None,
                                            bool(red_conf.get("liquidacion_corta")), referidos,
                                            json.loads(Path(a.textos_ia).read_text()).get("textos") if a.textos_ia else None,
                                            int(red_conf.get("min_clase", 1)), ret,
                                            comite=red_conf.get("comite_nuevo"), pago_partido=bool(red_conf.get("pago_partido")),
                                            presta_firmante=red_conf.get("presta_firmante"), peticiones=peticiones)
        out = Path(a.salida); out.mkdir(parents=True, exist_ok=True)
        (out / "registros.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in registros))
        (out / "nodos.json").write_text(json.dumps(nodos, indent=1))
        (out / "altas.jsonl").write_text("".join(json.dumps(al, ensure_ascii=False) + "\n" for al in admitidas))
        (out / "reclamos.jsonl").write_text("".join(json.dumps(r) + "\n" for r in reclamos))
        if referidos:
            (out / "referidos.jsonl").write_text("".join(json.dumps(r) + "\n" for r in referidos))
        if peticiones:
            (out / "peticiones.jsonl").write_text("".join(json.dumps(r) + "\n" for r in peticiones))
        if escaladas is not None:
            (out / "escaladas.jsonl").write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in escaladas["entradas"]))
            (out / "pesos.json").write_text(json.dumps(escaladas["pesos"], indent=1))
        if trabajos is not None:
            (out / "trabajos.jsonl").write_text("".join(json.dumps(t, ensure_ascii=False) + "\n" for t in trabajos))
        if tesoreria is not None:
            res = export["result"]["epochs"][-1]
            usados = [dict(p, tipo="propuesta_tesoreria") for p in res.get("treasury_proposals", [])] + \
                     [dict(v, tipo="voto_tesoreria") for v in res.get("treasury_votes", [])] + \
                     [dict(x, tipo="delegacion") for x in res.get("delegations", [])]
            (out / "tesoreria.jsonl").write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in usados))
        (out / "modelos.json").write_text(json.dumps(modelos, indent=1, ensure_ascii=False))
        (out / "incluidos.json").write_text(json.dumps(sorted(ya | cerrados(registros, liq))))
        (out / "pendientes.json").write_text(json.dumps(liq["pendientes"]))
        if int(red_conf.get("min_clase", 1)) >= 2:
            (out / "retencion.json").write_text(json.dumps(liq["retencion"]))
        (out / "export.json").write_text(canonical(export).decode())
        (out / "checkpoint.json").write_text(canonical(checkpoint).decode())
        print(json.dumps({"checkpoint": checkpoint, "registros_nuevos": len(registros), "altas": len(admitidas), "reclamos": len(reclamos), "referidos": len(referidos), "cuenta": liq["cuenta"], "resumen": liq["resumen"]}, indent=1))
    elif a.cmd == "firmar":
        d = Path(a.epoca)
        anterior, ya, pend, ret = leer_anterior(a.anterior)
        todos = [json.loads(l) for l in (d / "registros.jsonl").read_text().splitlines() if l.strip()]
        registros = seleccionar(todos, ya)
        if len(registros) != len(todos):
            sys.exit("NO FIRMO: la época incluye registros que ya se cerraron o verificaciones sueltas")
        export, checkpoint = json.loads((d / "export.json").read_text()), json.loads((d / "checkpoint.json").read_text())
        # Modelos: los del propio firmante. Nodos: los de la época anterior firmada, más las altas
        # firmadas por cada clave nueva (entran con depósito prestado). Nadie puede inventar ni quitar nodos.
        modelos = json.loads(Path(a.modelos).read_text())
        if canonical(modelos) != canonical(json.loads((d / "modelos.json").read_text())):
            sys.exit("NO FIRMO: la lista de modelos no es la mía")
        nodos = json.loads((d / "nodos.json").read_text())
        altas = leer_jsonl(d / "altas.jsonl")
        propuestos = leer_jsonl(d / "reclamos.jsonl")
        red_conf = json.loads(Path(a.red_conf).read_text()) if a.red_conf else {}
        try:
            con_cuenta, reclamos = aplicar_reclamos(lista_base(a.anterior, a.nodos), propuestos, red_conf.get("chain_id"))
            if canonical(reclamos) != canonical(propuestos):
                raise ValueError("la propuesta trae reclamos de cuenta que no son válidos")
            ref_propuestos = leer_jsonl(d / "referidos.jsonl")
            con_cuenta, referidos = aplicar_referidos(con_cuenta, ref_propuestos, red_conf.get("chain_id"))
            if canonical(referidos) != canonical(ref_propuestos):
                raise ValueError("la propuesta trae referidos que no son válidos")
            peticiones = pet_propuestas = leer_jsonl(d / "peticiones.jsonl")
            if pet_propuestas:   # solo entonces hace falta el módulo: un firmante sin él sigue firmando las demás
                import nint_peticiones as pt
                peticiones = pt.aplicar(con_cuenta, pet_propuestas, red_conf.get("chain_id"))
            if canonical(peticiones) != canonical(pet_propuestas):
                raise ValueError("la propuesta trae retiradas o peticiones de validador que no son válidas")
            comprobar_lista(nodos, con_cuenta, altas)
        except (ValueError, AttributeError, TypeError) as e:
            sys.exit(f"NO FIRMO: {e}")
        try:
            sorteo = comprobar_sorteo(export, anterior, registros, red_conf)
        except (ValueError, KeyError, TypeError) as e:
            sys.exit(f"NO FIRMO: {e}")
        emision = red_conf.get("emision")
        hora = export["epochs"][-1]["manifest"].get("emision", {}).get("hora") if emision else None
        if emision and not (isinstance(hora, int) and hora <= hora_actual(emision)):
            sys.exit("NO FIRMO: la época dice una hora que todavía no ha llegado")
        escaladas = None
        if red_conf.get("escaladas"):   # los pesos los da la cadena; si no cuadran, la cadena rechaza la época
            if not (d / "pesos.json").exists():
                sys.exit("NO FIRMO: la época no trae los pesos de voto (pesos.json)")
            escaladas = {"entradas": leer_jsonl(d / "escaladas.jsonl"), "pesos": json.loads((d / "pesos.json").read_text()),
                         "chain_id": red_conf.get("chain_id")}
        tesoreria = None
        if red_conf.get("tesoreria_votada"):
            tesoreria = {"entradas": leer_jsonl(d / "tesoreria.jsonl"), "chain_id": red_conf.get("chain_id")}
        trabajos = leer_jsonl(d / "trabajos.jsonl") if red_conf.get("pagos_clientes") else None
        try:
            export2, checkpoint2, liq2 = construir(checkpoint["network"], anterior, registros, nodos, modelos, sorteo, pend,
                                                   reclamos, emision, hora, escaladas, tesoreria, trabajos,
                                                   bool(red_conf.get("generador")), receta_propuesta(export),
                                                   motor_propuesto(export), bool(red_conf.get("liquidacion_corta")),
                                                   referidos, textos_propuestos(export), int(red_conf.get("min_clase", 1)), ret,
                                                   comite=red_conf.get("comite_nuevo"), pago_partido=bool(red_conf.get("pago_partido")),
                                            presta_firmante=red_conf.get("presta_firmante"), peticiones=peticiones)
        except ValueError as e:
            sys.exit(f"NO FIRMO: {e}")
        if canonical(export2) != canonical(export) or canonical(checkpoint2) != canonical(checkpoint):
            sys.exit("NO FIRMO: la liquidación recalculada no coincide con la propuesta")
        # Lo que guarda el firmante para la época siguiente lo calcula él, no lo copia de la propuesta.
        (d / "incluidos.json").write_text(json.dumps(sorted(ya | cerrados(registros, liq2))))
        (d / "pendientes.json").write_text(json.dumps(liq2["pendientes"]))
        if int(red_conf.get("min_clase", 1)) >= 2:
            (d / "retencion.json").write_text(json.dumps(liq2["retencion"]))
        k = cargar_clave(Path(a.clave))
        firma = {"signer": publica_hex(k), "signature": k.sign(DOMINIO + canonical(checkpoint)).hex()}
        (d / f"firma-{firma['signer'][:16]}.json").write_text(json.dumps(firma))
        print(f"firmado: época {checkpoint['height']}, tip {checkpoint['tip'][:16]}…, clave {firma['signer'][:16]}…")
    else:
        d = Path(a.epoca)
        checkpoint = json.loads((d / "checkpoint.json").read_text())
        firmas, vistos = [], set()
        for fp in sorted(d.glob("firma-*.json")):
            fi = json.loads(fp.read_text())
            try:
                Ed25519PublicKey.from_public_bytes(bytes.fromhex(fi["signer"])).verify(bytes.fromhex(fi["signature"]), DOMINIO + canonical(checkpoint))
            except Exception:
                sys.exit(f"firma no válida: {fp.name}")
            if fi["signer"] not in vistos:
                vistos.add(fi["signer"]); firmas.append(fi)
        if len(firmas) < a.minimo:
            sys.exit(f"faltan firmas: {len(firmas)} de {a.minimo}")
        cadena = (d / "export.json").read_bytes()
        if sha(cadena) != checkpoint["export_sha256"]:   # liquidación corta: solo la última época
            cadena = canonical(para_liquidar(json.loads(cadena)))
            if sha(cadena) != checkpoint["export_sha256"]:
                sys.exit("el export no corresponde al checkpoint")
        paquete = b'{"chain":' + cadena + b',"checkpoint":' + canonical(checkpoint) + \
                  b',"signatures":' + canonical(firmas) + b'}'
        (d / "paquete.json").write_bytes(paquete)
        print(f"paquete.json listo con {len(firmas)} firmas, sha256 {sha(paquete)}")


if __name__ == "__main__":
    main()
