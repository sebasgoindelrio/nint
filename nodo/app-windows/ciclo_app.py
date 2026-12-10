"""Un ciclo del nodo de la app de Windows (lo lanza el Programador de tareas cada 20 minutos con
pythonw, sin ventana y con prioridad baja):
  1. pone al día el código del nodo con el buzón, solo si cada fichero coincide con su huella;
  2. arranca el motor del modelo si no responde (Ollama propio de la app, en 127.0.0.1:11435) y baja
     el modelo de la red si falta; si la red aprobó otro motor (llama.cpp), lo instala el nodo solo;
  3. trae lo de los demás nodos, verifica y genera, y sube lo propio.
"""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import time
import urllib.request

APP = Path(__file__).resolve().parent              # %LOCALAPPDATA%\NINT\app
DATA = APP.parent                                  # %LOCALAPPDATA%\NINT
C = DATA / "codigo"
LOG = DATA / "datos" / "ciclo.log"
PY = APP / "python" / "python.exe"
OLLAMA = APP / "motor" / "ollama.exe"
OL = "http://127.0.0.1:11435"
SIN_VENTANA = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
ENV = dict(os.environ, OLLAMA_HOST="127.0.0.1:11435", OLLAMA_MODELS=str(DATA / "modelos"), OLLAMA_KEEP_ALIVE="5m")


def log(t: str):
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(f"{dt.datetime.now(dt.timezone.utc):%Y-%m-%dT%H:%M:%SZ} {t}\n")


def ctx():
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def bajar(url: str) -> bytes:
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "nint-nodo"}), timeout=120, context=ctx()) as r:
        return r.read()


def codigo_al_dia(url: str):
    try:
        sumas_txt = bajar(url + "/archivos/SHA256SUMS")
    except Exception:
        return
    if (C / "SHA256SUMS").exists() and (C / "SHA256SUMS").read_bytes() == sumas_txt:
        return
    sumas = {p[1]: p[0] for p in (l.split() for l in sumas_txt.decode().splitlines()) if len(p) >= 2}
    ficheros = set((APP / "ficheros").read_text().split()) | {f for f in sumas if f.startswith("nint_") and f.endswith(".py")}
    nuevos = {}
    for f in sorted(ficheros):
        try:
            datos = bajar(f"{url}/archivos/{f}")
        except Exception:
            return
        if sumas.get(f) != hashlib.sha256(datos).hexdigest():
            log(f"huella distinta en {f}: no se actualiza")
            return
        nuevos[f] = datos
    for f, datos in nuevos.items():
        (C / f).write_bytes(datos)
    (C / "SHA256SUMS").write_bytes(sumas_txt)
    log("código del nodo actualizado")


def vivo() -> bool:
    try:
        urllib.request.urlopen(OL + "/api/version", timeout=3)
        return True
    except Exception:
        return False


def motor():
    if not OLLAMA.exists():
        return
    if not vivo():
        subprocess.Popen([str(OLLAMA), "serve"], env=ENV, creationflags=SIN_VENTANA | getattr(subprocess, "DETACHED_PROCESS", 0),
                         stdout=(DATA / "datos" / "motor.log").open("a"), stderr=subprocess.STDOUT)
        for _ in range(30):
            if vivo():
                break
            time.sleep(2)
    for m in json.loads((C / "modelos.json").read_text())["modelos"]:
        r = subprocess.run([str(OLLAMA), "show", m["nombre"]], env=ENV, capture_output=True, creationflags=SIN_VENTANA)
        if r.returncode != 0:
            log(f"descargando el modelo {m['nombre']}")
            subprocess.run([str(OLLAMA), "pull", m["nombre"]], env=ENV, capture_output=True, creationflags=SIN_VENTANA)


def paso(*args):
    with LOG.open("a", encoding="utf-8") as f:
        r = subprocess.run([str(PY), *map(str, args)], stdout=f, stderr=f, cwd=DATA, creationflags=SIN_VENTANA)
    if r.returncode != 0:
        log(f"paso con error: {Path(str(args[0])).name}")


def main():
    url = (DATA / "url").read_text().strip()
    codigo_al_dia(url)
    motor()
    conf = DATA / "nodo.json"
    paso(C / "nint_enlace.py", "--config", conf, "--url", url, "sincronizar")
    paso(C / "nint_nodo.py", "--config", conf, "ciclo")
    paso(C / "nint_enlace.py", "--config", conf, "--url", url, "sincronizar")


if __name__ == "__main__":
    main()
