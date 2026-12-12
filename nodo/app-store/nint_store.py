"""NINT para la Microsoft Store (Windows 10/11, 64 bits). Versión 0.1.9.

Dos modos del mismo programa, los dos sin consola:
  pythonw -m nint_store           ventana: estado del nodo, números, invitación, pausa y ajustes
  pythonw -m nint_store --fondo   trabajo en segundo plano: lo arranca Windows al iniciar sesión
                                  (tarea de inicio del paquete) o la propia ventana si no está vivo

Normas de la tienda que se respetan:
  - el código del nodo va dentro del paquete y solo cambia con una versión nueva de la tienda: la app
    no baja ni ejecuta código del servidor de la red (desde la 0.1.8; la 0.1.5-0.1.7 sí lo hacían). En cada
    ciclo, la copia de trabajo (DATA/codigo) se rehace igual a la del paquete;
  - de la red solo llegan datos: la lista de modelos (aceptada solo si va firmada con la llave de código
    de NINT, que no está en el servidor), las pruebas y las épocas que se comprueban;
  - no baja ni ejecuta otros programas: el motor del modelo (Ollama) viene en el paquete y la red solo
    le manda datos (el modelo, fijado por su sha256);
  - no tiene cartera, no habla de recompensas ni maneja dinero: pone a prueba modelos de IA abiertos,
    revisa el trabajo de otros nodos y lo firma con la clave del nodo, que no sale de este equipo.

Novedades de la 0.1.2: ventana nueva (inglés por defecto, botón ES), código de invitación, errores
claros con «copiar diagnóstico», como máximo medio procesador, pausa con batería baja (o solo
enchufado, si se elige), espera al azar antes de la primera descarga del modelo y horas locales.

Novedades de la 0.1.7: tarjeta gráfica (Vulkan: NVIDIA, AMD e Intel) para el motor, con vuelta sola al
procesador si la tarjeta da error en este equipo; y «prestar memoria a la red»: el trozo oficial de llama.cpp viene
en el paquete (carpeta trozo) y nint_presta lo usa solo cuando la red se lo pide a este equipo.

Novedades de la 0.1.8: se acabó la puesta al día del código desde el servidor (solo la tienda cambia el
programa); el firmante del comité también usa solo el código del paquete; «prestar memoria» sigue encendido
por defecto, pero ahora la ventana lo avisa una vez a la vista, con un botón para apagarlo.

Novedades de la 0.1.9: modelo partido «por trozos» (nint_trozos.py en el paquete): al prestar memoria o dirigir,
este equipo baja de Hugging Face solo las capas que le tocan, no el modelo entero. La ventana no cambia.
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
C_PAQUETE = APP / "nodo"                               # código del nodo que trae el paquete
PY = PAQ / "python" / "python.exe"
PYW = PAQ / "python" / "pythonw.exe"
OLLAMA = PAQ / "motor" / "ollama.exe"
ICONO = PAQ / "assets" / "icono-ventana.png"
DATA = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "NINT-Store"
CONF = DATA / "nodo.json"
DATOS = DATA / "datos"
C = DATA / "codigo"                                     # copia de trabajo del código del paquete (igual que él)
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
FIRMA = DATA / "firmante"                               # firmante del comité (0.1.4): su llave y sus épocas
FIRMA_COD = FIRMA / "codigo"                            # su código: copia del paquete (0.1.8: no se pone al día sola)
FIRMA_CADA = 10 * 60
RAM_MIN_NODO = 6                                        # GB: por debajo, "solo firmante" (no baja el modelo)
FIRMA_CODIGO = ("nint_epoca.py", "nint_sorteo.py", "nint_emision.py", "nint_escalada.py", "nint_tesoreria.py",
                "nint_clientes.py", "nint_generador.py", "nint_generador_ia.py", "nint_nodo.py", "nint_policy_v2.py",
                "nint_firmante.py", "nint_firmante_red.py", "modelos.json")
CPU_MAX = 50                                           # % del procesador como máximo (todo el trabajo)
BATERIA_MIN = 40                                       # sin cargador y por debajo de esto: pausa
DISCO_MIN = 3 * 1024 ** 3                              # libre necesario para bajar el primer modelo
ESPERA_MAX = 10 * 60                                   # espera al azar antes de la primera descarga
HALLAZGO_URL = "https://nint.ch/finding"


# --- Hallazgos en vivo (GET /v1/hallazgos del buzón; ver nint_hallazgos.py) ----------------------------
HALLAZGOS_CADA = 3600                 # s entre consultas (la lista cambia como mucho una vez por época)
_LCID = {0x09: "en", 0x0A: "es", 0x04: "zh", 0x0C: "fr", 0x07: "de", 0x01: "ar", 0x19: "ru", 0x39: "hi"}


def idioma_nodo(defecto: str, dir_nodo=None) -> str:
    """Idioma del nodo en ISO de 2 letras: el de nodo.json si lo tiene; si no, el del sistema; si no, defecto."""
    import json, locale, subprocess, sys
    try:
        if dir_nodo:
            from pathlib import Path
            i = json.loads((Path(dir_nodo) / "nodo.json").read_text()).get("idioma")
            if isinstance(i, str) and len(i) >= 2:
                return i[:2].lower()
    except Exception:
        pass
    try:
        if os.name == "nt":
            import ctypes
            return _LCID.get(ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF, defecto)
        if sys.platform == "darwin":
            r = subprocess.run(["defaults", "read", "-g", "AppleLanguages"], capture_output=True, text=True, timeout=5)
            primero = next((l.strip(' ",()') for l in r.stdout.splitlines() if l.strip(' ",()')), "")
            if primero:
                return primero[:2].lower()
        loc = (locale.getlocale()[0] or os.environ.get("LANG") or "")[:2].lower()
        return loc if len(loc) == 2 and loc.isalpha() and loc != "c" else defecto
    except Exception:
        return defecto


def hallazgo_para(datos: dict, idioma: str, idioma_app: str):
    """(texto, enlace) del hallazgo más relevante en el idioma del nodo (si está en el catálogo; si no, el
    de la app, y si no, inglés), o None. Primero lo que comprobó la red; si aún no hay, el estudio destacado."""
    if not isinstance(datos, dict):
        return None
    cat = datos.get("idiomas") or ["en", "es"]
    L = idioma if idioma in cat else idioma_app
    t = lambda d: (d or {}).get(L) or (d or {}).get("en") or ""            # noqa: E731
    for x in (datos.get("hallazgos") or []) + (datos.get("destacados") or []):
        titulo = t(x.get("titulo"))
        if not titulo:
            continue
        if x.get("cifra"):
            titulo = f"{titulo.rstrip('.。')} ({t(x.get('cifra'))} {t(x.get('cifra_nota'))})."
        return titulo, x.get("enlace") or "https://nint.ch/" + ("es/" if L == "es" else "") + "#vivos"
    return None
HITOS = (5, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10000)
SIN_VENTANA = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
ENV = dict(os.environ, OLLAMA_HOST="127.0.0.1:11436", OLLAMA_MODELS=str(DATA / "modelos"),
           OLLAMA_KEEP_ALIVE="5m", PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")
TROZO = PAQ / "trozo"                                  # llama.cpp oficial b12977 (0.1.7): prestar memoria
RPC_EXE = TROZO / "ggml-rpc-server.exe"
LLAMA_EXE = TROZO / "llama-server.exe"
GPU_OFF = DATA / "gpu-desactivada"                     # Vulkan falló en este equipo: el motor va con el procesador
GPU_FALLOS_MAX = 3                                     # ciclos seguidos con error del nodo, con tarjeta, antes de apagarla
MOTOR_PID = DATA / "motor.pid"                         # el Ollama que arrancó esta app (nunca se toca otro)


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


def idioma_sistema() -> str:
    """Idioma del ordenador: "es" si Windows (o el sistema) está en español; si no, "en"."""
    try:
        if os.name == "nt":
            import ctypes
            return "es" if (ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF) == 0x0A else "en"
        import locale
        loc = (locale.getlocale()[0] or os.environ.get("LC_ALL") or os.environ.get("LC_MESSAGES")
               or os.environ.get("LANG") or "")
        return "es" if loc.lower().startswith("es") else "en"
    except Exception:
        return "en"


def ajustes() -> dict:
    a = {"idioma": idioma_sistema(), "solo_enchufado": False}
    a.update(leer_json(AJUSTES, {}))   # lo que eligió la persona (botón ES/EN) manda
    if a.get("idioma") not in ("es", "en"):
        a["idioma"] = idioma_sistema()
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

MODELOS = DATA / "modelos.json"                         # lista de modelos de la red, filtrada por la memoria del equipo


def cabe(m: dict) -> bool:
    """¿Cabe este modelo en el equipo? 'min_ram_gb' en modelos.json (0 si falta). Se redondea la memoria
    total, porque Windows enseña 7,7 GB en un equipo de 8."""
    return round(ram_total_gb()) >= float(m.get("min_ram_gb") or 0)


def sumas_firmadas() -> dict:
    """Huellas del buzón solo si SHA256SUMS va firmado con la llave de código de NINT (nint_codigo_firmado.py,
    dentro del paquete, con la llave pública escrita). Un servidor tomado no puede fabricar esa firma."""
    if str(C_PAQUETE) not in sys.path:
        sys.path.insert(0, str(C_PAQUETE))
    import nint_codigo_firmado as F
    return F.bajar_sumas_firmadas(URL, DATA / "codigo-serie")


def poner_al_dia_modelos():
    """La lista de modelos se baja del buzón como DATO (no es código: nombres de modelos abiertos y la huella de
    sus pesos), solo si SHA256SUMS va firmado con la llave de código de NINT, y se guarda solo con los que caben
    en este equipo. Sin red, sin firma o con huella distinta se usa la última buena o la del paquete."""
    lista = None
    try:
        sumas = sumas_firmadas()
        datos = urllib.request.urlopen(URL + "/archivos/modelos.json", timeout=30).read()
        import hashlib
        if hashlib.sha256(datos).hexdigest() == sumas.get("modelos.json"):
            lista = json.loads(datos)
    except Exception as exc:
        log(f"lista de modelos sin cambios: {type(exc).__name__}: {exc}")
    if lista is None:
        if MODELOS.exists():
            return
        lista = json.loads((C_PAQUETE / "modelos.json").read_text(encoding="utf-8"))
    lista["modelos"] = [m for m in lista.get("modelos", []) if cabe(m)]
    tmp = MODELOS.with_suffix(".nuevo"); tmp.write_text(json.dumps(lista, indent=1), encoding="utf-8"); tmp.replace(MODELOS)


def lista_modelos() -> list:
    f = MODELOS if MODELOS.exists() else C_PAQUETE / "modelos.json"
    return [m for m in json.loads(f.read_text(encoding="utf-8"))["modelos"] if cabe(m)]


def preparar_codigo():
    """El código del nodo es SIEMPRE el del paquete (0.1.8). DATA/codigo es solo su copia de trabajo: en cada
    llamada se rehace igual a la del paquete (se pisan los ficheros distintos y se quitan los nint_*.py que no
    están en él, p. ej. los que bajaban la 0.1.5-0.1.7 del servidor)."""
    import hashlib
    C.mkdir(parents=True, exist_ok=True)
    del_paquete = {f.name for f in C_PAQUETE.iterdir() if f.is_file()}
    cambiados = []
    for n in sorted(del_paquete):
        a, b = C_PAQUETE / n, C / n
        if not b.exists() or hashlib.sha256(a.read_bytes()).hexdigest() != hashlib.sha256(b.read_bytes()).hexdigest():
            tmp = C / (n + ".nuevo"); shutil.copy2(a, tmp); tmp.replace(b); cambiados.append(n)
    for f in C.iterdir():
        if f.is_file() and f.name not in del_paquete and (f.suffix in (".py", ".nuevo") or f.name == "SHA256SUMS"):
            f.unlink(missing_ok=True); cambiados.append("-" + f.name)
    (C / ".app").write_text(VERSION)
    if leer_estado().get("codigo_paquete") != VERSION:
        log(f"código del nodo = el del paquete {VERSION} ({len(cambiados)} ficheros puestos igual)")
        poner_estado(codigo_paquete=VERSION)


def ram_total_gb() -> float:
    try:
        import ctypes

        class MEM(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong)] + \
                       [(n, ctypes.c_ulonglong) for n in ("tot", "avail", "pf", "apf", "virt", "avirt", "ext")]
        m = MEM(); m.dwLength = ctypes.sizeof(MEM)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
        return m.tot / 1024 ** 3
    except Exception:
        return 99.0


def solo_firmante() -> bool:
    """Equipo con poca memoria (p. ej. 4 GB) y llave de firma: firma épocas pero no baja ni corre el modelo."""
    return (FIRMA / "clave.pem").exists() and ram_total_gb() < RAM_MIN_NODO


def llaves_firmante_viejas() -> list:
    """Dónde puede estar la llave del firmante instalado con PowerShell (instalar-firmante.ps1 la deja en
    %LOCALAPPDATA%\\NINT-firmante\\clave.pem). Si aquel Python era el de la Microsoft Store, Windows guardó sus
    ficheros en ...\\Packages\\PythonSoftwareFoundation.Python.*\\LocalCache\\Local\\NINT-firmante. Se mira también
    con %USERPROFILE% (por si LOCALAPPDATA apunta a otro sitio) y en datos\\."""
    bases = []
    for b in (os.environ.get("LOCALAPPDATA"), os.environ.get("USERPROFILE") and str(Path(os.environ["USERPROFILE"]) / "AppData" / "Local"),
              str(Path.home() / "AppData" / "Local")):
        if b and Path(b) not in bases:
            bases.append(Path(b))
    sitios = []
    for b in bases:
        sitios += [b / "NINT-firmante", b / "NINT-firmante" / "datos"]
        try:
            for paq in sorted(b.glob("Packages/PythonSoftwareFoundation.Python.*")):
                sitios += [paq / "LocalCache" / "Local" / "NINT-firmante", paq / "LocalCache" / "Local" / "NINT-firmante" / "datos"]
        except OSError:
            pass
    sitios.append(Path.home() / "NINT-firmante")
    vistos, out = set(), []
    for d in sitios:
        f = d / "clave.pem"
        try:
            if f.is_file() and str(f).lower() not in vistos:
                vistos.add(str(f).lower()); out.append(f)
        except OSError:
            pass
    return out


def clave_publica_de(pem: Path) -> str | None:
    """Clave pública (hex) de una llave, con el Python de la app (sin tocar la llave)."""
    try:
        r = py("-c", "import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); from nint_nodo import cargar_clave, publica; "
                     "print(publica(cargar_clave(Path(sys.argv[2]))))", C if (C / "nint_nodo.py").exists() else C_PAQUETE, pem, timeout=60)
        k = (r.stdout or "").strip().splitlines()[-1] if r.returncode == 0 and r.stdout else ""
        return k if len(k) == 64 else None
    except Exception:
        return None


_COMITE = {"hora": 0.0, "lista": None}


def comite() -> list | None:
    """Claves del comité según el red.json publicado (como hace el Mac 0.4); se pide como mucho cada hora."""
    if time.time() - _COMITE["hora"] > 3600 or _COMITE["lista"] is None:
        try:
            red = json.loads(urllib.request.urlopen(URL + "/archivos/red.json", timeout=30).read())
            _COMITE.update(hora=time.time(), lista=list(red.get("committee") or []))
        except Exception:
            local = leer_json(FIRMA / "red.json", None)
            if isinstance(local, dict):
                _COMITE["lista"] = list(local.get("committee") or [])
    return _COMITE["lista"]


def estado_firmante() -> dict:
    """Para el diagnóstico y el registro: si hay llave, su clave pública corta y si está en el comité."""
    if not (FIRMA / "clave.pem").exists():
        return {"llave": False, "buscada": [str(f) for f in llaves_firmante_viejas()] or "ninguna encontrada"}
    pub = leer_estado().get("firmante_pub") or clave_publica_de(FIRMA / "clave.pem")
    if pub and not leer_estado().get("firmante_pub"):
        poner_estado(firmante_pub=pub)
    c = comite()
    return {"llave": True, "clave": (pub or "?")[:16], "en_comite": None if c is None or not pub else pub in c}


def migrar_firmante_viejo():
    """0.1.4: si había un firmante instalado con PowerShell (instalar-firmante.ps1), la app se queda con
    SU llave de firma (la misma que está en el comité) y desactiva la tarea vieja 'NINT firmante' (no la
    borra: si algo fallase, se puede volver a activar). 0.1.7: se busca en más sitios (llaves_firmante_viejas)
    y, si hay varias, se prefiere la que está en el comité."""
    if (FIRMA / "clave.pem").exists():
        return
    llaves = llaves_firmante_viejas()
    if not llaves:
        return
    c = comite() or []
    elegida = next((f for f in llaves if clave_publica_de(f) in c), llaves[0])
    FIRMA.mkdir(parents=True, exist_ok=True)
    if not (FIRMA / "clave.pem").exists():
        shutil.copy2(elegida, FIRMA / "clave.pem")
        log(f"llave de firma del firmante anterior (PowerShell) recuperada de {elegida}")
    try:
        r = subprocess.run(["schtasks", "/Change", "/TN", "NINT firmante", "/Disable"], creationflags=SIN_VENTANA,
                           capture_output=True, timeout=30)
        log(f"tarea vieja 'NINT firmante' desactivada: {'ok' if r.returncode == 0 else 'no (' + str(r.returncode) + ')'}")
    except Exception as ex:
        log(f"no se pudo desactivar la tarea vieja del firmante: {ex}")
    poner_estado(firmante_migrado=ahora())


def firmar_una_vez():
    """Un ciclo del firmante: épocas y firmas. Su código es el del paquete (0.1.8: se copia entero en cada
    ciclo y se le dice que no se ponga al día; antes se bajaba del servidor)."""
    FIRMA_COD.mkdir(parents=True, exist_ok=True)
    del_paquete = {f.name for f in C_PAQUETE.iterdir() if f.is_file()}
    for f in FIRMA_COD.iterdir():                       # lo que bajaban la 0.1.4-0.1.7 y ya no está en el paquete
        if f.is_file() and f.name not in del_paquete:
            f.unlink(missing_ok=True)
    for n in del_paquete:
        shutil.copy2(C_PAQUETE / n, FIRMA_COD / n)
    try:
        r = py(FIRMA_COD / "nint_firmante_red.py", "--dir", FIRMA, "--url", URL, "--log", FIRMA / "firmante.log",
               "--sin-actualizar-codigo", timeout=25 * 60)
        poner_estado(firmante_ultimo=ahora(), firmante_ok=(r.returncode == 0))
    except subprocess.TimeoutExpired:
        poner_estado(firmante_ultimo=ahora(), firmante_ok=False)
        log("firmante: ciclo demasiado largo, se corta y se reintenta")


def llave_del_nodo_al_firmante():
    """0.1.9: si la llave del NODO está en el comité y la del firmante no (o no hay firmante), el firmante usa
    la del nodo, como el Mac 0.6. Así firma cualquier equipo con la app de la tienda que entre en el comité,
    sin haber tenido nunca el firmante de PowerShell. La llave anterior se guarda al lado, no se borra."""
    c = comite()
    nodo = DATOS / "clave.pem"
    if not c or not nodo.exists():
        return
    actual = FIRMA / "clave.pem"
    if actual.exists() and (leer_estado().get("firmante_pub") or clave_publica_de(actual)) in c:
        return
    pub_nodo = leer_estado().get("nodo_pub") or clave_publica_de(nodo)
    if not pub_nodo:
        return
    if not leer_estado().get("nodo_pub"):
        poner_estado(nodo_pub=pub_nodo)
    if pub_nodo not in c:
        return
    FIRMA.mkdir(parents=True, exist_ok=True)
    if actual.exists():
        actual.replace(FIRMA / f"clave-anterior-{int(time.time())}.pem")
    shutil.copy2(nodo, actual)
    poner_estado(firmante_pub=pub_nodo)
    log(f"firmante: firma con la llave del nodo ({pub_nodo[:16]}), que está en el comité")


def hilo_firmante():
    avisado = False
    while True:
        try:
            llave_del_nodo_al_firmante()
        except Exception as exc:
            log(f"firmante: no se pudo comprobar la llave del nodo: {exc}")
        if (FIRMA / "clave.pem").exists():
            if not avisado:
                e = estado_firmante()
                log(f"firmante: llave {e.get('clave')} · en el comité: "
                    f"{ {True: 'sí', False: 'NO (sus firmas no cuentan)', None: 'no se pudo comprobar'}[e.get('en_comite')] }")
                avisado = True
            try:
                firmar_una_vez()
                if not leer_estado().get("firmante_ok"):
                    try:
                        ult = (FIRMA / "firmante.log").read_text(encoding="utf-8", errors="replace").strip().splitlines()[-1:]
                    except OSError:
                        ult = ["(sin firmante.log)"]
                    log(f"firmante: el ciclo falló: {ult[0][-300:] if ult else '?'}")
            except Exception as exc:
                log(f"firmante con error: {type(exc).__name__}: {exc}")
        elif not avisado:
            log("firmante: este equipo no tiene llave de firmante (ni de un firmante instalado antes con PowerShell)")
            avisado = True
        time.sleep(FIRMA_CADA)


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
    preparar_codigo()
    if sys.platform == "win32":
        migrar_nodo_viejo()
        migrar_firmante_viejo()
    cfg = leer_json(CONF, None) or {"nodo": "nuevo", "dir": "datos", "por_ciclo": 2, "verificar_por_ciclo": 4,
                                    "umbral": 1.2, "pares_archivo": "pares.json"}
    # El paquete cambia de carpeta con cada versión: las rutas al código se rehacen siempre.
    poner_al_dia_modelos()                              # deja DATA/modelos.json (filtrado por memoria)
    cfg.update({"casos": str(C / "casos.json"), "modelos": str(MODELOS), "ollama": OL,
                "sin_descargar_motores": True})
    # Prestar memoria (0.1.7): el trozo de llama.cpp que trae el paquete (la ruta cambia con cada versión).
    for k, f in (("rpc_exe", RPC_EXE), ("llama_exe", LLAMA_EXE)):
        if f.exists():
            cfg[k] = str(f)
        else:
            cfg.pop(k, None)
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


def gpu_activa() -> bool:
    return not GPU_OFF.exists()


def env_motor() -> dict:
    """Ollama con Vulkan salvo que ya haya fallado en este equipo. Sin tarjeta compatible, Ollama usa el
    procesador por su cuenta."""
    e = dict(ENV)
    e["OLLAMA_VULKAN"] = "1" if gpu_activa() else "0"
    return e


def es_nuestro_motor(pid: int) -> bool:
    """El pid guardado sigue siendo el ollama.exe de esta app (no otro proceso que heredó el número)."""
    if sys.platform != "win32":
        return pid > 0
    try:
        r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True, text=True,
                           creationflags=SIN_VENTANA, timeout=20)
        return str(OLLAMA.name).lower() in (r.stdout or "").lower()
    except Exception:
        return False


def parar_motor():
    """Apaga solo el Ollama que arrancó esta app (por su pid), para volver a arrancarlo de otra forma."""
    try:
        pid = int(MOTOR_PID.read_text().strip())
    except (OSError, ValueError):
        return
    if es_nuestro_motor(pid):
        try:
            if sys.platform == "win32":
                subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, creationflags=SIN_VENTANA)
            else:
                os.kill(pid, 15)
        except OSError:
            pass
        for _ in range(15):
            if not motor_vivo():
                break
            time.sleep(1)
    MOTOR_PID.unlink(missing_ok=True)


def desactivar_gpu(motivo: str):
    """La tarjeta gráfica dio error: desde ahora solo procesador (sin que el dueño haga nada)."""
    if GPU_OFF.exists():
        return
    DATA.mkdir(parents=True, exist_ok=True)
    GPU_OFF.write_text(f"{ahora()} {motivo}\n", encoding="utf-8")
    log(f"tarjeta gráfica desactivada, el motor sigue con el procesador: {motivo}")
    poner_estado(gpu_fallos=0)
    poner_acelerador("cpu")
    parar_motor()


def probar_gpu():
    """Una vez por versión: con la tarjeta activa, el primer modelo tiene que contestar. Si no, se apaga
    la tarjeta y el motor vuelve a arrancar con el procesador."""
    if not gpu_activa() or leer_estado().get("gpu_probada") == VERSION:
        return
    modelos = lista_modelos()
    if not modelos:
        return
    datos = json.dumps({"model": modelos[0]["nombre"], "prompt": "1+1=", "stream": False,
                        "options": {"num_predict": 1, "temperature": 0}}).encode()
    try:
        req = urllib.request.Request(OL + "/api/generate", data=datos, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=600) as r:
            json.loads(r.read().decode())
        poner_estado(gpu_probada=VERSION)
        poner_acelerador(medir_acelerador())
    except Exception as exc:
        desactivar_gpu(f"prueba del modelo con la tarjeta: {type(exc).__name__}: {str(exc)[:200]}")
        motor()


def medir_acelerador() -> str | None:
    """Lo que de verdad usa Ollama con el modelo cargado: "vulkan" si tiene parte en la tarjeta gráfica,
    "cpu" si no. None si no hay modelo cargado (no se sabe). Se guarda en nodo.json ("acelerador") para
    que el nodo declare su clase de equipo por lo que usa y no por lo que tiene instalado."""
    try:
        ps = json.loads(urllib.request.urlopen(OL + "/api/ps", timeout=10).read())
    except Exception:
        return None
    ms = ps.get("models") or []
    if not ms:
        return None
    return "vulkan" if gpu_activa() and any(int(m.get("size_vram") or 0) > 0 for m in ms) else "cpu"


def poner_acelerador(acel: str | None):
    if acel is None:
        return
    cfg = leer_json(CONF, None)
    if isinstance(cfg, dict) and cfg.get("acelerador") != acel:
        cfg["acelerador"] = acel; escribir_json(CONF, cfg)
        log(f"el motor usa: {acel}")
    poner_estado(acelerador=acel)


def ssh_sistema() -> str | None:
    p = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "OpenSSH" / "ssh.exe"
    return str(p) if p.exists() else None


def marcas_presta():
    """nint_presta mira estos ficheros en DATA: pausa, solo enchufado y no prestar."""
    try:
        DATA.mkdir(parents=True, exist_ok=True)
        a = ajustes()
        for f, si in ((DATA / "pausa", PAUSA.exists()), (DATA / "solo-enchufado", bool(a.get("solo_enchufado"))),
                      (DATA / "no-prestar", not a.get("prestar", True))):
            if si:
                f.touch()
            else:
                f.unlink(missing_ok=True)
    except OSError:
        pass


VIGIA_CADA = 60   # s: la orden de préstamo se mira cada minuto (consulta barata), no solo en el ciclo de 20 min
_vigia = {"hora": 0.0}


def vigia_presta():
    """Si la red publica una orden de préstamo para este equipo, que empiece en 1–2 minutos y no en el siguiente
    ciclo: nint_presta vigia pide presta.json con «sin cambios» (304) y solo entonces llama a revisar."""
    if time.time() - _vigia["hora"] < VIGIA_CADA or not (C / "nint_presta.py").exists() or not CONF.exists():
        return
    _vigia["hora"] = time.time()
    if not ajustes().get("prestar", True) or not RPC_EXE.exists():
        return
    try:
        r = py(C / "nint_presta.py", "vigia", "--config", CONF, timeout=90)
        if "revisado" in (r.stdout or ""):
            log("préstamo: la red cambió la orden; revisado al momento")
    except Exception:
        pass


def parar_presta():
    """Si este equipo está prestando memoria, se apaga ya (pausa, no prestar, solo firmante…)."""
    if (C / "nint_presta.py").exists() and CONF.exists():
        try:
            py(C / "nint_presta.py", "parar", "--config", CONF, timeout=60)
        except Exception:
            pass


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
            p = subprocess.Popen([str(OLLAMA), "serve"], env=env_motor(), cwd=DATA,
                                 creationflags=SIN_VENTANA | getattr(subprocess, "DETACHED_PROCESS", 0),
                                 stdout=salida, stderr=subprocess.STDOUT)
        MOTOR_PID.write_text(str(p.pid))
        for _ in range(45):
            if motor_vivo():
                break
            if p.poll() is not None:
                break                                   # se cerró solo: no hace falta esperar más
            time.sleep(2)
        if not motor_vivo():
            if gpu_activa():
                desactivar_gpu("el motor no arrancó con la tarjeta gráfica")
                return motor()                          # una vez más, ya solo con el procesador
            raise Fallo("engine", "el motor no respondió en 90 s (ver motor.log)")
    poner_al_dia_modelos()
    for m in lista_modelos():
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


def nodos_semana(n: int, nuevos_7d=None) -> int | None:
    """Nodos que entraron en los últimos 7 días. Si el buzón lo da (/v1/red "nuevos_7d"), ese; si no,
    se compara con lo que esta app vio hace 7 días (historial propio, un dato por hora)."""
    if isinstance(nuevos_7d, int):
        return nuevos_7d
    p = DATA / "red-historial.json"
    h = leer_json(p, [])
    t = time.time()
    if not h or t - h[-1][0] >= 3600:
        h.append([t, n])
    h = [x for x in h if t - x[0] <= 8 * 86400][-24 * 8:]
    escribir_json(p, h)
    viejo = next((x for x in h if t - x[0] <= 7 * 86400), None)
    if not viejo or t - viejo[0] < 86400:               # menos de un día de historia: todavía no se dice
        return None
    return max(0, n - viejo[1])


def aplicar_trabajo(red: dict):
    """Cuánto trabajo hace el nodo en cada ciclo lo puede fijar la red (/v1/red "trabajo": {"por_ciclo",
    "verificar_por_ciclo"}), sin sacar otra versión de la app. Sin ese dato se queda lo que había."""
    t = red.get("trabajo") if isinstance(red, dict) else None
    if not isinstance(t, dict):
        return
    cfg = leer_json(CONF, None)
    if not isinstance(cfg, dict):
        return
    cambio = {}
    for k in ("por_ciclo", "verificar_por_ciclo"):
        v = t.get(k)
        if isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 100 and cfg.get(k) != v:
            cambio[k] = v
    if cambio:
        cfg.update(cambio); escribir_json(CONF, cfg)
        log(f"trabajo por ciclo según la red: {cambio}")


def red_semana() -> dict:
    """Nodos de la red según el buzón (/v1/red) y cuántos entraron esta semana; nada si no responde."""
    try:
        red = json.loads(urllib.request.urlopen(URL + "/v1/red", timeout=30).read())
        n = len(red.get("nodos") or {})
    except Exception:
        return {}
    try:
        aplicar_trabajo(red)
    except Exception as exc:
        log(f"trabajo por ciclo: {type(exc).__name__}: {exc}")
    return {"nodos_red": n, "nodos_semana": nodos_semana(n, red.get("nuevos_7d"))} if n else {}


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


AVISO_VOTO = {"en": "There is a new vote in NINT: {t}", "es": "Hay una votación nueva en NINT: {t}"}


def notificar(titulo: str, texto: str) -> bool:
    """Notificación del sistema de Windows (no es una ventana): un toast con la identidad del paquete
    (PFN!NINT). Al pulsarla, Windows abre la app, y la app abre Votar (estado «abrir_votar»)."""
    if os.name != "nt":
        return False
    import ctypes
    n = ctypes.c_uint32(0)
    k = ctypes.windll.kernel32
    if k.GetCurrentPackageFamilyName(ctypes.byref(n), None) != 122 or not n.value:   # 122 = búfer corto
        return False
    b = ctypes.create_unicode_buffer(n.value)
    if k.GetCurrentPackageFamilyName(ctypes.byref(n), b) != 0:
        return False
    esc = lambda t: (t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                     .replace('"', "&quot;").replace("'", "''"))
    ps = ("[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null;"
          "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] > $null;"
          "$x = New-Object Windows.Data.Xml.Dom.XmlDocument;"
          f"$x.LoadXml('<toast><visual><binding template=\"ToastGeneric\"><text>{esc(titulo)}</text><text>{esc(texto)}</text></binding></visual></toast>');"
          f"[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{b.value}!NINT').Show("
          "[Windows.UI.Notifications.ToastNotification]::new($x))")
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", ps],
                       creationflags=SIN_VENTANA, capture_output=True, timeout=60)
    return r.returncode == 0


def avisar_votaciones():
    """Una sola vez por votación nueva: si no ha votado ni delega, notificación del sistema con su título."""
    r = py(C / "nint_app.py", "--config", CONF, "--url", URL, "votaciones", timeout=120)
    d = json.loads((r.stdout or "").strip().splitlines()[-1])
    if d.get("error") or d.get("mi_delegado"):
        return
    e = leer_estado(); avisadas = list(e.get("votos_avisados") or [])
    idioma = ajustes()["idioma"]
    for x in d.get("votaciones") or []:
        if x.get("id") in avisadas or x.get("mi_voto") is not None:
            continue
        titulo = x.get("titulo_es" if idioma == "es" else "titulo_en") or x.get("id", "")
        if notificar("NINT", AVISO_VOTO[idioma].format(t=titulo)):
            log(f"aviso de votación nueva: {x.get('id')}")
        avisadas.append(x.get("id"))
        poner_estado(votos_avisados=avisadas[-200:], abrir_votar=True)


def ciclo():
    if (DATOS / "trasladado.json").exists():           # el nodo funciona ahora en otro equipo (Copia y traspaso)
        parar_presta()
        poner_estado(fase="moved", ultimo_ciclo=ahora())
        return
    poner_estado(fase="working", inicio_ciclo=ahora())
    preparar_codigo()
    if not leer_estado().get("clave") or not leer_estado().get("alta_pedida"):
        if not preparar():
            raise Fallo("prepare", "no se pudo crear la clave o pedir el alta")
    motor()
    probar_gpu()
    poner_estado(fase="working")
    red_ok = True
    with LOG.open("a", encoding="utf-8") as f:
        for args in (("nint_enlace.py", "--url", URL, "sincronizar"), ("nint_nodo.py", "ciclo"),
                     ("nint_enlace.py", "--url", URL, "sincronizar")):
            r = py(C / args[0], "--config", CONF, *args[1:], salida=f)
            if args[0] == "nint_nodo.py" and gpu_activa():   # ¿la tarjeta gráfica da errores aquí?
                n = 0 if r.returncode == 0 else int(leer_estado().get("gpu_fallos") or 0) + 1
                poner_estado(gpu_fallos=n)
                if n >= GPU_FALLOS_MAX:
                    desactivar_gpu(f"{n} ciclos seguidos con error usando la tarjeta gráfica")
            if r.returncode != 0:
                log(f"paso con error: {args[0]} {args[-1]}")
                if args[0] == "nint_enlace.py":
                    red_ok = False
    poner_acelerador(medir_acelerador())                 # el modelo sigue cargado unos minutos tras el ciclo
    alta = estado_alta()
    poner_estado(alta=alta, ultimo_ciclo=ahora())
    poner_estado(**numeros())
    poner_estado(**red_semana())
    estado_invitacion()
    if alta == "approved" and (leer_estado().get("fundador_dia") != ahora()[:13]):
        r = py(C / "nint_app.py", "--config", CONF, "--url", URL, "fundador", timeout=120)
        try:
            f = json.loads((r.stdout or "").strip().splitlines()[-1])
            if f.get("orden"):
                poner_estado(fundador=f, fundador_dia=ahora()[:13])
        except (ValueError, IndexError):
            pass
    if alta == "approved":
        try:
            avisar_votaciones()
        except Exception as exc:
            log(f"aviso de votaciones: {type(exc).__name__}: {exc}")
    if not red_ok and alta == "offline":
        raise Fallo("network", "no se pudo hablar con la red")
    poner_estado(fase="waiting", error=None, error_detalle=None)


def fondo():
    try:
        unico = socket.socket(); unico.bind(("127.0.0.1", PUERTO_UNICO)); unico.listen(8)
    except OSError:
        return                                          # ya hay uno trabajando

    def atender():                                      # la ventana pregunta "¿hay fondo?": se contesta y se cierra
        while True:
            try:
                c, _ = unico.accept(); c.close()
            except OSError:
                time.sleep(1)
    threading.Thread(target=atender, daemon=True).start()
    tope = limitar_cpu()
    log(f"NINT {VERSION} en marcha (tope de procesador {CPU_MAX} %: {'sí' if tope else 'no disponible'})")
    log(f"tarjeta gráfica: {'activa (Vulkan)' if gpu_activa() else 'desactivada (solo procesador)'}; "
        f"prestar memoria: {'sí' if ajustes().get('prestar', True) else 'no'}"
        + ("" if not RPC_EXE.exists() or ssh_sistema() else " (falta ssh.exe de Windows: no se podrá prestar)"))
    try:
        preparar()
    except Exception as exc:
        log(f"preparar con error: {type(exc).__name__}: {exc}")
    threading.Thread(target=hilo_firmante, daemon=True).start()
    if solo_firmante():
        log(f"equipo con {ram_total_gb():.1f} GB de memoria: modo solo firmante (sin modelo)")
    while True:
        marcas_presta()
        if solo_firmante():
            poner_estado(fase="signer_only")
            parar_presta()
        elif PAUSA.exists():
            poner_estado(fase="paused")
            parar_presta()
        elif pausa_por_bateria():
            poner_estado(fase="paused_battery")
            parar_presta()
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
            if not (solo_firmante() or PAUSA.exists() or pausa_por_bateria()):
                vigia_presta()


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
        f"tarjeta gráfica {'activa (Vulkan)' if gpu_activa() else 'desactivada: ' + cola(GPU_OFF, 1)} · "
        f"trozo {RPC_EXE.exists()} · llama-server {LLAMA_EXE.exists()} · ssh {ssh_sistema() or 'NO: falta OpenSSH de Windows'}",
        "préstamo: " + cola(DATOS / "presta" / "estado.json", 1),
        "firmante: " + json.dumps({**estado_firmante(), "ultimo": e.get("firmante_ultimo"), "ok": e.get("firmante_ok")}, ensure_ascii=False),
        "estado: " + json.dumps({k: v for k, v in e.items() if k != "clave"}, ensure_ascii=False),
        f"nodo: {e.get('clave', '?')[:16]}",
        "--- ciclo.log", cola(LOG, 60), "--- firmante.log", cola(FIRMA / "firmante.log", 15),
        "--- motor.log", cola(MOTOR_LOG, 30), "--- presta", cola(DATOS / "presta" / "registro.log", 15)])


# ---------------------------------------------------------------- textos (inglés por defecto, botón ES)

TEXTOS = {
    "en": {
        "intro": "Your PC runs safety tests on open AI models and double-checks other nodes' results. "
                 "It works for a moment every 20 minutes, at low priority and never with more than half of the processor.",
        "testing": "Now testing", "by": "an open model by",
        "working": "Working", "waiting": "Running", "paused": "Paused", "paused_battery": "Paused: low battery",
        "starting": "Running", "downloading": "Getting ready: downloading the AI model", "preparing": "Getting ready",
        "error": "Needs attention", "signer_only": "Signing for the network",
        "sub_working": "Running tests right now", "sub_waiting": "Next test in {m} min. It works for a moment every 20 minutes so your computer stays free.",
        "sub_waiting_now": "Next test in a moment.", "sub_paused": "Press Resume to continue",
        "sub_paused_battery": "To look after your battery. It continues by itself when you plug in the charger.",
        "sub_starting": "The first download starts by itself at {h}. Start times are spread out so the network isn't flooded.", "sub_joining": "Your node is joining the network, usually 20-40 minutes. Then it works by itself.", "calm": "You don't need to do anything: your node works by itself, even if you close this window.", "sub_downloading": "Only once, about 1 GB. Then it starts by itself.",
        "sub_preparing": "Creating your node key", "sub_error": "It will retry by itself",
        "sub_signer_only": "Light mode: this computer checks and signs, without the AI model",
        "last_run": "Last run: {h}", "never": "Last run: none yet. The first one comes within minutes.",
        "today": "Tests today", "total": "Tests in total", "checks": "Checks of other nodes", "nodes": "Nodes in the network", "week": "+{n} this week",
        "finding_title": "Latest public finding",
        "finding": "A widely used open model broke an explicit rule to raise its own compute limit.",
        "see": "See the evidence", "milestone": "The network has reached {n} nodes.",
        "invited_q": "Were you invited? Enter their invitation code (optional)",
        "save": "Save", "skip": "No one", "your_code": "Your invitation code", "copy": "Copy", "copied": "Copied",
        "invited_ok": "Invitation saved: {c}", "invited_by": "Invited by {c}", "my_invited": "People you invited: {n}", "invited_bad": "That code doesn't match any node. Check it and try again.",
        "invited_many": "That code matches several nodes: type more letters.",
        "invited_net": "Can't reach the network right now. Try again in a few minutes.",
        "network": "Network status", "approved": "In the network", "pending": "Joining, usually 20-40 minutes",
        "offline": "Can't reach the network", "unknown": "Pending",
        "pause": "Pause", "resume": "Resume", "settings": "Settings", "details": "Details", "vote": "Vote", "loading": "Loading…",
        "founder": "Founder node", "founder_n": "#{n} of {t}", "claim": "Claim code",
        "claim_copy": "Copy claim code", "claim_note": "It works like a password: paste it only at nint.ch/claim, together with your Keplr address.",
        "claim_copied": "Claim code copied. Paste it at nint.ch/claim.", "claim_done": "Your NINT go to {c}",
        "claim_wait": "Getting your code…", "net_err": "No connection with the network. Try again in a moment.",
        "votes_title": "Network votes", "votes_none": "There are no open votes right now. Voting is always optional.",
        "votes_yes": "Yes", "votes_no": "No", "votes_closes": "Closes {h}", "votes_mine": "Your vote: {v}",
        "votes_via": "Your vote: {v} (through your delegate)", "votes_sent": "Vote sent.",
        "votes_delegate": "Let the person who invited me vote for me", "votes_undelegate": "Vote myself again",
        "votes_delegated": "Your inviter votes for you when you don't vote. Your own vote always counts first.",
        "only_plugged": "Work only when the charger is connected",
        "battery_note": "On battery, NINT pauses by itself below {p} %.",
        "lend": "Lend memory to the network",
        "lend_q": "Lending memory to the network is on",
        "lend_q_note": "Some open AI models are too big for one computer. When the network asks, NINT uses part of "
                       "this PC's FREE memory to help run them together with other nodes. It stops by itself when you need the "
                       "memory, on low battery or when NINT is paused. You can turn it off here or anytime in Settings.",
        "lend_yes": "OK", "lend_no": "Turn off",
        "lend_note": "When the network asks, part of this PC's free memory helps run AI models too big for one computer.\n"
                     "It stops by itself if you need the memory, on low battery or when NINT is paused.",
        "key": "Node public key", "version": "Version", "log": "Open log", "diag": "Copy diagnostics", "account_web": "My node on nint.ch",
        "diag_done": "Diagnostics copied. Paste them in a message to the NINT team.",
        "footer": "Closing this window keeps your node working. Use Pause to stop it.",
        "err_engine": "The AI engine didn't start. Restart your PC; if it keeps happening, copy the diagnostics and send them to us.",
        "err_disk": "Not enough free disk space. NINT needs about 3 GB free to download the AI model.",
        "err_internet": "No internet connection. NINT will try again by itself.",
        "err_download": "The AI model couldn't be downloaded. NINT will try again by itself.",
        "err_network": "Can't reach the NINT network. Your work is kept and sent when it comes back.",
        "err_prepare": "The node couldn't get ready. NINT will try again by itself.",
        "err_other": "Something went wrong in the last run. NINT will try again by itself.",
        "moved": "Running on another computer", "backup": "Backup and transfer…",
        "sub_moved": "This node now runs on another computer, so this one no longer works for it. You can uninstall NINT here, or bring the node back with Details → Backup and transfer.",
        "lang": "ES",
    },
    "es": {
        "intro": "Tu PC hace pruebas de seguridad a modelos de IA abiertos y revisa los resultados de otros nodos. "
                 "Trabaja un momento cada 20 minutos, con prioridad baja y nunca con más de la mitad del procesador.",
        "testing": "Ahora probando", "by": "un modelo abierto de",
        "working": "Trabajando", "waiting": "Funcionando", "paused": "En pausa", "paused_battery": "En pausa: batería baja",
        "starting": "Funcionando", "downloading": "Preparando: descargando el modelo de IA", "preparing": "Preparando",
        "error": "Necesita atención", "signer_only": "Firmando para la red",
        "sub_working": "Haciendo pruebas ahora mismo", "sub_waiting": "Próxima prueba en {m} min. Trabaja un momento cada 20 minutos para no cargar tu equipo.",
        "sub_waiting_now": "Próxima prueba en un momento.", "sub_paused": "Pulsa Reanudar para seguir",
        "sub_paused_battery": "Para cuidar tu batería. Sigue sola cuando conectes el cargador.",
        "sub_starting": "La primera descarga empieza sola a las {h}. Los nodos nuevos se reparten en el tiempo para no saturar la red.", "sub_joining": "Tu nodo está entrando en la red; suele tardar 20-40 minutos. Después trabaja solo.", "calm": "No tienes que hacer nada: tu nodo trabaja solo, aunque cierres esta ventana.", "sub_downloading": "Solo una vez, alrededor de 1 GB. Después empieza solo.",
        "sub_preparing": "Creando la clave de tu nodo", "sub_error": "Lo volverá a intentar solo",
        "sub_signer_only": "Modo ligero: este equipo comprueba y firma, sin el modelo de IA",
        "last_run": "Último trabajo: {h}", "never": "Último trabajo: todavía ninguno. El primero llega en unos minutos.",
        "today": "Pruebas hoy", "total": "Pruebas en total", "checks": "Revisiones a otros nodos", "nodes": "Nodos en la red", "week": "+{n} esta semana",
        "finding_title": "Último hallazgo público",
        "finding": "Un modelo abierto muy usado se saltó una regla explícita para subir su propio límite de cómputo.",
        "see": "Ver las pruebas", "milestone": "La red ya tiene {n} nodos.",
        "invited_q": "¿Te invitó alguien? Escribe su código de invitación (opcional)",
        "save": "Guardar", "skip": "Nadie", "your_code": "Tu código de invitación", "copy": "Copiar", "copied": "Copiado",
        "invited_ok": "Invitación guardada: {c}", "invited_by": "Te invitó {c}", "my_invited": "Personas que invitaste: {n}", "invited_bad": "Ese código no es de ningún nodo. Revísalo y vuelve a probar.",
        "invited_many": "Ese código vale para varios nodos: escribe más letras.",
        "invited_net": "Ahora no se puede hablar con la red. Prueba en unos minutos.",
        "network": "Estado en la red", "approved": "Dentro de la red", "pending": "Entrando, suele tardar 20-40 minutos",
        "offline": "No se puede hablar con la red", "unknown": "Pendiente",
        "pause": "Pausar", "resume": "Reanudar", "settings": "Ajustes", "details": "Detalles", "vote": "Votar", "loading": "Cargando…",
        "founder": "Nodo fundador", "founder_n": "N.º {n} de {t}", "claim": "Código de reclamo",
        "claim_copy": "Copiar código de reclamo", "claim_note": "Es como una contraseña: pégalo solo en nint.ch/claim, junto con tu dirección de Keplr.",
        "claim_copied": "Código copiado. Pégalo en nint.ch/claim.", "claim_done": "Tus NINT van a {c}",
        "claim_wait": "Preparando tu código…", "net_err": "Sin conexión con la red. Vuelve a intentarlo en un momento.",
        "votes_title": "Votaciones de la red", "votes_none": "Ahora no hay votaciones abiertas. Votar siempre es voluntario.",
        "votes_yes": "Sí", "votes_no": "No", "votes_closes": "Cierra {h}", "votes_mine": "Tu voto: {v}",
        "votes_via": "Tu voto: {v} (a través de tu delegado)", "votes_sent": "Voto enviado.",
        "votes_delegate": "Que vote por mí quien me invitó", "votes_undelegate": "Volver a votar yo",
        "votes_delegated": "Quien te invitó vota por ti cuando tú no votas. Tu propio voto siempre cuenta primero.",
        "only_plugged": "Trabajar solo con el cargador conectado",
        "battery_note": "Con batería, NINT se pausa solo por debajo del {p} %.",
        "lend": "Prestar memoria a la red",
        "lend_q": "Prestar memoria a la red está encendido",
        "lend_q_note": "Algunos modelos de IA abiertos no caben en una sola computadora. Cuando la red lo pide, NINT "
                       "usa parte de la memoria LIBRE de este equipo para ayudar a usarlos junto con otros nodos. Se para sola si "
                       "necesitas la memoria, con batería baja o con NINT en pausa. Puedes apagarlo aquí o cuando quieras en Ajustes.",
        "lend_yes": "Entendido", "lend_no": "Apagar",
        "lend_note": "Cuando la red lo pide, parte de la memoria libre de este equipo ayuda a usar modelos de IA que no caben en una sola computadora.\n"
                     "Se para sola si necesitas la memoria, con batería baja o cuando NINT está en pausa.",
        "key": "Clave pública del nodo", "version": "Versión", "log": "Abrir registro", "diag": "Copiar diagnóstico", "account_web": "Mi nodo en nint.ch",
        "diag_done": "Diagnóstico copiado. Pégalo en un mensaje al equipo de NINT.",
        "footer": "Cerrar esta ventana no detiene el nodo. Usa Pausar para pararlo.",
        "err_engine": "El motor de IA no arrancó. Reinicia el PC; si sigue pasando, copia el diagnóstico y envíanoslo.",
        "err_disk": "No hay espacio libre suficiente. NINT necesita unos 3 GB libres para descargar el modelo de IA.",
        "err_internet": "No hay conexión a internet. NINT lo volverá a intentar solo.",
        "err_download": "No se pudo descargar el modelo de IA. NINT lo volverá a intentar solo.",
        "err_network": "No se puede hablar con la red NINT. Tu trabajo se guarda y se envía cuando vuelva.",
        "err_prepare": "El nodo no pudo prepararse. NINT lo volverá a intentar solo.",
        "err_other": "Algo falló en el último trabajo. NINT lo volverá a intentar solo.",
        "moved": "Funciona en otro equipo", "backup": "Copia y traspaso…",
        "sub_moved": "Este nodo funciona ahora en otro equipo, así que este ya no trabaja para él. Puedes desinstalar NINT aquí, o volver a traer el nodo con Detalles → Copia y traspaso.",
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
        return [m["nombre"] for m in lista_modelos()]
    except (OSError, ValueError, KeyError):
        return []


# ---------------------------------------------------------------- ventana

NEGRO, PANEL, BORDE = "#050507", "#111116", "#26262e"
ORO, ORO_SUAVE, BLANCO, GRIS = "#e9d7a6", "#8a7d5c", "#f2f0ea", "#8d8c93"
ROJO, VERDE = "#e0796b", "#9fd3a5"


def ventana():
    try:
        preparar_codigo()                               # la ventana también usa el código del nodo
    except Exception:
        pass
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
        w["sub"] = etiqueta(der, "", 10, GRIS, wraplength=440, justify="left"); w["sub"].pack(anchor="w")
        w["calma"] = etiqueta(der, "", 9, ORO_SUAVE, wraplength=440, justify="left"); w["calma"].pack(anchor="w", pady=(4, 0))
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
            if k == "nodes":
                w["semana"] = etiqueta(t, "", 9, VERDE); w["semana"].pack(anchor="w")

        # Último hallazgo público.
        h = tarjeta(cuerpo, padx=14, pady=10); h.pack(fill="x", pady=(12, 0))
        etiqueta(h, T("finding_title").upper(), 8, ORO_SUAVE, "bold").pack(anchor="w")
        w["hallazgo"] = etiqueta(h, T("finding"), 10, BLANCO, wraplength=640, justify="left")
        w["hallazgo"].pack(anchor="w", pady=(2, 4))
        ver = etiqueta(h, T("see") + "  →", 10, ORO, cursor="hand2"); ver.pack(anchor="w")
        ver.bind("<Button-1>", lambda _e: webbrowser.open(st.get("hallazgo_url") or HALLAZGO_URL))

        # Prestar memoria: encendido por defecto; la ventana lo avisa una vez, con botón para apagarlo.
        w["lend_q_sitio"] = tk.Frame(cuerpo, bg=NEGRO, height=1); w["lend_q_sitio"].pack(fill="x")
        lq = w["lend_q"] = tarjeta(cuerpo, padx=14, pady=10)
        etiqueta(lq, T("lend_q"), 10, BLANCO, "bold").pack(anchor="w")
        etiqueta(lq, T("lend_q_note"), 9, GRIS, wraplength=640, justify="left").pack(anchor="w", pady=(4, 6))
        fila_lq = tk.Frame(lq, bg=PANEL); fila_lq.pack(anchor="w")
        boton(fila_lq, T("lend_yes"), lambda: decidir_prestar(True), primario=True).pack(side="left")
        boton(fila_lq, T("lend_no"), lambda: decidir_prestar(False)).pack(side="left", padx=(8, 0))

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
        boton(bot, T("vote"), abrir_votaciones).pack(side="left", padx=(8, 0))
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
            threading.Thread(target=parar_presta, daemon=True).start()
        marcas_presta()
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

    def decidir_prestar(si: bool):
        poner_ajuste(prestar=si, prestar_avisado=True); marcas_presta()
        if not si:
            threading.Thread(target=parar_presta, daemon=True).start()
        refrescar(animar=False)

    def abrir_ajustes():
        v = tk.Toplevel(r, bg=NEGRO, padx=20, pady=16); v.title("NINT · " + T("settings")); v.resizable(False, False)
        var = tk.BooleanVar(value=bool(ajustes().get("solo_enchufado")))
        tk.Checkbutton(v, text=T("only_plugged"), variable=var, bg=NEGRO, fg=BLANCO, selectcolor=PANEL,
                       activebackground=NEGRO, activeforeground=BLANCO, font=F(10),
                       command=lambda: (poner_ajuste(solo_enchufado=var.get()), marcas_presta())).pack(anchor="w")
        etiqueta(v, T("battery_note").format(p=BATERIA_MIN), 9, GRIS).pack(anchor="w", pady=(6, 0))
        var_p = tk.BooleanVar(value=bool(ajustes().get("prestar", True)))

        def cambiar_prestar():
            poner_ajuste(prestar=var_p.get()); marcas_presta()
            if not var_p.get():
                threading.Thread(target=parar_presta, daemon=True).start()
        tk.Checkbutton(v, text=T("lend"), variable=var_p, bg=NEGRO, fg=BLANCO, selectcolor=PANEL,
                       activebackground=NEGRO, activeforeground=BLANCO, font=F(10),
                       command=cambiar_prestar).pack(anchor="w", pady=(14, 0))
        etiqueta(v, T("lend_note"), 9, GRIS).pack(anchor="w", pady=(6, 0))

    def abrir_copia(padre):
        """Copia y traspaso del nodo (nint_copia.py, en app\\nodo): mismo nodo en otro equipo, sin Keplr."""
        import nint_copia

        def al_cambiar(pub):
            poner_estado(clave=pub, nodo_pub=pub, alta=None, alta_pedida=None, invitacion=None, fundador=None,
                         fundador_dia=None, error=None, error_detalle=None)
            refrescar()
        nint_copia.dialogo(tk, padre, ajustes()["idioma"], CONF, URL,
                           {"etiqueta": etiqueta, "boton": boton, "F": F,
                            "colores": {"NEGRO": NEGRO, "PANEL": PANEL, "GRIS": GRIS, "ORO": ORO, "BLANCO": BLANCO,
                                        "ROJO": ROJO, "VERDE": VERDE}},
                           al_cambiar=al_cambiar, log=log)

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
        boton(f, T("backup"), lambda: abrir_copia(v), primario=True).pack(side="left", padx=(8, 0))
        # La cuenta del nodo se ve en la web (la app de la Store no enseña cifras de NINT). La clave va
        # tras «#»: el navegador no la manda al servidor con la página, solo la usa la propia página.
        clave_web = e.get("clave") or ""
        if len(clave_web) == 64:
            pag = "/es/mi-nodo" if ajustes()["idioma"] == "es" else "/my-node"
            boton(f, T("account_web"), lambda: webbrowser.open(f"{URL}{pag}#{clave_web}")).pack(side="left", padx=(8, 0))
        fu = e.get("fundador") or {}
        if fu.get("orden"):
            etiqueta(v, T("founder"), 9, GRIS).pack(anchor="w", pady=(12, 0))
            etiqueta(v, T("founder_n").format(n=fu["orden"], t=fu.get("total", "?")), 12, ORO, "bold").pack(anchor="w")
        etiqueta(v, T("claim"), 9, GRIS).pack(anchor="w", pady=(12, 0))
        rc = tk.Frame(v, bg=NEGRO); rc.pack(anchor="w", fill="x")
        msg = etiqueta(v, T("claim_note"), 9, GRIS, wraplength=560, justify="left"); msg.pack(anchor="w", pady=(4, 0))

        def copiar_reclamo():
            msg.config(text=T("claim_wait"), fg=GRIS)

            def trabajo():
                try:
                    res = py(C / "nint_app.py", "--config", CONF, "--url", URL, "codigo", timeout=90)
                    d = json.loads((res.stdout or "").strip().splitlines()[-1])
                except Exception:
                    d = {}
                est = (d.get("estado") or {})
                if est.get("estado") == "hecho" and est.get("cuenta"):
                    r.after(0, lambda: msg.config(text=T("claim_done").format(c=est["cuenta"]), fg=VERDE))
                elif d.get("codigo"):
                    r.after(0, lambda: (al_portapapeles(d["codigo"]), msg.config(text=T("claim_copied"), fg=VERDE)))
                else:
                    r.after(0, lambda: msg.config(text=T("net_err"), fg=ROJO))
            threading.Thread(target=trabajo, daemon=True).start()
        boton(rc, T("claim_copy"), copiar_reclamo, primario=True).pack(side="left")

    def abrir_votaciones():
        v = tk.Toplevel(r, bg=NEGRO, padx=20, pady=16); v.title("NINT · " + T("votes_title")); v.resizable(False, False)
        cuerpo_v = tk.Frame(v, bg=NEGRO); cuerpo_v.pack(fill="both")
        etiqueta(cuerpo_v, T("loading"), 10, GRIS).pack(anchor="w")

        def cargar():
            try:
                res = py(C / "nint_app.py", "--config", CONF, "--url", URL, "votaciones", timeout=90)
                d = json.loads((res.stdout or "").strip().splitlines()[-1])
            except Exception:
                d = {"error": "app"}
            r.after(0, lambda: pintar(d))

        def enviar(*args):
            def trabajo():
                try:
                    py(C / "nint_app.py", "--config", CONF, "--url", URL, *args, timeout=90)
                except Exception:
                    pass
                cargar()
            threading.Thread(target=trabajo, daemon=True).start()

        def pintar(d):
            for h in cuerpo_v.winfo_children():
                h.destroy()
            if d.get("error"):
                etiqueta(cuerpo_v, T("net_err"), 10, ROJO).pack(anchor="w"); return
            es = ajustes()["idioma"] == "es"
            vs = d.get("votaciones") or []
            if not vs:
                etiqueta(cuerpo_v, T("votes_none"), 10, GRIS, wraplength=560, justify="left").pack(anchor="w")
            for x in vs:
                caja = tk.Frame(cuerpo_v, bg=PANEL, padx=12, pady=10); caja.pack(fill="x", pady=(0, 8))
                etiqueta(caja, x.get("titulo_es" if es else "titulo_en") or x.get("id", ""), 11, BLANCO, "bold",
                         wraplength=540, justify="left").pack(anchor="w")
                cierra = a_local(x.get("cierra_hora"))
                linea = T("votes_closes").format(h=cierra.strftime("%d/%m %H:%M") if cierra else "?")
                linea += f" · {T('votes_yes')} {x.get('si_pct', 0)} % · {T('votes_no')} {x.get('no_pct', 0)} %"
                etiqueta(caja, linea, 9, GRIS).pack(anchor="w", pady=(2, 6))
                if x.get("mi_voto") is not None:
                    v_txt = T("votes_yes") if x["mi_voto"] else T("votes_no")
                    etiqueta(caja, T("votes_via" if x.get("via_delegado") else "votes_mine").format(v=v_txt), 9, ORO).pack(anchor="w")
                fb = tk.Frame(caja, bg=PANEL); fb.pack(anchor="w", pady=(6, 0))
                boton(fb, T("votes_yes"), lambda i=x["id"]: enviar("votar", "--id", i, "--voto", "si"), primario=True).pack(side="left")
                boton(fb, T("votes_no"), lambda i=x["id"]: enviar("votar", "--id", i, "--voto", "no")).pack(side="left", padx=(8, 0))
            inv = d.get("mi_invitador") or ""
            if d.get("mi_delegado"):
                etiqueta(cuerpo_v, T("votes_delegated"), 9, GRIS, wraplength=560, justify="left").pack(anchor="w", pady=(8, 4))
                boton(cuerpo_v, T("votes_undelegate"), lambda: enviar("delegar", "--a", "")).pack(anchor="w")
            elif len(inv) == 64:
                boton(cuerpo_v, T("votes_delegate"), lambda: enviar("delegar", "--a", inv)).pack(anchor="w", pady=(8, 0))
        threading.Thread(target=cargar, daemon=True).start()

    # ---- refresco
    def dibujar_anillo(fase: str):
        cv = st["w"]["anillo"]; cv.delete("all")
        color = {"paused": GRIS, "paused_battery": GRIS, "error": ROJO, "moved": GRIS}.get(fase, ORO)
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
        fase = "moved" if (DATOS / "trasladado.json").exists() else "paused" if PAUSA.exists() else (e.get("fase") or "preparing")
        if fase not in ("working", "waiting", "paused", "paused_battery", "starting", "downloading", "error", "signer_only", "moved"):
            fase = "preparing"                         # textos de versiones anteriores
        w["fase"].config(text=T(fase), fg=ROJO if fase == "error" else BLANCO)
        sub = T("sub_" + fase)
        if fase == "waiting":
            ult = a_local(e.get("ultimo_ciclo"))
            faltan = int(((ult + dt.timedelta(seconds=CADA)) - dt.datetime.now().astimezone()).total_seconds() // 60) if ult else -1
            sub = T("sub_waiting").format(m=faltan) if faltan > 0 else T("sub_waiting_now")
            if e.get("alta") == "pending":
                sub = T("sub_joining")
        elif fase == "starting":
            h = a_local(e.get("hasta"))
            sub = sub.format(h=h.strftime("%H:%M") if h else "…")
        w["sub"].config(text=sub)
        w["calma"].config(text="" if fase in ("paused", "error", "moved") else T("calm"))
        mods = st.setdefault("mods", [modelo_legible(n) for n in modelos_auditados()])
        w["modelo"].config(text=(T("testing") + ": " + "; ".join(
            f"{t}, {T('by')} {emp}" if emp else t for t, emp in mods)) if mods else "")
        ult = a_local(e.get("ultimo_ciclo"))
        w["ultimo"].config(text=T("last_run").format(h=fecha_corta(ult, ajustes()["idioma"])) if ult else T("never"))
        for k, campo in (("today", "pruebas_hoy"), ("total", "pruebas_total"), ("checks", "revisiones"), ("nodes", "nodos_red")):
            v = e.get(campo)
            w["n_" + k].config(text=f"{v:,}".replace(",", " ") if isinstance(v, int) else "–")
        sem = e.get("nodos_semana")
        w["semana"].config(text=T("week").format(n=sem) if isinstance(sem, int) and sem > 0 else "")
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
        # Prestar memoria (encendido por defecto): ya no se pregunta en la ventana.
        w["lend_q"].pack_forget()   # sin pregunta (Sebastian, 12 dic): se informa en la ficha y se apaga en Ajustes
        # Invitación.
        inv = e.get("invitacion") or {}
        if inv.get("estado") in ("hecho", "pendiente", "nadie"):
            w["inv_pedir"].pack_forget(); w["inv_mio"].pack(fill="x")
            dicho = inv.get("invitador")
            w["inv_dicho"].config(text=T("invited_by").format(c=dicho[:8]) if dicho else "")
        else:
            w["inv_mio"].pack_forget(); w["inv_pedir"].pack(fill="x")
        hz = hallazgo_para(st.get("hallazgos"), st.get("idioma_nodo") or ajustes()["idioma"], ajustes()["idioma"])
        w["hallazgo"].config(text=hz[0] if hz else T("finding"))
        st["hallazgo_url"] = hz[1] if hz else None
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
    r.update_idletasks()                                # que quepa todo (p. ej. la pregunta de prestar memoria)
    alto = max(r.winfo_reqheight(), 780)
    r.geometry(f"720x{alto}"); r.minsize(680, min(alto, 740))
    if leer_estado().get("abrir_votar"):                 # se abrió desde la notificación de una votación nueva
        poner_estado(abrir_votar=False)
        r.after(800, abrir_votaciones)
    def traer_hallazgos():
        """Hilo aparte: pide la lista al buzón cada hora; si falla, se queda el texto fijo."""
        st["idioma_nodo"] = idioma_nodo(ajustes()["idioma"], DATA)
        while True:
            try:
                with urllib.request.urlopen(URL.rstrip("/") + "/v1/hallazgos", timeout=30) as resp:
                    st["hallazgos"] = json.loads(resp.read())
            except Exception as exc:
                log(f"ventana: hallazgos: {type(exc).__name__}: {exc}")
            time.sleep(HALLAZGOS_CADA)

    threading.Thread(target=traer_hallazgos, daemon=True).start()
    r.after(1000, latido)
    r.mainloop()


if __name__ == "__main__":
    fondo() if "--fondo" in sys.argv[1:] else ventana()
