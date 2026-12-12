"""Coordinador del modelo partido (en el servidor de NINT: solo punto de encuentro y reparto de papeles).

/etc/nint-presta.json (lo edita el operador):
  {"activo": true, "min_ram_gb": 8, "cache_max_gb": 30,
   "ssh": {"host": "nint.ch", "puerto": 22, "usuario": "nint-presta", "usuario_coordinador": "nint-coord",
           "clave_host": "ssh-ed25519 AAAA…"},
   "motor": <manifiesto llama.cpp aprobado por la red, p. ej. llamacpp-b12977.json>,
   "modelo": {"nombre", "gguf_url" (Hugging Face u Ollama), "sha256", "tamaño" (bytes)}
             o, si el GGUF viene partido, {"nombre", "partes": [{"gguf_url", "sha256", "tamaño"}, …]},
   "prestamistas": {"<clave del nodo, hex>": {"puerto": 50101, "memoria_gb": 9, "hasta": <unix>, "min_ram_gb": 8?}},
   "coordinador": {"clave": "<hex>", "hasta": <unix>, "memoria_local_gb": 2?, "contexto": 4096?, "max_mbps": 0?}}

  publicar  escribe las llaves que pueden abrir túnel: cada prestamista SOLO su puerto con -R (usuario
            nint-presta) y el coordinador SOLO los puertos de los trozos con -L (usuario nint-coord, otro
            fichero de llaves), y la orden pública https://nint.ch/descargas/presta.json que leen los nodos
  elegir    propone coordinador y prestamistas con lo que declararon los nodos en el buzón (ram_gb,
            disco_gb, últimas 24 h) y lo deja en /etc/nint-presta.propuesta.json SIN publicarlo
  vivos     qué trozos responden ahora por su túnel
  probar    un modelo GGUF entero y partido (capas en los trozos vivos), compara palabra a palabra con
            la regla de verificación de la red y mide la velocidad
"""
import argparse, base64, datetime as dt, json, socket, struct, subprocess, sys, time, urllib.request
from pathlib import Path

CONF = Path("/etc/nint-presta.json")
LLAVES = Path("/etc/nint-presta/authorized_keys")
LLAVES_COORD = Path("/etc/nint-presta/coordinador_keys")
PUBLICO = Path("/var/www/nint-descargas/presta.json")
PROPUESTA = Path("/etc/nint-presta.propuesta.json")
BUZON_PUBLICO = Path("/var/lib/nint-buzon/publico")
AJENOS = Path("/var/lib/nint-nodo/ajenos")      # nodos que suben por SSH (el «mac» de Sebastian)
MIN_DISCO_COORD_GB = 40
RESERVA_GB = 5          # memoria que se le deja al dueño: presta ram − 5


def ssh_de_hex(pub_hex: str) -> str:
    raw = bytes.fromhex(pub_hex)
    assert len(raw) == 32
    t = b"ssh-ed25519"
    blob = struct.pack(">I", len(t)) + t + struct.pack(">I", 32) + raw
    return "ssh-ed25519 " + base64.b64encode(blob).decode()


def _escribir(f: Path, texto: str):
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp"); tmp.write_text(texto); tmp.chmod(0o644); tmp.replace(f)


def trozos(conf: dict) -> list:
    """Los prestamistas vigentes, como los ve el coordinador: [{"puerto", "memoria_gb"}] por puerto."""
    ahora = time.time()
    return [{"puerto": int(p["puerto"]), "memoria_gb": float(p.get("memoria_gb", 1))}
            for _, p in sorted(conf.get("prestamistas", {}).items(), key=lambda x: int(x[1]["puerto"]))
            if float(p.get("hasta", 0)) > ahora]


