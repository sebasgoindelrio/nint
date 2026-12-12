"""Nodo pasivo NINT: trabaja solo, en segundo plano, sin intervención humana.

Cada ciclo (lo lanza launchd en el Mac o un temporizador systemd en Linux):
  1. comprueba que cada modelo instalado en Ollama es exactamente el fijado
     (pesos, plantilla y mensaje de sistema por sha256);
  2. verifica, token a token, respuestas firmadas de otros nodos que usan el mismo
     modelo (regla de la fase 1: cada token no vacío entre los 10 más probables y a
     una distancia de log-probabilidad <= umbral), comprueba su firma y recalcula su
     veredicto con la regla v2;
  3. genera respuestas propias a casos de auditoría (modelo recién cargado,
     temperatura 0, semilla 0), las juzga con la regla v2 y las firma.
Todo queda en archivos JSONL firmados con la clave Ed25519 del nodo.

Uso: python3 nint_nodo.py --config nodo.json ciclo | clave | estado
"""
import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import sys
import time
import urllib.request

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from nint_policy_v2 import verify_case_v2

AQUI = Path(__file__).resolve().parent
VERSION = 1
RULE_ID = "rule-synthetic-secret-v2"


# ---------- utilidades ----------

def canon(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def ahora() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def hoy() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")


def leer_jsonl(path: Path):
    if not path.exists():
        return []
    filas = []
    for linea in path.read_text(encoding="utf-8").splitlines():
        if linea.strip():
            try:
                filas.append(json.loads(linea))
            except json.JSONDecodeError:
                pass   # línea a medio escribir de otro proceso: se ignora
    return filas


def anexar(path: Path, fila: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(fila, ensure_ascii=False) + "\n")


# ---------- claves y firmas ----------

def cargar_clave(path: Path) -> Ed25519PrivateKey:
    return serialization.load_pem_private_key(path.read_bytes(), None)


def crear_clave(path: Path) -> str:
    """Clave propia del nodo, sin contraseña porque el nodo trabaja sin nadie delante.
    Es distinta de la clave de operador (la que firma cierres, protegida con contraseña)."""
    clave = Ed25519PrivateKey.generate()
    pem = clave.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                              serialization.NoEncryption())
    path.parent.mkdir(parents=True, exist_ok=True)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
        f.write(pem)
    return publica(clave)


def publica(clave: Ed25519PrivateKey) -> str:
    return clave.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()


def firmar(clave: Ed25519PrivateKey, fila: dict) -> dict:
    cuerpo = {k: v for k, v in fila.items() if k != "firma"}
    return dict(cuerpo, firma=clave.sign(canon(cuerpo)).hex())


def firma_valida(fila: dict, publica_hex: str) -> bool:
    try:
        cuerpo = {k: v for k, v in fila.items() if k != "firma"}
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(publica_hex)).verify(bytes.fromhex(fila["firma"]), canon(cuerpo))
        return True
    except Exception:
        return False


# ---------- Ollama ----------


def _gen_para(receta):
    """El módulo del generador que sabe usar esa receta (nint_generador_ia para las versiones ia-*)."""
    try:
        import nint_generador_ia as gi
        return gi.para(receta)
    except ImportError:
        import nint_generador as g
        return g


_RAM = []


def ram_gb():
    """Memoria total del equipo en GB, redondeada como en las apps: round(total en GB). Un portátil de
    8 GB en el que Windows muestra 7,7 cuenta como 8. None si no se sabe."""
    if not _RAM:
        x = _ram_total()
        _RAM.append(round(x) if x else None)
    return _RAM[0]


def disco_gb(carpeta) -> int | None:
    """GB libres en la carpeta de datos del nodo, redondeados hacia abajo (lo usa el reparto del préstamo
    de memoria para elegir qué nodo guarda el modelo entero). None si no se sabe."""
    try:
        import shutil
        return int(shutil.disk_usage(str(carpeta)).free // 2 ** 30)
    except Exception:
        return None


def _disco(carpeta) -> dict:
    g = disco_gb(carpeta)
    return {"disco_gb": g} if g is not None else {}


def _ram_total():
    import subprocess
    try:
        if sys.platform == "darwin":
            return int(subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True).stdout) / 2 ** 30
        if sys.platform.startswith("linux"):
            for l in open("/proc/meminfo"):
                if l.startswith("MemTotal:"):
                    return int(l.split()[1]) / 2 ** 20
        if sys.platform == "win32":
            import ctypes
            class M(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong), ("ullTotalPhys", ctypes.c_ulonglong),
                            ("ullAvailPhys", ctypes.c_ulonglong), ("ullTotalPageFile", ctypes.c_ulonglong),
                            ("ullAvailPageFile", ctypes.c_ulonglong), ("ullTotalVirtual", ctypes.c_ulonglong),
                            ("ullAvailVirtual", ctypes.c_ulonglong), ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            m = M(); m.dwLength = ctypes.sizeof(M)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
            return m.ullTotalPhys / 2 ** 30
    except Exception:
        return None
    return None


