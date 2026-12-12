"""Capa Mac de la ventana de NINT (nint_ventana.py): de dónde salen el estado y los ajustes en Mac.

El trabajo lo hace el LaunchAgent org.nint.nodo con ciclo.sh cada 20 minutos; esta ventana solo lee
lo que deja (datos/, fundador.json) y escribe ficheros que ciclo.sh ya entiende: «pausa» y
«solo-enchufado». Lo que pide a la red (clave, alta, invitación, nodos de la red) lo pide en un hilo,
como mucho cada 10 minutos, y lo guarda en estado-app.json.
Uso (lo lanza el ejecutable NINT): python3 nint_ventana_mac.py   [NINT_DATOS=carpeta para pruebas]
"""
import datetime as dt
import json
import os
import plistlib
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

MOSTRAR_NINT = True                                     # la app Mac (fuera de tiendas) enseña los NINT recibidos
R = Path(__file__).resolve().parent                     # NINT.app/Contents/Resources
sys.path.insert(0, str(R))
import nint_ventana as V                                # noqa: E402

PLATAFORMA = "mac"
DATA = Path(os.environ.get("NINT_DATOS") or Path.home() / "Library/Application Support/NINT")
C, CONF, DATOS = DATA / "codigo", DATA / "nodo.json", DATA / "datos"
DIR_NODO = DATA                        # nodo.json: su "idioma" elige el idioma de los hallazgos
ESTADO, AJUSTES = DATA / "estado-app.json", DATA / "ajustes.json"
PAUSA, SOLO_ENCHUFADO = DATA / "pausa", DATA / "solo-enchufado"
# Prestar memoria: encendido por defecto; «no-prestar» (lo miran nint_presta y vigia.sh) lo apaga.
# La ventana lo avisa una vez, con botón para apagarlo.
NO_PRESTAR = DATA / "no-prestar"
PUEDE_PRESTAR = True
LOG = DATOS / "ciclo.log"
PY = sys.executable
URL = next((p.read_text().strip() for p in (DATA / "url", R / "url") if p.exists()), "https://nint.ch")
ICONO = R / "icono-ventana.png" if (R / "icono-ventana.png").exists() else None
BATERIA_MIN = 40                                        # como ciclo.sh
CADA = 20 * 60
PRUEBA = bool(os.environ.get("NINT_DATOS"))             # carpeta de pruebas: no toca las tareas del sistema
try:
    VERSION = plistlib.loads((R.parent / "Info.plist").read_bytes())["CFBundleShortVersionString"]
except Exception:
    VERSION = "dev"


def log(t: str):
    try:
        DATOS.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {t}\n")
    except OSError:
        pass


def leer_json(p: Path, defecto):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return defecto


def escribir_json(p: Path, d):
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp"); tmp.write_text(json.dumps(d, indent=1), encoding="utf-8"); tmp.replace(p)


# ---------------------------------------------------------------- ajustes e idioma

def idioma_sistema() -> str:
    """Idioma del Mac (el primero de Preferencias del Sistema > General > Idioma): "es" o "en"."""
    try:
        r = subprocess.run(["defaults", "read", "-g", "AppleLanguages"], capture_output=True, text=True, timeout=5)
        primero = next((l.strip(' ",()') for l in r.stdout.splitlines() if l.strip(' ",()')), "")
        if primero:
            return "es" if primero.lower().startswith("es") else "en"
    except Exception:
        pass
    return "es" if (os.environ.get("LANG") or "").lower().startswith("es") else "en"


def ajustes() -> dict:
    a = {"idioma": None, "hito_visto": 0}
    a.update(leer_json(AJUSTES, {}))                    # lo que eligió la persona (botón ES/EN) manda
    if a.get("idioma") not in ("es", "en"):
        a["idioma"] = idioma_sistema()
    a["solo_enchufado"] = SOLO_ENCHUFADO.exists()       # el ajuste es el fichero que lee ciclo.sh
    a["prestar"] = not NO_PRESTAR.exists()
    return a


