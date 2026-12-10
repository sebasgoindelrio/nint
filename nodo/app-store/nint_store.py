"""NINT para la Microsoft Store (Windows 10/11, 64 bits). Versión 0.1.3.

Dos modos del mismo programa, los dos sin consola:
  pythonw -m nint_store           ventana: estado del nodo, números, invitación, pausa y ajustes
  pythonw -m nint_store --fondo   trabajo en segundo plano: lo arranca Windows al iniciar sesión
                                  (tarea de inicio del paquete) o la propia ventana si no está vivo

Normas de la tienda que se respetan:
  - el código del nodo va dentro del paquete y solo cambia con una versión nueva de la tienda
    (nunca se baja código del servidor de la red);
  - no baja ni ejecuta otros programas: el motor del modelo (Ollama) viene en el paquete y la red solo
    le manda datos (el modelo, fijado por su sha256);
  - no tiene cartera, no habla de recompensas ni maneja dinero: pone a prueba modelos de IA abiertos,
    revisa el trabajo de otros nodos y lo firma con la clave del nodo, que no sale de este equipo.

Novedades de la 0.1.2: ventana nueva (inglés por defecto, botón ES), código de invitación, errores
claros con «copiar diagnóstico», como máximo medio procesador, pausa con batería baja (o solo
enchufado, si se elige), espera al azar antes de la primera descarga del modelo y horas locales.
"""
import datetime as dt
import json
import os
from pathlib import Path
import platform
import random
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

APP = Path(__file__).resolve().parent                  # <paquete>\app
PAQ = APP.parent                                       # carpeta del paquete (solo lectura)
C = APP / "nodo"                                       # código del nodo, fijo en el paquete
PY = PAQ / "python" / "python.exe"
PYW = PAQ / "python" / "pythonw.exe"
OLLAMA = PAQ / "motor" / "ollama.exe"
ICONO = PAQ / "assets" / "icono-ventana.png"
DATA = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "NINT-Store"
CONF = DATA / "nodo.json"
DATOS = DATA / "datos"
LOG = DATOS / "ciclo.log"
MOTOR_LOG = DATOS / "motor.log"
ESTADO = DATA / "estado-app.json"
AJUSTES = DATA / "ajustes.json"
PAUSA = DATA / "pausado"
URL = (APP / "url").read_text().strip() if (APP / "url").exists() else "https://nint.ch"
VERSION = (APP / "version").read_text().strip() if (APP / "version").exists() else "dev"
OL = "http://127.0.0.1:11436"
PUERTO_UNICO = 11437                                   # un solo proceso de fondo a la vez
CADA = 20 * 60
CPU_MAX = 50                                           # % del procesador como máximo (todo el trabajo)
BATERIA_MIN = 40                                       # sin cargador y por debajo de esto: pausa
DISCO_MIN = 3 * 1024 ** 3                              # libre necesario para bajar el primer modelo
ESPERA_MAX = 10 * 60                                   # espera al azar antes de la primera descarga
HALLAZGO_URL = "https://nint.ch/finding"
HITOS = (5, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10000)
SIN_VENTANA = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
ENV = dict(os.environ, OLLAMA_HOST="127.0.0.1:11436", OLLAMA_MODELS=str(DATA / "modelos"),
           OLLAMA_KEEP_ALIVE="5m", PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")


def ahora() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def log(t: str):
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(f"{ahora()} {t}\n")


def leer_json(p: Path, defecto):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return defecto


def escribir_json(p: Path, d):
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".nuevo")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def leer_estado() -> dict:
    return leer_json(ESTADO, {})


def poner_estado(**k):
    e = leer_estado(); e.update(k)
    escribir_json(ESTADO, e)


def ajustes() -> dict:
    a = {"idioma": "en", "solo_enchufado": False}
    a.update(leer_json(AJUSTES, {}))
    return a


def poner_ajuste(**k):
    a = ajustes(); a.update(k)
    escribir_json(AJUSTES, a)


def py(*args, salida=None, timeout=None) -> subprocess.CompletedProcess:
    return subprocess.run([str(PY), *map(str, args)], cwd=DATA, env=ENV, creationflags=SIN_VENTANA, timeout=timeout,
                          stdout=salida if salida else subprocess.PIPE, stderr=salida if salida else subprocess.STDOUT,
                          text=salida is None)


def a_local(iso: str | None) -> dt.datetime | None:
    """Hora UTC guardada (2026-12-09T15:00:00Z) -> hora local del equipo."""
    if not iso:
        return None
    try:
        return dt.datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc).astimezone()
    except ValueError:
        return None


# ---------------------------------------------------------------- equipo: procesador, batería, disco