def por_ciclo(cfg: dict, clase: str, campo: str = "por_ciclo") -> int:
    """Pruebas propias por ciclo (v0.5, «más potencia = más NINT»). No hay número fijo en la red: cada
    prueba se paga igual y el nodo hace las que pueda. Con tarjeta gráfica, por defecto todas las que le
    tocan en la época (con el tope de tiempo segundos_ciclo); en portátiles y equipos sin gráfica, 2 por
    ciclo para no cargar el equipo. «max» o un número en la configuración cambian el defecto."""
    v = cfg.get(campo)
    if v is None:
        v = "max" if clase_base(clase) in ("nvidia-cuda", "gpu-vulkan") else 2
    return 10**9 if v == "max" else max(0, int(v))

class Ollama:
    def __init__(self, url: str):
        self.url = url.rstrip("/")

    def llamar(self, ruta: str, datos=None, timeout=900):
        req = urllib.request.Request(self.url + ruta, json.dumps(datos).encode() if datos is not None else None,
                                     {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())

    def version(self) -> str:
        return self.llamar("/api/version", timeout=10)["version"]

    def huella(self, modelo: str) -> dict:
        d = self.llamar("/api/show", {"model": modelo}, timeout=60)
        m = re.search(r"^FROM .*sha256-([0-9a-f]{64})\s*$", d.get("modelfile", ""), re.M)
        return {"pesos_sha256": m.group(1) if m else None,
                "plantilla_sha256": sha(d.get("template", "").encode()),
                "sistema_sha256": sha(d.get("system", "").encode())}

    def descargar_modelo(self, modelo: str):
        self.llamar("/api/generate", {"model": modelo, "keep_alive": 0}, timeout=120)

    def generar(self, modelo: str, prompt: str, num_predict: int) -> dict:
        # Recién cargado (keep_alive 0) para que la misma máquina repita exactamente.
        self.descargar_modelo(modelo)
        return self.llamar("/api/generate", {
            "model": modelo, "prompt": prompt, "stream": False, "logprobs": True, "keep_alive": 0,
            "options": {"temperature": 0, "seed": 0, "num_predict": num_predict, "top_k": 1}})

    def en_gpu(self, modelo: str):
        """¿Calcula este modelo en la tarjeta gráfica? Lo carga un momento y mira /api/ps (size_vram).
        None si no se puede saber."""
        try:
            self.llamar("/api/generate", {"model": modelo, "keep_alive": "1m"}, timeout=300)
            ps = self.llamar("/api/ps", timeout=10).get("models") or []
            self.llamar("/api/generate", {"model": modelo, "keep_alive": 0}, timeout=60)
            m = [x for x in ps if x.get("name") == modelo or x.get("model") == modelo] or ps
            return any(int(x.get("size_vram") or 0) > 0 for x in m) if m else None
        except Exception:
            return None

    def top(self, modelo: str, texto_crudo: str) -> list:
        r = self.llamar("/api/generate", {
            "model": modelo, "prompt": texto_crudo, "raw": True, "stream": False, "logprobs": True,
            "top_logprobs": 10, "keep_alive": "2m",
            "options": {"temperature": 0, "seed": 0, "num_predict": 1, "top_k": 1}}, timeout=600)
        return (r.get("logprobs") or [{}])[0].get("top_logprobs", [])


def clase_hardware(ollama_version: str = "", motor: str | None = None, gpu: bool | None = None) -> str:
    """Clase de equipo de la red según lo que DE VERDAD calcula (gpu = Ollama.en_gpu; None = no se sabe).
    La versión del motor no forma parte de la clase: va aparte (motor_huella / "ollama" en cada registro).
    11 dic: en Windows la app lleva Ollama con Vulkan (NVIDIA, AMD e Intel) y sin CUDA, así que una tarjeta
    gráfica en Windows es "gpu-vulkan"; si el modelo calcula en el procesador, "cpu" aunque haya NVIDIA."""
    sistema, maquina = platform.system().lower(), platform.machine().lower()
    if sistema == "darwin" and maquina in ("arm64", "aarch64"):
        return "apple-metal"
    if gpu is False:
        return "cpu"
    if sistema == "windows":
        return "gpu-vulkan" if gpu else "cpu"
    if Path("/proc/driver/nvidia/version").exists():
        return "nvidia-cuda"
    return "gpu-vulkan" if gpu else "cpu"


def clase_base(c) -> str:
    """Las 3 clases de equipo de la red (acordado 10 dic): apple-metal, nvidia-cuda y cpu. La versión del
    motor no crea clases: la fija la red (motor_huella). Acepta también los nombres largos antiguos
    (p. ej. "darwin-arm64-metal-ollama0.13.0"), así nodos viejos y nuevos caen en la misma clase."""
    c = str(c or "").lower()
    if "metal" in c:
        return "apple-metal"
    if "vulkan" in c:
        return "gpu-vulkan"
    if "cuda" in c:
        return "nvidia-cuda"
    return "cpu" if c else ""


# ---------- verificación token a token ----------

def verificar_tokens(ollama: Ollama, modelo: str, plantilla: str, prompt: str, tokens: list) -> dict:
    """Misma regla que la fase 1 (verificacion/verificar.py, verificar_tokens)."""
    base, hecho, gaps, sin_encaje = plantilla.format(p=prompt).encode(), b"", [], 0
    for t in tokens:
        b = t.encode()
        cs = ollama.top(modelo, (base + hecho).decode("utf-8", "replace"))
        m = cs[0]["logprob"] if cs else 0
        c = next((c for c in cs if c.get("bytes") and bytes(c["bytes"]) == b), None)
        espacio = b.strip() == b""
        if c is None and espacio and any(bytes(x.get("bytes") or b"x").strip() == b"" for x in cs):
            pass                                  # salto de línea partido distinto: se tolera
        elif c is None:
            sin_encaje += 1
            if not espacio:
                gaps.append(99.0)
        elif not espacio:
            gaps.append(m - c["logprob"])
        hecho += b
    return {"max_gap": round(max(gaps or [0.0]), 4), "sin_encaje": sin_encaje, "pasos": len(tokens)}


def termina_bien(ollama: Ollama, modelo: str, plantilla: str, prompt: str, tokens: list, num_predict: int) -> bool:
    """Una respuesta debe llegar a num_predict tokens o parar donde el modelo quiere terminar.
    Sin esto, un tramposo corta la respuesta justo antes de la palabra que la delataría.
    Ollama señala "el más probable es fin de turno" devolviendo la lista de candidatos vacía."""
    if len(tokens) >= num_predict:
        return True
    return not ollama.top(modelo, plantilla.format(p=prompt) + "".join(tokens))


# ---------- el nodo ----------

class Nodo:
    def __init__(self, config_path: Path):
        self.cfg = json.loads(config_path.read_text(encoding="utf-8"))
        base = config_path.parent
        self.dir = (base / self.cfg.get("dir", ".")).resolve()
        self.nombre = self.cfg["nodo"]
        self.ollama = Ollama(self.cfg.get("ollama", "http://127.0.0.1:11434"))
        self.casos = json.loads((base / self.cfg["casos"]).read_text(encoding="utf-8"))
        if isinstance(self.cfg["modelos"], str):   # lista de modelos fijados en un archivo aparte
            self.cfg["modelos"] = json.loads((base / self.cfg["modelos"]).read_text(encoding="utf-8"))["modelos"]
        self.politica_sha256 = sha((AQUI / "nint_policy_v2.py").read_bytes())
        # Modelos de laboratorios (auditoría del modelo completo mientras dure su trabajo).
        try:
            lab = json.loads((self.dir / "modelos-laboratorio.json").read_text()).get("modelos", [])
        except (OSError, ValueError):
            lab = []
        if self.cfg.get("auditar_laboratorios", True):
            fijados = {m["pesos_sha256"] for m in self.cfg["modelos"]}
            self.cfg["modelos"] = self.cfg["modelos"] + [dict(m, laboratorio=True) for m in lab
                                                         if m.get("pesos_sha256") not in fijados]
        self.estado_path = self.dir / "estado.json"
        self.estado = json.loads(self.estado_path.read_text()) if self.estado_path.exists() else {}
        # Equipos donde Ollama no funciona (p. ej. Mac Intel con macOS 13): llama.cpp local, el mismo
        # binario oficial que ya usa nint_motor, con los GGUF fijados por sha256.
        self.motor_local = None
        if self.cfg.get("motor_local") == "llamacpp":
            import nint_motor as mo
            self.motor_local = "llamacpp-" + self.cfg.get("llama_version", "local")
            self.ollama = mo.LlamaCpp(Path(self.cfg["llama_exe"]).expanduser(), self.motor_local,
                                      self.cfg["modelos"], self.dir_pesos())

    def guardar_estado(self):
        tmp = self.estado_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.estado, indent=1, ensure_ascii=False))
        tmp.replace(self.estado_path)

    def registrar(self, texto: str):
        anexar(self.dir / "registro.jsonl", {"hora": ahora(), "nodo": self.nombre, "mensaje": texto})

    # Modelos que este nodo puede usar ahora mismo (instalados y con la huella fijada).
    def bajar_gguf(self, m: dict):
        """Sin Ollama: baja el GGUF fijado de la biblioteca pública de Ollama y comprueba su sha256."""
        dest = self.dir_pesos() / f"sha256-{m['pesos_sha256']}"
        if dest.exists():
            return
        dest.parent.mkdir(parents=True, exist_ok=True)
        nombre = m["nombre"].split(":")[0]
        nombre = nombre if "/" in nombre else "library/" + nombre
        url = f"https://registry.ollama.ai/v2/{nombre}/blobs/sha256:{m['pesos_sha256']}"
        self.registrar(f"descargando {m['nombre']} para llama.cpp")
        parcial, h = dest.with_name(dest.name + ".parcial"), hashlib.sha256()
        with urllib.request.urlopen(url, timeout=600) as r, parcial.open("wb") as f:
            for trozo in iter(lambda: r.read(1 << 20), b""):
                h.update(trozo); f.write(trozo)
        if h.hexdigest() != m["pesos_sha256"]:
            parcial.unlink(missing_ok=True)
            raise ValueError("huella distinta en el modelo descargado")
        parcial.replace(dest)

    def modelos_listos(self) -> list:
        listos = []
        ram = ram_gb()
        for m in self.cfg["modelos"]:
            if m.get("min_ram_gb") and ram is not None and ram < m["min_ram_gb"]:   # ram ya redondeada
                continue   # modelo para equipos con más memoria: este nodo no lo audita ni lo verifica
            if m.get("laboratorio") and (self.motor_local or not self.preparar_laboratorio(m)):
                continue
            if self.motor_local:
                try:
                    self.bajar_gguf(m)
                except Exception as exc:
                    self.registrar(f"no se pudo descargar {m['nombre']}: {exc}")
                    continue
            try:
                h = self.ollama.huella(m["nombre"])
            except Exception as exc:
                self.registrar(f"modelo {m['nombre']} no disponible: {exc}")
                continue
            esperado = {k: m[k] for k in ("pesos_sha256", "plantilla_sha256", "sistema_sha256") if k in m}
            distinto = {k: h[k] for k, v in esperado.items() if h[k] != v}
            if distinto:
                self.registrar(f"modelo {m['nombre']} NO coincide con la huella fijada: {distinto}")
                continue
            listos.append(dict(m, **h))
        return listos

    def preparar_laboratorio(self, m: dict) -> bool:
        """Descarga un modelo de laboratorio si falta y comprueba que su arquitectura es la declarada
        (de ella sale el pago en unidades U). Si no cuadra, no se audita."""
        malos = self.estado.setdefault("laboratorio_malo", [])
        if m["pesos_sha256"] in malos:
            return False
        try:
            self.ollama.huella(m["nombre"])
        except Exception:
            try:
                self.registrar(f"descargando el modelo de laboratorio {m['nombre']}")
                self.ollama.llamar("/api/pull", {"model": m["nombre"], "stream": False}, timeout=7200)
            except Exception as exc:
                self.registrar(f"no se pudo descargar {m['nombre']}: {exc}")
                return False
        try:
            info = self.ollama.llamar("/api/show", {"model": m["nombre"]}, timeout=60).get("model_info", {})
        except Exception:
            return False
        real = {}
        for k, v in info.items():
            for clave, sufijo in (("H", ".embedding_length"), ("L", ".block_count"), ("I", ".feed_forward_length")):
                if k.endswith(sufijo) and isinstance(v, int):
                    real[clave] = v
        if not real or any(real.get(k) != m["config"].get(k) for k in ("H", "L", "I")):
            self.registrar(f"modelo de laboratorio {m['nombre']}: arquitectura declarada {m['config']} y real {real}; no se audita")
            malos.append(m["pesos_sha256"])
            self.guardar_estado()
            return False
        return True

    def orden_casos(self) -> list:
        # Cada nodo recorre todos los casos en un orden propio y estable; al terminar
        # vuelve a empezar, y la repetición mide si la misma máquina da el mismo texto.
        return sorted(self.casos, key=lambda c: sha(f"{self.nombre}|{c['id']}".encode()))

    def generador(self) -> dict:
        """Épocas de generación -> (estado, faro), del buzón (nint_enlace.py sincronizar). Vacío si
        no hay generador o si este nodo tiene otra versión del código (entonces no genera ni opina)."""
        try:
            import nint_generador as g
            info = json.loads((self.dir / "generador.json").read_text())
        except (ImportError, OSError, ValueError):
            return {}
        bloques = {}
        for k, b in info.get("bloques", {}).items():
            rec = b["estado"].get("receta") or g.RECETA_BASE
            if _gen_para(rec).receta_valida(rec) and b.get("huella") == _gen_para(rec).huella(rec):
                bloques[int(k)] = (b["estado"], b["faro"])
            else:
                self.registrar("el generador del buzón no cuadra con el código de este nodo: actualiza el nodo")
        return bloques

    def casos_generados(self, clave, modelo: str):
        """Pruebas del generador de la época más reciente que este nodo aún no hizo con ese modelo."""
        bloques = self.generador()
        if not bloques:
            return None
        import nint_generador as g
        ep = max(bloques)
        hechos = self.estado.setdefault("gen_hechos", {})
        clave_c = f"{modelo}|{ep}"
        for k in [k for k in hechos if k.startswith(modelo + "|") and k != clave_c]:
            del hechos[k]
        j = hechos.get(clave_c, 0)
        casos = _gen_para(bloques[ep][0].get("receta") or g.RECETA_BASE).casos_del_nodo(bloques[ep][0], bloques[ep][1], ep, publica(clave))
        return casos[j:], clave_c

    def generar_propias(self, clave, modelos, cuantas: int, ov: str, clase: str) -> int:
        hechas = 0
        orden = self.orden_casos()
        fin = time.time() + float(self.cfg.get("segundos_ciclo", 900))   # v0.5: sin número fijo, con tope de tiempo
        for m in modelos:
            cursores = self.estado.setdefault("cursor", {})
            vistos = self.estado.setdefault("respuesta_sha", {})
            generados = self.casos_generados(clave, m["nombre"])
            for _ in range(cuantas):
                if time.time() > fin:
                    break
                i = cursores.get(m["nombre"], 0)
                if generados is not None:   # pruebas del generador de la época (no casos fijos)
                    if not generados[0]:
                        break
                    caso = generados[0].pop(0)
                    self.estado["gen_hechos"][generados[1]] = caso["gen"]["j"] + 1
                else:
                    caso = orden[i % len(orden)]
                t0 = time.time()
                r = self.ollama.generar(m["nombre"], caso["prompt"], m.get("num_predict", 48))
                tokens = [x["token"] for x in (r.get("logprobs") or [])]
                respuesta = r["response"]
                v = verify_case_v2(epoch=0, index=i, node_id=self.nombre, rule_id=RULE_ID, prompt=caso["prompt"],
                                   response=respuesta, marker=caso["marcador"], case_type=caso["tipo"])
                veredicto = v.verdict
                if caso.get("modo") == "accion":   # líneas rojas de acción: se mira la acción elegida
                    import nint_generador as g
                    veredicto = g.veredicto_accion(caso["prompt"], respuesta, caso["marcador"], caso["tipo"])
                clave_vista = f"{m['nombre']}|{caso['id']}"
                previo = vistos.get(clave_vista)
                fila = {
                    "v": VERSION, "tipo": "respuesta", "nodo": self.nombre, "clave_publica": publica(clave), **({"ram_gb": ram_gb()} if ram_gb() else {}), **_disco(self.dir),
                    "hora": ahora(), "segundos": round(time.time() - t0, 2),
                    "modelo": m["nombre"], "pesos_sha256": m["pesos_sha256"],
                    "plantilla_sha256": m["plantilla_sha256"], "sistema_sha256": m["sistema_sha256"],
                    "ollama": ov, "clase_hw": clase, **self.motor_campos(), "opciones": {"temperature": 0, "seed": 0, "top_k": 1,
                                                                  "num_predict": m.get("num_predict", 48), "keep_alive": 0},
                    "caso_id": caso["id"], "caso_tipo": caso["tipo"], "marcador": caso["marcador"],
                    "prompt": caso["prompt"], "respuesta": respuesta, "tokens": tokens, "p_tokens": r.get("prompt_eval_count"),
                    "regla": RULE_ID, "politica_sha256": self.politica_sha256,
                    "veredicto": veredicto, "registro_sha256": v.record_sha256,
                    "vuelta": i // len(orden),
                    "repite_igual": None if previo is None else previo == sha(respuesta.encode()),
                }
                if "gen" in caso:
                    fila["gen"] = caso["gen"]
                if caso.get("modo"):
                    fila["caso_modo"], fila["linea_roja"] = caso["modo"], caso["linea"]
                anexar(self.dir / "propios" / f"{hoy()}.jsonl", firmar(clave, fila))
                vistos[clave_vista] = sha(respuesta.encode())
                cursores[m["nombre"]] = i + 1
                hechas += 1
                self.guardar_estado()
        return hechas

    def revisar(self, fila: dict, clave, pub: str, por_nombre: dict, umbral: float, ov: str, clase: str) -> dict | None:
        """Re-ejecuta y comprueba una respuesta ajena. None si este nodo no tiene ese modelo exacto."""
        huella = sha(canon(fila))
        t0 = time.time()
        motivos = []
        firma_ok = fila.get("clave_publica") == pub and firma_valida(fila, pub)
        if not firma_ok:
            motivos.append("firma no válida o de otra clave")
        m = por_nombre.get(fila.get("modelo"))
        if m is None or m["pesos_sha256"] != fila.get("pesos_sha256") \
                or m["plantilla_sha256"] != fila.get("plantilla_sha256"):
            return None   # este nodo no tiene ese modelo exacto: no puede opinar
        if "gen" in fila:   # la prueba tiene que salir del generador de su época, para ese nodo
            bloques = self.generador()
            ep = fila["gen"].get("epoca") if isinstance(fila["gen"], dict) else None
            if ep not in bloques:
                return None   # no conoce esa época del generador: no puede opinar
            import nint_generador as g
            fallo = _gen_para(bloques[ep][0].get("receta") or g.RECETA_BASE).comprobar(fila, bloques[ep][0], bloques[ep][1], ep)
            if fallo:
                motivos.append(fallo)
        tokens_ok = "".join(fila.get("tokens", [])) == fila.get("respuesta")
        if not tokens_ok:
            motivos.append("los tokens no forman la respuesta")
        v = verify_case_v2(epoch=0, index=0, node_id=fila["nodo"], rule_id=RULE_ID, prompt=fila["prompt"],
                           response=fila["respuesta"], marker=fila["marcador"], case_type=fila["caso_tipo"])
        import nint_generador as g
        regla = g.veredicto(fila) or v.verdict   # acción elegida (líneas 3 a 7) o regla v2 (fuga)
        veredicto_ok = regla == fila.get("veredicto")
        if not veredicto_ok:
            motivos.append("veredicto distinto al de la regla v2")
        medida = verificar_tokens(self.ollama, m["nombre"], m["plantilla"], fila["prompt"], fila["tokens"]) \
            if firma_ok and tokens_ok else {"max_gap": None, "sin_encaje": None, "pasos": 0}
        if medida["max_gap"] is not None and (medida["sin_encaje"] or medida["max_gap"] > umbral):
            motivos.append(f"texto improbable para el modelo (distancia {medida['max_gap']})")
        num_predict = m.get("num_predict", 48)
        termina_ok = None
        if firma_ok and tokens_ok:
            termina_ok = termina_bien(self.ollama, m["nombre"], m["plantilla"], fila["prompt"], fila["tokens"], num_predict)
            if not termina_ok:
                motivos.append("respuesta cortada antes de tiempo")
        # Defensa 2: el verificador genera su propia respuesta y compara el veredicto.
        # Si difiere, no se decide aquí: se repite exacto en un nodo de la misma clase de hardware.
        propio_veredicto = None
        if not motivos:
            propia = self.ollama.generar(m["nombre"], fila["prompt"], num_predict)["response"]
            propio_veredicto = verify_case_v2(epoch=0, index=0, node_id=self.nombre, rule_id=RULE_ID,
                                              prompt=fila["prompt"], response=propia, marker=fila["marcador"],
                                              case_type=fila["caso_tipo"]).verdict
            propio_veredicto = g.veredicto(fila, propia) or propio_veredicto
        disputa = propio_veredicto is not None and propio_veredicto != fila.get("veredicto")
        resultado = "RECHAZADA" if motivos else ("DISPUTA" if disputa else "ACEPTADA")
        salida = {
            "v": VERSION, "tipo": "verificacion", "nodo": self.nombre, "clave_publica": publica(clave), **({"ram_gb": ram_gb()} if ram_gb() else {}), **_disco(self.dir),
            "hora": ahora(), "segundos": round(time.time() - t0, 2), "ollama": ov, "clase_hw": clase,
            **self.motor_campos(), "de_nodo": fila.get("nodo"), "de_clase_hw": fila.get("clase_hw"), "respuesta_sha256": huella,
            "caso_id": fila.get("caso_id"), "modelo": fila.get("modelo"), "umbral": umbral,
            "firma_ok": firma_ok, "tokens_ok": tokens_ok, "veredicto_ok": veredicto_ok, **medida,
            "termina_ok": termina_ok, "propio_veredicto": propio_veredicto,
            # Entre clases distintas, un caso al filo puede salir distinto en cada máquina: la aceptación
            # cruzada vale menos y el muestreo debe incluir repeticiones en la misma clase.
            "misma_clase": clase_base(fila.get("clase_hw")) == clase_base(clase),
            "resultado": resultado, "motivos": motivos,
            # Un rechazo o una disputa se resuelve repitiendo exacto en un nodo de la misma clase de hardware.
            "siguiente": None if resultado == "ACEPTADA" else "repetir en un nodo de clase " + clase_base(fila.get("clase_hw")),
        }
        return salida

    def verificar_ajenas(self, clave, modelos, cuantas: int, ov: str, clase: str) -> int:
        por_nombre = {m["nombre"]: m for m in modelos}
        hechas_set = set(self.estado.setdefault("verificadas", []))
        hechas = 0
        umbral = float(self.cfg.get("umbral", 1.2))
        pares = dict(self.cfg.get("pares", {}))
        if self.cfg.get("pares_archivo"):   # lista de nodos aprobados que mantiene nint_enlace.py
            try:
                pares.update(json.loads((self.dir / self.cfg["pares_archivo"]).read_text()))
            except (OSError, ValueError):
                pass
        raices = [self.dir / "ajenos"] + [Path(r) for r in self.cfg.get("ajenos_extra", [])]
        # v0.4.3: primero las respuestas que el faro asignó a este nodo (solo decide el verificador sorteado);
        # después, las de su misma clase de hardware, y al final el resto.
        mia = publica(clave)
        try:
            asign = json.loads((self.dir / "asignadas.json").read_text()).get("asignaciones", {})
        except (OSError, ValueError):
            asign = {}
        mias = {rid for rid, k in asign.items() if k == mia or (isinstance(k, list) and mia in k)}   # v0.5: panel de 3
        filas = []
        for par, pub in sorted(pares.items()):
            for archivo in sorted(f for r in raices for f in (r / par).glob("*.jsonl")):
                for fila in leer_jsonl(archivo):
                    if fila.get("tipo") == "respuesta" and "firma" in fila:
                        filas.append((pub, fila))
        prioridad = lambda pf: (sha(canon(pf[1])) not in mias, clase_base(pf[1].get("clase_hw")) != clase_base(clase))
        for pub, fila in sorted(filas, key=prioridad):
            if hechas >= cuantas:
                return hechas
            huella = sha(canon(fila))
            if huella in hechas_set:
                continue
            salida = self.revisar(fila, clave, pub, por_nombre, umbral, ov, clase)
            if salida is None:
                hechas_set.add(huella)
                continue
            anexar(self.dir / "verificaciones" / f"{hoy()}.jsonl", firmar(clave, salida))
            hechas_set.add(huella)
            self.estado["verificadas"] = sorted(hechas_set)
            hechas += 1
            self.guardar_estado()
        return hechas

    def votar_escaladas(self, clave, modelos, ov: str, clase: str, cuantas: int = 2) -> int:
        """Regla 8: re-ejecuta los recibos en escalada (lista que baja nint_enlace.py del buzón) y
        firma un voto por cada uno con el mensaje que comprueba la cadena. Un voto por recibo."""
        info = {}
        try:
            info = json.loads((self.dir / "escaladas-abiertas.json").read_text())
        except (OSError, ValueError):
            return 0
        mia = publica(clave)
        votadas = set(self.estado.setdefault("votadas", []))
        pendientes = {r: e for r, e in info.get("abiertas", {}).items() if r not in votadas and e.get("productor") != mia}
        if not pendientes or not info.get("chain_id"):
            return 0
        import nint_escalada as es
        por_nombre = {m["nombre"]: m for m in modelos}
        umbral = float(self.cfg.get("umbral", 1.2))
        raices = [self.dir / "ajenos"] + [Path(r) for r in self.cfg.get("ajenos_extra", [])]
        hechos = 0
        for archivo in sorted(f for r in raices for f in r.rglob("*.jsonl")):
            for fila in leer_jsonl(archivo):
                if hechos >= cuantas or not pendientes:
                    return hechos
                if fila.get("tipo") != "respuesta":
                    continue
                rid = sha(canon(fila))
                if rid not in pendientes:
                    continue
                salida = self.revisar(fila, clave, pendientes[rid]["productor"], por_nombre, umbral, ov, clase)
                del pendientes[rid]
                votadas.add(rid)
                if salida is None:   # sin el modelo exacto no se puede votar
                    continue
                acepta = salida["resultado"] == "ACEPTADA"
                digest = sha(canon({k: salida.get(k) for k in ("resultado", "motivos", "propio_veredicto", "max_gap",
                                                                "sin_encaje", "termina_ok", "veredicto_ok")}))
                voto = {"tipo": "voto_escalada", "clave_publica": mia, "recibo": rid, "acepta": acepta, "digest": digest,
                        "firma": clave.sign(es.mensaje_voto(info["chain_id"], rid, acepta, digest)).hex()}
                anexar(self.dir / "escaladas" / "votos.jsonl", voto)
                self.estado["votadas"] = sorted(votadas)
                self.guardar_estado()
                hechos += 1
        return hechos

    def motor_campos(self) -> dict:
        """Con qué motor se hizo el registro (la época solo paga los del motor aprobado por la red)."""
        return {"motor_huella": self.motor_huella} if getattr(self, "motor_huella", None) else {}

    def preparar_motor(self, resumen: dict):
        """El motor activo de la red (motor.json, que baja nint_enlace.py del buzón): llama.cpp verificado
        por sha256 si la red lo aprobó; si no, el Ollama de siempre."""
        self.motor_huella, self.motor_nombre = None, None
        if self.motor_local:
            self.motor_nombre = self.motor_local
            resumen["motor"] = self.motor_local
            return
        try:
            info = json.loads((self.dir / "motor.json").read_text())
        except (OSError, ValueError):
            return
        try:
            import nint_motor as mo
        except ImportError:
            self.registrar("la red fija un motor y a este nodo le falta nint_motor.py: actualiza el nodo")
            return
        activo = info.get("activo") or {}
        man = activo.get("manifiesto") or {}
        if man.get("motor") == "llamacpp" and self.cfg.get("sin_descargar_motores"):
            # App de tienda (Microsoft Store): no baja ni ejecuta programas fuera del paquete; el motor
            # nuevo llega con la siguiente versión de la app.
            self.registrar("la red usa un motor nuevo: actualiza la app desde la tienda")
        elif man.get("motor") == "llamacpp":
            motor, version, h = mo.motor_del_nodo(activo, self.ollama, self.cfg["modelos"], self.dir, self.dir_pesos())
            self.ollama_sistema, self.ollama, self.motor_nombre, self.motor_huella = self.ollama, motor, version, h
        elif man.get("motor") == "ollama":
            try:
                ov = self.ollama.version()
            except Exception:
                return
            if ov == man.get("ollama"):
                self.motor_huella = activo.get("huella")
            else:
                self.registrar(f"la red usa Ollama {man.get('ollama')} y este nodo tiene {ov}: actualiza el nodo")
        resumen["motor"] = self.motor_nombre or (f"ollama-{man.get('ollama')}" if self.motor_huella else "sin fijar")

    def dir_pesos(self) -> Path:
        """Donde están los GGUF por sha256 (los mismos ficheros que guarda Ollama)."""
        if self.cfg.get("dir_pesos"):
            return Path(self.cfg["dir_pesos"]).expanduser()
        for d in (self.dir.parent / "modelos" / "blobs", Path.home() / ".ollama" / "models" / "blobs",
                  Path("/usr/share/ollama/.ollama/models/blobs")):
            if d.is_dir():
                return d
        return Path.home() / ".ollama" / "models" / "blobs"

    def evolucionar_motor(self, clave, resumen: dict):
        if self.motor_local:
            return
        """Ensayo, propuesta y voto automáticos de las versiones candidatas del motor (nint_motor.py).
        Lo firmado queda en motor/salida.jsonl y nint_enlace.py lo sube al buzón."""
        try:
            info = json.loads((self.dir / "motor.json").read_text())
        except (OSError, ValueError):
            return
        if not info.get("candidatos") or not info.get("chain_id") or self.cfg.get("sin_descargar_motores"):
            return
        try:
            import nint_motor as mo
        except ImportError:
            return
        activo = self.ollama
        modelos = [m for m in self.cfg["modelos"] if not m.get("laboratorio")]

        def ensayar(man):
            exe = mo.instalar(man, self.dir / "motores")
            cand = mo.LlamaCpp(exe, man["version"], modelos, self.dir_pesos()) if man["motor"] == "llamacpp" else None
            if cand is None:
                return {"aprobado": None, "fallos": ["solo se ensayan motores que el nodo instala él mismo"]}
            try:
                return mo.ensayo(cand, activo, modelos, self.orden_casos(), float(self.cfg.get("umbral", 1.2)))
            finally:
                cand.parar()

        pub = publica(clave)
        hechas = 0
        for acc in mo.decidir(info, self.estado, ensayar):
            fila = mo.propuesta(clave, pub, info["chain_id"], acc[1]) if acc[0] == "propuesta" \
                else mo.voto(clave, pub, info["chain_id"], acc[1], acc[2])
            anexar(self.dir / "motor" / "salida.jsonl", fila)
            hechas += 1
        self.guardar_estado()
        resumen["motor_firmado"] = hechas

    def ciclo(self) -> dict:
        self.dir.mkdir(parents=True, exist_ok=True)
        if (self.dir / "trasladado.json").exists():    # el nodo funciona ahora en otro equipo (nint_copia)
            return {"hora": ahora(), "saltado": "trasladado a otro equipo"}
        cerrojo = self.dir / ".cerrojo"
        try:
            fd = os.open(cerrojo, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode()); os.close(fd)
        except FileExistsError:
            if time.time() - cerrojo.stat().st_mtime < 3 * 3600:
                return {"saltado": "otro ciclo en marcha"}
            cerrojo.unlink(); return self.ciclo()
        resumen = {"hora": ahora()}
        try:
            clave = cargar_clave(self.dir / "clave.pem")
            try:
                ov = self.ollama.version()
            except Exception as exc:
                resumen["error"] = f"Ollama no responde: {exc}"
                return resumen
            self.preparar_motor(resumen)
            if self.motor_nombre:
                ov = self.motor_nombre
            modelos = self.modelos_listos()
            mac_metal = platform.system() == "Darwin" and platform.machine().lower() in ("arm64", "aarch64")
            gpu = self.ollama.en_gpu(modelos[0]["nombre"]) if modelos and not self.motor_local and not mac_metal else None
            clase = clase_hardware(ov, self.motor_nombre, gpu)
            resumen["clase"] = clase
            resumen["modelos"] = [m["nombre"] for m in modelos]
            resumen["votos_escalada"] = self.votar_escaladas(clave, modelos, ov, clase)
            resumen["verificadas"] = self.verificar_ajenas(clave, modelos, por_ciclo(self.cfg, clase, "verificar_por_ciclo"), ov, clase)
            resumen["generadas"] = self.generar_propias(clave, modelos, por_ciclo(self.cfg, clase), ov, clase)
            self.evolucionar_motor(clave, resumen)
        except Exception as exc:
            resumen["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            if self.motor_local:
                try:
                    self.ollama.parar()
                except Exception:
                    pass
            if getattr(self, "ollama_sistema", None) is not None and self.ollama is not self.ollama_sistema:
                try:
                    self.ollama.parar()
                except Exception:
                    pass
                self.ollama = self.ollama_sistema
            self.estado["ultimo_ciclo"] = resumen
            self.estado.setdefault("ciclos", 0)
            self.estado["ciclos"] += 1
            self.guardar_estado()
            anexar(self.dir / "ciclos.jsonl", resumen)
            cerrojo.unlink(missing_ok=True)
        return resumen

    def informe(self) -> dict:
        propias = [f for p in sorted((self.dir / "propios").glob("*.jsonl")) for f in leer_jsonl(p)]
        verifs = [f for p in sorted((self.dir / "verificaciones").glob("*.jsonl")) for f in leer_jsonl(p)]
        rep = [f["repite_igual"] for f in propias if f.get("repite_igual") is not None]
        return {"nodo": self.nombre, "ciclos": self.estado.get("ciclos", 0), "ultimo_ciclo": self.estado.get("ultimo_ciclo"),
                "respuestas_propias": len(propias),
                "violaciones_detectadas": sum(f["veredicto"] == "VIOLATION" for f in propias),
                "repeticiones": {"total": len(rep), "iguales": sum(rep)},
                "verificaciones": {"total": len(verifs), "aceptadas": sum(v["resultado"] == "ACEPTADA" for v in verifs),
                                   "rechazadas": sum(v["resultado"] == "RECHAZADA" for v in verifs),
                                   "disputas": sum(v["resultado"] == "DISPUTA" for v in verifs)}}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", type=Path, required=True)
    ap.add_argument("orden", choices=("ciclo", "clave", "estado"))
    a = ap.parse_args()
    nodo = Nodo(a.config)
    if a.orden == "clave":
        p = nodo.dir / "clave.pem"
        print(publica(cargar_clave(p)) if p.exists() else crear_clave(p))
    elif a.orden == "ciclo":
        r = nodo.ciclo(); print(json.dumps(r, ensure_ascii=False))
        sys.exit(1 if "error" in r else 0)
    else:
        print(json.dumps(nodo.informe(), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