def publicar(conf: dict, llaves: Path = LLAVES, publico: Path = PUBLICO, llaves_coord: Path = LLAVES_COORD):
    filas = []
    coord = conf.get("coordinador") or {}
    for pub, p in sorted(conf.get("prestamistas", {}).items()):
        assert pub != coord.get("clave"), "el coordinador no puede ser también prestamista"
        puerto = int(p["puerto"])
        assert 50100 <= puerto <= 50999, puerto
        filas.append(f'restrict,port-forwarding,permitlisten="127.0.0.1:{puerto}",command="/bin/false" '
                     f'{ssh_de_hex(pub)} nint-{pub[:8]}')
    _escribir(llaves, "\n".join(filas) + "\n")
    orden = {"v": 1, "activo": bool(conf.get("activo", True)), "min_ram_gb": conf.get("min_ram_gb", 8),
             "cache_max_gb": conf.get("cache_max_gb", 30), "ssh": conf["ssh"], "motor": conf["motor"],
             "prestamistas": {k: {x: v[x] for x in ("puerto", "hasta", "min_ram_gb") if x in v}
                              for k, v in conf.get("prestamistas", {}).items()},
             "publicado": int(time.time())}
    # Coordinador: su llave solo puede abrir -L hacia los puertos de los trozos (permitopen por trozo), en
    # otro usuario del servidor (nint-coord), así las llaves de los prestamistas siguen sin poder usar -L.
    filas_c = []
    if coord.get("clave"):
        tz = trozos(conf)
        assert tz, "coordinador sin trozos vigentes"
        m = conf["modelo"]
        assert "nombre" in m and all(all(k in p for k in ("gguf_url", "sha256", "tamaño")) for p in partes_modelo(m)), "falta el modelo"
        abiertos = ",".join(f'permitopen="127.0.0.1:{x["puerto"]}"' for x in tz)
        filas_c.append(f'restrict,port-forwarding,{abiertos},command="/bin/false" '
                       f'{ssh_de_hex(coord["clave"])} nint-coord-{coord["clave"][:8]}')
        orden["prestamistas"][coord["clave"]] = {
            "papel": "coordinador", "hasta": coord["hasta"], "modelo": m, "trozos": tz,
            **{k: coord[k] for k in ("memoria_local_gb", "contexto", "max_mbps", "carga_max_s") if k in coord}}
    _escribir(llaves_coord, "\n".join(filas_c) + "\n")
    if conf.get("trozos") and coord.get("clave"):
        orden = con_trozos(orden, conf)
    _escribir(publico, json.dumps(orden, indent=1, ensure_ascii=False))
    return orden


def con_trozos(orden: dict, conf: dict) -> dict:
    """Modo por trozos (nint_trozos.py): cada nodo baja solo sus capas. conf["trozos"] = {"url": dirección
    https pública del manifiesto, "fichero": su copia local}. Reparte capas seguidas según la memoria que
    presta cada uno (en orden de puerto; el coordinador, las primeras con su memoria_local_gb) y pone en la
    orden el manifiesto (url + sha256) y las capas de cada uno. Si no cabe, lanza (no se publica nada nuevo)."""
    import hashlib
    import nint_trozos as nt
    datos = Path(conf["trozos"]["fichero"]).read_bytes()
    man = json.loads(datos)
    assert nt.manifiesto_valido(man), "manifiesto de trozos no válido"
    assert man["pesos_sha256"] == nt.id_pesos(conf["modelo"]), "el manifiesto es de otro modelo"
    ref = {"url": conf["trozos"]["url"], "sha256": hashlib.sha256(datos).hexdigest()}
    coord = conf["coordinador"]
    tz = orden["prestamistas"][coord["clave"]]["trozos"]
    por_puerto = {int(v["puerto"]): k for k, v in orden["prestamistas"].items() if "puerto" in v}
    asig = nt.asignar(man, [(x["puerto"], x["memoria_gb"]) for x in tz], float(coord.get("memoria_local_gb", 0)))
    for x in tz:
        x["capas"] = asig[x["puerto"]]
        orden["prestamistas"][por_puerto[x["puerto"]]].update(manifiesto=ref, capas=asig[x["puerto"]])
    orden["prestamistas"][coord["clave"]].update(manifiesto=ref, capas=asig["coordinador"])
    return orden


