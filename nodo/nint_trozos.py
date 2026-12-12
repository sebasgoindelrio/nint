"""Modelo partido por trozos: cada nodo baja solo las capas que le tocan, nunca el modelo entero.

Por qué hace falta: hoy, en el modelo partido (llama.cpp RPC), quien dirige baja el GGUF entero y
manda las capas a los que prestan memoria. Para un modelo de 600 GB (Ergo) eso no cabe en ningún
equipo, y con una conexión lenta un modelo de 35 GB ya tarda medio día.

Cómo se consigue SIN cambiar llama.cpp (se siguen usando los binarios oficiales, comprobados por sha256):
  - El trozo de llama.cpp (ggml-rpc-server -c) tiene una caché: antes de mandar un peso grande
    (> 10 MiB), quien dirige manda solo su huella FNV-1a de 64 bits; si el trozo tiene en su caché un
    fichero con ese nombre, carga los pesos de ahí y no viajan por la red.
  - Quien dirige usa un GGUF «con huecos»: la cabecera y los pesos que guarda él son los reales; cada
    peso grande que vive en otro nodo es todo ceros (huecos del disco, no ocupan sitio) salvo una
    marca de 8 bytes al final, distinta para cada peso. Su huella FNV se calcula sin leer nada.
  - Cada nodo que presta baja de Hugging Face (peticiones Range) solo los bytes de sus capas, comprueba
    cada peso con su sha256 y lo guarda en su caché con el nombre de la huella de la marca. Cuando
    quien dirige pide «¿tienes la huella X?», el trozo tiene los pesos reales.

El «manifiesto de trozos» fija, para cada peso, dónde está en el GGUF oficial y su sha256. Lo hace una
sola vez alguien que lee el GGUF entero de corrido sin guardarlo (el servidor, a la velocidad de su
conexión con Hugging Face) y comprueba a la vez el sha256 oficial de cada fichero, así que cada trozo
queda atado a la huella oficial del modelo. La orden de la red (presta.json) fija el sha256 del
manifiesto, igual que hoy fija el del modelo.

Uso:
  nint_trozos.py manifiesto --modelo modelo.json [--local fichero.gguf …] > trozos.json
  nint_trozos.py asignar trozos.json --memoria id=GB … [--coordinador-gb GB]
  nint_trozos.py bajar trozos.json --capas 0-9 --cache DIR
  nint_trozos.py hueco trozos.json --dir DIR --capas 10-19
"""
import argparse, hashlib, json, os, re, struct, sys, time, urllib.request
from pathlib import Path

VERSION = "trozos-1"
UMBRAL_HUELLA = 10 * 1024 * 1024      # llama.cpp RPC usa la huella solo por encima de esto (HASH_THRESHOLD)
FNV_INICIO, FNV_PRIMO, M64 = 0xcbf29ce484222325, 0x100000001b3, (1 << 64) - 1
BLOQUE = 8 * 2 ** 20                   # lectura/escritura por bloques de 8 MB
PETICION = 256 * 2 ** 20               # una petición Range junta pesos seguidos hasta 256 MB

