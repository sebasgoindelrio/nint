"""Calendario de emisión NINT v0.7.4, reglas 1 a 9 (enteros, determinista).

Cada época del protocolo es una hora (regla 1), numerada desde el arranque (regla 11):
    hora = floor((t - arranque) / 3600)
Una época liquidada lleva su hora; las horas sin trabajo no acuñan su base (regla 4).

El trabajo se mide en U (regla 1 de Verificación); h_ref = U / (R_ref x 3600) con R_ref = 400,000 u/s,
así que 1 h_ref = R = 1,440,000,000 U. Los pagos salen en micro NINT (unint), redondeados hacia abajo.

Estado que pasa de una época a la siguiente (va en el manifiesto, así cualquiera lo recalcula):
    k        tramo (desde 1)
    inicio   primera hora del tramo
    tope     tope del tramo en unint                         (regla 2)
    N        N_k en U                                        (regla 8)
    h        U finales acumulados en el tramo
    bonif    lo que queda de la bolsa de bonificación (unint) (regla 5)
    exc      lo que queda de la bolsa de excedentes (unint)   (regla 6)
    hora_N   hora en que el tramo alcanzó N_k (o null)
    hora     última hora liquidada
"""
R = 400_000 * 3600            # U por h_ref
T_MIN, T_MAX = 4_380, 13_140   # regla 3
N_MIN, N_MAX = 50_000 * R, 400_000 * R


def estado_inicial(tope_1: int, inicio: int, n_1_href: int = 100_000) -> dict:
    return abrir(1, inicio, tope_1, n_1_href * R)


def abrir(k: int, inicio: int, tope: int, N: int) -> dict:
    return {"k": k, "inicio": inicio, "tope": tope, "N": N, "h": 0,
            "bonif": tope * 20 // 100, "exc": tope * 80 * 8_760 // (100 * T_MAX), "hora_N": None, "hora": inicio - 1}


def fin_del_tramo(e: dict) -> int:
    """Última hora del tramo según lo que se sabe: si ya llegó a N, al llegar o en la hora 4,380
    (lo que sea más tarde); si no, en la 13,140 (regla 3)."""
    if e["hora_N"] is not None:
        return max(e["inicio"] + T_MIN - 1, e["hora_N"])
    return e["inicio"] + T_MAX - 1


def avanzar(e: dict, hora: int) -> dict:
    """Cierra los tramos que terminaron antes de `hora` y abre los siguientes (reglas 2, 3 y 8)."""
    e = dict(e)
    while hora > fin_del_tramo(e):
        fin = fin_del_tramo(e)
        D = fin - e["inicio"] + 1
        N = min(max(e["h"] * 8_760 // D, N_MIN), N_MAX)
        e = abrir(e["k"] + 1, fin + 1, e["tope"] * 90 // 100, N)
    return e


def pagar(e: dict, hora: int, validos: dict, faltas_u: int = 0) -> tuple[dict, dict]:
    """Pagos de la época `hora`. validos: nodo -> U finales válidos en la época. faltas_u: U decididos
    inválidos o perdidos en ella (cuentan en el denominador de la base y su parte no se acuña).
    Devuelve (pagos nodo -> unint, estado nuevo)."""
    if hora <= e["hora"]:
        raise ValueError("la hora de la época no avanza")
    e = avanzar(e, hora)
    t = hora - e["inicio"] + 1
    u_val = sum(validos.values())
    pagos = {n: 0 for n in validos}
    if u_val:
        base = e["tope"] * 80 // (100 * T_MAX)                                  # regla 4
        den = u_val + faltas_u
        for n, u in validos.items():
            pagos[n] += base * u // den
        tarifa = e["tope"] * 20 // 100 * R // e["N"]                           # regla 5, unint por h_ref
        u_a = min(u_val, max(e["N"] - e["h"], 0))                               # hasta N_k
        u_b = u_val - u_a                                                       # después de N_k
        pago_a = min(tarifa * u_a // R, e["bonif"])
        pago_b = min(tarifa * u_b // R, e["exc"]) if t <= T_MIN else 0          # reglas 6 y 7
        bono = pago_a + pago_b
        for n, u in validos.items():                                            # misma tarifa efectiva (D-32)
            pagos[n] += bono * u // u_val
        e["bonif"] -= pago_a
        e["exc"] -= pago_b
        e["h"] += u_val
        if e["hora_N"] is None and e["h"] >= e["N"]:
            e["hora_N"] = hora
    e["hora"] = hora
    return {n: p for n, p in sorted(pagos.items()) if p > 0}, e


def pago_estimado(e: dict, hora: int, u: int, u_epoca: int, tau_bps: int = 700) -> int:
    """r_e aproximado de una tarea de u unidades en esta época, para multas (Verificación regla 9)."""
    e = avanzar(e, hora)
    base = e["tope"] * 80 // (100 * T_MAX)
    tarifa = e["tope"] * 20 // 100 * R // e["N"]
    r = base * u // max(u_epoca, u, 1) + tarifa * u // R
    return r * (10_000 - tau_bps) // 10_000


def hora_de(t_unix: int, arranque_unix: int) -> int:
    return (t_unix - arranque_unix) // 3600
