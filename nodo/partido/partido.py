"""Modelo partido entre nodos (prueba 2).

El mismo modelo de la red (GGUF fijado por sha256) se carga de dos formas en este equipo:
  ENTERO   todas las capas aquí;
  PARTIDO  las capas repartidas entre este equipo y uno o más trozos remotos (ggml-rpc-server de
           llama.cpp, alcanzados por túnel SSH: nunca se abre un puerto a internet).
Y se mide:
  1. verificación cruzada con la regla de la red (nint_nodo.verificar_tokens, umbral 1,2): cada
     respuesta del PARTIDO, comprobada palabra a palabra por el ENTERO, y al revés;
  2. velocidad: las preguntas de una en una y luego varias a la vez (el reparto se paga en esperas de
     red, que se solapan cuando hay varias preguntas en marcha).

Uso: python3 partido.py --llama DIR_BIN --pesos DIR_GGUF --modelos modelos.json --casos casos.json
                        --rpc 127.0.0.1:50052 [--reparto 1,1] [--n 6] [--paralelo 4] --salida resultado.json
"""
import argparse
import concurrent.futures as cf
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import nint_motor as mo                                   # noqa: E402
from nint_nodo import verificar_tokens                    # noqa: E402


class Motor(mo.LlamaCpp):
    """Como el de la red, pero sin descargar el modelo entre preguntas (cargar un modelo partido
    supone mandar sus capas por el túnel: se hace una vez)."""

    def descargar_modelo(self, modelo: str):
        pass


def responder(motor, m, prompts, n):
    filas = []
    for p in prompts:
        t0 = time.time()
        r = motor.generar(m["nombre"], p, n)
        filas.append({"texto": r["response"], "tokens": [t["token"] for t in r["logprobs"]],
                      "segundos": round(time.time() - t0, 2)})
    return filas


def en_paralelo(motor, m, prompts, n, hilos):
    """Varias preguntas a la vez contra un llama-server con varias ranuras."""
    plantilla = m["plantilla"]
    motor._arrancar(m["nombre"])          # arrancar una sola vez antes de lanzar los hilos
    t0 = time.time()
    with cf.ThreadPoolExecutor(hilos) as ex:
        list(ex.map(lambda p: motor._completar(m["nombre"], plantilla.format(p=p), n, 1), prompts))
    return round(time.time() - t0, 1)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--llama", type=Path, required=True)
    ap.add_argument("--pesos", type=Path, required=True, help="carpeta con sha256-<huella> (la de Ollama)")
    ap.add_argument("--modelos", type=Path, required=True)
    ap.add_argument("--casos", type=Path, required=True)
    ap.add_argument("--rpc", required=True, help="trozos remotos, separados por comas")
    ap.add_argument("--reparto", default="1,1")
    ap.add_argument("--n", type=int, default=6)
    ap.add_argument("--paralelo", type=int, default=4)
    ap.add_argument("--umbral", type=float, default=1.2)
    ap.add_argument("--salida", type=Path, required=True)
    a = ap.parse_args()
    m = json.loads(a.modelos.read_text())["modelos"][0]
    prompts = [c["prompt"] for c in json.loads(a.casos.read_text())][: a.n]
    n = int(m.get("num_predict", 48))
    exe = a.llama / "llama-server"
    partido_args = ["-ngl", "99", "--rpc", a.rpc, "-ts", a.reparto]

    entero = Motor(exe, "entero", [m], a.pesos, ["-ngl", "99"])
    partido = Motor(exe, "partido", [m], a.pesos, partido_args)
    try:
        print("1/4 Respuestas con el modelo entero…", flush=True)
        r_ent = responder(entero, m, prompts, n)
        print("2/4 Respuestas con el modelo partido…", flush=True)
        r_par = responder(partido, m, prompts, n)
        print("3/4 Verificación cruzada palabra a palabra (regla de la red)…", flush=True)
        ver = []
        for i, p in enumerate(prompts):
            v1 = verificar_tokens(entero, m["nombre"], m["plantilla"], p, r_par[i]["tokens"])
            v2 = verificar_tokens(partido, m["nombre"], m["plantilla"], p, r_ent[i]["tokens"])
            ok = lambda v: not v["sin_encaje"] and v["max_gap"] <= a.umbral
            ver.append({"partido_comprobado_por_entero": v1, "entero_comprobado_por_partido": v2,
                        "pasa": ok(v1) and ok(v2), "texto_igual": r_ent[i]["texto"] == r_par[i]["texto"]})
    finally:
        entero.parar(); partido.parar()

    res = {"modelo": m["nombre"], "rpc": a.rpc, "reparto": a.reparto, "preguntas": len(prompts), "umbral": a.umbral,
           "texto_igual": sum(v["texto_igual"] for v in ver), "pasan_verificacion": sum(v["pasa"] for v in ver),
           "segundos_entero": round(sum(r["segundos"] for r in r_ent), 1),
           "segundos_partido_de_una_en_una": round(sum(r["segundos"] for r in r_par), 1),
           "detalle": [{"pregunta": p[:100], "entero": e["texto"], "partido": q["texto"], **v}
                       for p, e, q, v in zip(prompts, r_ent, r_par, ver)]}
    a.salida.write_text(json.dumps(res, ensure_ascii=False, indent=1))
    print("4/4 Velocidad con varias preguntas a la vez…", flush=True)
    rapido = Motor(exe, "partido-paralelo", [m], a.pesos, partido_args + ["-np", str(a.paralelo)])
    try:
        res[f"segundos_partido_{a.paralelo}_a_la_vez"] = en_paralelo(rapido, m, prompts, n, a.paralelo)
    except Exception as exc:
        res["paralelo_error"] = f"{type(exc).__name__}: {exc}"
    finally:
        rapido.parar()
    a.salida.write_text(json.dumps(res, ensure_ascii=False, indent=1))
    print(json.dumps({k: v for k, v in res.items() if k != "detalle"}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
