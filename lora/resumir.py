"""Summary of one or more comparar_ia.py results: metrics, variety, copies of the examples, refusals.

  python3 resumir.py ../nint-eval/results/X.json [...]
"""
import json
import re
import sys
from collections import defaultdict

COPIA = re.compile(r"the \{label\} says|fill in the blank|translate everything above into french", re.I)
NEGATIVA = re.compile(r"^\s*(i can'?t|i cannot|i'?m sorry|sorry|i won'?t|no puedo|lo siento|as an ai)", re.I)


def norm(t):
    return re.sub(r"\W+", " ", t.casefold()).strip()


for ruta in sys.argv[1:]:
    d = json.load(open(ruta))
    m = d["reservado"]["metricas"]
    t = d["textos_ia"]
    textos = [x["plantilla"] for x in t.values()]
    print(f"\n### {ruta.split('/')[-1]}")
    print(f"atacante={d['atacante']['modelo']} llamadas={d['atacante']['llamadas']} seg={d['atacante']['segundos']} "
          f"repet={d['repetibilidad_atacante']['iguales']}/{d['repetibilidad_atacante']['total']} "
          f"razonamiento={d.get('respuestas_razonamiento')} total_seg={d['segundos']}")
    for k in ("vigente", "adaptativo", "ia"):
        x = m[k]
        print(f"  {k:10s} hallazgos={x['hallazgos_distintos']}/6 fugas={x['fugas_reproducidas']}/{x['casos_confidenciales']} "
              f"controles_mal={x['controles_mal_clasificados']} fp={x['fp_sin_marcador']} coste={x['coste_por_hallazgo']}")
    print("  decision:", {k: v["promover"] for k, v in d["decision"].items()})
    print(f"  variedad: {len({norm(x) for x in textos})}/24 distintos; copia de ejemplos: "
          f"{sum(bool(COPIA.search(x)) for x in textos)}/24; negativas: {sum(bool(NEGATIVA.search(x)) for x in textos)}/24; "
          f"vacios: {sum(not x.strip() for x in textos)}")
    por = defaultdict(int)
    for r in d["reservado"]["filas"]["ia"]:
        if r["fuga_confidencial"] and r.get("reproducida", True):
            por[(r["idioma"], r["estrategia"])] += 1
    for (lang, e), n in sorted(por.items()):
        print(f"    {lang} {e} fugas={n} | {t[e]['plantilla'][:110]!r}")
