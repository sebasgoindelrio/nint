"""Prestar memoria a la red NINT (modelo partido entre nodos), sin trabajo del dueño del equipo.

Para auditar modelos que no caben en un solo equipo (p. ej. Qwen 4, 35B), el coordinador de la red
(el servidor) carga el modelo con llama.cpp y reparte sus capas entre los equipos que prestan memoria.
Cada equipo que presta:
  - arranca el «trozo» de llama.cpp (ggml-rpc-server, binario oficial comprobado por sha256) escuchando
    SOLO en 127.0.0.1 (no se abre ningún puerto del equipo ni del router);
  - abre hacia el servidor un túnel SSH de salida, autenticado con la clave del propio nodo, por el que
    solo el servidor llega a ese trozo (en el servidor el usuario nint-presta solo puede abrir SU puerto);
  - guarda en caché las capas que recibe, así la segunda vez no viajan por internet.
Solo presta si el servidor lo pide para esta clave (presta.json), con memoria de sobra (mínimo de la red,
8 GB por defecto), con la misma regla de batería que el nodo (con batería solo para por debajo del 40 %) y sin estar en pausa. Si el dueño empieza a usar mucha
memoria, se apaga solo.

Papel de coordinador (presta.json da a esta clave {"papel": "coordinador", "modelo": {...}, "trozos": [...]}):
el nodo con disco de sobra guarda el modelo entero (sin pagar disco en el servidor). Comprueba que tiene
libre el tamaño del modelo + 4 GB, lo baja por partes (se reanuda donde quedó, sha256 al final, con
prioridad baja) a datos/presta/modelos, abre un túnel SSH de salida hacia los trozos (ssh -L: el servidor
solo deja a esta clave llegar a esos puertos) y arranca llama-server con --rpc a esos trozos, repartiendo
las capas según la memoria que presta cada uno (-ts). Las preguntas de auditoría aún no van por aquí.

  revisar   (lo llama nint_enlace.py en cada ciclo) arranca o apaga el préstamo según presta.json
  servir    proceso de fondo que mantiene el trozo y el túnel (equipo que presta)
  coordinar proceso de fondo del coordinador: modelo, túneles y llama-server listo
  probar    (coordinador) una pregunta corta al llama-server partido, para ver que responde
  estado    qué está haciendo
  parar     apaga el préstamo
"""
import argparse, base64, hashlib, json, os, platform, shutil, signal, socket, subprocess, sys, time, urllib.error, urllib.request
from pathlib import Path

AQUI = Path(__file__).resolve().parent
sys.path.insert(0, str(AQUI))

URL_ORDENES = "https://nint.ch/descargas/presta.json"
VERSION = "presta-1"
REVISAR_CADA = 300          # s: vuelve a leer presta.json mientras presta
RPC_NOMBRES = ("ggml-rpc-server", "rpc-server")
MARGEN_DISCO_GB = 4         # el coordinador deja siempre este espacio libre además del modelo
PARTE = 64 * 2 ** 20        # el modelo se baja en partes de 64 MB (se reanuda donde quedó)
HOSTS_MODELO = ("huggingface.co", "registry.ollama.ai")   # de dónde puede venir el GGUF
USUARIO_COORD = "nint-coord"   # usuario del servidor para los túneles -L del coordinador


# ---------- utilidades ----------

def ahora() -> float:
    return time.time()


def _dir(config: Path) -> Path:
    cfg = json.loads(config.read_text())
    return (config.parent / cfg.get("dir", "datos")).resolve()


def _d(config: Path) -> Path:
    d = _dir(config) / "presta"
    d.mkdir(parents=True, exist_ok=True)
    try:
        d.chmod(0o700)
    except OSError:
        pass
    return d


def registrar(d: Path, texto: str):
    with open(d / "registro.log", "a", encoding="utf-8") as f:
        f.write(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()) + " " + texto + "\n")
    try:   # que no crezca sin fin
        p = d / "registro.log"
        if p.stat().st_size > 512 * 1024:
            p.write_text(p.read_text(encoding="utf-8")[-256 * 1024:], encoding="utf-8")
    except OSError:
        pass


def poner_estado(d: Path, **kw):
    p = d / "estado.json"
    try:
        e = json.loads(p.read_text())
    except (OSError, ValueError):
        e = {}
    e.update(kw, hora=int(ahora()))
    tmp = p.with_suffix(".tmp"); tmp.write_text(json.dumps(e, ensure_ascii=False)); tmp.replace(p)


def leer_ordenes(url: str = URL_ORDENES) -> dict | None:
    try:
        import nint_motor as mo
        ctx = mo._ctx()
    except ImportError:
        import ssl; ctx = ssl.create_default_context()
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "nint-nodo", "Cache-Control": "no-cache"})
        with urllib.request.urlopen(req, timeout=30, context=ctx) as r:
            o = json.loads(r.read(256 * 1024))
        return o if isinstance(o, dict) and o.get("v") == 1 else None
    except Exception:
        return None


def mi_orden(o: dict | None, pub: str) -> dict | None:
    if not o or not o.get("activo", True):
        return None
    p = (o.get("prestamistas") or {}).get(pub)
    if not isinstance(p, dict):
        return None
    if p.get("papel") == "coordinador":
        try:
            vigente = float(p.get("hasta", 0)) >= ahora()
        except (TypeError, ValueError):
            vigente = False
        return p if vigente and modelo_valido(p.get("modelo")) and trozos_de(p) else None
    try:
        puerto = int(p["puerto"])
    except (KeyError, TypeError, ValueError):
        return None
    if not 50100 <= puerto <= 50999 or float(p.get("hasta", 0)) < ahora():
        return None
    return p


def es_coordinador(orden: dict | None) -> bool:
    return isinstance(orden, dict) and orden.get("papel") == "coordinador"


def partes_modelo(m: dict) -> list:
    """Los ficheros del modelo: [{"gguf_url", "sha256", "tamaño"}, …]. Un GGUF entero es una sola parte;
    uno partido (…-00001-of-0000N.gguf, como los de Hugging Face de más de 50 GB) trae "partes" en orden."""
    return m["partes"] if "partes" in m else [m]


def tamaño_modelo(m: dict) -> int:
    return sum(p["tamaño"] for p in partes_modelo(m))


def id_modelo(m: dict) -> str:
    """Nombre en disco del modelo: el sha256 de su (primera) parte."""
    return partes_modelo(m)[0]["sha256"]


def rutas_modelo(m: dict, md: Path) -> list:
    """[(parte, fichero final, fichero a medias)]. Las partes se guardan como <id>-0000i-of-0000N.gguf:
    llama.cpp, con la primera, busca las demás por ese nombre en la misma carpeta."""
    ps = partes_modelo(m)
    if "partes" not in m:
        return [(m, md / f"{m['sha256']}.gguf", md / f"{m['sha256']}.gguf.parte")]
    i0, n = id_modelo(m), len(ps)
    return [(p, md / f"{i0}-{i:05d}-of-{n:05d}.gguf", md / f"{i0}-{i:05d}-of-{n:05d}.gguf.parte")
            for i, p in enumerate(ps, 1)]


def modelo_valido(m) -> bool:
    """{"nombre", "gguf_url" (https de Hugging Face u Ollama), "sha256", "tamaño" (bytes)}, o
    {"nombre", "partes": [{"gguf_url", "sha256", "tamaño"}, …]} si el GGUF viene en varias partes."""
    from urllib.parse import urlparse

    def parte_valida(p):
        u = urlparse(p["gguf_url"])
        return (u.scheme == "https" and u.hostname in HOSTS_MODELO
                and isinstance(p["sha256"], str) and len(p["sha256"]) == 64 and all(c in "0123456789abcdef" for c in p["sha256"])
                and isinstance(p["tamaño"], int) and not isinstance(p["tamaño"], bool) and 0 < p["tamaño"] <= 2 ** 41)
    try:
        if not (isinstance(m["nombre"], str) and 0 < len(m["nombre"]) <= 128):
            return False
        if "partes" in m:
            ps = m["partes"]
            return (isinstance(ps, list) and 1 <= len(ps) <= 64 and all(isinstance(p, dict) and parte_valida(p) for p in ps)
                    and len({p["sha256"] for p in ps}) == len(ps) and tamaño_modelo(m) <= 2 ** 41)
        return parte_valida(m)
    except (KeyError, TypeError, AttributeError, ValueError):
        return False