def poner_ajuste(**k):
    if "solo_enchufado" in k:
        if k.pop("solo_enchufado"):
            DATA.mkdir(parents=True, exist_ok=True); SOLO_ENCHUFADO.touch()
        else:
            SOLO_ENCHUFADO.unlink(missing_ok=True)
    if "prestar" in k:
        DATA.mkdir(parents=True, exist_ok=True)
        if k.pop("prestar"):
            NO_PRESTAR.unlink(missing_ok=True)
        else:
            NO_PRESTAR.touch()
            try:                                        # si estaba prestando, se para ya
                _py("nint_presta.py", "parar", "--config", str(CONF), timeout=60)
            except Exception:
                pass
    if k:
        a = leer_json(AJUSTES, {}); a.update(k); escribir_json(AJUSTES, a)


# ---------------------------------------------------------------- pausa

def pausado() -> bool:
    return PAUSA.exists()


def alternar_pausa():
    if PAUSA.exists():
        PAUSA.unlink(missing_ok=True)
        if not PRUEBA:                                  # que trabaje ya, sin esperar al siguiente ciclo
            subprocess.run(["launchctl", "kickstart", f"gui/{os.getuid()}/org.nint.nodo"], capture_output=True, timeout=10)
    else:
        DATA.mkdir(parents=True, exist_ok=True)
        PAUSA.write_text(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))


# ---------------------------------------------------------------- programas del nodo

def _py(programa: str, *args, timeout=120) -> subprocess.CompletedProcess:
    return subprocess.run([PY, str(C / programa), "--config", str(CONF), "--url", URL, *map(str, args)],
                          cwd=str(DATA), capture_output=True, text=True, timeout=timeout)


def enlace(*args, timeout=120):
    return _py("nint_enlace.py", *args, timeout=timeout)


def app(*args, timeout=120):
    return _py("nint_app.py", *args, timeout=timeout)


def modelos() -> list:
    """Modelos que este Mac prueba: los de la red que caben en su memoria (como ciclo.sh)."""
    try:
        ms = leer_json(C / "modelos.json", {}).get("modelos") or []
        gb = round(int(subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True).stdout) / 1024 ** 3)
        if (R / "motor_local").exists():
            return [m["nombre"] for m in ms]
        return [m["nombre"] for m in ms if gb >= float(m.get("min_ram_gb") or 0)]
    except Exception:
        return []


# ---------------------------------------------------------------- estado

def _contar(carpeta: Path, patron: str = "*.jsonl") -> int:
    n = 0
    for f in carpeta.glob(patron):
        try:
            with f.open("rb") as h:
                n += sum(1 for _ in h)
        except OSError:
            pass
    return n


def _bateria() -> tuple[bool, int | None]:
    """(con batería, %): como lo mira ciclo.sh con pmset."""
    try:
        s = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=5).stdout
    except Exception:
        return False, None
    import re
    m = re.search(r"(\d+)%", s)
    return "'Battery Power'" in s, int(m.group(1)) if m else None


def _ciclo_en_marcha() -> bool:
    try:
        return subprocess.run(["pgrep", "-f", str(R / "ciclo.sh")], capture_output=True, timeout=5).returncode == 0
    except Exception:
        return False


def _cola(p: Path, n: int = 40) -> list[str]:
    try:
        with p.open("rb") as f:
            f.seek(0, 2); f.seek(max(0, f.tell() - 16384))
            return f.read().decode("utf-8", "replace").splitlines()[-n:]
    except OSError:
        return []


_cache = {"t": 0.0, "d": {}}