# tipo ggml → (elementos por bloque, bytes por bloque); igual que GGML_QUANT_SIZES de gguf-py
QK_K = 256
TIPOS = {0: (1, 4), 1: (1, 2), 2: (32, 18), 3: (32, 20), 6: (32, 22), 7: (32, 24), 8: (32, 34), 9: (32, 36),
         10: (256, 2 + 2 + QK_K // 16 + QK_K // 4), 11: (256, 2 + QK_K // 4 + QK_K // 8 + 12),
         12: (256, 2 + 2 + QK_K // 2 + 12), 13: (256, 2 + 2 + QK_K // 2 + QK_K // 8 + 12),
         14: (256, 2 + QK_K // 2 + QK_K // 4 + QK_K // 16), 15: (256, 4 + QK_K + QK_K // 8),
         16: (256, 2 + QK_K // 4), 17: (256, 2 + QK_K // 4 + QK_K // 32), 18: (256, 2 + QK_K // 4 + QK_K // 8),
         19: (256, 2 + QK_K // 8 + QK_K // 16), 20: (32, 18), 21: (256, 2 + QK_K // 4 + QK_K // 8 + QK_K // 32 + 4),
         22: (256, 2 + QK_K // 4 + QK_K // 16), 23: (256, 2 + 2 + QK_K // 2 + QK_K // 64),
         24: (1, 1), 25: (1, 2), 26: (1, 4), 27: (1, 8), 28: (1, 8), 29: (256, QK_K // 8 + QK_K // 16 + QK_K // 32),
         30: (1, 2), 34: (256, 2 + 4 * 13), 35: (256, 2 + 64), 39: (32, 17), 40: (64, 36), 41: (128, 18),
         42: (64, 18), 43: (1, 1)}
CAPA = re.compile(r"^blk\.(\d+)\.")


# ---------- huellas ----------

def fnv(datos: bytes, h: int = FNV_INICIO) -> int:
    for b in datos:
        h = ((h ^ b) * FNV_PRIMO) & M64
    return h


def marca(modelo: str, nombre: str) -> bytes:
    """8 bytes distintos para cada peso de cada modelo (van al final de su hueco)."""
    return hashlib.sha256(f"nint-trozo|{modelo}|{nombre}".encode()).digest()[:8]


def huella_hueco(modelo: str, nombre: str, tamaño: int) -> str:
    """Huella FNV-1a (la de llama.cpp RPC) de un hueco: tamaño-8 ceros y la marca. Con ceros, cada paso
    de FNV-1a es solo multiplicar por el primo, así que no hace falta recorrerlos."""
    h = (FNV_INICIO * pow(FNV_PRIMO, tamaño - 8, 1 << 64)) & M64
    return f"{fnv(marca(modelo, nombre), h):016x}"


def remoto(t: dict) -> bool:
    """¿Este peso puede vivir solo en el nodo que presta? Solo los grandes: los pequeños los manda
    siempre quien dirige, así que él necesita sus bytes reales."""
    return t["b"] > UMBRAL_HUELLA


# ---------- leer GGUF ----------

class Lector:
    """Lee un fichero local o una URL (con Range) por bloques, sin bajarlo entero."""

    def __init__(self, fuente: str, abrir=None):
        self.fuente, self.abrir = fuente, abrir or urllib.request.urlopen
        self.buf, self.ini, self.pos = b"", 0, 0
        self.f = None if fuente.startswith("https://") or fuente.startswith("http://") else open(fuente, "rb")

    def trozo(self, ini: int, n: int) -> bytes:
        if self.f:
            self.f.seek(ini)
            return self.f.read(n)
        req = urllib.request.Request(self.fuente, headers={"User-Agent": "nint-nodo", "Range": f"bytes={ini}-{ini + n - 1}"})
        with self.abrir(req, timeout=120) as r:
            if getattr(r, "status", 206) != 206:
                raise RuntimeError("el servidor del modelo no acepta peticiones por partes (Range)")
            return r.read()

    def leer(self, n: int) -> bytes:
        while self.pos + n > self.ini + len(self.buf):
            más = self.trozo(self.ini + len(self.buf), max(n, 2 ** 20))
            if not más:
                raise RuntimeError("GGUF cortado")
            self.buf += más
        i = self.pos - self.ini
        self.pos += n
        return self.buf[i:i + n]

    def u32(self): return struct.unpack("<I", self.leer(4))[0]
    def u64(self): return struct.unpack("<Q", self.leer(8))[0]
    def cadena(self): return self.leer(self.u64()).decode("utf-8", "replace")

    def valor(self, tipo: int):
        fijos = {0: "<B", 1: "<b", 2: "<H", 3: "<h", 4: "<I", 5: "<i", 6: "<f", 7: "<?", 10: "<Q", 11: "<q", 12: "<d"}
        if tipo in fijos:
            f = fijos[tipo]
            return struct.unpack(f, self.leer(struct.calcsize(f)))[0]
        if tipo == 8:
            return self.cadena()
        if tipo == 9:
            t, n = self.u32(), self.u64()
            if t in fijos and t != 8:          # listas largas (vocabulario): se saltan sin guardar
                self.leer(n * struct.calcsize(fijos[t]))
                return None
            vals = [self.valor(t) for _ in range(n)]   # listas de textos (vocabulario): se leen y no se guardan
            return vals if n <= 64 else None
        raise RuntimeError(f"tipo GGUF desconocido {tipo}")


def tamaño_tensor(tipo: int, dims: list) -> int:
    if tipo not in TIPOS:
        raise RuntimeError(f"tipo de peso ggml {tipo} desconocido")
    blq, bytes_blq = TIPOS[tipo]
    n = 1
    for d in dims:
        n *= d
    if dims[0] % blq:
        raise RuntimeError("dimensión no múltiplo del bloque")
    return n // blq * bytes_blq


def cabecera(fuente: str, abrir=None) -> dict:
    """Lee la cabecera de un GGUF: {"cabecera": bytes hasta el inicio de los datos, "tensores": [...]}.
    Cada tensor: {"n": nombre, "o": posición absoluta en el fichero, "b": bytes}."""
    r = Lector(fuente, abrir)
    if r.leer(4) != b"GGUF":
        raise RuntimeError("no es un GGUF")
    version = r.u32()
    if version < 2:
        raise RuntimeError("GGUF demasiado viejo")
    n_t, n_kv = r.u64(), r.u64()
    alin = 32
    for _ in range(n_kv):
        k, tipo = r.cadena(), r.u32()
        v = r.valor(tipo)
        if k == "general.alignment" and isinstance(v, int):
            alin = v
    info = []
    for _ in range(n_t):
        nombre = r.cadena()
        nd = r.u32()
        dims = [r.u64() for _ in range(nd)]
        tipo, off = r.u32(), r.u64()
        info.append((nombre, tamaño_tensor(tipo, dims), off))
    datos = (r.pos + alin - 1) // alin * alin
    cab = r.trozo(0, datos)
    return {"cabecera": cab, "tensores": [{"n": n, "o": datos + o, "b": b} for n, b, o in info]}


# ---------- manifiesto ----------

def partes(modelo: dict) -> list:
    return modelo["partes"] if "partes" in modelo else [modelo]


def id_pesos(modelo: dict) -> str:
    sh = [p["sha256"] for p in partes(modelo)]
    return sh[0] if len(sh) == 1 else hashlib.sha256(":".join(sh).encode()).hexdigest()


def manifiesto(modelo: dict, locales: list | None = None, abrir=None, aviso=lambda s: None) -> dict:
    """Lee cada parte del GGUF de corrido (sin guardarla), comprueba su sha256 oficial y apunta el
    sha256 de su cabecera y de cada peso. Lo hace una sola vez quien tenga buena conexión."""
    pesos, out_partes, tensores = id_pesos(modelo), [], []
    for i, p in enumerate(partes(modelo)):
        fuente = (locales or [None] * 99)[i] or p["gguf_url"]
        cab = cabecera(fuente, abrir)
        ts = sorted(cab["tensores"], key=lambda t: t["o"])
        total, h = hashlib.sha256(), None
        pos, j = 0, 0
        abiertos = []                    # [(tensor, sha256 en curso)]
        if fuente.startswith("http"):
            req = urllib.request.Request(fuente, headers={"User-Agent": "nint-nodo"})
            flujo = (abrir or urllib.request.urlopen)(req, timeout=120)
        else:
            flujo = open(fuente, "rb")
        with flujo:
            while True:
                b = flujo.read(BLOQUE)
                if not b:
                    break
                total.update(b)
                fin = pos + len(b)
                while j < len(ts) and ts[j]["o"] < fin:
                    abiertos.append((ts[j], hashlib.sha256())); j += 1
                quedan = []
                for t, ht in abiertos:
                    a, z = max(t["o"], pos), min(t["o"] + t["b"], fin)
                    if z > a:
                        ht.update(b[a - pos:z - pos])
                    if t["o"] + t["b"] <= fin:
                        tensores.append({"n": t["n"], "p": i, "o": t["o"], "b": t["b"], "s": ht.hexdigest()})
                    else:
                        quedan.append((t, ht))
                abiertos = quedan
                pos = fin
                aviso(f"parte {i + 1}: {pos / 2 ** 30:.1f} GB")
        if total.hexdigest() != p["sha256"] or pos != p["tamaño"]:
            raise RuntimeError(f"la parte {i + 1} no cuadra con su sha256 oficial")
        if abiertos or j != len(ts):
            raise RuntimeError("pesos fuera del fichero")
        out_partes.append({"gguf_url": p["gguf_url"], "sha256": p["sha256"], "tamaño": p["tamaño"],
                           "cabecera_b": len(cab["cabecera"]), "cabecera_s": hashlib.sha256(cab["cabecera"]).hexdigest()})
    capas = 1 + max([int(m.group(1)) for t in tensores if (m := CAPA.match(t["n"]))] or [-1])
    return {"version": VERSION, "pesos_sha256": pesos, "nombre": modelo.get("nombre", ""), "partes": out_partes,
            "capas": capas, "tensores": tensores}


def manifiesto_valido(m) -> bool:
    try:
        ok = (m["version"] == VERSION and len(m["pesos_sha256"]) == 64 and 1 <= len(m["partes"]) <= 64
              and 0 < m["capas"] <= 4096 and m["tensores"])
        for t in m["tensores"]:
            ok = ok and isinstance(t["n"], str) and 0 <= t["p"] < len(m["partes"]) and t["b"] > 0 and len(t["s"]) == 64
            ok = ok and t["o"] + t["b"] <= m["partes"][t["p"]]["tamaño"]
        return bool(ok)
    except (KeyError, TypeError):
        return False


def capa_de(t: dict) -> int | None:
    m = CAPA.match(t["n"])
    return int(m.group(1)) if m else None


def bytes_por_capa(m: dict) -> list:
    out = [0] * m["capas"]
    for t in m["tensores"]:
        c = capa_de(t)
        if c is not None:
            out[c] += t["b"]
    return out


# ---------- asignar capas ----------

def asignar(m: dict, memorias: list, coordinador_gb: float = 0) -> dict:
    """Reparte capas seguidas según la memoria de cada uno. memorias = [(id, GB)] de los que prestan,
    en orden. El coordinador (quien dirige) se queda las primeras capas que le quepan además de los
    pesos generales. Devuelve {"coordinador": [ini, fin), id: [ini, fin), …} o lanza si no cabe."""
    pc = bytes_por_capa(m)
    generales = sum(t["b"] for t in m["tensores"] if capa_de(t) is None)
    huecos = [("coordinador", max(0.0, coordinador_gb * 2 ** 30 - generales))] + [(i, g * 2 ** 30) for i, g in memorias]
    out, c = {}, 0
    for i, cap in huecos:
        ini = c
        while c < len(pc) and pc[c] <= cap:
            cap -= pc[c]; c += 1
        out[i] = [ini, c]
    if c < len(pc):
        falta = sum(pc[c:]) / 2 ** 30
        raise RuntimeError(f"no cabe: faltan {falta:.1f} GB de memoria")
    return out


def rango(txt: str) -> list:
    a, _, b = txt.partition("-")
    return [int(a), int(b or a) + 1]


def de_trozo(m: dict, capas: list) -> list:
    """Pesos que guarda en caché un nodo que presta las capas [ini, fin)."""
    return [t for t in m["tensores"] if (c := capa_de(t)) is not None and capas[0] <= c < capas[1] and remoto(t)]


def patron_capas(capas: list) -> str:
    return r"blk\.(" + "|".join(str(c) for c in range(*capas)) + r")\."


def args_ot(asig: dict, dispositivos: dict) -> list:
    """Argumentos -ot de llama.cpp: cada capa al dispositivo de quien la guarda. dispositivos = {id: nombre
    del tipo de memoria de llama.cpp, p. ej. "RPC0[127.0.0.1:50101]" o "CPU"}. Los pesos generales
    (entrada, salida) se quedan en quien dirige."""
    out = []
    for i, capas in asig.items():
        if capas[1] > capas[0]:
            out += ["-ot", f"{patron_capas(capas)}={dispositivos[i]}"]
    return out + ["-ot", r"^output\.=CPU", "-ot", r"^output_norm\.=CPU"]


# ---------- bajar ----------

def _bajar_rango(url: str, ini: int, n: int, abrir=None, seguir=lambda: None):
    req = urllib.request.Request(url, headers={"User-Agent": "nint-nodo", "Range": f"bytes={ini}-{ini + n - 1}"})
    with (abrir or urllib.request.urlopen)(req, timeout=120) as r:
        if getattr(r, "status", 206) != 206:
            raise RuntimeError("el servidor del modelo no acepta peticiones por partes (Range)")
        while True:
            seguir()
            b = r.read(BLOQUE)
            if not b:
                break
            yield b


def grupos(ts: list) -> list:
    """Junta pesos seguidos de la misma parte en peticiones de hasta PETICION bytes."""
    out = []
    for t in sorted(ts, key=lambda t: (t["p"], t["o"])):
        g = out[-1] if out else None
        if g and g[-1]["p"] == t["p"] and g[-1]["o"] + g[-1]["b"] == t["o"] and sum(x["b"] for x in g) + t["b"] <= PETICION:
            g.append(t)
        else:
            out.append([t])
    return out


def bajar(m: dict, ts: list, guardar, abrir=None, seguir=lambda: None, aviso=lambda s: None, fuentes=None):
    """Baja los pesos ts (solo sus bytes), comprueba cada uno con su sha256 y llama guardar(t, ruta_tmp).
    Si un peso no cuadra se borra y se lanza error (se reintenta en la siguiente pasada)."""
    hechos = 0
    for g in grupos(ts):
        url = (fuentes or {}).get(g[0]["p"]) or m["partes"][g[0]["p"]]["gguf_url"]
        ini, n = g[0]["o"], g[-1]["o"] + g[-1]["b"] - g[0]["o"]
        cola, actual, h, f, escrito = list(g), None, None, None, 0
        try:
            for b in _bajar_rango(url, ini, n, abrir, seguir):
                while b:
                    if actual is None:
                        actual = cola.pop(0); h = hashlib.sha256(); escrito = 0
                        tmp = guardar(actual, None)
                        f = open(tmp, "wb")
                    k = min(len(b), actual["b"] - escrito)
                    f.write(b[:k]); h.update(b[:k]); escrito += k; b = b[k:]
                    if escrito == actual["b"]:
                        f.close(); f = None
                        if h.hexdigest() != actual["s"]:
                            os.unlink(tmp)
                            raise RuntimeError(f"el peso {actual['n']} no cuadra con su sha256: se vuelve a bajar")
                        guardar(actual, tmp)
                        hechos += actual["b"]; actual = None
            if actual is not None or cola:
                raise RuntimeError("descarga cortada")
        finally:
            if f:
                f.close()
        aviso(f"{hechos / 2 ** 30:.2f} GB bajados")
    return hechos


def preparar_cache(m: dict, capas: list, cache: Path, abrir=None, seguir=lambda: None, aviso=lambda s: None) -> int:
    """Nodo que presta: deja en la caché del trozo de llama.cpp (cache/<huella>) los pesos de sus capas.
    Solo baja los que faltan. Devuelve los bytes bajados."""
    cache.mkdir(parents=True, exist_ok=True)
    falta = []
    for t in de_trozo(m, capas):
        f = cache / huella_hueco(m["pesos_sha256"], t["n"], t["b"])
        if not (f.exists() and f.stat().st_size == t["b"]):
            falta.append(t)

    def guardar(t, tmp):
        dest = cache / huella_hueco(m["pesos_sha256"], t["n"], t["b"])
        if tmp is None:
            return str(dest) + ".parte"
        os.replace(tmp, dest)
    return bajar(m, falta, guardar, abrir, seguir, aviso) if falta else 0


def esperados(m: dict, capas: list) -> dict:
    return {huella_hueco(m["pesos_sha256"], t["n"], t["b"]): t for t in de_trozo(m, capas)}


def limpiar_cache(m: dict, capas: list, cache: Path) -> list:
    """Borra de la caché lo que no es de este trozo. Si llama.cpp guardó algo por su cuenta (un fallo
    de caché: le habrían llegado ceros), se borra y se devuelve su nombre para avisar."""
    esp, raros = esperados(m, capas), []
    for f in cache.iterdir() if cache.exists() else []:
        if f.name not in esp or f.stat().st_size != esp[f.name]["b"]:
            raros.append(f.name); f.unlink()
    return raros


def comprobar_cache(m: dict, capas: list, cache: Path) -> bool:
    """Lee cada peso de la caché y comprueba su sha256 (lento: solo al empezar a prestar)."""
    for nombre, t in esperados(m, capas).items():
        f = cache / nombre
        h = hashlib.sha256()
        with open(f, "rb") as fh:
            for b in iter(lambda: fh.read(BLOQUE), b""):
                h.update(b)
        if h.hexdigest() != t["s"]:
            f.unlink()
            return False
    return True


# ---------- GGUF con huecos (quien dirige) ----------

def _disperso(f):
    """En Windows hay que marcar el fichero como disperso para que los huecos no ocupen disco."""
    if os.name != "nt":
        return
    import ctypes, msvcrt
    from ctypes import wintypes
    h = msvcrt.get_osfhandle(f.fileno())
    ret = wintypes.DWORD()
    ctypes.windll.kernel32.DeviceIoControl(wintypes.HANDLE(h), 0x900C4, None, 0, None, 0, ctypes.byref(ret), None)


def rutas_hueco(m: dict, d: Path) -> list:
    """Nombres como los de un GGUF partido de Hugging Face: llama.cpp busca las demás partes así."""
    n, i0 = len(m["partes"]), m["pesos_sha256"][:16]
    if n == 1:
        return [d / f"{i0}-trozos.gguf"]
    return [d / f"{i0}-trozos-{i:05d}-of-{n:05d}.gguf" for i in range(1, n + 1)]


def propios(m: dict, capas: list) -> list:
    """Pesos con bytes reales en quien dirige: los generales, los pequeños y los de sus capas."""
    return [t for t in m["tensores"] if (c := capa_de(t)) is None or not remoto(t) or capas[0] <= c < capas[1]]


def bytes_coordinador(m: dict, capas: list) -> int:
    return sum(p["cabecera_b"] for p in m["partes"]) + sum(t["b"] for t in propios(m, capas))


def preparar_hueco(m: dict, capas: list, d: Path, abrir=None, seguir=lambda: None, aviso=lambda s: None) -> Path:
    """Quien dirige: arma el GGUF con huecos (cabecera real, sus pesos reales, el resto ceros + marca).
    Reanuda: lo ya bajado y comprobado se apunta en <fichero>.hecho. Devuelve la primera parte."""
    d.mkdir(parents=True, exist_ok=True)
    rutas = rutas_hueco(m, d)
    hecho_f = rutas[0].with_suffix(".hecho")
    hecho = set(json.loads(hecho_f.read_text())) if hecho_f.exists() else set()
    clave = lambda t: f"{t['p']}:{t['n']}"
    for i, (p, ruta) in enumerate(zip(m["partes"], rutas)):
        if not ruta.exists():
            with open(ruta, "wb") as f:
                _disperso(f)
                f.truncate(p["tamaño"])
        if f"cab{i}" not in hecho:
            cab = Lector(p["gguf_url"], abrir).trozo(0, p["cabecera_b"])
            if hashlib.sha256(cab).hexdigest() != p["cabecera_s"]:
                raise RuntimeError("la cabecera bajada no cuadra con su sha256")
            with open(ruta, "r+b") as f:
                f.write(cab)
            hecho.add(f"cab{i}")
        with open(ruta, "r+b") as f:     # marcas de los pesos que viven en otros nodos
            for t in m["tensores"]:
                c = capa_de(t)
                if t["p"] == i and remoto(t) and c is not None and not capas[0] <= c < capas[1]:
                    f.seek(t["o"] + t["b"] - 8)
                    f.write(marca(m["pesos_sha256"], t["n"]))
    hecho_f.write_text(json.dumps(sorted(hecho)))
    falta = [t for t in propios(m, capas) if clave(t) not in hecho]

    def guardar(t, tmp):
        if tmp is None:
            return str(rutas[t["p"]]) + ".peso"
        with open(tmp, "rb") as src, open(rutas[t["p"]], "r+b") as dst:
            dst.seek(t["o"])
            for b in iter(lambda: src.read(BLOQUE), b""):
                dst.write(b)
        os.unlink(tmp)
        hecho.add(clave(t))
        hecho_f.write_text(json.dumps(sorted(hecho)))
    if falta:
        bajar(m, falta, guardar, abrir, seguir, aviso)
    return rutas[0]


# ---------- línea de órdenes ----------

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="orden", required=True)
    a = sub.add_parser("manifiesto"); a.add_argument("--modelo", required=True); a.add_argument("--local", nargs="*")
    a = sub.add_parser("asignar"); a.add_argument("manifiesto"); a.add_argument("--memoria", nargs="+", default=[])
    a.add_argument("--coordinador-gb", type=float, default=0)
    a = sub.add_parser("bajar"); a.add_argument("manifiesto"); a.add_argument("--capas", required=True); a.add_argument("--cache", required=True)
    a = sub.add_parser("hueco"); a.add_argument("manifiesto"); a.add_argument("--capas", required=True); a.add_argument("--dir", required=True)
    x = ap.parse_args(argv)
    if x.orden == "manifiesto":
        print(json.dumps(manifiesto(json.loads(Path(x.modelo).read_text()), x.local,
                                    aviso=lambda s: print(s, file=sys.stderr, end="\r")), ensure_ascii=False))
        return
    m = json.loads(Path(x.manifiesto).read_text())
    if not manifiesto_valido(m):
        sys.exit("manifiesto no válido")
    if x.orden == "asignar":
        mem = [(s.split("=")[0], float(s.split("=")[1])) for s in x.memoria]
        print(json.dumps(asignar(m, mem, x.coordinador_gb)))
    elif x.orden == "bajar":
        n = preparar_cache(m, rango(x.capas), Path(x.cache), aviso=lambda s: print(s, file=sys.stderr))
        print(f"{n / 2 ** 30:.2f} GB bajados")
    elif x.orden == "hueco":
        print(preparar_hueco(m, rango(x.capas), Path(x.dir), aviso=lambda s: print(s, file=sys.stderr)))


if __name__ == "__main__":
    main()