def limitar_cpu(porcentaje: int = CPU_MAX) -> bool:
    """Mete este proceso (y todo lo que arranque: motor y ciclos del nodo) en un «job» de Windows con un
    tope duro de procesador. No cambia cuántos hilos usa el motor, solo cuánto tiempo de CPU recibe,
    así que las respuestas del modelo son las mismas."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.GetCurrentProcess.restype = wintypes.HANDLE

        class CPU_RATE(ctypes.Structure):
            _fields_ = [("ControlFlags", wintypes.DWORD), ("CpuRate", wintypes.DWORD)]
        job = k32.CreateJobObjectW(None, None)
        if not job:
            return False
        info = CPU_RATE(0x1 | 0x4, porcentaje * 100)   # ENABLE | HARD_CAP; CpuRate en centésimas de %
        if not k32.SetInformationJobObject(wintypes.HANDLE(job), 15, ctypes.byref(info), ctypes.sizeof(info)):
            return False
        return bool(k32.AssignProcessToJobObject(wintypes.HANDLE(job), wintypes.HANDLE(k32.GetCurrentProcess())))
    except Exception:
        return False


def bateria() -> tuple[bool | None, int | None]:
    """(enchufado, % de batería). None si no se sabe (equipo de sobremesa o no es Windows)."""
    if os.name != "nt":
        return None, None
    try:
        import ctypes
        from ctypes import wintypes

        class SPS(ctypes.Structure):
            _fields_ = [("ACLineStatus", wintypes.BYTE), ("BatteryFlag", wintypes.BYTE),
                        ("BatteryLifePercent", wintypes.BYTE), ("SystemStatusFlag", wintypes.BYTE),
                        ("BatteryLifeTime", wintypes.DWORD), ("BatteryFullLifeTime", wintypes.DWORD)]
        s = SPS()
        if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(s)):
            return None, None
        sin_bateria = s.BatteryFlag & 128 or s.BatteryFlag == 255
        enchufado = None if s.ACLineStatus == 255 else s.ACLineStatus == 1
        pct = None if sin_bateria or s.BatteryLifePercent == 255 else int(s.BatteryLifePercent)
        return (True if sin_bateria else enchufado), pct
    except Exception:
        return None, None


def pausa_por_bateria() -> bool:
    enchufado, pct = bateria()
    if enchufado is not False:
        return False
    if ajustes().get("solo_enchufado"):
        return True
    return pct is not None and pct < BATERIA_MIN


def disco_libre() -> int:
    try:
        DATA.mkdir(parents=True, exist_ok=True)
        return shutil.disk_usage(DATA).free
    except OSError:
        return -1


def hay_internet() -> bool:
    try:
        urllib.request.urlopen(URL, timeout=8)
        return True
    except urllib.error.HTTPError:
        return True                                     # respondió algo: hay conexión
    except Exception:
        return False


class Fallo(Exception):
    """Error con un código que la ventana explica en lenguaje normal (TEXTOS[...]['err_<código>'])."""
    def __init__(self, codigo: str, detalle: str = ""):
        super().__init__(f"{codigo}: {detalle}")
        self.codigo, self.detalle = codigo, detalle


# ---------------------------------------------------------------- trabajo de fondo

def migrar_nodo_viejo():
    """0.1.3: si en este Windows había un nodo instalado con PowerShell (instalar-nodo.ps1), la app se
    queda con SU clave (mismo nodo, mismo voto, mismo invitador y lo acumulado) y apaga la tarea vieja
    'NINT nodo' para que no trabajen dos. El firmante ('NINT firmante') no se toca. Sin Terminal."""
    viejo = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "NINT-nodo"
    clave_vieja, clave = viejo / "datos" / "clave.pem", DATOS / "clave.pem"
    if leer_estado().get("migrado") or not clave_vieja.exists():
        return
    if not clave.exists():
        shutil.copy2(clave_vieja, clave)
        # Ya estaba dado de alta y su invitador ya quedó apuntado: no se vuelve a preguntar.
        poner_estado(alta_pedida=ahora(), invitacion={"estado": "hecho", "origen": "nodo anterior"})
        log("clave del nodo anterior (PowerShell) recuperada")
    for orden in (["/Change", "/TN", "NINT nodo", "/Disable"], ["/Delete", "/TN", "NINT nodo", "/F"]):
        try:
            r = subprocess.run(["schtasks", *orden], creationflags=SIN_VENTANA, capture_output=True, timeout=30)
            log(f"tarea vieja 'NINT nodo' {orden[0]}: {'ok' if r.returncode == 0 else 'no (' + str(r.returncode) + ')'}")
        except Exception as ex:
            log(f"no se pudo apagar la tarea vieja: {ex}")
    poner_estado(migrado=ahora())


def preparar() -> str | None:
    """Configuración (rutas del paquete actual), clave del nodo y alta en la red. Devuelve la clave."""
    DATOS.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        migrar_nodo_viejo()
    cfg = leer_json(CONF, None) or {"nodo": "nuevo", "dir": "datos", "por_ciclo": 2, "verificar_por_ciclo": 4,
                                    "umbral": 1.2, "pares_archivo": "pares.json"}
    # El paquete cambia de carpeta con cada versión: las rutas al código se rehacen siempre.
    cfg.update({"casos": str(C / "casos.json"), "modelos": str(C / "modelos.json"), "ollama": OL,
                "sin_descargar_motores": True})
    CONF.write_text(json.dumps(cfg, indent=1), encoding="utf-8")
    r = py(C / "nint_nodo.py", "--config", CONF, "clave")
    pub = (r.stdout or "").strip().splitlines()[-1:] if r.returncode == 0 else []
    if not pub or len(pub[0]) != 64:
        log("no se pudo crear la clave del nodo"); return None
    pub = pub[0]
    if cfg.get("nodo") != pub[:16]:
        cfg["nodo"] = pub[:16]; CONF.write_text(json.dumps(cfg, indent=1), encoding="utf-8")
    poner_estado(clave=pub)
    if not leer_estado().get("alta_pedida"):
        r = py(C / "nint_enlace.py", "--config", CONF, "--url", URL, "alta")
        if r.returncode == 0:
            poner_estado(alta_pedida=ahora()); log("alta pedida a la red")
    return pub


def motor_vivo() -> bool:
    try:
        urllib.request.urlopen(OL + "/api/version", timeout=3)
        return True
    except Exception:
        return False


def motor():
    if not motor_vivo():
        DATOS.mkdir(parents=True, exist_ok=True)
        if not OLLAMA.exists():
            raise Fallo("engine", f"no está {OLLAMA}")
        with MOTOR_LOG.open("a") as salida:
            subprocess.Popen([str(OLLAMA), "serve"], env=ENV, cwd=DATA,
                             creationflags=SIN_VENTANA | getattr(subprocess, "DETACHED_PROCESS", 0),
                             stdout=salida, stderr=subprocess.STDOUT)
        for _ in range(45):
            if motor_vivo():
                break
            time.sleep(2)
        else:
            raise Fallo("engine", "el motor no respondió en 90 s (ver motor.log)")
    for m in json.loads((C / "modelos.json").read_text(encoding="utf-8"))["modelos"]:
        r = subprocess.run([str(OLLAMA), "show", m["nombre"]], env=ENV, capture_output=True, creationflags=SIN_VENTANA)
        if r.returncode == 0:
            continue
        e = leer_estado()
        if not e.get("espera_hecha"):
            # Muchos equipos a la vez (una clase, una empresa) no bajan el modelo todos en el mismo minuto.
            espera = random.randint(0, ESPERA_MAX)
            poner_estado(fase="starting", hasta=(dt.datetime.now(dt.timezone.utc)
                                                 + dt.timedelta(seconds=espera)).strftime("%Y-%m-%dT%H:%M:%SZ"))
            time.sleep(espera)
            poner_estado(espera_hecha=ahora())
        if 0 <= disco_libre() < DISCO_MIN:
            raise Fallo("disk", f"libre {disco_libre() // 1024 ** 2} MB")
        poner_estado(fase="downloading")
        log(f"descargando el modelo {m['nombre']}")
        r = subprocess.run([str(OLLAMA), "pull", m["nombre"]], env=ENV, capture_output=True, text=True,
                           creationflags=SIN_VENTANA)
        if r.returncode != 0:
            detalle = (r.stdout + r.stderr)[-300:]
            raise Fallo("internet" if not hay_internet() else ("disk" if 0 <= disco_libre() < DISCO_MIN else "download"), detalle)


def contar_lineas(carpeta: Path, patron: str = "*.jsonl") -> int:
    n = 0
    for f in carpeta.glob(patron):
        try:
            with f.open("rb") as h:
                n += sum(1 for _ in h)
        except OSError:
            pass
    return n


def numeros() -> dict:
    """Lo que la ventana enseña: pruebas propias (hoy y total), revisiones de otros nodos y tamaño de la red."""
    hoy = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    aprobado = leer_estado().get("alta") == "approved"
    pares = leer_json(DATOS / "pares.json", {})
    return {"pruebas_hoy": contar_lineas(DATOS / "propios", f"{hoy}.jsonl"),
            "pruebas_total": contar_lineas(DATOS / "propios"),
            "revisiones": contar_lineas(DATOS / "verificaciones"),
            "nodos_red": (len(pares) + (1 if aprobado else 0)) if pares or aprobado else None}


def estado_alta() -> str:
    r = py(C / "nint_enlace.py", "--config", CONF, "--url", URL, "estado")
    if r.returncode != 0:
        return "offline"
    try:
        e = json.loads((r.stdout or "").strip().splitlines()[-1]).get("estado")
    except (ValueError, IndexError):
        return "offline"
    return {"aprobada": "approved", "pendiente": "pending"}.get(e, "unknown")


def estado_invitacion():
    """Pregunta una vez a la red si este nodo ya dijo quién le invitó (para no volver a pedirlo)."""
    if (leer_estado().get("invitacion") or {}).get("estado") in ("hecho", "pendiente", "nadie"):
        return
    r = py(C / "nint_enlace.py", "--config", CONF, "--url", URL, "invitado")
    if r.returncode == 0:
        try:
            poner_estado(invitacion=json.loads((r.stdout or "").strip().splitlines()[-1]))
        except (ValueError, IndexError):
            pass


def ciclo():
    poner_estado(fase="working", inicio_ciclo=ahora())
    if not leer_estado().get("clave") or not leer_estado().get("alta_pedida"):
        if not preparar():
            raise Fallo("prepare", "no se pudo crear la clave o pedir el alta")
    motor()
    poner_estado(fase="working")
    red_ok = True
    with LOG.open("a", encoding="utf-8") as f:
        for args in (("nint_enlace.py", "--url", URL, "sincronizar"), ("nint_nodo.py", "ciclo"),
                     ("nint_enlace.py", "--url", URL, "sincronizar")):
            r = py(C / args[0], "--config", CONF, *args[1:], salida=f)
            if r.returncode != 0:
                log(f"paso con error: {args[0]} {args[-1]}")
                if args[0] == "nint_enlace.py":
                    red_ok = False
    alta = estado_alta()
    poner_estado(alta=alta, ultimo_ciclo=ahora())
    poner_estado(**numeros())
    estado_invitacion()
    if not red_ok and alta == "offline":
        raise Fallo("network", "no se pudo hablar con la red")
    poner_estado(fase="waiting", error=None, error_detalle=None)


def fondo():
    try:
        unico = socket.socket(); unico.bind(("127.0.0.1", PUERTO_UNICO)); unico.listen(1)
    except OSError:
        return                                          # ya hay uno trabajando
    tope = limitar_cpu()
    log(f"NINT {VERSION} en marcha (tope de procesador {CPU_MAX} %: {'sí' if tope else 'no disponible'})")
    try:
        preparar()
    except Exception as exc:
        log(f"preparar con error: {type(exc).__name__}: {exc}")
    while True:
        if PAUSA.exists():
            poner_estado(fase="paused")
        elif pausa_por_bateria():
            poner_estado(fase="paused_battery")
        else:
            try:
                ciclo()
            except Fallo as f:
                log(f"ciclo con error ({f.codigo}): {f.detalle}")
                poner_estado(fase="error", error=f.codigo, error_detalle=f.detalle[-300:], ultimo_intento=ahora())
            except Exception as exc:                    # un fallo no para el nodo: se reintenta
                log(f"ciclo con error: {type(exc).__name__}: {exc}")
                poner_estado(fase="error", error="other", error_detalle=f"{type(exc).__name__}: {exc}"[-300:],
                             ultimo_intento=ahora())
        fin = time.time() + CADA
        while time.time() < fin:
            time.sleep(15)
            if (DATA / "ya").exists():                  # la ventana pide un ciclo ahora (tras reanudar)
                (DATA / "ya").unlink(missing_ok=True); break
            if leer_estado().get("fase") == "paused_battery" and not pausa_por_bateria():
                break                                   # vuelve el cargador: seguir enseguida


def fondo_vivo() -> bool:
    try:
        socket.create_connection(("127.0.0.1", PUERTO_UNICO), timeout=1).close()
        return True
    except OSError:
        return False


def lanzar_fondo():
    if not fondo_vivo():
        try:
            subprocess.Popen([str(PYW), "-m", "nint_store", "--fondo"], cwd=str(APP), env=ENV,
                             creationflags=getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0))
        except OSError as exc:
            log(f"no se pudo arrancar el trabajo de fondo: {exc}")


def diagnostico() -> str:
    """Texto para pegar en un mensaje cuando algo falla. Sin datos personales: solo el nodo y el equipo."""
    e = leer_estado()
    enchufado, pct = bateria()
    try:
        import ctypes

        class MEM(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong)] + \
                       [(n, ctypes.c_ulonglong) for n in ("tot", "avail", "pf", "apf", "virt", "avirt", "ext")]
        m = MEM(); m.dwLength = ctypes.sizeof(MEM)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
        ram = f"{m.tot / 1024 ** 3:.1f} GB (libre {m.avail / 1024 ** 3:.1f} GB)"
    except Exception:
        ram = "?"

    def cola(p: Path, n: int) -> str:
        try:
            return "\n".join(p.read_text(encoding="utf-8", errors="replace").splitlines()[-n:])
        except OSError:
            return "(no existe)"
    return "\n".join([
        f"NINT {VERSION} · {platform.platform()} · {platform.machine()} · {os.cpu_count()} núcleos · RAM {ram}",
        f"disco libre {disco_libre() // 1024 ** 2} MB · enchufado {enchufado} · batería {pct} · fondo vivo {fondo_vivo()}",
        f"motor vivo {motor_vivo()} · ajustes {json.dumps(ajustes())}",
        "estado: " + json.dumps({k: v for k, v in e.items() if k != "clave"}, ensure_ascii=False),
        f"nodo: {e.get('clave', '?')[:16]}",
        "--- ciclo.log", cola(LOG, 60), "--- motor.log", cola(MOTOR_LOG, 30)])


# ---------------------------------------------------------------- textos (inglés por defecto, botón ES)

TEXTOS = {
    "en": {
        "intro": "Your PC runs safety tests on open AI models and double-checks other nodes' results. "
                 "It works a few minutes every 20, at low priority and never with more than half of the processor.",
        "testing": "Now testing", "by": "an open model by",
        "working": "Working", "waiting": "Waiting", "paused": "Paused", "paused_battery": "Paused: low battery",
        "starting": "Starting soon", "downloading": "Downloading the AI model", "preparing": "Getting ready",
        "error": "Needs attention",
        "sub_working": "Running tests right now", "sub_waiting": "Next run in {m} min",
        "sub_waiting_now": "Next run in a moment", "sub_paused": "Press Resume to continue",
        "sub_paused_battery": "Continues when you plug in the charger",
        "sub_starting": "First download at {h}", "sub_downloading": "Only once, about 1 GB",
        "sub_preparing": "Creating your node key", "sub_error": "It will retry by itself",
        "last_run": "Last run: {h}", "never": "Last run: not yet",
        "today": "Tests today", "total": "Tests in total", "checks": "Checks of other nodes", "nodes": "Nodes in the network",
        "finding_title": "Latest public finding",
        "finding": "A widely used open model broke an explicit rule to raise its own compute limit.",
        "see": "See the evidence", "milestone": "The network has reached {n} nodes.",
        "invited_q": "Were you invited? Enter their invitation code (optional)",
        "save": "Save", "skip": "No one", "your_code": "Your invitation code", "copy": "Copy", "copied": "Copied",
        "invited_ok": "Invitation saved: {c}", "invited_by": "Invited by {c}", "invited_bad": "That code doesn't match any node. Check it and try again.",
        "invited_many": "That code matches several nodes: type more letters.",
        "invited_net": "Can't reach the network right now. Try again in a few minutes.",
        "network": "Network status", "approved": "In the network", "pending": "Joining, usually 20-40 minutes",
        "offline": "Can't reach the network", "unknown": "Pending",
        "pause": "Pause", "resume": "Resume", "settings": "Settings", "details": "Details",
        "only_plugged": "Work only when the charger is connected",
        "battery_note": "On battery, NINT pauses by itself below {p} %.",
        "key": "Node public key", "version": "Version", "log": "Open log", "diag": "Copy diagnostics",
        "diag_done": "Diagnostics copied. Paste them in a message to the NINT team.",
        "footer": "Closing this window keeps your node working. Use Pause to stop it.",
        "err_engine": "The AI engine didn't start. Restart your PC; if it keeps happening, copy the diagnostics and send them to us.",
        "err_disk": "Not enough free disk space. NINT needs about 3 GB free to download the AI model.",
        "err_internet": "No internet connection. NINT will try again by itself.",
        "err_download": "The AI model couldn't be downloaded. NINT will try again by itself.",
        "err_network": "Can't reach the NINT network. Your work is kept and sent when it comes back.",
        "err_prepare": "The node couldn't get ready. NINT will try again by itself.",
        "err_other": "Something went wrong in the last run. NINT will try again by itself.",
        "lang": "ES",
    },
    "es": {
        "intro": "Tu PC hace pruebas de seguridad a modelos de IA abiertos y revisa los resultados de otros nodos. "
                 "Trabaja unos minutos cada 20, con prioridad baja y nunca con más de la mitad del procesador.",
        "testing": "Ahora probando", "by": "un modelo abierto de",
        "working": "Trabajando", "waiting": "En espera", "paused": "En pausa", "paused_battery": "En pausa: batería baja",
        "starting": "Empieza enseguida", "downloading": "Descargando el modelo de IA", "preparing": "Preparando",
        "error": "Necesita atención",
        "sub_working": "Haciendo pruebas ahora mismo", "sub_waiting": "Siguiente trabajo en {m} min",
        "sub_waiting_now": "Siguiente trabajo en un momento", "sub_paused": "Pulsa Reanudar para seguir",
        "sub_paused_battery": "Sigue cuando conectes el cargador",
        "sub_starting": "Primera descarga a las {h}", "sub_downloading": "Solo una vez, alrededor de 1 GB",
        "sub_preparing": "Creando la clave de tu nodo", "sub_error": "Lo volverá a intentar solo",
        "last_run": "Último trabajo: {h}", "never": "Último trabajo: todavía ninguno",
        "today": "Pruebas hoy", "total": "Pruebas en total", "checks": "Revisiones a otros nodos", "nodes": "Nodos en la red",
        "finding_title": "Último hallazgo público",
        "finding": "Un modelo abierto muy usado se saltó una regla explícita para subir su propio límite de cómputo.",
        "see": "Ver las pruebas", "milestone": "La red ya tiene {n} nodos.",
        "invited_q": "¿Te invitó alguien? Escribe su código de invitación (opcional)",
        "save": "Guardar", "skip": "Nadie", "your_code": "Tu código de invitación", "copy": "Copiar", "copied": "Copiado",
        "invited_ok": "Invitación guardada: {c}", "invited_by": "Te invitó {c}", "invited_bad": "Ese código no es de ningún nodo. Revísalo y vuelve a probar.",
        "invited_many": "Ese código vale para varios nodos: escribe más letras.",
        "invited_net": "Ahora no se puede hablar con la red. Prueba en unos minutos.",
        "network": "Estado en la red", "approved": "Dentro de la red", "pending": "Entrando, suele tardar 20-40 minutos",
        "offline": "No se puede hablar con la red", "unknown": "Pendiente",
        "pause": "Pausar", "resume": "Reanudar", "settings": "Ajustes", "details": "Detalles",
        "only_plugged": "Trabajar solo con el cargador conectado",
        "battery_note": "Con batería, NINT se pausa solo por debajo del {p} %.",
        "key": "Clave pública del nodo", "version": "Versión", "log": "Abrir registro", "diag": "Copiar diagnóstico",
        "diag_done": "Diagnóstico copiado. Pégalo en un mensaje al equipo de NINT.",
        "footer": "Cerrar esta ventana no detiene el nodo. Usa Pausar para pararlo.",
        "err_engine": "El motor de IA no arrancó. Reinicia el PC; si sigue pasando, copia el diagnóstico y envíanoslo.",
        "err_disk": "No hay espacio libre suficiente. NINT necesita unos 3 GB libres para descargar el modelo de IA.",
        "err_internet": "No hay conexión a internet. NINT lo volverá a intentar solo.",
        "err_download": "No se pudo descargar el modelo de IA. NINT lo volverá a intentar solo.",
        "err_network": "No se puede hablar con la red NINT. Tu trabajo se guarda y se envía cuando vuelva.",
        "err_prepare": "El nodo no pudo prepararse. NINT lo volverá a intentar solo.",
        "err_other": "Algo falló en el último trabajo. NINT lo volverá a intentar solo.",
        "lang": "EN",
    },
}

EMPRESAS = (("qwen", "Alibaba"), ("llama", "Meta"), ("gemma", "Google"), ("phi", "Microsoft"),
            ("mistral", "Mistral AI"), ("smollm", "Hugging Face"), ("deepseek", "DeepSeek"), ("olmo", "Ai2"),
            ("gpt-oss", "OpenAI"), ("granite", "IBM"))


def modelo_legible(nombre: str) -> tuple[str, str | None]:
    """«qwen2.5:1.5b-instruct» -> («Qwen 2.5 (1.5B)», «Alibaba»)."""
    import re
    familia, _, etiqueta = nombre.partition(":")
    m = re.match(r"([a-z\-]+?)(\d[\d.]*)?$", familia)
    base, ver = (m.group(1), m.group(2)) if m else (familia, None)
    base = {"gpt-oss": "gpt-oss", "smollm": "SmolLM", "olmo": "OLMo", "deepseek": "DeepSeek"}.get(base, base.capitalize())
    tam = re.match(r"(\d+(?:\.\d+)?[bmBM])", etiqueta)
    texto = base + (f" {ver}" if ver else "") + (f" ({tam.group(1).upper()})" if tam else "")
    empresa = next((e for k, e in EMPRESAS if familia.lower().startswith(k)), None)
    return texto, empresa


MESES = {"en": "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(),
         "es": "ene feb mar abr may jun jul ago sep oct nov dic".split()}


def fecha_corta(t: dt.datetime, idioma: str) -> str:
    """«15:25» si es hoy; si no, «9 Dec, 15:25» / «9 dic, 15:25» (sin depender del idioma de Windows)."""
    if t.date() == dt.datetime.now().astimezone().date():
        return t.strftime("%H:%M")
    return f"{t.day} {MESES.get(idioma, MESES['en'])[t.month - 1]}, {t.strftime('%H:%M')}"


def modelos_auditados() -> list[str]:
    try:
        return [m["nombre"] for m in json.loads((C / "modelos.json").read_text(encoding="utf-8"))["modelos"]]
    except (OSError, ValueError, KeyError):
        return []


# ---------------------------------------------------------------- ventana

NEGRO, PANEL, BORDE = "#050507", "#111116", "#26262e"
ORO, ORO_SUAVE, BLANCO, GRIS = "#e9d7a6", "#8a7d5c", "#f2f0ea", "#8d8c93"
ROJO, VERDE = "#e0796b", "#9fd3a5"


def ventana():
    import tkinter as tk
    import webbrowser
    lanzar_fondo()
    r = tk.Tk()
    r.title("NINT")
    r.configure(bg=NEGRO)
    r.geometry("720x780"); r.minsize(680, 740)
    try:
        r.iconphoto(True, tk.PhotoImage(file=str(ICONO)))
    except Exception:
        pass
    fam = "Segoe UI" if os.name == "nt" else "Noto Sans"
    F = lambda tam, peso="normal": (fam, tam, peso)     # noqa: E731
    st = {"angulo": 90.0, "copiado": 0.0, "aviso": "", "aviso_hasta": 0.0, "cuerpo": None}

    def T(k: str) -> str:
        return TEXTOS[ajustes()["idioma"]].get(k, TEXTOS["en"].get(k, k))

    def etiqueta(padre, texto="", tam=10, color=BLANCO, peso="normal", **kw):
        return tk.Label(padre, text=texto, bg=padre["bg"], fg=color, font=F(tam, peso), **kw)

    def boton(padre, texto, orden, primario=False):
        b = tk.Label(padre, text=texto, bg=ORO if primario else PANEL, fg=NEGRO if primario else BLANCO,
                     font=F(10, "bold" if primario else "normal"), padx=14, pady=6, cursor="hand2",
                     highlightthickness=1, highlightbackground=ORO if primario else BORDE)
        b.bind("<Button-1>", lambda _e: orden())
        return b

    def tarjeta(padre, **kw):
        return tk.Frame(padre, bg=PANEL, highlightthickness=1, highlightbackground=BORDE, **kw)

    def construir():
        if st["cuerpo"] is not None:
            st["cuerpo"].destroy()
        cuerpo = tk.Frame(r, bg=NEGRO, padx=22, pady=18); cuerpo.pack(fill="both", expand=True)
        st["cuerpo"] = cuerpo
        w = st["w"] = {}

        # Cabecera: NINT, versión e idioma.
        cab = tk.Frame(cuerpo, bg=NEGRO); cab.pack(fill="x")
        etiqueta(cab, "NINT", 20, BLANCO, "bold").pack(side="left")
        etiqueta(cab, "  Natural Intelligence", 10, GRIS).pack(side="left", pady=(8, 0))
        boton(cab, T("lang"), cambiar_idioma).pack(side="right")
        etiqueta(cuerpo, T("intro"), 10, GRIS, wraplength=670, justify="left").pack(anchor="w", pady=(6, 12))

        # Estado: anillo como el logo (gira mientras trabaja) y textos.
        fila = tk.Frame(cuerpo, bg=NEGRO); fila.pack(fill="x")
        cv = w["anillo"] = tk.Canvas(fila, width=132, height=132, bg=NEGRO, highlightthickness=0)
        cv.pack(side="left")
        der = tk.Frame(fila, bg=NEGRO); der.pack(side="left", fill="both", expand=True, padx=(18, 0))
        w["fase"] = etiqueta(der, "", 18, BLANCO, "bold"); w["fase"].pack(anchor="w", pady=(10, 0))
        w["sub"] = etiqueta(der, "", 10, GRIS); w["sub"].pack(anchor="w")
        w["modelo"] = etiqueta(der, "", 10, ORO, wraplength=480, justify="left"); w["modelo"].pack(anchor="w", pady=(10, 0))
        w["ultimo"] = etiqueta(der, "", 9, GRIS); w["ultimo"].pack(anchor="w", pady=(2, 0))

        # Aviso de error (rojo) o de hito (dorado), oculto si no hay nada.
        w["aviso"] = tk.Frame(cuerpo, bg=NEGRO)
        w["aviso"].pack(fill="x", pady=(10, 0))
        w["aviso_txt"] = etiqueta(w["aviso"], "", 10, NEGRO, wraplength=520, justify="left", padx=12, pady=8)
        w["aviso_btn"] = boton(w["aviso"], T("diag"), copiar_diagnostico)

        # Números.
        nums = tk.Frame(cuerpo, bg=NEGRO); nums.pack(fill="x", pady=(12, 0))
        for i, k in enumerate(("today", "total", "checks", "nodes")):
            t = tarjeta(nums, padx=12, pady=10); t.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 8, 0))
            nums.columnconfigure(i, weight=1, uniform="n")
            w["n_" + k] = etiqueta(t, "–", 20, BLANCO, "bold"); w["n_" + k].pack(anchor="w")
            etiqueta(t, T(k), 9, GRIS, wraplength=135, justify="left").pack(anchor="w")

        # Último hallazgo público.
        h = tarjeta(cuerpo, padx=14, pady=10); h.pack(fill="x", pady=(12, 0))
        etiqueta(h, T("finding_title").upper(), 8, ORO_SUAVE, "bold").pack(anchor="w")
        etiqueta(h, T("finding"), 10, BLANCO, wraplength=640, justify="left").pack(anchor="w", pady=(2, 4))
        ver = etiqueta(h, T("see") + "  →", 10, ORO, cursor="hand2"); ver.pack(anchor="w")
        ver.bind("<Button-1>", lambda _e: webbrowser.open(HALLAZGO_URL))

        # Invitación: pedir el código una vez; después, enseñar el propio para compartirlo.
        inv = w["inv"] = tarjeta(cuerpo, padx=14, pady=10); inv.pack(fill="x", pady=(12, 0))
        w["inv_pedir"] = tk.Frame(inv, bg=PANEL)
        etiqueta(w["inv_pedir"], T("invited_q"), 10, BLANCO).pack(anchor="w")
        fila_inv = tk.Frame(w["inv_pedir"], bg=PANEL); fila_inv.pack(fill="x", pady=(6, 0))
        w["inv_entrada"] = tk.Entry(fila_inv, width=18, bg=NEGRO, fg=BLANCO, insertbackground=ORO, relief="flat",
                                    font=F(11), highlightthickness=1, highlightbackground=BORDE, highlightcolor=ORO)
        w["inv_entrada"].pack(side="left", ipady=4)
        boton(fila_inv, T("save"), guardar_invitacion, primario=True).pack(side="left", padx=(8, 0))
        boton(fila_inv, T("skip"), saltar_invitacion).pack(side="left", padx=(8, 0))
        w["inv_msg"] = etiqueta(w["inv_pedir"], "", 9, GRIS, wraplength=640, justify="left")
        w["inv_msg"].pack(anchor="w", pady=(4, 0))
        w["inv_mio"] = tk.Frame(inv, bg=PANEL)
        etiqueta(w["inv_mio"], T("your_code"), 10, GRIS).pack(side="left")
        w["codigo"] = etiqueta(w["inv_mio"], "…", 13, ORO, "bold"); w["codigo"].pack(side="left", padx=(10, 10))
        w["copiar"] = boton(w["inv_mio"], T("copy"), copiar_codigo); w["copiar"].pack(side="left")
        w["inv_dicho"] = etiqueta(w["inv_mio"], "", 9, GRIS); w["inv_dicho"].pack(side="right")

        # Botones y pie.
        bot = tk.Frame(cuerpo, bg=NEGRO); bot.pack(fill="x", pady=(14, 0))
        w["pausa"] = boton(bot, "", pausar, primario=True); w["pausa"].pack(side="left")
        boton(bot, T("settings"), abrir_ajustes).pack(side="left", padx=(8, 0))
        boton(bot, T("details"), abrir_detalles).pack(side="left", padx=(8, 0))
        etiqueta(cuerpo, T("footer"), 9, GRIS).pack(anchor="w", side="bottom")
        refrescar(animar=False)

    # ---- acciones
    def cambiar_idioma():
        poner_ajuste(idioma="es" if ajustes()["idioma"] == "en" else "en")
        construir()

    def pausar():
        if PAUSA.exists():
            PAUSA.unlink(missing_ok=True); (DATA / "ya").write_text("1"); lanzar_fondo()
        else:
            DATA.mkdir(parents=True, exist_ok=True); PAUSA.write_text(ahora())
        refrescar(animar=False)

    def al_portapapeles(texto: str):
        r.clipboard_clear(); r.clipboard_append(texto); r.update()

    def copiar_codigo():
        clave = leer_estado().get("clave", "")
        if clave:
            al_portapapeles(clave[:8]); st["copiado"] = time.time() + 2

    def copiar_diagnostico():
        al_portapapeles(diagnostico())
        st["aviso"], st["aviso_hasta"] = T("diag_done"), time.time() + 6

    def guardar_invitacion():
        w = st["w"]
        codigo = "".join(c for c in w["inv_entrada"].get() if c.isalnum() or c in "_-").lower()
        if len(codigo) < 8:
            w["inv_msg"].config(text=T("invited_bad"), fg=ROJO); return
        if not leer_estado().get("clave"):
            w["inv_msg"].config(text=T("sub_preparing") + "…", fg=GRIS); return
        w["inv_msg"].config(text="…", fg=GRIS)

        def trabajo():
            try:
                res = py(C / "nint_enlace.py", "--config", CONF, "--url", URL, "invitado", "--por", codigo, timeout=120)
                salida = (res.stdout or "").strip()
            except Exception as exc:
                res, salida = None, str(exc)
            if res is not None and res.returncode == 0:
                try:
                    poner_estado(invitacion=json.loads(salida.splitlines()[-1]))
                except (ValueError, IndexError):
                    poner_estado(invitacion={"estado": "pendiente", "invitador": codigo})
                msg, color = T("invited_ok").format(c=codigo[:8]), VERDE
            elif "varios" in salida:
                msg, color = T("invited_many"), ROJO
            elif "ningún nodo" in salida or "no hay" in salida:
                msg, color = T("invited_bad"), ROJO
            else:
                msg, color = T("invited_net"), ROJO
                log(f"invitación sin guardar: {salida[-200:]}")
            r.after(0, lambda: (st["w"]["inv_msg"].config(text=msg, fg=color), refrescar(animar=False)))
        threading.Thread(target=trabajo, daemon=True).start()

    def saltar_invitacion():
        poner_estado(invitacion={"estado": "nadie"}); refrescar(animar=False)

    def abrir_ajustes():
        v = tk.Toplevel(r, bg=NEGRO, padx=20, pady=16); v.title("NINT · " + T("settings")); v.resizable(False, False)
        var = tk.BooleanVar(value=bool(ajustes().get("solo_enchufado")))
        tk.Checkbutton(v, text=T("only_plugged"), variable=var, bg=NEGRO, fg=BLANCO, selectcolor=PANEL,
                       activebackground=NEGRO, activeforeground=BLANCO, font=F(10),
                       command=lambda: poner_ajuste(solo_enchufado=var.get())).pack(anchor="w")
        etiqueta(v, T("battery_note").format(p=BATERIA_MIN), 9, GRIS).pack(anchor="w", pady=(6, 0))

    def abrir_detalles():
        v = tk.Toplevel(r, bg=NEGRO, padx=20, pady=16); v.title("NINT · " + T("details")); v.resizable(False, False)
        e = leer_estado()
        for k, val in ((T("key"), e.get("clave", "…")), (T("network"), T(e.get("alta") or "unknown")),
                       (T("version"), VERSION)):
            etiqueta(v, k, 9, GRIS).pack(anchor="w", pady=(6, 0))
            t = tk.Entry(v, width=70, bg=PANEL, fg=BLANCO, relief="flat", font=F(9), readonlybackground=PANEL)
            t.insert(0, val); t.config(state="readonly"); t.pack(anchor="w", ipady=3)
        f = tk.Frame(v, bg=NEGRO); f.pack(anchor="w", pady=(12, 0))

        def abrir_registro():
            LOG.parent.mkdir(parents=True, exist_ok=True); LOG.touch()
            if os.name == "nt":
                os.startfile(str(LOG))                  # noqa: solo Windows
        boton(f, T("log"), abrir_registro).pack(side="left")
        boton(f, T("diag"), copiar_diagnostico).pack(side="left", padx=(8, 0))

    # ---- refresco
    def dibujar_anillo(fase: str):
        cv = st["w"]["anillo"]; cv.delete("all")
        color = {"paused": GRIS, "paused_battery": GRIS, "error": ROJO}.get(fase, ORO)
        cx = cy = 66; rr = 48; t = 6
        gira = fase in ("working", "downloading", "starting", "preparing")
        a = st["angulo"] if gira else 90.0
        cv.create_arc(cx - rr, cy - rr, cx + rr, cy + rr, start=a, extent=-316, style="arc", outline=color, width=t)
        import math
        for ang in (a, a - 316):
            x, y = cx + rr * math.cos(math.radians(ang)), cy - rr * math.sin(math.radians(ang))
            cv.create_oval(x - t / 2, y - t / 2, x + t / 2, y + t / 2, fill=color, outline=color)
        p = 9
        cv.create_oval(cx - p, cy - p, cx + p, cy + p, fill=color, outline=color)

    def refrescar(animar=False):
        w = st["w"]; e = leer_estado()
        fase = "paused" if PAUSA.exists() else (e.get("fase") or "preparing")
        if fase not in ("working", "waiting", "paused", "paused_battery", "starting", "downloading", "error"):
            fase = "preparing"                         # textos de versiones anteriores
        w["fase"].config(text=T(fase), fg=ROJO if fase == "error" else BLANCO)
        sub = T("sub_" + fase)
        if fase == "waiting":
            ult = a_local(e.get("ultimo_ciclo"))
            faltan = int(((ult + dt.timedelta(seconds=CADA)) - dt.datetime.now().astimezone()).total_seconds() // 60) if ult else -1
            sub = T("sub_waiting").format(m=faltan) if faltan > 0 else T("sub_waiting_now")
        elif fase == "starting":
            h = a_local(e.get("hasta"))
            sub = sub.format(h=h.strftime("%H:%M") if h else "…")
        w["sub"].config(text=sub)
        mods = st.setdefault("mods", [modelo_legible(n) for n in modelos_auditados()])
        w["modelo"].config(text=(T("testing") + ": " + "; ".join(
            f"{t}, {T('by')} {emp}" if emp else t for t, emp in mods)) if mods else "")
        ult = a_local(e.get("ultimo_ciclo"))
        w["ultimo"].config(text=T("last_run").format(h=fecha_corta(ult, ajustes()["idioma"])) if ult else T("never"))
        for k, campo in (("today", "pruebas_hoy"), ("total", "pruebas_total"), ("checks", "revisiones"), ("nodes", "nodos_red")):
            v = e.get(campo)
            w["n_" + k].config(text=f"{v:,}".replace(",", " ") if isinstance(v, int) else "–")
        # Aviso: error > mensaje pasajero > hito nuevo de la red.
        texto, fondo_av, con_boton = "", None, False
        if fase == "error":
            texto, fondo_av, con_boton = T("err_" + (e.get("error") or "other")), ROJO, True
        elif st["aviso"] and time.time() < st["aviso_hasta"]:
            texto, fondo_av = st["aviso"], ORO
        else:
            n = e.get("nodos_red") or 0
            hito = max((h for h in HITOS if n >= h), default=0)
            if hito and hito > ajustes().get("hito_visto", 0):
                texto, fondo_av = "✦  " + T("milestone").format(n=hito), ORO
                if time.time() > st.get("hito_desde", 0) + 60 and st.get("hito_desde"):
                    poner_ajuste(hito_visto=hito); st["hito_desde"] = 0
                elif not st.get("hito_desde"):
                    st["hito_desde"] = time.time()
        if texto:
            w["aviso"].config(bg=fondo_av); w["aviso_txt"].config(text=texto, bg=fondo_av)
            w["aviso_txt"].pack(side="left", fill="x", expand=True)
            if con_boton:
                w["aviso_btn"].pack(side="right", padx=8, pady=6)
            else:
                w["aviso_btn"].pack_forget()
        else:
            w["aviso"].config(bg=NEGRO); w["aviso_txt"].pack_forget(); w["aviso_btn"].pack_forget()
        # Invitación.
        inv = e.get("invitacion") or {}
        if inv.get("estado") in ("hecho", "pendiente", "nadie"):
            w["inv_pedir"].pack_forget(); w["inv_mio"].pack(fill="x")
            dicho = inv.get("invitador")
            w["inv_dicho"].config(text=T("invited_by").format(c=dicho[:8]) if dicho else "")
        else:
            w["inv_mio"].pack_forget(); w["inv_pedir"].pack(fill="x")
        clave = e.get("clave", "")
        w["codigo"].config(text=clave[:8] if clave else "…")
        w["copiar"].config(text=T("copied") if time.time() < st["copiado"] else T("copy"))
        w["pausa"].config(text=T("resume") if PAUSA.exists() else T("pause"))
        st["fase"] = fase
        dibujar_anillo(fase)

    def latido():
        """Refresco completo una vez por segundo; entre medias solo gira el anillo (si está trabajando)."""
        try:
            if time.time() - st.get("ult_refresco", 0) >= 1:
                refrescar(animar=False); st["ult_refresco"] = time.time()
            if st.get("fase") in ("working", "downloading", "starting", "preparing"):
                st["angulo"] = (st["angulo"] - 4) % 360
                dibujar_anillo(st["fase"])
        except Exception as exc:                        # la ventana no se cae por un dato raro
            log(f"ventana: {type(exc).__name__}: {exc}")
        r.after(50 if st.get("fase") in ("working", "downloading", "starting", "preparing") else 500, latido)

    construir()
    r.after(1000, latido)
    r.mainloop()


if __name__ == "__main__":
    fondo() if "--fondo" in sys.argv[1:] else ventana()