def leer_estado() -> dict:
    """Lo que enseña la ventana. Lo local se mira como mucho cada 3 s; lo de la red, en estado-app.json."""
    if time.time() - _cache["t"] < 3:
        return _cache["d"]
    e = leer_json(ESTADO, {})
    hoy = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    ciclos = _cola(DATOS / "ciclos.jsonl", 3)
    ultimo = None
    for l in reversed(ciclos):
        try:
            ultimo = json.loads(l).get("hora"); break
        except ValueError:
            pass
    cola = _cola(LOG, 30)
    en_bat, pct = _bateria()
    if not CONF.exists() or not e.get("clave"):
        fase = "preparing"
    elif en_bat and (SOLO_ENCHUFADO.exists() or (pct is not None and pct < BATERIA_MIN)):
        fase = "paused_battery"
    elif _ciclo_en_marcha():
        fase = "downloading" if any("descargando el modelo" in l for l in cola[-3:]) else "working"
    elif any("sin conexión con el buzón" in l for l in cola[-6:]) and e.get("alta") == "offline":
        fase, e["error"] = "error", "network"
    else:
        fase = "waiting"
    pares = leer_json(DATOS / "pares.json", {})
    red = e.get("red_nodos")
    if not isinstance(red, int):
        red = (len(pares) + (1 if e.get("alta") == "approved" else 0)) if pares or e.get("alta") == "approved" else None
    d = dict(e, fase=fase, ultimo_ciclo=ultimo,
             pruebas_hoy=_contar(DATOS / "propios", f"{hoy}.jsonl"), pruebas_total=_contar(DATOS / "propios"),
             revisiones=_contar(DATOS / "verificaciones"), nodos_red=red,
             fundador=leer_json(DATA / "fundador.json", {}) or e.get("fundador"))
    _cache.update(t=time.time(), d=d)
    return d


def poner_estado(**k):
    e = leer_json(ESTADO, {}); e.update(k); escribir_json(ESTADO, e); _cache["t"] = 0


# ---------------------------------------------------------------- lo que se pide a la red (en un hilo)

def nodos_semana(n: int, nuevos_7d=None) -> int | None:
    """Nodos que entraron en los últimos 7 días. Si el buzón lo da (/v1/red "nuevos_7d"), ese; si no,
    se compara con lo que esta app vio hace 7 días (historial propio, un dato por hora)."""
    if isinstance(nuevos_7d, int):
        return nuevos_7d
    p = DATA / "red-historial.json"
    h = leer_json(p, [])
    ahora = time.time()
    if not h or ahora - h[-1][0] >= 3600:
        h.append([ahora, n])
    h = [x for x in h if ahora - x[0] <= 8 * 86400][-24 * 8:]
    escribir_json(p, h)
    viejo = next((x for x in h if ahora - x[0] <= 7 * 86400), None)
    if not viejo or ahora - viejo[0] < 86400:           # menos de un día de historia: todavía no se dice
        return None
    return max(0, n - viejo[1])


def preguntar_red():
    while True:
        try:
            e = leer_json(ESTADO, {})
            cambios = {}
            if not e.get("clave") and CONF.exists():
                r = subprocess.run([PY, str(C / "nint_nodo.py"), "--config", str(CONF), "clave"], cwd=str(DATA),
                                   capture_output=True, text=True, timeout=60)
                if r.returncode == 0 and len(r.stdout.strip()) == 64:
                    cambios["clave"] = r.stdout.strip()
            if CONF.exists():
                try:
                    est = V.json_ultima(enlace("estado", timeout=60).stdout).get("estado")
                    cambios["alta"] = {"aprobada": "approved", "pendiente": "pending"}.get(est, "unknown")
                except Exception:
                    cambios["alta"] = "offline"
                if (e.get("invitacion") or {}).get("estado") not in ("hecho", "pendiente", "nadie"):
                    try:
                        r = enlace("invitado", timeout=60)
                        if r.returncode == 0:
                            cambios["invitacion"] = V.json_ultima(r.stdout)
                    except Exception:
                        pass
            clave = cambios.get("clave") or e.get("clave")
            if clave:
                try:                                    # NINT recibidos (0.5): /v1/saldo/<clave>; 404 = aún no está en la red
                    with urllib.request.urlopen(f"{URL}/v1/saldo/{clave}", timeout=30) as resp:
                        sal = json.loads(resp.read())
                    if isinstance(sal, dict) and isinstance(sal.get("recibido_unint"), int):
                        cambios["saldo"] = sal
                except Exception:
                    pass
            try:
                with urllib.request.urlopen(URL + "/v1/red", timeout=30) as resp:
                    red = json.loads(resp.read())
                n = len(red.get("nodos") or {})
                if n:
                    cambios["red_nodos"] = n
                    cambios["nodos_semana"] = nodos_semana(n, red.get("nuevos_7d"))
            except Exception:
                pass
            if cambios:
                poner_estado(**cambios)
        except Exception as exc:
            log(f"ventana: red: {exc}")
        time.sleep(600 if leer_json(ESTADO, {}).get("clave") else 30)


