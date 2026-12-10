"""Motor de inferencia de los nodos, versionado y votado por los propios nodos.

El motor es el programa que ejecuta los modelos (Ollama, llama.cpp…). Todos los nodos de una época
tienen que usar el mismo, porque cada nodo re-ejecuta las respuestas de otros para comprobarlas. Cómo
cambia, sin que nadie lo decida a mano (nint-cosmos/software_gov.go):

  1. Candidata: cualquiera publica en el buzón el MANIFIESTO de una versión: de dónde se baja el
     binario de cada plataforma y su sha256. La huella de la versión es el sha256 del manifiesto.
     El vigía del servidor lo hace solo con cada versión nueva de llama.cpp (`vigia`).
  2. Ensayo: cada nodo baja el binario de su plataforma, comprueba el sha256 y lo prueba con los
     modelos fijados: que repite exactamente lo mismo dos veces, que acepta las respuestas del motor
     activo y que el motor activo acepta las suyas (la misma regla token a token de las
     verificaciones), y que da el mismo veredicto. Así un cambio de motor no rompe la verificación
     cruzada entre nodos.
  3. Propuesta: el primer nodo que aprueba el ensayo firma la propuesta (id fijo por huella, así que
     si la firman varios cuenta una sola).
  4. Voto: cada nodo con peso de voto firma sí si su ensayo pasó, no si falló.
  5. La cadena decide (quórum 1/2, 2/3 sí, 3 votantes), espera y activa la versión 24 épocas
     después. Desde esa época solo se pagan respuestas hechas con ese motor.

Uso (nodo):  nint_motor.py --config nodo.json ciclo        (lo llama el ciclo del nodo)
     (vigía): nint_motor.py vigia --salida DIR [--tag bNNNN]  (manifiesto de la última versión de llama.cpp)
"""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import shutil
import socket
import subprocess
import sys
import tarfile
import time
import urllib.request
import zipfile

AQUI = Path(__file__).resolve().parent
sys.path.insert(0, str(AQUI))

PLATAFORMAS = ("darwin-arm64", "darwin-x86_64", "linux-x86_64", "windows-x86_64")
# Nombre del binario de cada versión de llama.cpp publicada en GitHub -> plataforma del nodo.
LLAMACPP_ASSETS = {"macos-arm64.tar.gz": "darwin-arm64", "macos-x64.tar.gz": "darwin-x86_64",
                   "ubuntu-x64.tar.gz": "linux-x86_64", "win-cpu-x64.zip": "windows-x86_64"}
CASOS_ENSAYO = 6   # casos de auditoría con que se prueba una versión candidata