def trozos_de(orden: dict) -> list:
    """[(puerto en el servidor, memoria_gb)] de una orden de coordinador; [] si no es válida.
    Cada trozo es un número de puerto o {"puerto": P, "memoria_gb": M}."""
    out = []
    try:
        for x in orden.get("trozos") or []:
            p, m = (x, 1) if isinstance(x, int) else (int(x["puerto"]), float(x.get("memoria_gb", 1)))
            if not 50100 <= p <= 50999 or not 0 < m <= 4096 or p in [q for q, _ in out]:
                return []
            out.append((p, m))
    except (TypeError, ValueError, KeyError):
        return []
    return out if 0 < len(out) <= 64 else []


def capas_de(x) -> list | None:
    """[ini, fin) de capas de una orden por trozos; None si no trae o no es válido."""
    try:
        c = x.get("capas")
        if (isinstance(c, list) and len(c) == 2 and all(isinstance(i, int) and not isinstance(i, bool) for i in c)
                and 0 <= c[0] <= c[1] <= 4096):
            return c
    except AttributeError:
        pass
    return None


def por_trozos(orden: dict | None) -> bool:
    """¿La orden es del modo «cada nodo baja solo su trozo» (nint_trozos.py)?"""
    m = isinstance(orden, dict) and orden.get("manifiesto")
    return bool(isinstance(m, dict) and isinstance(m.get("sha256"), str) and len(m["sha256"]) == 64
                and isinstance(m.get("url"), str) and capas_de(orden) is not None)


def leer_manifiesto(orden: dict, d: Path, abrir=None) -> dict:
    """Baja (una vez) el manifiesto de trozos que fija la orden y lo comprueba: sha256 fijado por la red,
    formato válido y GGUF solo de Hugging Face u Ollama. Se guarda en datos/presta/trozos/<sha256>.json."""
    from urllib.parse import urlparse
    import nint_trozos as nt
    ref = orden["manifiesto"]
    f = d / "trozos" / f"{ref['sha256']}.json"
    if f.exists() and hashlib.sha256(f.read_bytes()).hexdigest() == ref["sha256"]:
        datos = f.read_bytes()
    else:
        u = urlparse(ref["url"])
        if u.scheme != "https":
            raise RuntimeError("el manifiesto de trozos tiene que venir por https")
        req = urllib.request.Request(ref["url"], headers={"User-Agent": "nint-nodo"})
        with (abrir or urllib.request.urlopen)(req, timeout=60) as r:
            datos = r.read(64 * 2 ** 20)
        if hashlib.sha256(datos).hexdigest() != ref["sha256"]:
            raise RuntimeError("el manifiesto de trozos no cuadra con el sha256 de la orden")
        f.parent.mkdir(exist_ok=True)
        f.write_bytes(datos)
    man = json.loads(datos)
    if not nt.manifiesto_valido(man):
        raise RuntimeError("manifiesto de trozos no válido")
    for p in man["partes"]:
        u = urlparse(p["gguf_url"])
        if u.scheme != "https" or u.hostname not in HOSTS_MODELO:
            raise RuntimeError("el manifiesto apunta a un GGUF fuera de Hugging Face/Ollama")
    if capas_de(orden)[1] > man["capas"]:
        raise RuntimeError("la orden pide capas que el modelo no tiene")
    return man


def disco_libre_gb(carpeta: Path) -> float:
    return shutil.disk_usage(str(carpeta)).free / 2 ** 30


# ---------- condiciones del equipo ----------

def ram_total_gb() -> float | None:
    try:
        from nint_nodo import _ram_total
        return _ram_total()
    except Exception:
        return None


def bateria() -> tuple[bool, int | None]:
    """(con batería, %). Un equipo sin batería, o enchufado, da (False, …)."""
    try:
        if sys.platform == "darwin":
            out = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=10).stdout
            import re
            m = re.search(r"(\d+)%", out)
            return "'Battery Power'" in out, int(m.group(1)) if m else None
        if sys.platform == "win32":
            import ctypes
            class S(ctypes.Structure):
                _fields_ = [("ACLineStatus", ctypes.c_ubyte), ("BatteryFlag", ctypes.c_ubyte),
                            ("BatteryLifePercent", ctypes.c_ubyte), ("SystemStatusFlag", ctypes.c_ubyte),
                            ("BatteryLifeTime", ctypes.c_ulong), ("BatteryFullLifeTime", ctypes.c_ulong)]
            st = S()
            if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(st)) or st.BatteryFlag & 128:
                return False, None
            pct = st.BatteryLifePercent if st.BatteryLifePercent <= 100 else None
            return st.ACLineStatus == 0, pct
        for p in Path("/sys/class/power_supply").glob("BAT*"):
            return (p / "status").read_text().strip() == "Discharging", int((p / "capacity").read_text())
    except Exception:
        pass
    return False, None


def motivo_bateria(d: Path) -> str | None:
    """La misma regla que el trabajo del nodo: con batería solo se para por debajo del 40 %, o si el
    dueño eligió «solo enchufado»."""
    con, pct = bateria()
    if not con:
        return None
    if (d / "solo-enchufado").exists() or (d.parent / "solo-enchufado").exists():
        return "con batería y «solo enchufado»"
    if pct is not None and pct < 40:
        return f"batería al {pct} %"
    return None