def al_abrir():
    threading.Thread(target=preguntar_red, daemon=True).start()


# ---------------------------------------------------------------- detalles y ajustes

def diagnostico() -> str:
    e = leer_estado()
    mac = subprocess.run(["sw_vers", "-productVersion"], capture_output=True, text=True).stdout.strip()
    lineas = [f"NINT {VERSION} (Mac {mac}, {os.uname().machine}, motor {'llama.cpp' if (R / 'motor_local').exists() else 'Ollama'})",
              f"fase: {e.get('fase')}  alta: {e.get('alta')}  clave: {(e.get('clave') or '')[:16]}",
              f"último ciclo: {e.get('ultimo_ciclo')}  pausa: {pausado()}  solo enchufado: {SOLO_ENCHUFADO.exists()}",
              "--- ciclo.log"] + _cola(LOG, 40)
    return "\n".join(lineas)


def abrir_registro():
    DATOS.mkdir(parents=True, exist_ok=True); LOG.touch()
    subprocess.run(["open", "-a", "Console", str(LOG)], capture_output=True) \
        if Path("/System/Applications/Utilities/Console.app").exists() else subprocess.run(["open", "-t", str(LOG)])


def quitar_abrir_votar() -> bool:
    """ciclo.sh deja «abrir-votar» al avisar de una votación nueva: la ventana abre Votar una vez."""
    f = DATA / "abrir-votar"
    if f.exists():
        f.unlink(missing_ok=True)
        return True
    return False


def ajustes_extra(v, ui):
    """En Mac, «Desinstalar…» (como en la versión de diálogos): conservar o mandar también los datos a la Papelera."""
    T, boton, etiqueta, tk = ui["T"], ui["boton"], ui["etiqueta"], ui["tk"]
    f = tk.Frame(v, bg=v["bg"]); f.pack(anchor="w", pady=(16, 0))

    def preguntar():
        q = tk.Toplevel(v, bg=v["bg"], padx=20, pady=16); q.title("NINT"); q.resizable(False, False)
        etiqueta(q, T("uninstall_q"), 10, ui["colores"]["BLANCO"], wraplength=460, justify="left").pack(anchor="w")
        fb = tk.Frame(q, bg=q["bg"]); fb.pack(anchor="w", pady=(12, 0))

        def hacer(*extra):
            if PRUEBA:
                salida = "(prueba: no se desinstala nada)"
            else:
                salida = subprocess.run(["bash", str(R / "desinstalar.sh"), *extra], capture_output=True, text=True).stdout.strip()
            ui["messagebox"].showinfo("NINT", salida, parent=q)
            if not PRUEBA:
                ui["raiz"].destroy()
        boton(fb, T("uninstall_keep"), lambda: hacer(), primario=True).pack(side="left")
        boton(fb, T("uninstall_all"), lambda: hacer("--borrar-datos")).pack(side="left", padx=(8, 0))
        boton(fb, T("cancel"), q.destroy).pack(side="left", padx=(8, 0))
    boton(f, T("uninstall"), preguntar).pack(side="left")


if __name__ == "__main__":
    V.ventana(sys.modules[__name__])