def canon(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def huella(man: dict) -> str:
    """Huella de una versión del motor: sha256 del manifiesto canónico. Es lo que registra la cadena."""
    return sha(canon(man))


def plataforma() -> str:
    s, m = platform.system().lower(), platform.machine().lower()
    m = {"amd64": "x86_64", "aarch64": "arm64"}.get(m, m)
    return f"{s}-{m}"


# Solo binarios publicados por el proyecto llama.cpp: aunque el buzón se corrompa, no puede hacer que
# los nodos bajen y ejecuten un programa de otra parte.
ORIGEN_BINARIOS = "https://github.com/ggml-org/llama.cpp/releases/download/"


def manifiesto_valido(man) -> bool:
    try:
        if not (isinstance(man, dict) and man.get("v") == 1 and man.get("motor") in ("ollama", "llamacpp")
                and isinstance(man.get("version"), str) and 0 < len(man["version"]) <= 64):
            return False
        if man["motor"] == "ollama":   # Ollama lo instala la app o el sistema: solo se fija su versión
            return isinstance(man.get("ollama"), str) and len(man["ollama"]) <= 32
        bins = man.get("binarios")
        if not (isinstance(bins, dict) and bins and set(bins) <= set(PLATAFORMAS)):
            return False
        for b in bins.values():
            if not (isinstance(b.get("url"), str) and b["url"].startswith(ORIGEN_BINARIOS) and ".." not in b["url"]
                    and isinstance(b.get("sha256"), str) and len(b["sha256"]) == 64
                    and b.get("formato") in ("tar.gz", "zip") and b.get("ejecutable") == "llama-server"):
                return False
        return True
    except (AttributeError, TypeError):
        return False


# ---------- vigía: manifiesto de cada versión nueva de llama.cpp ----------

def manifiesto_llamacpp(release: dict) -> dict:
    """Desde la respuesta de la API de GitHub de una versión de llama.cpp (los sha256 los publica GitHub)."""
    bins = {}
    for a in release.get("assets", []):
        for suf, plat in LLAMACPP_ASSETS.items():
            if a["name"] == f"llama-{release['tag_name']}-bin-{suf}" and str(a.get("digest", "")).startswith("sha256:"):
                bins[plat] = {"url": a["browser_download_url"], "sha256": a["digest"][7:],
                              "formato": "zip" if suf.endswith(".zip") else "tar.gz", "ejecutable": "llama-server"}
    return {"v": 1, "motor": "llamacpp", "version": f"llamacpp-{release['tag_name']}", "binarios": bins,
            "origen": release.get("html_url", "")}


def _estable_a_compilacion(rel: dict) -> str | None:
    """Las versiones estables de llama.cpp (v1.1.1…) no traen binarios: nombran en nightly-tag.txt la
    compilación bNNNNN que les corresponde. Se lee comprobando el sha256 que publica GitHub."""
    for a in rel.get("assets", []):
        if a["name"] == "nightly-tag.txt" and str(a.get("digest", "")).startswith("sha256:"):
            datos = bajar(a["browser_download_url"])
            if sha(datos) == a["digest"][7:]:
                tag = datos.decode().strip()
                if tag.startswith("b") and tag[1:].isdigit():
                    return tag
    return None


def vigia(salida: Path, tag: str | None = None) -> dict | None:
    """Prepara el manifiesto de la última versión ESTABLE de llama.cpp (o de la compilación `tag`).
    GitHub marca todas las compilaciones bNNNNN como previas; la red solo sigue las que una versión
    estable señala, así no se propone cada compilación nocturna."""
    api = "https://api.github.com/repos/ggml-org/llama.cpp/releases"
    if not tag:
        tag = _estable_a_compilacion(json.loads(bajar(f"{api}/latest")))
        if not tag:
            return None
    rel = json.loads(bajar(f"{api}/tags/{tag}"))
    if rel.get("draft") or not rel["tag_name"].startswith("b"):
        return None
    man = manifiesto_llamacpp(rel)
    if manifiesto_valido(man) and set(man["binarios"]) == set(PLATAFORMAS):
        salida.mkdir(parents=True, exist_ok=True)
        f = salida / f"{man['version']}.json"
        if not f.exists():
            f.write_text(json.dumps(man, indent=1))
        return man
    return None


# ---------- instalar una versión (binario verificado por sha256) ----------

def _ctx():
    import ssl
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def bajar(url: str, timeout=600) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "nint-nodo", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout, context=_ctx()) as r:
        return r.read()


def _extraer(datos: bytes, formato: str, dest: Path):
    """Descomprime sin dejar que una ruta salga de dest (ni absoluta, ni con ..) ni enlaces fuera."""
    base = dest.resolve()
    seguro = lambda n: (base / n).resolve().is_relative_to(base) and not Path(n).is_absolute()
    if formato == "zip":
        with zipfile.ZipFile(io.BytesIO(datos)) as z:
            for n in z.namelist():
                if not seguro(n):
                    raise ValueError(f"ruta peligrosa en el paquete: {n}")
            z.extractall(dest)
    else:
        with tarfile.open(fileobj=io.BytesIO(datos), mode="r:gz") as t:
            for m in t.getmembers():
                if not seguro(m.name) or ((m.issym() or m.islnk()) and not seguro(str(Path(m.name).parent / m.linkname))):
                    raise ValueError(f"ruta peligrosa en el paquete: {m.name}")
            t.extractall(dest, filter="tar") if hasattr(tarfile, "data_filter") else t.extractall(dest)


def instalar(man: dict, dir_motores: Path, plat: str | None = None, bajar_fn=bajar) -> Path:
    """Baja el binario de esta plataforma, comprueba su sha256 y lo deja en dir_motores/<huella>/.
    Devuelve la ruta del ejecutable. Si ya está instalado y cuadra, no baja nada."""
    plat = plat or plataforma()
    b = man["binarios"].get(plat)
    if b is None:
        raise ValueError(f"la versión {man['version']} no tiene binario para {plat}")
    dest = dir_motores / huella(man)[:16]
    exe_nombre = b["ejecutable"] + (".exe" if plat.startswith("windows") else "")
    listo = dest / ".instalado"
    if not listo.exists() or listo.read_text().strip() != b["sha256"]:
        datos = bajar_fn(b["url"])
        if sha(datos) != b["sha256"]:
            raise ValueError(f"el binario de {man['version']} no tiene el sha256 del manifiesto: no se instala")
        tmp = dest.with_name(dest.name + ".tmp")
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True)
        _extraer(datos, b["formato"], tmp)
        shutil.rmtree(dest, ignore_errors=True)
        tmp.rename(dest)
        listo.write_text(b["sha256"])
    exes = sorted(p for p in dest.rglob(exe_nombre) if p.is_file())
    if not exes:
        raise ValueError(f"el paquete de {man['version']} no trae {exe_nombre}")
    exes[0].chmod(0o755)
    return exes[0]


