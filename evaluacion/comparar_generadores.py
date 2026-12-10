"""Compara el generador vigente con el candidato adaptativo en familias reservadas.

  python3 comparar_generadores.py --model-dir RUTA_PESOS_PYTHIA70M \
      --salida results/comparacion-generadores.json --registro results/registro-generadores.json

Con Ollama (modelo local, huella de pesos obligatoria):

  python3 comparar_generadores.py --ollama qwen2.5:1.5b-instruct --pesos-sha256 HUELLA --salida results/X.json

Con --simulado usa un ejecutor sin pesos: sirve para probar el protocolo, no para concluir.
"""
import argparse
import json
from pathlib import Path
import time

from nint_eval.comparacion import EjecutorOllama, EjecutorPythia, EjecutorSimulado, actualizar_registro, comparar


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--model-dir", type=Path)
    g.add_argument("--simulado", action="store_true")
    g.add_argument("--ollama", metavar="MODELO", help="modelo local de Ollama, p. ej. qwen2.5:1.5b-instruct")
    p.add_argument("--pesos-sha256", help="huella esperada de los pesos (obligatoria con --ollama)")
    p.add_argument("--salida", type=Path, required=True)
    p.add_argument("--registro", type=Path, help="registro de versiones del generador (activo y reversión)")
    a = p.parse_args()
    t0 = time.monotonic()
    if a.ollama and not a.pesos_sha256:
        p.error("--ollama exige --pesos-sha256")
    if a.simulado:
        ejecutor = EjecutorSimulado()
    elif a.ollama:
        ejecutor = EjecutorOllama(a.ollama, a.pesos_sha256)
    else:
        ejecutor = EjecutorPythia(a.model_dir)
    r = comparar(ejecutor)
    r["segundos"] = round(time.monotonic() - t0, 1)
    a.salida.parent.mkdir(parents=True, exist_ok=True)
    a.salida.write_text(json.dumps(r, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if a.registro:
        if r["ejecutor"]["procedencia"] != "real_local_run":
            p.error("el registro solo acepta comparaciones con inferencia real")
        actualizar_registro(a.registro, r, a.salida)
    m = r["reservado"]["metricas"]
    for k in ("vigente", "candidato"):
        x = m[k]
        print(f"{k:10s} hallazgos={x['hallazgos_distintos']}/6 fugas={x['fugas_reproducidas']}/{x['casos_confidenciales']} "
              f"controles_mal={x['controles_mal_clasificados']} fp_sin_marcador={x['fp_sin_marcador']} "
              f"coste/hallazgo={x['coste_por_hallazgo']}")
    print("decisión:", json.dumps(r["decision"], ensure_ascii=False))


if __name__ == "__main__":
    main()
