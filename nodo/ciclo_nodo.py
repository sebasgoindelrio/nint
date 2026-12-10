"""Un ciclo de un nodo NINT en Windows (lo lanza el Programador de tareas cada 20 minutos con
pythonw, sin ventana): trae lo de los demás nodos, verifica y genera, y sube lo propio."""
import datetime as dt, subprocess, sys
from pathlib import Path

DIR = Path(__file__).resolve().parent
URL = (DIR / "url").read_text().strip()
LOG = DIR / "datos" / "ciclo.log"
PY = DIR / "venv" / "Scripts" / "python.exe"
SIN_VENTANA = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)


def paso(*args):
    with LOG.open("a", encoding="utf-8") as log:
        r = subprocess.run([str(PY), *map(str, args)], stdout=log, stderr=log, creationflags=SIN_VENTANA)
        if r.returncode != 0:
            log.write(f"{dt.datetime.now(dt.timezone.utc):%Y-%m-%dT%H:%M:%SZ} paso con error: {args[0]}\n")


LOG.parent.mkdir(exist_ok=True)
paso(DIR / "nint_enlace.py", "--config", DIR / "nodo.json", "--url", URL, "sincronizar")
paso(DIR / "nint_nodo.py", "--config", DIR / "nodo.json", "ciclo")
paso(DIR / "nint_enlace.py", "--config", DIR / "nodo.json", "--url", URL, "sincronizar")