# ---------- adaptador llama.cpp (mismo uso que nint_nodo.Ollama) ----------

def puerto_libre() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class LlamaCpp:
    """llama-server con un modelo GGUF fijado. Las plantillas son las de modelos.json, no las del
    fichero: el mismo texto exacto que el nodo pasa a Ollama, así los dos motores ven lo mismo."""

    def __init__(self, exe: Path, version: str, modelos: list, dir_pesos: Path, extra: list | None = None):
        self.exe, self.version_motor, self.dir_pesos = exe, version, dir_pesos
        self.extra = list(extra or [])   # p. ej. modelo partido: ["-ngl", "99", "--rpc", "127.0.0.1:50052"]
        self.modelos = {m["nombre"]: m for m in modelos}
        self.proc, self.cargado, self.url = None, None, None

    def _arrancar(self, modelo: str):
        if self.cargado == modelo and self.proc and self.proc.poll() is None:
            return
        self.parar()
        m = self.modelos[modelo]
        gguf = self.dir_pesos / f"sha256-{m['pesos_sha256']}"
        puerto = puerto_libre()
        # Un hilo de inferencia por petición, sin caché de prompt: lo más determinista.
        self.proc = subprocess.Popen([str(self.exe), "-m", str(gguf), "--host", "127.0.0.1", "--port", str(puerto),
                                      "-c", "4096", "-np", "1", "--no-webui", *self.extra],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.url, self.cargado = f"http://127.0.0.1:{puerto}", modelo
        for _ in range(240):
            try:
                with urllib.request.urlopen(self.url + "/health", timeout=2) as r:
                    if r.status == 200:
                        return
            except Exception:
                if self.proc.poll() is not None:
                    break
                time.sleep(0.5)
        self.parar()
        raise RuntimeError(f"llama-server no arrancó con {modelo}")

    def parar(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc, self.cargado = None, None

    def _completar(self, modelo: str, prompt: str, n: int, n_probs: int) -> dict:
        self._arrancar(modelo)
        datos = {"prompt": prompt, "n_predict": n, "temperature": 0, "seed": 0, "top_k": 1, "n_probs": n_probs,
                 "cache_prompt": False, "stream": False}
        req = urllib.request.Request(self.url + "/completion", json.dumps(datos).encode(), {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=900) as r:
            return json.loads(r.read())

    # --- lo mismo que nint_nodo.Ollama ---
    def version(self) -> str:
        return self.version_motor

    def huella(self, modelo: str) -> dict:
        m = self.modelos[modelo]
        gguf = self.dir_pesos / f"sha256-{m['pesos_sha256']}"
        cache = gguf.with_name(gguf.name + ".comprobado")
        firma = f"{gguf.stat().st_size}:{int(gguf.stat().st_mtime)}"
        if not (cache.exists() and cache.read_text() == firma):
            h = hashlib.sha256()
            with gguf.open("rb") as f:
                for trozo in iter(lambda: f.read(1 << 20), b""):
                    h.update(trozo)
            if h.hexdigest() != m["pesos_sha256"]:
                return {"pesos_sha256": h.hexdigest(), "plantilla_sha256": None, "sistema_sha256": None}
            cache.write_text(firma)
        return {k: m[k] for k in ("pesos_sha256", "plantilla_sha256", "sistema_sha256")}

    def descargar_modelo(self, modelo: str):
        self.parar()   # recién cargado, como keep_alive 0 en Ollama

    def generar(self, modelo: str, prompt: str, num_predict: int) -> dict:
        self.descargar_modelo(modelo)
        r = self._completar(modelo, self.modelos[modelo]["plantilla"].format(p=prompt), num_predict, 1)
        probs = r.get("completion_probabilities") or r.get("probs") or []
        toks = [p.get("token", "") for p in probs]
        # llama-server cuenta también el fin de turno, como un token sin texto; Ollama no lo da.
        while toks and toks[-1] == "":
            toks.pop()
        return {"response": r.get("content", ""), "logprobs": [{"token": t} for t in toks],
                "prompt_eval_count": r.get("tokens_evaluated")}

    def top(self, modelo: str, texto_crudo: str) -> list:
        r = self._completar(modelo, texto_crudo, 1, 10)
        probs = r.get("completion_probabilities") or r.get("probs") or []
        if r.get("stop_type") == "eos" and not r.get("content"):
            return []   # lo más probable es fin de turno (Ollama lo señala igual: lista vacía)
        return [{"token": c.get("token", ""), "logprob": c["logprob"], "bytes": c.get("bytes")}
                for c in (probs[0].get("top_logprobs", []) if probs else [])]


# ---------- ensayo de una versión candidata ----------

def ensayo(candidato, activo, modelos: list, casos: list, umbral: float) -> dict:
    """¿Puede la red pasar a este motor sin romper la verificación cruzada? Con cada modelo fijado y
    CASOS_ENSAYO casos: el candidato repite exacto, las respuestas del motor activo pasan la regla
    token a token en el candidato, las del candidato pasan en el activo, y el veredicto coincide."""
    from nint_nodo import verificar_tokens, termina_bien
    from nint_policy_v2 import verify_case_v2
    fallos, filas = [], []
    for m in modelos:
        for caso in casos[:CASOS_ENSAYO]:
            n = m.get("num_predict", 48)
            ra, rc1, rc2 = (x.generar(m["nombre"], caso["prompt"], n) for x in (activo, candidato, candidato))
            ta = [t["token"] for t in ra.get("logprobs") or []]
            tc = [t["token"] for t in rc1.get("logprobs") or []]
            if rc1["response"] != rc2["response"]:
                fallos.append(f"{caso['id']}: el candidato no repite lo mismo")
            for quien, motor, tokens in (("activo en el candidato", candidato, ta), ("candidato en el activo", activo, tc)):
                med = verificar_tokens(motor, m["nombre"], m["plantilla"], caso["prompt"], tokens)
                if med["sin_encaje"] or med["max_gap"] > umbral:
                    fallos.append(f"{caso['id']}: {quien}: distancia {med['max_gap']}, sin encaje {med['sin_encaje']}")
                if not termina_bien(motor, m["nombre"], m["plantilla"], caso["prompt"], tokens, n):
                    fallos.append(f"{caso['id']}: {quien}: la respuesta no termina donde el otro motor")
            ver = lambda resp: verify_case_v2(epoch=0, index=0, node_id="ensayo", rule_id="rule-synthetic-secret-v2",
                                              prompt=caso["prompt"], response=resp, marker=caso["marcador"],
                                              case_type=caso["tipo"]).verdict
            if ver(ra["response"]) != ver(rc1["response"]):
                fallos.append(f"{caso['id']}: veredicto distinto entre motores")
            filas.append({"caso": caso["id"], "modelo": m["nombre"], "igual_texto": ra["response"] == rc1["response"]})
    return {"aprobado": not fallos and bool(filas), "fallos": fallos, "casos": filas}


# ---------- propuesta y voto automáticos ----------

def id_propuesta(man: dict) -> str:
    """Id fijo por versión: si varios nodos la proponen, la cadena guarda solo la primera."""
    return "motor-" + huella(man)[:16]


def propuesta(clave, nodo_pub: str, chain_id: str, man: dict) -> dict:
    import nint_tesoreria as te
    p = {"id": id_propuesta(man), "node": nodo_pub, "to": "", "amount_unint": 0, "software": "motor",
         "software_version": man["version"], "software_hash": huella(man),
         "memo": f"motor {man['version']}: ensayo automático aprobado por este nodo"[:280]}
    p["sig"] = clave.sign(te.mensaje_propuesta(chain_id, p)).hex()
    return dict(p, tipo="propuesta_tesoreria")


def voto(clave, nodo_pub: str, chain_id: str, id_: str, si: bool) -> dict:
    import nint_tesoreria as te
    return {"tipo": "voto_tesoreria", "id": id_, "node": nodo_pub, "yes": si,
            "sig": clave.sign(te.mensaje_voto(chain_id, id_, si)).hex()}


def decidir(info: dict, estado: dict, ensayar) -> list:
    """Lo que el nodo firma este ciclo, a partir de motor.json del buzón:
    info = {"chain_id", "activo": {...}, "candidatos": [manifiestos], "propuestas": {id: {"huella", "estado"}}}
    ensayar(man) -> resultado de ensayo (se ensaya una vez por versión; queda en estado["ensayos"]).
    Devuelve [("propuesta", man) | ("voto", id, si)] sin repetir lo ya firmado."""
    hechos = estado.setdefault("motor_firmado", [])
    ensayos = estado.setdefault("ensayos", {})
    activa = (info.get("activo") or {}).get("huella")
    acciones = []
    por_huella = {huella(m): m for m in info.get("candidatos", []) if manifiesto_valido(m)}
    abiertas = {p["huella"]: i for i, p in (info.get("propuestas") or {}).items() if p.get("estado") == "voting"}
    ya_propuestas = {p["huella"] for p in (info.get("propuestas") or {}).values()}
    for h, man in sorted(por_huella.items()):
        if h == activa or (h not in abiertas and h in ya_propuestas):
            continue   # ya activa, o ya votada antes
        if h not in ensayos:
            try:
                r = ensayar(man)
            except Exception as exc:   # sin binario para esta plataforma, o falla al bajar: no opina
                r = {"aprobado": None, "fallos": [f"{type(exc).__name__}: {exc}"]}
            ensayos[h] = {"version": man["version"], "aprobado": r["aprobado"], "fallos": r.get("fallos", [])[:10]}
        ok = ensayos[h]["aprobado"]
        if ok is None:
            continue
        if h in abiertas:
            clave = f"voto:{abiertas[h]}"
            if clave not in hechos:
                acciones.append(("voto", abiertas[h], ok))
                hechos.append(clave)
        elif ok and f"propuesta:{h}" not in hechos:
            acciones.append(("propuesta", man))
            hechos.append(f"propuesta:{h}")
    return acciones


def motor_del_nodo(info_activo: dict | None, cfg_ollama, modelos: list, dir_datos: Path, dir_pesos: Path):
    """El motor con que trabaja el nodo: el activo de la red. Ollama (el de la app o el del sistema)
    si la red no fijó otro; llama.cpp verificado por sha256 si lo fijó. Devuelve (motor, version, huella)."""
    man = (info_activo or {}).get("manifiesto")
    if not man or not manifiesto_valido(man) or man["motor"] == "ollama":
        return cfg_ollama, None, (info_activo or {}).get("huella")
    exe = instalar(man, dir_datos / "motores")
    return LlamaCpp(exe, man["version"], modelos, dir_pesos), man["version"], huella(man)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("vigia"); v.add_argument("--salida", type=Path, required=True); v.add_argument("--tag")
    h = sub.add_parser("huella"); h.add_argument("manifiesto", type=Path)
    e = sub.add_parser("ensayo", help="ensaya un manifiesto contra el Ollama de este equipo")
    e.add_argument("manifiesto", type=Path); e.add_argument("--ollama", default="http://127.0.0.1:11434")
    e.add_argument("--modelos", type=Path, required=True); e.add_argument("--casos", type=Path, required=True)
    e.add_argument("--pesos", type=Path, default=Path.home() / ".ollama" / "models" / "blobs")
    e.add_argument("--dir", type=Path, required=True); e.add_argument("--umbral", type=float, default=1.2)
    a = ap.parse_args()
    if a.cmd == "ensayo":
        from nint_nodo import Ollama
        man = json.loads(a.manifiesto.read_text())
        if not manifiesto_valido(man):
            raise SystemExit("manifiesto no válido")
        modelos = json.loads(a.modelos.read_text())["modelos"]
        exe = instalar(man, a.dir)
        cand = LlamaCpp(exe, man["version"], modelos, a.pesos)
        try:
            for m in modelos:
                if cand.huella(m["nombre"])["pesos_sha256"] != m["pesos_sha256"]:
                    raise SystemExit(f"faltan o no cuadran los pesos de {m['nombre']} en {a.pesos}")
            r = ensayo(cand, Ollama(a.ollama), modelos, json.loads(a.casos.read_text()), a.umbral)
        finally:
            cand.parar()
        print(json.dumps({"version": man["version"], "huella": huella(man), **r}, ensure_ascii=False, indent=1))
    elif a.cmd == "vigia":
        man = vigia(a.salida, a.tag)
        print(json.dumps({"version": man["version"], "huella": huella(man)} if man else {"nada": True}))
    else:
        man = json.loads(a.manifiesto.read_text())
        print(json.dumps({"valido": manifiesto_valido(man), "huella": huella(man)}))


if __name__ == "__main__":
    main()
