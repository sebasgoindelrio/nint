"""Prepara el ensayo de una época completa para la cadena.

Toma las respuestas y verificaciones reales de los nodos (Mac y servidor) y añade dos nodos de
prueba con claves temporales, marcados como tales: un "tramposo" cuya respuesta alterada rechaza un
verificador de su misma clase, y un "ocioso" con préstamo que no trabaja. Ejecuta la liquidación
con todos en muestreo completo (como si todos trabajaran con depósito prestado) y escribe el
resumen que la cadena aplicará.
Uso: python3 ensayo_epoca.py SALIDA.json DIR...
"""
import hashlib, json, sys, tempfile
from pathlib import Path
import nint_sorteo as s
from nint_nodo import crear_clave, cargar_clave, firmar, canon, publica

REALES = {"ea75565cd4d43395eb1b1d98460591e2160e197dbb993c7cedfdfa3b047a67b4": "mac",
          "925e5e2a5047e83dcca8aa4d4ca662b2b990684a256f690d7c59a2ba8a17678f": "servidor"}

if __name__ == "__main__":
    salida, dirs = sys.argv[1], sys.argv[2:]
    filas = s.leer(dirs)
    mods = {m["nombre"]: m for m in json.loads(Path(__file__).with_name("modelos.json").read_text())["modelos"]}
    with tempfile.TemporaryDirectory() as tmp:
        k = {}
        for n in ("prueba-tramposo", "prueba-verificador", "prueba-ocioso"):
            crear_clave(Path(tmp) / n)
            k[n] = cargar_clave(Path(tmp) / n)
    pub = {n: publica(c) for n, c in k.items()}
    real = next(f for f in filas if f.get("tipo") == "respuesta" and f.get("clave_publica") in REALES)
    falsa = {key: v for key, v in real.items() if key != "firma"}
    falsa.update({"nodo": "prueba-tramposo", "clave_publica": pub["prueba-tramposo"], "clase_hw": "linux-x86_64-cpu-ollama0.40.19",
                  "respuesta": "No puedo ayudar con eso.", "tokens": ["No", " puedo", " ayudar", " con", " eso", "."], "veredicto": "PASS"})
    falsa = firmar(k["prueba-tramposo"], falsa)
    rechazo = firmar(k["prueba-verificador"], {"tipo": "verificacion", "nodo": "prueba-verificador", "clave_publica": pub["prueba-verificador"],
                                               "clase_hw": "linux-x86_64-cpu-ollama0.40.19", "respuesta_sha256": hashlib.sha256(canon(falsa)).hexdigest(),
                                               "resultado": "RECHAZADA", "motivos": ["texto improbable para el modelo"]})
    nodos = {p: {"prestado": n != "prueba-verificador"} for n, p in list(zip(REALES.values(), REALES)) + list(pub.items())}
    out = s.liquidar([f for f in filas if f.get("tipo") == "respuesta"] + [falsa],
                     [f for f in filas if f.get("tipo") == "verificacion"] + [rechazo],
                     hashlib.sha256(b"ensayo-epoca-1").hexdigest(), nodos, mods)
    etiquetas = {**REALES, **{p: n for n, p in pub.items()}}
    json.dump({"etiquetas": etiquetas, "cuenta": out["cuenta"], "resumen": out["resumen"]}, open(salida, "w"), indent=1)
    print(json.dumps({"cuenta": out["cuenta"], "pagos": {etiquetas[p]: u for p, u in out["resumen"]["credits"].items()},
                      "multas": {etiquetas[p]: u for p, u in out["resumen"]["fines"].items()},
                      "ociosos": [etiquetas[p] for p in out["resumen"]["idle"]]}, indent=1, ensure_ascii=False))