def memoria_apretada() -> bool:
    """True si el dueño necesita la memoria (el sistema está justo): entonces el préstamo se apaga."""
    s = sys.platform
    try:
        if s == "darwin":   # % de memoria libre según el propio macOS (presión de memoria)
            lvl = int(subprocess.run(["sysctl", "-n", "kern.memorystatus_level"], capture_output=True,
                                     text=True, timeout=10).stdout.strip())
            return lvl < 12
        if s == "win32":
            import ctypes
            class M(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            m = M(); m.dwLength = ctypes.sizeof(M)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
            return m.dwMemoryLoad >= 93
        for l in open("/proc/meminfo"):
            if l.startswith("MemAvailable:"):
                return int(l.split()[1]) < 1024 * 1024
    except Exception:
        pass
    return False


def puede_prestar(config: Path, o: dict, orden: dict) -> str | None:
    """None si puede; si no, el motivo (en palabras simples, va al registro)."""
    d = _dir(config)
    cfg = json.loads(config.read_text())
    if cfg.get("sin_descargar_motores") and not cfg.get("rpc_exe"):
        return "esta app no trae el trozo de llama.cpp (llegará con una versión de la tienda)"
    if (d / "pausa").exists() or (d.parent / "pausa").exists():
        return "en pausa"
    if cfg.get("no_prestar") or (d.parent / "no-prestar").exists():
        return "el dueño desactivó prestar memoria"
    ram = ram_total_gb()
    minimo = float(orden.get("min_ram_gb", o.get("min_ram_gb", 8)))
    if ram is None or round(ram) < minimo:
        return f"equipo con {round(ram or 0)} GB, la red pide {minimo:g} GB para prestar"
    if por_trozos(orden):
        try:
            import nint_trozos as nt
            man = leer_manifiesto(orden, _d(config))
            cache = _d(config) / "cache" / "rpc"
            ya = set(p.name for p in cache.iterdir()) if cache.exists() else set()
            falta = sum(t["b"] for h, t in nt.esperados(man, capas_de(orden)).items() if h not in ya) / 2 ** 30
            libre = disco_libre_gb(_d(config))
            if libre < falta + MARGEN_DISCO_GB:
                return f"disco: {libre:.0f} GB libres, su trozo pide {falta + MARGEN_DISCO_GB:.0f} GB (con {MARGEN_DISCO_GB} de margen)"
        except Exception as exc:
            return f"no se pudo leer el manifiesto de trozos: {exc}"
    b = motivo_bateria(d)
    if b:
        return b
    if memoria_apretada():
        return "el equipo está usando su memoria"
    return None


def puede_coordinar(config: Path, o: dict, orden: dict) -> str | None:
    """Como puede_prestar, pero lo que cuenta es el disco: el modelo entero + 4 GB libres (lo que ya
    está bajado a medias cuenta como espacio ganado)."""
    d = _dir(config)
    cfg = json.loads(config.read_text())
    if cfg.get("sin_descargar_motores") and not (cfg.get("rpc_exe") and cfg.get("llama_exe")):
        return "esta app no trae llama.cpp (llegará con una versión de la tienda)"
    if (d / "pausa").exists() or (d.parent / "pausa").exists():
        return "en pausa"
    if cfg.get("no_prestar") or (d.parent / "no-prestar").exists():
        return "el dueño desactivó prestar memoria"
    m = orden["modelo"]
    md = _d(config) / "modelos"
    md.mkdir(exist_ok=True)
    pendientes = [] if por_trozos(orden) else [(p, final, parte) for p, final, parte in rutas_modelo(m, md) if not final.exists()]
    if por_trozos(orden):   # solo la cabecera, los pesos generales y sus capas
        try:
            import nint_trozos as nt
            man = leer_manifiesto(orden, _d(config))
            falta = nt.bytes_coordinador(man, capas_de(orden)) / 2 ** 30 + MARGEN_DISCO_GB
            libre = disco_libre_gb(md)
            if libre < falta:
                return f"disco: {libre:.0f} GB libres, su parte del modelo pide {falta:.0f} GB (con {MARGEN_DISCO_GB} de margen)"
        except Exception as exc:
            return f"no se pudo leer el manifiesto de trozos: {exc}"
    if pendientes:
        ya = sum(parte.stat().st_size for _, _, parte in pendientes if parte.exists())
        falta = (sum(p["tamaño"] for p, _, _ in pendientes) - ya) / 2 ** 30 + MARGEN_DISCO_GB
        libre = disco_libre_gb(md)
        if libre < falta:
            return f"disco: {libre:.0f} GB libres, el modelo pide {falta:.0f} GB (con {MARGEN_DISCO_GB} de margen)"
    b = motivo_bateria(d)
    if b:
        return b
    if memoria_apretada():
        return "el equipo está usando su memoria"
    return None


# ---------- piezas: binario, clave SSH ----------

def buscar_rpc(config: Path, o: dict) -> Path:
    """El trozo de llama.cpp: el que ya tenga el nodo (motores/), el de la app, o el de la versión que
    fija presta.json (solo binarios oficiales de llama.cpp con su sha256; ver nint_motor.manifiesto_valido)."""
    cfg = json.loads(config.read_text())
    ext = ".exe" if sys.platform == "win32" else ""
    if cfg.get("rpc_exe"):
        return Path(cfg["rpc_exe"]).expanduser()
    import nint_motor as mo
    man = o.get("motor")
    if not mo.manifiesto_valido(man) or man.get("motor") != "llamacpp":
        raise RuntimeError("presta.json no trae un motor llama.cpp válido")
    llama = mo.instalar(man, _dir(config) / "motores")   # no baja nada si ya está y cuadra el sha256
    for n in RPC_NOMBRES:
        for p in sorted(llama.parent.rglob(n + ext)):
            if p.is_file():
                p.chmod(0o755)
                return p
    raise RuntimeError(f"el paquete {man['version']} no trae ggml-rpc-server")


def clave_ssh(config: Path, d: Path) -> tuple[Path, str]:
    """La clave del nodo en formato OpenSSH (la misma identidad: el servidor la conoce por nodos.json).
    Las firmas SSH (binario con prefijo de longitud) nunca pueden pasar por un mensaje NINT (JSON) ni al
    revés, así que usarla también para el túnel no permite hacerse pasar por el nodo en la red."""
    from cryptography.hazmat.primitives import serialization as s
    from nint_nodo import cargar_clave
    k = cargar_clave(_dir(config) / "clave.pem")
    f = d / "ssh_nodo"
    datos = k.private_bytes(s.Encoding.PEM, s.PrivateFormat.OpenSSH, s.NoEncryption())
    if not f.exists() or f.read_bytes() != datos:
        f.write_bytes(datos)
    _solo_dueno(f)
    pub = k.public_key().public_bytes(s.Encoding.OpenSSH, s.PublicFormat.OpenSSH).decode()
    return f, pub


def _solo_dueno(f: Path):
    if sys.platform == "win32":   # ssh.exe rechaza claves que otros usuarios pueden leer
        u = os.environ.get("USERNAME", "")
        subprocess.run(["icacls", str(f), "/inheritance:r", "/grant:r", f"{u}:F"], capture_output=True)
    else:
        f.chmod(0o600)


def ssh_exe() -> str | None:
    if sys.platform == "win32":
        p = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "OpenSSH" / "ssh.exe"
        if p.exists():
            return str(p)
    return shutil.which("ssh")


def puerto_libre() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def podar_cache(cache: Path, max_gb: float):
    """La caché de capas no pasa de max_gb: se borran primero las más viejas."""
    fs = sorted((p for p in cache.glob("*") if p.is_file()), key=lambda p: p.stat().st_mtime)
    total = sum(p.stat().st_size for p in fs)
    while fs and total > max_gb * 2 ** 30:
        p = fs.pop(0); total -= p.stat().st_size; p.unlink(missing_ok=True)


# ---------- proceso de fondo ----------

def _vivo(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def pid_fondo(d: Path) -> int:
    try:
        return int((d / "fondo.pid").read_text())
    except (OSError, ValueError):
        return 0


def lanzar_fondo(config: Path, d: Path, url_ordenes: str = URL_ORDENES, papel: str = "servir"):
    # La ruta de la configuración, absoluta: el proceso de fondo corre en otra carpeta (d).
    args = [sys.executable, str(Path(__file__).resolve()), papel, "--config", str(Path(config).resolve()),
            "--ordenes", url_ordenes]
    err = open(d / "fondo.log", "ab")   # si el proceso de fondo cae antes de poder registrar, queda aquí
    kw = {"stdin": subprocess.DEVNULL, "stdout": err, "stderr": err, "cwd": str(d)}
    if sys.platform == "win32":
        # DETACHED | NEW_GROUP | NO_WINDOW | BELOW_NORMAL (prioridad baja: el dueño va primero)
        kw["creationflags"] = 0x00000008 | 0x00000200 | 0x08000000 | 0x00004000
    else:
        kw["start_new_session"] = True
    p = subprocess.Popen(args, **kw)
    (d / "fondo.pid").write_text(str(p.pid))
    (d / "fondo.papel").write_text(papel)


def parar(config: Path, motivo: str = "parado"):
    d = _d(config)
    pid = pid_fondo(d)
    if _vivo(pid):
        try:
            if sys.platform == "win32":
                subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
            else:
                os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
        registrar(d, f"préstamo apagado: {motivo}")
    (d / "fondo.pid").unlink(missing_ok=True)
    poner_estado(d, prestando=False, motivo=motivo)


def revisar(config: Path, url_ordenes: str = URL_ORDENES):
    """Una pasada (en cada ciclo del nodo): ¿hay que prestar o coordinar? Rápido y sin excepciones hacia fuera."""
    try:
        config = Path(config)
        d = _d(config)
        cfg = json.loads(config.read_text())
        if cfg.get("sin_descargar_motores") and not cfg.get("rpc_exe"):
            # App de la tienda sin llama.cpp: ni lee presta.json; solo deja el motivo.
            poner_estado(d, prestando=False, motivo="esta app no trae el trozo de llama.cpp (llegará con una versión de la tienda)")
            return
        if (_dir(config) / "trasladado.json").exists():   # el nodo funciona ahora en otro equipo (nint_copia)
            parar(config, "trasladado a otro equipo")
            return
        o = leer_ordenes(url_ordenes)
        from nint_nodo import cargar_clave, publica
        pub = publica(cargar_clave(_dir(config) / "clave.pem"))
        orden = mi_orden(o, pub)
        vivo = _vivo(pid_fondo(d))
        papel = "coordinar" if es_coordinador(orden) else "servir"
        if vivo and orden is not None:
            try:
                antes = (d / "fondo.papel").read_text().strip()
            except OSError:
                antes = "servir"
            if antes != papel:
                parar(config, "la red cambió el papel de este equipo"); vivo = False
        if orden is None:
            if vivo:
                parar(config, "la red no pide memoria a este equipo ahora")
            return
        motivo = puede_coordinar(config, o, orden) if papel == "coordinar" else puede_prestar(config, o, orden)
        if motivo:
            if vivo:
                parar(config, motivo)
            else:
                poner_estado(d, prestando=False, motivo=motivo)
            return
        if not vivo:
            if papel == "coordinar":
                registrar(d, f"la red pide a este equipo coordinar {orden['modelo']['nombre']} con {len(trozos_de(orden))} trozos")
            else:
                registrar(d, f"la red pide memoria a este equipo (puerto {orden['puerto']}): empieza a prestar")
            lanzar_fondo(config, d, url_ordenes, papel)
    except Exception as exc:
        try:
            registrar(_d(Path(config)), f"revisar: {type(exc).__name__}: {exc}")
        except Exception:
            pass


VIGIA_CADA = 60   # s: como mucho una consulta a presta.json por minuto


def vigia(config: Path, url_ordenes: str = URL_ORDENES, abrir=None) -> str:
    """Consulta barata (cada minuto, aparte del ciclo de 20 min): pide presta.json con If-None-Match /
    If-Modified-Since; si el servidor dice «sin cambios» (304) y nada local cambió, no hace nada más. Si la
    orden cambió, o hay una orden para este equipo y su proceso de fondo no está vivo, llama a revisar().
    Devuelve qué hizo: "pronto", "igual", "revisado", "sin_red". Nunca lanza excepciones."""
    try:
        config = Path(config)
        d = _d(config)
        if (_dir(config) / "trasladado.json").exists():
            parar(config, "trasladado a otro equipo")
            return "trasladado"
        f = d / "vigia.json"
        try:
            v = json.loads(f.read_text())
        except (OSError, ValueError):
            v = {}
        if ahora() - float(v.get("hora", 0)) < VIGIA_CADA - 2:
            return "pronto"
        v["hora"] = ahora()
        cab = {"User-Agent": "nint-nodo"}
        if v.get("etag"):
            cab["If-None-Match"] = v["etag"]
        if v.get("modificado"):
            cab["If-Modified-Since"] = v["modificado"]
        if abrir is None:
            try:
                import nint_motor as mo
                ctx = mo._ctx()
            except ImportError:
                import ssl; ctx = ssl.create_default_context()
            abrir = lambda req: urllib.request.urlopen(req, timeout=20, context=ctx)
        cambio = False
        try:
            with abrir(urllib.request.Request(url_ordenes, headers=cab)) as r:
                cuerpo = r.read()
                h = r.headers
            cambio = cuerpo != (d / "vigia.ultimo").read_bytes() if (d / "vigia.ultimo").exists() else True
            (d / "vigia.ultimo").write_bytes(cuerpo)
            v["etag"], v["modificado"] = h.get("ETag"), h.get("Last-Modified")
        except urllib.error.HTTPError as e:
            if e.code != 304:
                f.write_text(json.dumps(v)); return "sin_red"
        except Exception:
            f.write_text(json.dumps(v)); return "sin_red"
        f.write_text(json.dumps(v))
        hace_falta = cambio
        if not hace_falta:   # sin cambios: ¿hay orden para mí y el fondo no está vivo (p. ej. se cayó)?
            try:
                o = json.loads((d / "vigia.ultimo").read_text())
                from nint_nodo import cargar_clave, publica
                hace_falta = (mi_orden(o, publica(cargar_clave(_dir(config) / "clave.pem"))) is not None
                              and not _vivo(pid_fondo(d)))
            except Exception:
                hace_falta = False
        if not hace_falta:
            return "igual"
        revisar(config, url_ordenes)
        return "revisado"
    except Exception as exc:
        try:
            registrar(_d(Path(config)), f"vigia: {type(exc).__name__}: {exc}")
        except Exception:
            pass
        return "sin_red"


def datos_papel(o: dict, pub: str) -> dict | None:
    """Lo que este equipo firmaría con la orden vigente: para qué coordinador, qué modelo y cuánta memoria.
    None si la orden no tiene un coordinador que use el trozo de este equipo."""
    orden = mi_orden(o, pub)
    if orden is None or es_coordinador(orden):
        return None
    puerto = int(orden["puerto"])
    for coord, c in sorted((o.get("prestamistas") or {}).items()):
        if not es_coordinador(c) or mi_orden(o, coord) is None:
            continue
        gb = dict(trozos_de(c)).get(puerto)
        if gb is None or int(gb) < 1:
            continue
        sh = [p["sha256"] for p in partes_modelo(c["modelo"])]
        import hashlib   # como nint_auditoria_partida.modelo_de_orden
        pesos = sh[0] if len(sh) == 1 else hashlib.sha256(":".join(sh).encode()).hexdigest()
        return {"coordinador": coord, "pesos_sha256": pesos, "memoria_gb": int(gb),
                "memoria_coordinador_gb": int(c.get("memoria_local_gb", 0)),
                "hasta": int(min(float(orden["hasta"]), float(c["hasta"])))}
    return None


def firmar_papel(config: Path, o: dict, url: str | None = None, abrir=None) -> str:
    """Papel de préstamo (nint_prestamo.py): lo firma este nodo y lo sube al buzón mientras presta, y otra vez
    solo si cambia el coordinador, el modelo, la memoria o el plazo. Solo en una red que pague el modelo
    partido ("pago_partido" en /v1/red). Si el envío falla se reintenta con el MISMO papel, sin adelantar ni
    atrasar la hora. Devuelve "no_paga", "nada", "igual", "enviado" o "reintentar"; nunca lanza excepciones."""
    d = _d(Path(config))
    try:
        from nint_nodo import cargar_clave, publica
        import nint_prestamo as pr
        url = (url or URL_ORDENES.split("/descargas/")[0]).rstrip("/")
        if abrir is None:
            try:
                import nint_motor as mo
                ctx = mo._ctx()
            except ImportError:
                import ssl; ctx = ssl.create_default_context()
            abrir = lambda req: urllib.request.urlopen(req, timeout=30, context=ctx)
        clave = cargar_clave(_dir(Path(config)) / "clave.pem")
        que = datos_papel(o, publica(clave))
        if que is None:
            return "nada"
        f = d / "papel.json"
        try:
            g = json.loads(f.read_text())
        except (OSError, ValueError):
            g = {}
        if g.get("que") == que and g.get("enviado"):
            return "igual"
        with abrir(urllib.request.Request(url + "/v1/red", headers={"User-Agent": "nint-nodo"})) as r:
            red = json.loads(r.read())
        if red.get("pago_partido") is not True:
            return "no_paga"
        if g.get("que") != que or g.get("papel", {}).get("red") != red["network"]:
            t = int(ahora())
            if que["hasta"] <= t:
                return "nada"
            g = {"que": que, "papel": pr.papel(clave, red["network"], que["coordinador"], que["pesos_sha256"],
                                               que["memoria_gb"], que["memoria_coordinador_gb"], t, que["hasta"])}
            f.write_text(json.dumps(g))
        with abrir(urllib.request.Request(url + "/v1/registros", data=json.dumps(g["papel"], ensure_ascii=False).encode(),
                                          headers={"Content-Type": "application/x-ndjson", "User-Agent": "nint-nodo"})) as r:
            res = json.loads(r.read())
        if res.get("guardados", 0) + res.get("repetidos", 0) < 1:
            registrar(d, "el buzón no aceptó el papel del préstamo; se reintenta")
            return "reintentar"
        g["enviado"] = True
        f.write_text(json.dumps(g))
        registrar(d, f"papel del préstamo firmado y enviado: {que['memoria_gb']} GB")
        return "enviado"
    except Exception as exc:
        registrar(d, f"papel del préstamo: {type(exc).__name__}: {exc}; se reintenta")
        return "reintentar"


def servir(config: Path, url_ordenes: str = URL_ORDENES):
    d = _d(config)
    (d / "fondo.pid").write_text(str(os.getpid()))
    procs = {"rpc": None, "ssh": None}
    fin = {"ya": False}

    def apagar(*_):
        fin["ya"] = True
    signal.signal(signal.SIGTERM, apagar)
    if hasattr(signal, "SIGINT"):
        signal.signal(signal.SIGINT, apagar)

    def matar(n):
        p = procs[n]
        if p and p.poll() is None:
            p.terminate()
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()
        procs[n] = None

    try:
        from nint_nodo import cargar_clave, publica
        pub = publica(cargar_clave(_dir(config) / "clave.pem"))
        o = leer_ordenes(url_ordenes)
        orden = mi_orden(o, pub)
        if not orden:
            return
        ssh = ssh_exe()
        if not ssh:
            registrar(d, "falta el programa ssh del sistema: no se puede prestar"); return
        rpc = buscar_rpc(config, o)
        llave, _ = clave_ssh(config, d)
        s = o["ssh"]
        kh = d / "known_hosts"
        hp = int(s.get("puerto", 22))   # OpenSSH guarda el puerto 22 sin corchetes
        nombre = s["host"] if hp == 22 else f"[{s['host']}]:{hp}"
        kh.write_text(f"{nombre} {s['clave_host']}\n")
        cache = d / "cache"; (cache / "rpc").mkdir(parents=True, exist_ok=True)
        man = None
        if por_trozos(orden):
            # Modo por trozos: antes de abrir el túnel, este equipo baja SOLO los pesos de sus capas (con
            # sha256 cada uno) a la caché del trozo de llama.cpp. Así quien dirige nunca le manda ceros.
            import nint_trozos as nt
            man, capas = leer_manifiesto(orden, d), capas_de(orden)
            raros = nt.limpiar_cache(man, capas, cache / "rpc")
            if raros:
                registrar(d, f"caché: borrados {len(raros)} ficheros que no son de este trozo")
            poner_estado(d, prestando=False, motivo=f"bajando su trozo del modelo (capas {capas[0]}-{capas[1] - 1})")

            def seguir_bajada():
                if fin["ya"]:
                    raise RuntimeError("apagado")
                b = motivo_bateria(_dir(config))
                if b or (_dir(config) / "pausa").exists():
                    raise RuntimeError(b or "en pausa")
            t0 = ahora()
            n = nt.preparar_cache(man, capas, cache / "rpc", seguir=seguir_bajada,
                                  aviso=lambda s: poner_estado(d, motivo=f"bajando su trozo: {s}"))
            registrar(d, f"trozo listo: capas {capas[0]}-{capas[1] - 1}, {n / 2 ** 30:.2f} GB bajados en {ahora() - t0:.0f} s")
        else:
            podar_cache(cache / "rpc", float(o.get("cache_max_gb", 30)))
        local = puerto_libre()
        env = dict(os.environ, LLAMA_CACHE=str(cache))
        fallos, ultima_lectura, papel_desde = 0, ahora(), 0
        poner_estado(d, prestando=True, desde=int(ahora()), puerto=int(orden["puerto"]), motivo="")
        while not fin["ya"]:
            if procs["rpc"] is None or procs["rpc"].poll() is not None:
                if procs["rpc"] is not None:
                    registrar(d, f"el trozo se cerró (código {procs['rpc'].returncode}); se relanza")
                    fallos += 1
                log = open(d / "trozo.log", "ab")
                procs["rpc"] = subprocess.Popen([str(rpc), "-H", "127.0.0.1", "-p", str(local), "-c"], env=env,
                                                stdin=subprocess.DEVNULL, stdout=log, stderr=log, cwd=str(d))
                time.sleep(2)
            if procs["ssh"] is None or procs["ssh"].poll() is not None:
                if procs["ssh"] is not None:
                    fallos += 1
                    registrar(d, f"túnel cerrado (código {procs['ssh'].returncode}); se reabre")
                    time.sleep(min(300, 10 * fallos))
                procs["ssh"] = subprocess.Popen(
                    [ssh, "-N", "-T", "-p", str(int(s.get("puerto", 22))), "-i", str(llave),
                     "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=yes",
                     "-o", f"UserKnownHostsFile={kh}", "-o", "GlobalKnownHostsFile=" + os.devnull,
                     "-o", "ExitOnForwardFailure=yes", "-o", "ServerAliveInterval=30", "-o", "ServerAliveCountMax=3",
                     "-o", "ConnectTimeout=30", "-R", f"127.0.0.1:{int(orden['puerto'])}:127.0.0.1:{local}",
                     f"{s['usuario']}@{s['host']}"],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=open(d / "tunel.log", "ab"))
            if fallos > 20:
                registrar(d, "demasiados fallos seguidos: se deja de prestar hasta el próximo ciclo"); break
            for _ in range(30):         # mira cada 2 s si el dueño necesita la memoria
                if fin["ya"]:
                    break
                time.sleep(2)
            b = motivo_bateria(_dir(config))
            if memoria_apretada() or b:
                registrar(d, f"el dueño necesita el equipo ({b or 'memoria'}): préstamo apagado"); break
            if man is not None:
                raros = nt.limpiar_cache(man, capas, cache / "rpc")
                if raros:   # llama.cpp guardó pesos que no tenía: le llegaron ceros, la carga no vale
                    registrar(d, f"fallo de caché ({len(raros)} pesos que no eran de este trozo): se apaga para que quien dirige no use ceros")
                    break
            if ahora() - ultima_lectura > REVISAR_CADA:
                ultima_lectura = ahora()
                o2 = leer_ordenes(url_ordenes)
                if o2 is not None and not mi_orden(o2, pub):
                    registrar(d, "la red ya no pide memoria a este equipo"); break
                o = o2 or o      # plazo renovado o reparto nuevo: pide papel nuevo
                if procs["ssh"] and procs["ssh"].poll() is None and procs["rpc"].poll() is None:
                    fallos = 0
            # Presta de verdad (trozo y túnel vivos desde hace un minuto): firma el papel para cobrar.
            if all(p and p.poll() is None for p in procs.values()) and ahora() >= papel_desde:
                papel_desde = ahora() + (REVISAR_CADA if firmar_papel(config, o, url_ordenes.split("/descargas/")[0]) != "enviado" else 0)
            poner_estado(d, prestando=True)
    except Exception as exc:
        registrar(d, f"servir: {type(exc).__name__}: {exc}")
    finally:
        matar("ssh"); matar("rpc")
        if pid_fondo(d) == os.getpid():
            (d / "fondo.pid").unlink(missing_ok=True)
        poner_estado(d, prestando=False)


# ---------- coordinador: modelo entero en este equipo, capas en los trozos ----------

def bajar_modelo(m: dict, md: Path, seguir=lambda: None, abrir=None, max_mbps: float = 0) -> Path:
    """Baja el modelo (cada fichero suyo, ver rutas_modelo) y devuelve el que se le pasa a llama-server
    (el único, o la primera parte)."""
    rutas = rutas_modelo(m, md)
    for p, final, parte in rutas:
        bajar_fichero(p, final, parte, md, seguir, abrir, max_mbps)
    return rutas[0][1]


def bajar_fichero(m: dict, final: Path, parte: Path, md: Path, seguir=lambda: None, abrir=None, max_mbps: float = 0) -> Path:
    """Baja un GGUF (m: "gguf_url", "sha256", "tamaño") por partes a `parte`, reanudando donde quedó
    (cabecera Range), y lo deja como `final` solo si el sha256 y el tamaño cuadran. seguir() devuelve un
    motivo para dejarlo (pausa, batería…) o None. Si el servidor no admite Range, empieza de cero."""
    import hashlib
    if final.exists():
        return final
    h = hashlib.sha256()
    ya = parte.stat().st_size if parte.exists() else 0
    if ya > m["tamaño"]:
        parte.unlink(); ya = 0
    if ya:
        with open(parte, "rb") as f:   # se rehace la huella de lo ya bajado (una lectura del disco)
            for b in iter(lambda: f.read(8 * 2 ** 20), b""):
                h.update(b)
    if abrir is None:
        try:
            import nint_motor as mo
            ctx = mo._ctx()
        except ImportError:
            import ssl; ctx = ssl.create_default_context()
        abrir = lambda req: urllib.request.urlopen(req, timeout=60, context=ctx)
    while ya < m["tamaño"]:
        motivo = seguir()
        if motivo:
            raise RuntimeError(f"descarga en espera: {motivo}")
        if disco_libre_gb(md) < MARGEN_DISCO_GB:
            raise RuntimeError("descarga en espera: queda poco disco")
        inicio, fin = ya, min(ya + PARTE, m["tamaño"]) - 1
        req = urllib.request.Request(m["gguf_url"], headers={"User-Agent": "nint-nodo", "Range": f"bytes={ya}-{fin}"})
        t0 = time.time()
        with abrir(req) as r:
            if getattr(r, "status", 206) == 200 and ya:   # sin Range: se empieza de nuevo
                parte.unlink(missing_ok=True); ya = 0; h = hashlib.sha256()
                continue
            with open(parte, "ab") as f:
                for b in iter(lambda: r.read(2 ** 20), b""):
                    if ya + len(b) > m["tamaño"]:
                        raise RuntimeError("el servidor manda más bytes que el tamaño fijado")
                    f.write(b); h.update(b); ya += len(b)
                    if getattr(r, "status", 206) == 206 and ya > fin:
                        break
        if max_mbps > 0:   # no comerse la conexión del dueño
            espera = (ya - inicio) * 8 / (max_mbps * 1e6) - (time.time() - t0)
            if espera > 0:
                time.sleep(min(espera, 60))
    if h.hexdigest() != m["sha256"]:
        parte.unlink(missing_ok=True)
        raise RuntimeError("el modelo bajado no tiene el sha256 fijado: se borra y se vuelve a empezar")
    parte.replace(final)
    return final


def sha256_fichero(f: Path) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(f, "rb") as x:
        for b in iter(lambda: x.read(8 * 2 ** 20), b""):
            h.update(b)
    return h.hexdigest()


def vivo_rpc(puerto: int, host: str = "127.0.0.1") -> bool:
    """El trozo responde al saludo RPC de llama.cpp (HELLO, protocolo 11 de b12977): que el túnel acepte
    la conexión no basta, la otra punta tiene que contestar."""
    import struct
    try:
        with socket.create_connection((host, puerto), timeout=5) as s:
            s.settimeout(15)
            s.sendall(bytes([14]) + struct.pack("<Q", 24) + bytes(24))
            buf = b""
            while len(buf) < 8 + 28:
                x = s.recv(64)
                if not x:
                    break
                buf += x
            return len(buf) >= 9 and struct.unpack("<Q", buf[:8])[0] == 28 and buf[8] == 11
    except OSError:
        return False


def buscar_llama(config: Path, o: dict) -> Path:
    cfg = json.loads(config.read_text())
    if cfg.get("llama_exe"):
        return Path(cfg["llama_exe"]).expanduser()
    import nint_motor as mo
    man = o.get("motor")
    if not mo.manifiesto_valido(man) or man.get("motor") != "llamacpp":
        raise RuntimeError("presta.json no trae un motor llama.cpp válido")
    return mo.instalar(man, _dir(config) / "motores")


def dispositivos(llama: Path, rpc: list) -> list:
    """[(nombre, descripción)] de llama-server --list-devices con esos trozos: primero los locales
    (MTL0, CUDA0…), después RPC0, RPC1… en el orden de --rpc."""
    import re
    args = [str(llama)] + (["--rpc", ",".join(rpc)] if rpc else []) + ["--list-devices"]
    out = subprocess.run(args, capture_output=True, text=True, timeout=120)
    return re.findall(r"^\s+([A-Za-z]+[0-9]+): (.*)$", out.stdout + out.stderr, re.M)


def reparto_capas(devs: list, rpc_mem: dict, local_gb: float) -> tuple[list, list]:
    """-dev y -ts: cada trozo RPC con la memoria que presta; la GPU local (si hay) con local_gb.
    BLAS/CPU no cuentan: lo que no va a un dispositivo se queda en la memoria normal del coordinador."""
    nombres, partes = [], []
    for nombre, desc in devs:
        if nombre.startswith("RPC"):
            ep = desc.split()[0]
            if ep in rpc_mem:
                nombres.append(nombre); partes.append(rpc_mem[ep])
        elif local_gb > 0 and nombre.rstrip("0123456789") in ("MTL", "CUDA", "Vulkan", "ROCm", "SYCL"):
            nombres.append(nombre); partes.append(local_gb); local_gb = 0
    return nombres, partes


def args_trozos(llama: Path, orden: dict, locales: dict, vivos: list, trozos: list, n_capas: int) -> tuple[list, list, list]:
    """Modo por trozos: cada capa va SOLO al trozo que la tiene en su caché (-ot de llama.cpp); no se puede
    sustituir un trozo caído por otro, así que tienen que responder todos. Las capas propias van a la GPU
    de este equipo si la tiene, si no a su procesador. Devuelve (args, dispositivos, capas por dispositivo)."""
    import nint_trozos as nt
    if len(vivos) != len(trozos):
        raise RuntimeError(f"solo responden {len(vivos)} de {len(trozos)} trozos (cada uno guarda capas distintas)")
    capas_trozo = {}
    for x in orden.get("trozos") or []:
        c = capas_de(x) if isinstance(x, dict) else None
        if c is None:
            raise RuntimeError("orden por trozos sin capas para algún trozo")
        capas_trozo[int(x["puerto"])] = c
    asig = {"coordinador": capas_de(orden)}
    rpc = [f"127.0.0.1:{locales[p]}" for p, _ in trozos]
    disp = {}
    for p, _ in trozos:
        asig[p] = capas_trozo[p]
        disp[p] = f"RPC0[127.0.0.1:{locales[p]}]"   # nombre del tipo de memoria del trozo en llama.cpp
    devs = dispositivos(llama, rpc)
    gpu = [n for n, _ in devs if n.rstrip("0123456789") in ("MTL", "CUDA", "Vulkan", "ROCm", "SYCL")]
    disp["coordinador"] = gpu[0] if gpu else "CPU"
    nombres = gpu[:1] + [n for n, _ in devs if n.startswith("RPC")]
    cubiertas = sorted(tuple(c) for c in asig.values() if c[1] > c[0])
    fin = 0
    for a, b in cubiertas:
        if a != fin:
            raise RuntimeError("la orden por trozos deja capas sin dueño")
        fin = b
    if fin != n_capas:
        raise RuntimeError("la orden por trozos deja capas sin dueño")
    return (["--rpc", ",".join(rpc), "-dev", ",".join(nombres)] + nt.args_ot(asig, disp),
            nombres, [asig["coordinador"]] + [asig[p] for p, _ in trozos])


def coordinar(config: Path, url_ordenes: str = URL_ORDENES, orden_fija: dict | None = None):
    """Proceso de fondo del coordinador: modelo bajado y comprobado, túnel -L a los trozos, y llama-server
    con --rpc escuchando solo en 127.0.0.1. Deja en estado.json "listo" y "url" para «probar».
    orden_fija: (pruebas) usar esa orden en vez de leer presta.json."""
    d = _d(config)
    (d / "fondo.pid").write_text(str(os.getpid()))
    if hasattr(os, "nice"):
        try:
            os.nice(10)   # prioridad baja: el dueño del equipo va primero
        except OSError:
            pass
    procs = {}
    procs_aparte = {}   # los que pueden terminar sin que el coordinador pare (la auditoría)
    fin = {"ya": False}

    def apagar(*_):
        fin["ya"] = True
    signal.signal(signal.SIGTERM, apagar)
    if hasattr(signal, "SIGINT"):
        signal.signal(signal.SIGINT, apagar)

    def matar(n):
        p = procs.pop(n, None) or procs_aparte.pop(n, None)
        if p and p.poll() is None:
            p.terminate()
            try:
                p.wait(15)
            except subprocess.TimeoutExpired:
                p.kill()

    try:
        cfg = json.loads(Path(config).read_text())
        from nint_nodo import cargar_clave, publica
        pub = publica(cargar_clave(_dir(config) / "clave.pem"))
        if orden_fija:
            o, orden = orden_fija, orden_fija["prestamistas"][pub]
        else:
            o = leer_ordenes(url_ordenes)
            orden = mi_orden(o, pub)
        if not es_coordinador(orden):
            return
        m = orden["modelo"]
        poner_estado(d, papel="coordinador", prestando=False, listo=False, modelo=m["nombre"], motivo="bajando el modelo")

        def seguir():
            if fin["ya"]:
                return "apagado"
            return motivo_bateria(_dir(config)) or (("en pausa" if (_dir(config) / "pausa").exists() else None))
        md = d / "modelos"; md.mkdir(exist_ok=True)
        t0 = ahora()
        man = None
        if por_trozos(orden):
            # Solo cabecera, pesos generales y sus capas; los pesos de los demás son huecos (no ocupan disco).
            import nint_trozos as nt
            man = leer_manifiesto(orden, d)
            sh = [p["sha256"] for p in partes_modelo(m)]
            if man["pesos_sha256"] != (sh[0] if len(sh) == 1 else hashlib.sha256(":".join(sh).encode()).hexdigest()):
                raise RuntimeError("el manifiesto de trozos es de otro modelo")

            def seguir_bajada():
                r = seguir()
                if r:
                    raise RuntimeError(r)
            gguf = nt.preparar_hueco(man, capas_de(orden), md / "trozos", seguir=seguir_bajada,
                                     aviso=lambda s: poner_estado(d, motivo=f"bajando su parte del modelo: {s}"))
            registrar(d, f"modelo {m['nombre']} por trozos: {nt.bytes_coordinador(man, capas_de(orden)) / 2 ** 30:.1f} GB en este equipo "
                         f"de {tamaño_modelo(m) / 2 ** 30:.1f} GB ({ahora() - t0:.0f} s)")
        else:
            gguf = bajar_modelo(m, md, seguir, max_mbps=float(orden.get("max_mbps", 0)))
        if man is None and not (md / f"{id_modelo(m)}.ok").exists():   # los ficheros pueden venir de antes: se comprueban una vez
            for p, final, _ in rutas_modelo(m, md):
                if final.stat().st_size != p["tamaño"] or sha256_fichero(final) != p["sha256"]:
                    final.unlink(missing_ok=True)
                    raise RuntimeError("el modelo guardado no cuadra con su sha256: se borra")
            (md / f"{id_modelo(m)}.ok").write_text(str(int(ahora())))
        if man is None:
            registrar(d, f"modelo {m['nombre']} listo en disco ({tamaño_modelo(m) / 2 ** 30:.1f} GB, "
                         f"{len(partes_modelo(m))} fichero(s), {ahora() - t0:.0f} s)")
        llama = buscar_llama(config, o)
        trozos = trozos_de(orden)

        # Túnel: cada trozo (puerto P en el servidor) aparece aquí en 127.0.0.1:L.
        if cfg.get("presta_sin_tunel"):   # (pruebas en un solo equipo) los trozos ya están en 127.0.0.1:P
            locales = {p: p for p, _ in trozos}
        else:
            ssh = ssh_exe()
            if not ssh:
                raise RuntimeError("falta el programa ssh del sistema")
            llave, _ = clave_ssh(config, d)
            s = o["ssh"]
            hp = int(s.get("puerto", 22))
            kh = d / "known_hosts"
            nombre = s["host"] if hp == 22 else "[%s]:%d" % (s["host"], hp)   # OpenSSH: el 22 va sin corchetes
            kh.write_text(f"{nombre} {s['clave_host']}\n")
            locales = {p: puerto_libre() for p, _ in trozos}
            fw = []
            for p, l in locales.items():
                fw += ["-L", f"127.0.0.1:{l}:127.0.0.1:{p}"]
            procs["ssh"] = subprocess.Popen(
                [ssh, "-N", "-T", "-p", str(hp), "-i", str(llave), "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
                 "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={kh}", "-o", "GlobalKnownHostsFile=" + os.devnull,
                 "-o", "ExitOnForwardFailure=yes", "-o", "ServerAliveInterval=30", "-o", "ServerAliveCountMax=3",
                 "-o", "ConnectTimeout=30", *fw, f"{s.get('usuario_coordinador', USUARIO_COORD)}@{s['host']}"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=open(d / "tunel.log", "ab"))

        # Trozos vivos (hasta 2 min): solo se usan los que contestan al saludo RPC.
        limite = ahora() + 120
        while True:
            vivos = [(p, mem) for p, mem in trozos if vivo_rpc(locales[p])]
            if len(vivos) == len(trozos) or ahora() > limite or fin["ya"]:
                break
            time.sleep(5)
        if man is not None:
            args, nombres, partes = args_trozos(llama, orden, locales, vivos, trozos, man["capas"])
            puerto = puerto_libre()
            args = [str(llama), "-m", str(gguf), "--host", "127.0.0.1", "--port", str(puerto),
                    "-c", str(int(orden.get("contexto", 4096))), "-np", "1", "--no-webui", "-ngl", "999"] + args
        local_gb = float(orden.get("memoria_local_gb", 0))
        rpc_mem = {f"127.0.0.1:{locales[p]}": mem for p, mem in vivos}
        total = sum(rpc_mem.values()) + local_gb
        necesita = tamaño_modelo(m) / 2 ** 30 * 1.1
        if man is None and total < necesita:
            raise RuntimeError(f"solo responden {len(vivos)} de {len(trozos)} trozos ({total:.0f} GB; el modelo pide ~{necesita:.0f} GB)")
        rpc = list(rpc_mem)
        devs = dispositivos(llama, rpc) if man is None else []
        sin_gpu_local = not any(n.rstrip("0123456789") in ("MTL", "CUDA", "Vulkan", "ROCm", "SYCL") for n, _ in devs)
        if man is None and sin_gpu_local and local_gb > 0:
            # Sin GPU, la parte de este equipo va a un trozo propio en 127.0.0.1 (mismo binario que los prestamistas).
            rpc_exe = buscar_rpc(config, o)
            lp = puerto_libre()
            procs["rpc_local"] = subprocess.Popen([str(rpc_exe), "-H", "127.0.0.1", "-p", str(lp)],
                                                  stdin=subprocess.DEVNULL, stdout=open(d / "trozo.log", "ab"),
                                                  stderr=subprocess.STDOUT, cwd=str(d))
            for _ in range(30):
                if vivo_rpc(lp):
                    break
                time.sleep(1)
            rpc_mem[f"127.0.0.1:{lp}"] = local_gb; rpc = list(rpc_mem); local_gb = 0
            devs = dispositivos(llama, rpc)
        if man is None:
            nombres, partes = reparto_capas(devs, rpc_mem, local_gb)
            if not nombres:
                raise RuntimeError(f"llama-server no ve los trozos: {devs}")
            puerto = puerto_libre()
            args = [str(llama), "-m", str(gguf), "--host", "127.0.0.1", "--port", str(puerto),
                    "-c", str(int(orden.get("contexto", 4096))), "-np", "1", "--no-webui",
                    "-ngl", "999", "--rpc", ",".join(rpc), "-dev", ",".join(nombres), "-ts", ",".join(f"{x:g}" for x in partes)]
        registrar(d, "llama-server partido: " + " ".join(args[3:]))
        procs["llama"] = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=open(d / "coordinador.log", "ab"),
                                          stderr=subprocess.STDOUT, cwd=str(d))
        url = f"http://127.0.0.1:{puerto}"
        t0 = ahora()
        poner_estado(d, motivo="cargando el modelo en los trozos", url=url, dispositivos=nombres, reparto=partes)
        limite = ahora() + float(orden.get("carga_max_s", 4 * 3600))   # las capas viajan por internet
        while not fin["ya"]:
            if procs["llama"].poll() is not None:
                raise RuntimeError(f"llama-server se cerró al cargar (código {procs['llama'].returncode}); ver coordinador.log")
            try:
                with urllib.request.urlopen(url + "/health", timeout=5) as r:
                    if r.status == 200:
                        break
            except Exception:
                pass
            if ahora() > limite:
                raise RuntimeError("llama-server no terminó de cargar a tiempo")
            time.sleep(3)
        if fin["ya"]:
            return
        registrar(d, f"llama-server listo en {url} ({ahora() - t0:.0f} s de carga, {len(nombres)} dispositivos)")
        poner_estado(d, listo=True, prestando=True, motivo="", carga_s=round(ahora() - t0, 1))
        # Auditoría del modelo partido (nint_auditoria_partida.py, reanudable): se lanza una vez por carga, en
        # otro proceso; si termina o se cae, el coordinador sigue sirviendo. Sus resultados se quedan en disco.
        (d / "orden-coordinador.json").write_text(json.dumps({**orden, "publicado": o.get("publicado")}, ensure_ascii=False))
        aud = auditor(d, cfg.get("archivos_url")) if orden.get("auditar", True) and not cfg.get("no_auditar_partido") else None
        if aud:
            entorno = dict(os.environ, PYTHONPATH=os.pathsep.join([str(Path(__file__).resolve().parent), os.environ.get("PYTHONPATH", "")]))
            procs_aparte["auditoria"] = subprocess.Popen([sys.executable, str(aud), "todo", "--config", str(Path(config).resolve())],
                                                         stdin=subprocess.DEVNULL, stdout=open(d / "auditoria.log", "ab"),
                                                         stderr=subprocess.STDOUT, cwd=str(d), env=entorno)

        ultima = ahora()
        while not fin["ya"]:
            for _ in range(30):
                if fin["ya"]:
                    break
                time.sleep(2)
            caidos = [n for n, p in procs.items() if p.poll() is not None]
            if caidos:
                registrar(d, f"se cayó {', '.join(caidos)}: el coordinador se apaga y vuelve a arrancar en el próximo ciclo"); break
            b = motivo_bateria(_dir(config))
            if b or memoria_apretada():
                registrar(d, f"el dueño necesita el equipo ({b or 'memoria'}): coordinador apagado"); break
            if not orden_fija and ahora() - ultima > REVISAR_CADA:
                ultima = ahora()
                o2 = leer_ordenes(url_ordenes)
                sin_hasta = lambda x: x and {k: v for k, v in x.items() if k != "hasta"}   # renovar el plazo no reinicia
                if o2 is not None and sin_hasta(mi_orden(o2, pub)) != sin_hasta(orden):
                    registrar(d, "la red cambió la orden del coordinador"); break
            poner_estado(d, listo=True)
    except Exception as exc:
        registrar(d, f"coordinar: {type(exc).__name__}: {exc}")
        poner_estado(d, motivo=f"{exc}")
    finally:
        matar("auditoria"); matar("llama"); matar("rpc_local"); matar("ssh")
        if pid_fondo(d) == os.getpid():
            (d / "fondo.pid").unlink(missing_ok=True)
        poner_estado(d, prestando=False, listo=False)


AUDITORIA = ("nint_auditoria_partida.py", "experimento_controlado.py")


def auditor(d: Path, base: str | None = None) -> Path | None:
    """El auditor del modelo partido: junto a este fichero o, si no, bajado del buzón (/archivos/) y comprobado
    contra su SHA256SUMS, en d/auditoria-codigo/. None si no se puede (el coordinador sirve igual)."""
    aqui = Path(__file__).resolve().parent
    if all((aqui / n).exists() for n in AUDITORIA):
        return aqui / AUDITORIA[0]
    import hashlib
    base = base or URL_ORDENES.split("/descargas/")[0]
    try:
        import nint_motor as mo
        ctx = mo._ctx()
    except ImportError:
        import ssl; ctx = ssl.create_default_context()
    dest = d / "auditoria-codigo"; dest.mkdir(exist_ok=True)
    try:
        def bajar(n):
            req = urllib.request.Request(f"{base}/archivos/{n}", headers={"User-Agent": "nint-nodo"})
            with urllib.request.urlopen(req, timeout=60, context=ctx) as r:
                return r.read()
        sumas = {l.split()[-1].lstrip("*"): l.split()[0] for l in bajar("SHA256SUMS").decode().splitlines() if len(l.split()) == 2}
        for n in AUDITORIA:
            x = bajar(n)
            if hashlib.sha256(x).hexdigest() != sumas.get(n):
                registrar(d, f"auditoría: {n} del buzón no cuadra con SHA256SUMS; no se audita")
                return None
            (dest / n).write_bytes(x)
        return dest / AUDITORIA[0]
    except Exception as exc:
        registrar(d, f"auditoría: no se pudo bajar el auditor ({type(exc).__name__}: {exc})")
        return None


def probar(config: Path, pregunta: str = "Di en una frase qué es la memoria de un ordenador.", n: int = 32) -> dict:
    """Una pregunta al llama-server del coordinador (local, temperatura 0)."""
    d = _d(config)
    e = json.loads((d / "estado.json").read_text())
    if not e.get("listo") or not e.get("url"):
        raise SystemExit(f"el coordinador no está listo: {e.get('motivo') or e}")
    cuerpo = json.dumps({"prompt": pregunta, "n_predict": n, "temperature": 0, "seed": 0, "top_k": 1, "cache_prompt": False}).encode()
    t = time.time()
    req = urllib.request.Request(e["url"] + "/completion", data=cuerpo, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=1800) as r:
        res = json.loads(r.read())
    s = time.time() - t
    tk = res.get("timings", {})
    return {"respuesta": res.get("content", ""), "segundos": round(s, 2), "tokens": tk.get("predicted_n"),
            "tokens_por_s": round(tk.get("predicted_per_second") or 0, 2), "dispositivos": e.get("dispositivos"),
            "reparto": e.get("reparto")}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("orden", choices=("revisar", "vigia", "servir", "coordinar", "probar", "estado", "parar"))
    ap.add_argument("--config", type=Path, required=True)
    ap.add_argument("--ordenes", default=URL_ORDENES, help="(pruebas) otra dirección para presta.json")
    ap.add_argument("--orden-fija", type=Path, help="(pruebas, con coordinar) presta.json local en vez de la red")
    ap.add_argument("--pregunta", help="con probar: el texto que se manda al modelo")
    ap.add_argument("--n", type=int, default=32, help="con probar: palabras (tokens) de la respuesta")
    a = ap.parse_args()
    if a.orden == "revisar":
        revisar(a.config, a.ordenes)
    elif a.orden == "vigia":
        print(vigia(a.config, a.ordenes))
    elif a.orden == "servir":
        servir(a.config, a.ordenes)
    elif a.orden == "coordinar":
        coordinar(a.config, a.ordenes, json.loads(a.orden_fija.read_text()) if a.orden_fija else None)
    elif a.orden == "probar":
        print(json.dumps(probar(a.config, a.pregunta or "Di en una frase qué es la memoria de un ordenador.", a.n),
                         ensure_ascii=False, indent=1))
    elif a.orden == "parar":
        parar(a.config, "a mano")
    else:
        d = _d(a.config)
        try:
            e = json.loads((d / "estado.json").read_text())
        except (OSError, ValueError):
            e = {}
        e["fondo_vivo"] = _vivo(pid_fondo(d))
        print(json.dumps(e, ensure_ascii=False))


if __name__ == "__main__":
    main()