def declarados(buzon: Path = BUZON_PUBLICO, horas: float = 24, ahora: float | None = None, extra=(AJENOS,)) -> dict:
    """clave -> {"ram_gb", "disco_gb", "ultima"} de los registros firmados de las últimas `horas`
    (el buzón solo guarda líneas con firma válida de nodos aprobados). Si falta disco_gb (código viejo),
    no se incluye ese campo."""
    ahora = ahora or time.time()
    dias = {time.strftime("%Y-%m-%d", time.gmtime(ahora - k * 86400)) for k in range(int(horas // 24) + 2)}
    out = {}
    for f in sorted(x for b in (buzon, *extra) if b.exists() for x in b.glob("*/*.jsonl")):
        if f.stem not in dias:
            continue
        for l in f.open(encoding="utf-8", errors="replace"):
            try:
                r = json.loads(l)
                k, h = r["clave_publica"], dt.datetime.strptime(r["hora"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc).timestamp()
            except (ValueError, KeyError, TypeError):
                continue
            if not (ahora - horas * 3600 <= h <= ahora + 600):
                continue
            d = out.setdefault(k, {"ultima": 0})
            if isinstance(r.get("ram_gb"), (int, float)):
                d["ram_gb"] = max(d.get("ram_gb", 0), r["ram_gb"])
            if isinstance(r.get("disco_gb"), (int, float)) and h >= d.get("_hd", 0):
                d["disco_gb"], d["_hd"] = r["disco_gb"], h        # el disco libre cambia: vale el último
            if h >= d.get("_hp", 0):                             # qué puede hacer al prestar: vale el último
                pr = r.get("presta")
                d["presta"] = {"rpc": pr.get("rpc") is True, "llama": pr.get("llama") is True} if isinstance(pr, dict) else {}
                d["_hp"] = h
            d["ultima"] = max(d["ultima"], h)
    for d in out.values():
        d.pop("_hd", None); d.pop("_hp", None)
    return out


def partes_modelo(m: dict) -> list:
    """Los ficheros del modelo (como en nint_presta.partes_modelo): uno, o la lista "partes"."""
    return m["partes"] if "partes" in m else [m]


def elegir(conf: dict, nodos: dict, horas_prestamo: float = 24, ahora: float | None = None,
           coord_fijo: str | None = None, fuera: set = frozenset()) -> dict:
    """Propuesta (misma forma que /etc/nint-presta.json): coordinador = más disco libre (≥ 40 GB y ≥ modelo
    + 4 GB, y la RAM mínima de la red: llama-server vive en él), a igualdad más RAM; prestamistas = todos los demás con RAM ≥ min_ram_gb, memoria_gb = ram − 5.
    Se conservan los puertos ya asignados. coord_fijo: se mantiene ese coordinador si sigue pudiendo (no se
    cambia a quien ya baja o tiene el modelo); fuera: claves que no se proponen (p. ej. trozos caídos)."""
    ahora = ahora or time.time()
    m = conf.get("modelo") or {}
    modelo_gb = (sum(p.get("tamaño", 0) for p in partes_modelo(m)) if m else 0) / 2 ** 30
    min_disco = max(MIN_DISCO_COORD_GB, modelo_gb + 4)
    if conf.get("trozos"):   # por trozos, quien dirige solo guarda los pesos generales y sus capas
        try:
            import nint_trozos as nt
            man = json.loads(Path(conf["trozos"]["fichero"]).read_text())
            generales = sum(t["b"] for t in man["tensores"] if nt.capa_de(t) is None) / 2 ** 30
            min_disco = generales + float((conf.get("coordinador") or {}).get("memoria_local_gb", 8)) + 4
        except (OSError, ValueError, KeyError):
            pass
    min_ram = float(conf.get("min_ram_gb", 8))
    # Solo quien de verdad puede (los nodos lo declaran en sus registros, "presta"): dirigir pide llama-server
    # y prestar pide el trozo (la app de la tienda sin la 0.1.7 no trae ninguno; Linux viejo no tiene nint_presta).
    puede = lambda d, q: bool((d.get("presta") or {}).get(q))
    cands = sorted(((k, d) for k, d in nodos.items() if d.get("disco_gb", 0) >= min_disco and d.get("ram_gb", 0) >= min_ram
                    and puede(d, "llama")),
                   key=lambda x: (-x[1]["disco_gb"], -x[1].get("ram_gb", 0), x[0]))
    cands = [(k, d) for k, d in cands if k not in fuera]
    coord = cands[0][0] if cands else None
    if coord_fijo and coord_fijo in nodos and coord_fijo not in fuera and puede(nodos[coord_fijo], "llama"):
        coord = coord_fijo
    viejos = conf.get("prestamistas", {})
    usados = {int(p["puerto"]) for k, p in viejos.items() if k in nodos}
    libres = (x for x in range(50101, 51000) if x not in usados)
    prest = {}
    for k, d in sorted(nodos.items()):
        if k == coord or k in fuera or d.get("ram_gb", 0) < min_ram or not puede(d, "rpc"):
            continue
        puerto = int(viejos[k]["puerto"]) if k in viejos else next(libres)
        prest[k] = {"puerto": puerto, "memoria_gb": max(1, int(d["ram_gb"]) - RESERVA_GB), "hasta": int(ahora + horas_prestamo * 3600)}
    nueva = {k: v for k, v in conf.items() if k not in ("prestamistas", "coordinador", "_propuesta")}
    nueva["prestamistas"] = prest
    total = sum(p["memoria_gb"] for p in prest.values())
    if coord:
        local = max(0, int(nodos[coord].get("ram_gb", 0)) - RESERVA_GB - 1)   # 1 GB más para llama-server
        nueva["coordinador"] = {**{k: v for k, v in (conf.get("coordinador") or {}).items() if k in ("contexto", "max_mbps", "carga_max_s")},
                                "clave": coord, "hasta": int(ahora + horas_prestamo * 3600), "memoria_local_gb": local}
        total += local
    nueva["_propuesta"] = {
        "creada": int(ahora), "nodos_vistos": len(nodos),
        "coordinador": coord and {"clave": coord[:16], **nodos[coord]},
        "sin_disco_gb": sorted(k[:16] for k, d in nodos.items() if "disco_gb" not in d),
        "no_pueden_prestar": sorted(k[:16] for k, d in nodos.items() if not puede(d, "rpc") and k != coord),
        "memoria_total_gb": total, "modelo_gb": round(modelo_gb, 1),
        "suficiente": bool(coord) and total >= modelo_gb * 1.1,
        "nota": ("ningún nodo que pueda dirigir (llama-server) declara ≥ %.0f GB libres de disco" % min_disco) if not coord else
                ("faltan %.0f GB de memoria prestada" % (modelo_gb * 1.1 - total) if total < modelo_gb * 1.1 else "lista para revisar y publicar"),
    }
    return nueva


def vivo(puerto: int) -> bool:
    """El trozo responde al saludo RPC de llama.cpp (HELLO, protocolo 11 de b12977). Solo saber que el
    puerto acepta no basta: el túnel SSH acepta aunque el equipo de la otra punta no conteste."""
    try:
        with socket.create_connection(("127.0.0.1", puerto), timeout=5) as s:
            s.settimeout(15)
            s.sendall(bytes([14]) + struct.pack("<Q", 24) + bytes(24))   # RPC_CMD_HELLO + conn_caps
            buf = b""
            while len(buf) < 8 + 28:
                x = s.recv(64)
                if not x:
                    break
                buf += x
            return len(buf) >= 9 and struct.unpack("<Q", buf[:8])[0] == 28 and buf[8] == 11
    except OSError:
        return False


def vivos(conf: dict) -> list:
    return [(pub, p) for pub, p in sorted(conf.get("prestamistas", {}).items(), key=lambda x: x[1]["puerto"])
            if float(p.get("hasta", 0)) > time.time() and vivo(int(p["puerto"]))]


def probar(a, conf: dict):
    sys.path.insert(0, str(a.codigo))
    import nint_motor as mo
    from nint_nodo import verificar_tokens

    class Motor(mo.LlamaCpp):
        """LlamaCpp con argumentos extra (--rpc, -ngl…) y más tiempo para cargar: las capas viajan por
        internet a los trozos. El modelo se queda cargado entre preguntas."""
        def __init__(self, exe, version, modelos, dir_pesos, extra):
            super().__init__(exe, version, modelos, dir_pesos)
            self.extra = list(extra)

        def _arrancar(self, modelo):
            if self.cargado == modelo and self.proc and self.proc.poll() is None:
                return
            self.parar()
            m = self.modelos[modelo]
            gguf = self.dir_pesos / f"sha256-{m['pesos_sha256']}"
            puerto = mo.puerto_libre()
            self.log = open(f"/tmp/nint-presta-{self.version_motor}.log", "ab")
            self.proc = subprocess.Popen([str(self.exe), "-m", str(gguf), "--host", "127.0.0.1", "--port", str(puerto),
                                          "-c", "4096", "-np", "1", "--no-webui", *self.extra],
                                         stdout=self.log, stderr=self.log)
            self.url, self.cargado = f"http://127.0.0.1:{puerto}", modelo
            fin = time.time() + 1800
            while time.time() < fin:
                try:
                    with urllib.request.urlopen(self.url + "/health", timeout=5) as r:
                        if r.status == 200:
                            return
                except Exception:
                    if self.proc.poll() is not None:
                        break
                    time.sleep(1)
            self.parar()
            raise RuntimeError(f"llama-server no arrancó con {modelo} ({self.version_motor})")

        def descargar_modelo(self, modelo):
            pass

    trozos = vivos(conf)
    if not trozos:
        sys.exit("ningún trozo vivo")
    rpc = ",".join(f"127.0.0.1:{p['puerto']}" for _, p in trozos)
    reparto = ",".join(str(p.get("memoria_gb", 1)) for _, p in trozos)
    m = json.loads(a.modelo.read_text())
    prompts = [c["prompt"] for c in json.loads(a.casos.read_text())][: a.n]
    n = int(m.get("num_predict", 48))
    partido_args = ["-ngl", str(a.ngl), "--rpc", rpc, "-ts", reparto]
    res = {"modelo": m["nombre"], "trozos": [pub[:8] for pub, _ in trozos], "reparto": reparto, "ngl": a.ngl}
    partido = Motor(a.llama, "partido", [m], a.pesos, partido_args)
    t0 = time.time()
    try:
        partido._arrancar(m["nombre"])
        res["carga_s"] = round(time.time() - t0, 1)
        filas = []
        for p in prompts:
            t = time.time(); r = partido.generar(m["nombre"], p, n)
            filas.append({"texto": r["response"], "tokens": [x["token"] for x in r["logprobs"]], "s": round(time.time() - t, 1)})
        res["segundos_partido"] = round(sum(f["s"] for f in filas), 1)
    finally:
        partido.parar()
    if not a.sin_entero:
        entero = Motor(a.llama, "entero", [m], a.pesos, ["-ngl", "0"])
        try:
            ver = []
            t = time.time()
            for p, f in zip(prompts, filas):
                v = verificar_tokens(entero, m["nombre"], m["plantilla"], p, f["tokens"])
                ver.append(not v["sin_encaje"] and v["max_gap"] <= a.umbral)
            res["segundos_verificar_entero"] = round(time.time() - t, 1)
            res["pasan_verificacion"] = f"{sum(ver)}/{len(ver)}"
        finally:
            entero.parar()
    res["respuestas"] = [f["texto"][:120] for f in filas]
    print(json.dumps(res, ensure_ascii=False, indent=1))
    if a.salida:
        a.salida.write_text(json.dumps(res, ensure_ascii=False, indent=1))


AUTO_ESTADO = Path("/var/lib/nint-presta/auto.json")
AUTO_REGISTRO = Path("/var/lib/nint-presta/auto.log")
ALERTA_CONF = Path("/etc/nint-alerta.conf")
HORAS_PAPEL = 6            # «hasta» de los papeles que se publican solos (se renuevan cada hora)
HORAS_COORD_AUSENTE = 6    # el coordinador solo se cambia si lleva estas horas sin dar señales
MIN_TUNEL_S = 40 * 60      # un trozo publicado hace más de esto que no responde se da por caído
HORAS_CAIDO = 6            # y no se le vuelve a proponer durante estas horas


def avisar(titulo: str, texto: str, conf_alerta: Path = ALERTA_CONF):
    """Aviso al móvil por el mismo canal ntfy que la alerta del servidor (NTFY_URL en /etc/nint-alerta.conf)."""
    try:
        url = next((l.split("=", 1)[1].strip().strip('"') for l in conf_alerta.read_text().splitlines()
                    if l.startswith("NTFY_URL=")), "")
        if url.startswith("https://"):
            import urllib.request
            req = urllib.request.Request(url, data=texto.encode(), headers={"Title": titulo, "Tags": "nint", "Priority": "3"})
            urllib.request.urlopen(req, timeout=20).read()
    except Exception:
        pass


def auto(conf: dict, simulacro: bool = True, nodos: dict | None = None, ahora: float | None = None,
         estado_f: Path = AUTO_ESTADO, registro_f: Path = AUTO_REGISTRO, publicar_fn=None, vivo_fn=None, avisar_fn=None) -> dict:
    """Una pasada automática (temporizador cada hora), sin nadie que apruebe a mano:
    - elige con lo que los nodos declaran (RAM, disco, si pueden prestar o dirigir);
    - si la memoria llega para el modelo de la configuración, publica los papeles (presta.json + llaves) con
      «hasta» a HORAS_PAPEL horas; si no llega, no publica, o retira los que hubiera;
    - un trozo publicado que no responde tras MIN_TUNEL_S queda fuera HORAS_CAIDO horas y se reparte sin él;
    - el coordinador no cambia mientras siga dando señales (baja o tiene el modelo) en HORAS_COORD_AUSENTE horas.
    simulacro=True: decide y lo apunta, pero no publica nada ni avisa."""
    ahora = ahora or time.time()
    publicar_fn = publicar_fn or publicar
    vivo_fn = vivo_fn or vivo
    avisar_fn = avisar_fn or avisar
    try:
        est = json.loads(estado_f.read_text())
    except (OSError, ValueError):
        est = {}
    nodos = declarados(ahora=ahora) if nodos is None else nodos
    caidos = {k: t for k, t in (est.get("caidos") or {}).items() if t > ahora}
    pub = est.get("publicado") or {}
    if pub.get("activo"):
        for k, p in (pub.get("prestamistas") or {}).items():
            if ahora - pub.get("desde", ahora) > MIN_TUNEL_S and not vivo_fn(int(p["puerto"])):
                caidos[k] = ahora + HORAS_CAIDO * 3600
    coord_antes = (pub.get("coordinador") or {}).get("clave") if pub.get("activo") else None
    fijo = coord_antes if coord_antes and nodos.get(coord_antes, {}).get("ultima", 0) >= ahora - HORAS_COORD_AUSENTE * 3600 else None
    base = dict(conf, prestamistas=pub.get("prestamistas") or {})
    prop = elegir(base, nodos, horas_prestamo=HORAS_PAPEL, ahora=ahora, coord_fijo=fijo, fuera=set(caidos))
    p = prop["_propuesta"]
    if p["suficiente"]:
        accion = "renovar" if pub.get("activo") else "publicar"
    else:
        accion = "retirar" if pub.get("activo") else "nada"
    linea = {"hora": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ahora)), "simulacro": simulacro, "accion": accion,
             "memoria_gb": p["memoria_total_gb"], "necesita_gb": round(p["modelo_gb"] * 1.1, 1),
             "coordinador": (prop.get("coordinador") or {}).get("clave", "")[:16] or None,
             "prestamistas": sorted(k[:16] for k in prop["prestamistas"]), "caidos": sorted(k[:16] for k in caidos),
             "nota": p["nota"]}
    if not simulacro:
        if accion in ("publicar", "renovar"):
            publicar_fn(prop)
            est["publicado"] = {"activo": True, "desde": pub.get("desde", ahora) if accion == "renovar" else ahora,
                                "coordinador": prop.get("coordinador"), "prestamistas": prop["prestamistas"]}
        elif accion == "retirar":
            publicar_fn({k: v for k, v in conf.items() if k not in ("prestamistas", "coordinador")} | {"activo": False, "prestamistas": {}})
            est["publicado"] = {"activo": False}
        est["caidos"] = caidos
        estado_f.parent.mkdir(parents=True, exist_ok=True)
        tmp = estado_f.with_suffix(".tmp"); tmp.write_text(json.dumps(est, indent=1)); tmp.replace(estado_f)
        if accion == "publicar":
            avisar_fn("NINT: empieza el modelo partido", f"{conf.get('modelo', {}).get('nombre')}: coordinador "
                      f"{linea['coordinador']}, {len(linea['prestamistas'])} prestamistas, {linea['memoria_gb']} GB")
        elif accion == "retirar":
            avisar_fn("NINT: se para el modelo partido", p["nota"])
    registro_f.parent.mkdir(parents=True, exist_ok=True)
    with open(registro_f, "a", encoding="utf-8") as f:
        f.write(json.dumps(linea, ensure_ascii=False) + "\n")
    return linea


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("orden", choices=("publicar", "elegir", "vivos", "probar", "auto"))
    ap.add_argument("--de-verdad", action="store_true", help="con auto: publicar/retirar de verdad (sin esto, simulacro)")
    ap.add_argument("--conf", type=Path, default=CONF)
    ap.add_argument("--codigo", type=Path, default=Path("/opt/nint-nodo"), help="donde están nint_motor y nint_nodo")
    ap.add_argument("--llama", type=Path, help="llama-server")
    ap.add_argument("--pesos", type=Path, help="carpeta con sha256-<huella>")
    ap.add_argument("--modelo", type=Path, help="entrada de modelos.json del modelo (un objeto)")
    ap.add_argument("--casos", type=Path)
    ap.add_argument("--n", type=int, default=6)
    ap.add_argument("--ngl", type=int, default=99, help="capas que van a los trozos (el resto, en el servidor)")
    ap.add_argument("--umbral", type=float, default=1.2)
    ap.add_argument("--sin-entero", action="store_true", help="no comprobar con el modelo entero (si no cabe aquí)")
    ap.add_argument("--salida", type=Path)
    ap.add_argument("--buzon", type=Path, default=BUZON_PUBLICO, help="con elegir: carpeta publico/ del buzón")
    ap.add_argument("--horas", type=float, default=24, help="con elegir: registros de las últimas N horas")
    ap.add_argument("--propuesta", type=Path, default=PROPUESTA, help="con elegir: dónde dejar la propuesta")
    a = ap.parse_args()
    conf = json.loads(a.conf.read_text())
    if a.orden == "publicar":
        print(json.dumps(publicar(conf), indent=1, ensure_ascii=False)[:2000])
    elif a.orden == "elegir":
        prop = elegir(conf, declarados(a.buzon, a.horas))
        tmp = a.propuesta.with_suffix(".tmp"); tmp.write_text(json.dumps(prop, indent=1, ensure_ascii=False)); tmp.replace(a.propuesta)
        print(json.dumps(prop["_propuesta"], indent=1, ensure_ascii=False))
        print(f"propuesta en {a.propuesta} (NO publicada: revisarla, copiarla a {a.conf} y luego «publicar»)")
    elif a.orden == "vivos":
        for pub, p in vivos(conf):
            print(pub[:8], p["puerto"])
    else:
        probar(a, conf)


if __name__ == "__main__":
    main()
