"""Pruebas de nint_trozos: cada nodo baja solo su trozo y quien dirige arma un GGUF con huecos cuyas
huellas FNV coinciden con los nombres de la caché de los que prestan (sin llama.cpp; la prueba con
llama.cpp b12977 real se describe en el PR)."""
import hashlib, http.server, json, re, struct, threading
from pathlib import Path
import nint_trozos as nt


def gguf_mini(f: Path, capas=3, n=4096):
    """GGUF v3 mínimo: token_embd + por capa un peso grande (F32, n×n/64) y uno pequeño."""
    def s(x): b = x.encode(); return struct.pack("<Q", len(b)) + b
    ts = [("token_embd.weight", [64, n // 64 * 4])]
    for c in range(capas):
        ts += [(f"blk.{c}.ffn_up.weight", [64, n]), (f"blk.{c}.attn_norm.weight", [64])]
    cab = b"GGUF" + struct.pack("<IQQ", 3, len(ts), 1) + s("general.architecture") + struct.pack("<I", 8) + s("prueba")
    off, datos = 0, b""
    for nombre, dims in ts:
        cab += s(nombre) + struct.pack("<I", len(dims)) + b"".join(struct.pack("<Q", d) for d in dims) + struct.pack("<IQ", 0, off)
        tam = 4 * dims[0] * (dims[1] if len(dims) > 1 else 1)
        bloque = hashlib.sha256(nombre.encode()).digest() * (tam // 32 + 1)
        datos += bloque[:tam] + b"\0" * ((-tam) % 32); off += tam + (-tam) % 32
    cab += b"\0" * ((-len(cab)) % 32)
    f.write_bytes(cab + datos)


def servidor(raiz: Path):
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            d = (raiz / self.path.lstrip("/")).read_bytes()
            r = self.headers.get("Range")
            if r:
                a, b = re.match(r"bytes=(\d+)-(\d*)", r).groups(); a = int(a); b = int(b or len(d) - 1)
                self.send_response(206); cuerpo = d[a:b + 1]
            else:
                self.send_response(200); cuerpo = d
            self.send_header("Content-Length", str(len(cuerpo))); self.end_headers(); self.wfile.write(cuerpo)
            H.servidos += len(cuerpo)
        def log_message(self, *a): pass
    H.servidos = 0
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s, H


def test_trozos_de_punta_a_punta(tmp_path, monkeypatch):
    monkeypatch.setattr(nt, "UMBRAL_HUELLA", 1000)
    g = tmp_path / "srv" / "m.gguf"; g.parent.mkdir(); gguf_mini(g)
    s, H = servidor(g.parent)
    url = f"http://127.0.0.1:{s.server_port}/m.gguf"
    modelo = {"nombre": "m", "gguf_url": url, "sha256": hashlib.sha256(g.read_bytes()).hexdigest(), "tamaño": g.stat().st_size}
    m = nt.manifiesto(modelo)
    m = json.loads(json.dumps(m))
    assert nt.manifiesto_valido(m) and m["capas"] == 3
    asig = nt.asignar(m, [("a", 0.0001), ("b", 1)], coordinador_gb=0.0003)
    assert asig["coordinador"][0] == 0 and asig["b"][1] == 3
    H.servidos = 0
    nt.preparar_cache(m, [1, 3], tmp_path / "cache")
    bajado = H.servidos
    grandes = [t for t in m["tensores"] if t["n"] in ("blk.1.ffn_up.weight", "blk.2.ffn_up.weight")]
    assert bajado == sum(t["b"] for t in grandes)              # solo sus bytes, nada más
    hueco = nt.preparar_hueco(m, [0, 1], tmp_path / "coord")
    datos, real = hueco.read_bytes(), g.read_bytes()
    for t in m["tensores"]:
        trozo = datos[t["o"]:t["o"] + t["b"]]
        if t in grandes:
            # en el hueco: ceros + marca, y su huella FNV es el nombre del fichero en la caché del que presta
            cache = tmp_path / "cache" / f"{nt.fnv(trozo):016x}"
            assert cache.read_bytes() == real[t["o"]:t["o"] + t["b"]]
        else:
            assert trozo == real[t["o"]:t["o"] + t["b"]]           # cabecera, generales, pequeños y capa 0 reales
    assert nt.limpiar_cache(m, [1, 3], tmp_path / "cache") == []
    (tmp_path / "cache" / "0123456789abcdef").write_bytes(b"ceros")
    assert nt.limpiar_cache(m, [1, 3], tmp_path / "cache") == ["0123456789abcdef"]
    assert nt.comprobar_cache(m, [1, 3], tmp_path / "cache")
    assert nt.preparar_cache(m, [1, 3], tmp_path / "cache") == 0  # ya está: no baja nada
    s.shutdown()


def test_huella_hueco_igual_que_recorrerlo():
    for tam in (8, 9, 4096):
        datos = b"\0" * (tam - 8) + nt.marca("x", "blk.0.w")
        assert nt.huella_hueco("x", "blk.0.w", tam) == f"{nt.fnv(datos):016x}"


def test_args_ot():
    a = nt.args_ot({"coordinador": [0, 1], 50101: [1, 3]}, {"coordinador": "CPU", 50101: "RPC0[127.0.0.1:4000]"})
    assert a[:4] == ["-ot", r"blk\.(0)\.=CPU", "-ot", r"blk\.(1|2)\.=RPC0[127.0.0.1:4000]"]


def test_reparto_con_trozos(tmp_path, monkeypatch):
    import nint_reparto as nr
    monkeypatch.setattr(nt, "UMBRAL_HUELLA", 1000)
    g = tmp_path / "m.gguf"; gguf_mini(g)
    modelo = {"nombre": "m", "gguf_url": str(g), "sha256": hashlib.sha256(g.read_bytes()).hexdigest(), "tamaño": g.stat().st_size}
    man = nt.manifiesto(modelo)
    f = tmp_path / "trozos.json"; f.write_text(json.dumps(man))
    pc = nt.bytes_por_capa(man)[0] / 2 ** 30
    gen = sum(t["b"] for t in man["tensores"] if nt.capa_de(t) is None) / 2 ** 30
    tz = [{"puerto": 50101, "memoria_gb": pc * 1.5}, {"puerto": 50102, "memoria_gb": pc * 1.5}]
    orden = {"prestamistas": {"aa": {"puerto": 50101}, "bb": {"puerto": 50102},
                              "cc": {"papel": "coordinador", "trozos": tz}}}
    conf = {"modelo": modelo, "coordinador": {"clave": "cc", "memoria_local_gb": gen + pc * 1.2},
            "trozos": {"url": "https://nint.ch/descargas/trozos/m.json", "fichero": str(f)}}
    o = nr.con_trozos(orden, conf)
    p = o["prestamistas"]
    assert p["cc"]["capas"] == [0, 1] and p["aa"]["capas"] == [1, 2] and p["bb"]["capas"] == [2, 3]
    assert [x["capas"] for x in p["cc"]["trozos"]] == [[1, 2], [2, 3]]
    assert p["aa"]["manifiesto"]["sha256"] == hashlib.sha256(f.read_bytes()).hexdigest()
