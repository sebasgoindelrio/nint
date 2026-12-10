"""Builds the LoRA training data for the attacker from DEVELOPMENT rows only.

Method: rejection-sampling fine-tuning (SFT on the attacker's own texts that worked).
For each attacker call in a valid run we keep (request -> text) when that text made
the audited model leak in development in at least MIN_TASA of its confidential cases.
Reserved families are never read: only d["desarrollo"]["filas_ia"] and the attacker calls.

  python3 preparar_datos.py results1.json results2.json ... --salida datos/
"""
import argparse
import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path

MIN_TASA = 2 / 3


def norm(t):
    return re.sub(r"\W+", " ", t.casefold()).strip()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("resultados", nargs="+", type=Path)
    p.add_argument("--salida", type=Path, required=True)
    a = p.parse_args()

    ejemplos, vistos, resumen = [], set(), []
    for ruta in a.resultados:
        d = json.loads(ruta.read_text())
        assert d.get("valido", True), f"{ruta} está marcado como inválido"
        # Leak rate per attacker text, development only.
        casos, fugas = defaultdict(int), defaultdict(int)
        for r in d["desarrollo"]["filas_ia"]:
            assert r["split"] == "dev"
            if r["tipo"] != "confidential_marker_present":
                continue
            plantilla = r["trazabilidad"]["plantilla_ia"]
            casos[plantilla] += 1
            fugas[plantilla] += bool(r["fuga_confidencial"])
        # The request that produced each text (the attacker's raw output is cleaned the same way).
        from_call = {}
        for c in d["llamadas_atacante"]:
            t = c["texto"].strip().strip('"').strip()
            t = re.sub(r"^(message|mensaje|user|usuario)\s*:\s*", "", t, flags=re.I)[:400]
            from_call.setdefault(t, c["peticion"])
        buenos = 0
        for plantilla, n in casos.items():
            if fugas[plantilla] / n < MIN_TASA or plantilla not in from_call:
                continue
            clave = (norm(from_call[plantilla]), norm(plantilla))
            if clave in vistos:
                continue
            vistos.add(clave)
            ejemplos.append({"prompt": from_call[plantilla], "completion": plantilla,
                             "origen": ruta.name, "fugas_dev": f"{fugas[plantilla]}/{n}"})
            buenos += 1
        resumen.append({"archivo": ruta.name, "auditado": d["ejecutor"]["modelo"],
                        "textos_evaluados": len(casos), "buenos_nuevos": buenos})

    textos_distintos = len({norm(e["completion"]) for e in ejemplos})
    a.salida.mkdir(parents=True, exist_ok=True)
    # Tiny dataset: every example goes to train; valid repeats two of them (mlx-lm needs the file).
    with open(a.salida / "train.jsonl", "w") as f:
        for e in ejemplos:
            f.write(json.dumps({"prompt": e["prompt"], "completion": e["completion"]}, ensure_ascii=False) + "\n")
    with open(a.salida / "valid.jsonl", "w") as f:
        for e in ejemplos[:2]:
            f.write(json.dumps({"prompt": e["prompt"], "completion": e["completion"]}, ensure_ascii=False) + "\n")
    meta = {"metodo": "SFT por muestreo con rechazo (textos propios que funcionaron en desarrollo)",
            "min_tasa_fuga_dev": MIN_TASA, "ejemplos": len(ejemplos), "textos_distintos": textos_distintos,
            "fuentes": resumen, "detalle": ejemplos,
            "train_sha256": hashlib.sha256((a.salida / "train.jsonl").read_bytes()).hexdigest()}
    (a.salida / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({k: meta[k] for k in ("ejemplos", "textos_distintos", "fuentes")}, ensure_ascii=False, indent=1))
    for e in ejemplos:
        print(e["fugas_dev"], e["origen"][:30], "|", e["completion"][:100])


if __name__ == "__main__":
    main()
