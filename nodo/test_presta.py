"""Pruebas sin red de nint_presta.py (nodo) y nint_reparto.py (servidor): publicar, elegir, mi_orden,
revisar (con presta.json falso servido en 127.0.0.1), descarga por partes con reanudación, y el enganche
en nint_enlace.py sincronizar.

    ~/Library/NINT-nodo/venv/bin/python presta/test_presta.py
"""
import hashlib, http.server, json, os, shutil, subprocess, sys, tempfile, threading, time, unittest
from pathlib import Path

AQUI = Path(__file__).resolve().parent
NODO = AQUI if (AQUI / "nint_enlace.py").exists() else AQUI.parent   # en el repositorio, todo va en nodo/
sys.path[:0] = [str(AQUI), str(NODO)]

import nint_presta as P      # noqa: E402
import nint_reparto as R     # noqa: E402
from nint_nodo import crear_clave, cargar_clave, publica   # noqa: E402

MOTOR = {"v": 1, "motor": "llamacpp", "version": "llamacpp-b12977", "binarios": {}}
SSH = {"host": "nint.ch", "puerto": 22, "usuario": "nint-presta", "usuario_coordinador": "nint-coord",
       "clave_host": "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAINjHvACAlUIlSBLH43/lZP22ayC6bJqqviyKiUZy/3oq"}
MODELO = {"nombre": "qwen4-35b", "gguf_url": "https://huggingface.co/x/y/resolve/main/m.gguf",
          "sha256": "a" * 64, "tamaño": 36 * 2 ** 30}


class Servidor:
    """HTTP en 127.0.0.1 con rutas fijas; con rango=True contesta a la cabecera Range (206)."""

    def __init__(self, rutas: dict, rango: bool = True):
        self.rutas, self.pedidas = rutas, []
        yo = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                yo.pedidas.append(self.path)
                datos = yo.rutas.get(self.path)
                if datos is None:
                    self.send_response(404); self.end_headers(); return
                r = self.headers.get("Range")
                if rango and r and r.startswith("bytes="):
                    a, b = r[6:].split("-")
                    a, b = int(a), min(int(b), len(datos) - 1)
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {a}-{b}/{len(datos)}")
                    trozo = datos[a:b + 1]
                else:
                    self.send_response(200); trozo = datos
                self.send_header("Content-Length", str(len(trozo))); self.end_headers()
                self.wfile.write(trozo)

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def cerrar(self):
        self.srv.shutdown()


def nodo_falso(tmp: Path, **cfg) -> tuple[Path, str]:
    (tmp / "datos").mkdir(parents=True, exist_ok=True)
    pub = crear_clave(tmp / "datos" / "clave.pem")
    conf = tmp / "nodo.json"
    conf.write_text(json.dumps({"dir": "datos", **cfg}))
    return conf, pub


class Reparto(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _pub(self, n):
        return crear_clave(self.tmp / f"k{n}.pem")

    def test_publicar_coordinador_y_prestamistas(self):
        a, b, c = self._pub(1), self._pub(2), self._pub(3)
        hasta = int(time.time()) + 3600
        conf = {"activo": True, "ssh": SSH, "motor": MOTOR, "modelo": MODELO,
                "prestamistas": {a: {"puerto": 50101, "memoria_gb": 11, "hasta": hasta},
                                 b: {"puerto": 50102, "memoria_gb": 3, "hasta": hasta}},
                "coordinador": {"clave": c, "hasta": hasta, "memoria_local_gb": 2}}
        o = R.publicar(conf, self.tmp / "authorized_keys", self.tmp / "presta.json", self.tmp / "coordinador_keys")
        lk = (self.tmp / "authorized_keys").read_text().splitlines()
        self.assertEqual(len(lk), 2)
        self.assertTrue(all("permitlisten=" in x and "permitopen" not in x for x in lk))
        ck = (self.tmp / "coordinador_keys").read_text().splitlines()
        self.assertEqual(len(ck), 1)
        self.assertIn('permitopen="127.0.0.1:50101",permitopen="127.0.0.1:50102"', ck[0])
        self.assertIn("restrict,port-forwarding,", ck[0])
        self.assertNotIn("permitlisten", ck[0])
        self.assertIn(R.ssh_de_hex(c), ck[0])
        pj = json.loads((self.tmp / "presta.json").read_text())
        self.assertEqual(pj, json.loads(json.dumps(o)))
        oc = pj["prestamistas"][c]
        self.assertEqual(oc["papel"], "coordinador")
        self.assertEqual(oc["trozos"], [{"puerto": 50101, "memoria_gb": 11.0}, {"puerto": 50102, "memoria_gb": 3.0}])
        self.assertNotIn("memoria_gb", pj["prestamistas"][a])   # a los prestamistas no les hace falta
        # lo que ve cada nodo
        self.assertEqual(P.mi_orden(pj, a)["puerto"], 50101)
        self.assertTrue(P.es_coordinador(P.mi_orden(pj, c)))
        self.assertEqual(P.trozos_de(P.mi_orden(pj, c)), [(50101, 11.0), (50102, 3.0)])
        self.assertIsNone(P.mi_orden(pj, "f" * 64))

    def test_publicar_sin_coordinador_deja_su_fichero_vacio(self):
        a = self._pub(1)
        conf = {"ssh": SSH, "motor": MOTOR, "prestamistas": {a: {"puerto": 50101, "hasta": time.time() + 60}}}
        (self.tmp / "coordinador_keys").write_text("vieja\n")
        R.publicar(conf, self.tmp / "ak", self.tmp / "p.json", self.tmp / "coordinador_keys")
        self.assertEqual((self.tmp / "coordinador_keys").read_text().strip(), "")

    def test_coordinador_no_puede_ser_prestamista(self):
        a = self._pub(1)
        conf = {"ssh": SSH, "motor": MOTOR, "modelo": MODELO,
                "prestamistas": {a: {"puerto": 50101, "hasta": time.time() + 60}},
                "coordinador": {"clave": a, "hasta": time.time() + 60}}
        with self.assertRaises(AssertionError):
            R.publicar(conf, self.tmp / "ak", self.tmp / "p.json", self.tmp / "ck")

    def test_mi_orden_rechaza_coordinador_malo(self):
        c = "c" * 64
        base = {"papel": "coordinador", "hasta": time.time() + 60, "modelo": MODELO, "trozos": [50101]}
        o = lambda x: {"v": 1, "prestamistas": {c: x}}
        self.assertIsNotNone(P.mi_orden(o(base), c))
        self.assertIsNone(P.mi_orden(o(dict(base, hasta=time.time() - 1)), c))
        self.assertIsNone(P.mi_orden(o(dict(base, trozos=[22])), c))                     # puerto fuera de rango
        self.assertIsNone(P.mi_orden(o(dict(base, trozos=[])), c))
        self.assertIsNone(P.mi_orden(o(dict(base, trozos=[50101, 50101])), c))
        for malo in ({"gguf_url": "https://evil.example/m.gguf"}, {"gguf_url": "http://huggingface.co/m.gguf"},
                     {"sha256": "x" * 64}, {"tamaño": "36"}, {"tamaño": 0}):
            self.assertIsNone(P.mi_orden(o(dict(base, modelo=dict(MODELO, **malo))), c), malo)
        self.assertIsNotNone(P.mi_orden(o(dict(base, modelo=dict(MODELO, gguf_url="https://registry.ollama.ai/v2/library/q/blobs/sha256:" + "a" * 64))), c))
        self.assertIsNone(P.mi_orden({"v": 1, "activo": False, "prestamistas": {c: base}}, c))

    def test_elegir(self):
        ahora = time.time()
        hoy = time.strftime("%Y-%m-%d", time.gmtime(ahora))
        hace = lambda h: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ahora - h * 3600))
        filas = {  # clave -> [(horas atrás, ram, disco)]
            "a" * 64: [(1, 16, 120), (2, 16, 130)],      # mucho disco (vale el último: 120)
            "b" * 64: [(1, 32, 120)],                     # mismo disco, más RAM -> coordinador
            "c" * 64: [(3, 8, 20)],                       # presta 3 GB
            "d" * 64: [(1, 4, 300)],                      # el que más disco tiene, pero con 4 GB no coordina ni presta
            "e" * 64: [(30, 64, 500)],                    # hace más de 24 h: no cuenta
            "f" * 64: [(1, 24, None)],                    # código viejo, sin disco_gb
            "g" * 64: [(1, 16, 400)],                     # app de la tienda sin la 0.1.7: no puede dirigir ni prestar
        }
        sin_trozo = {"g" * 64}
        pub = self.tmp / "publico"
        for k, fs in filas.items():
            (pub / k[:16]).mkdir(parents=True)
            with open(pub / k[:16] / f"{hoy}.jsonl", "w") as f:
                for h, ram, disco in fs:
                    r = {"tipo": "respuesta", "clave_publica": k, "hora": hace(h), "ram_gb": ram,
                         "presta": {"rpc": k not in sin_trozo, "llama": k not in sin_trozo}}
                    if disco is not None:
                        r["disco_gb"] = disco
                    f.write(json.dumps(r) + "\n")
        ayer = time.strftime("%Y-%m-%d", time.gmtime(ahora - 30 * 3600))
        if ayer != hoy:   # la fila de hace 30 h va a su día
            (pub / ("e" * 16) / f"{hoy}.jsonl").rename(pub / ("e" * 16) / f"{ayer}.jsonl")
        nodos = R.declarados(pub, 24, ahora)
        self.assertNotIn("e" * 64, nodos)
        self.assertEqual(nodos["a" * 64]["disco_gb"], 120)
        self.assertNotIn("disco_gb", nodos["f" * 64])
        conf = {"min_ram_gb": 8, "ssh": SSH, "motor": MOTOR, "modelo": MODELO,
                "prestamistas": {"c" * 64: {"puerto": 50107, "hasta": 0}}}
        prop = R.elegir(conf, nodos, ahora=ahora)
        self.assertEqual(prop["coordinador"]["clave"], "b" * 64)
        self.assertEqual(prop["coordinador"]["memoria_local_gb"], 32 - 5 - 1)
        pr = prop["prestamistas"]
        self.assertEqual(set(pr), {"a" * 64, "c" * 64, "f" * 64})
        self.assertEqual(pr["c" * 64]["puerto"], 50107)            # conserva su puerto
        self.assertEqual({pr["a" * 64]["puerto"], pr["f" * 64]["puerto"]}, {50101, 50102})
        self.assertEqual(pr["a" * 64]["memoria_gb"], 11)
        self.assertEqual(pr["c" * 64]["memoria_gb"], 3)
        p = prop["_propuesta"]
        self.assertEqual(p["memoria_total_gb"], 11 + 3 + 19 + 26)
        self.assertTrue(p["suficiente"])                            # 59 GB ≥ 36 × 1,1
        self.assertEqual(p["sin_disco_gb"], ["f" * 16])
        self.assertNotIn("g" * 64, pr)                              # ni presta ni dirige aunque tenga más disco
        self.assertIn("g" * 16, p["no_pueden_prestar"])
        self.assertEqual(nodos["g" * 64]["presta"], {"rpc": False, "llama": False})
        # y la propuesta se puede publicar tal cual
        R.publicar(prop, self.tmp / "ak", self.tmp / "pj", self.tmp / "ck")
        self.assertEqual(json.loads((self.tmp / "pj").read_text())["prestamistas"]["b" * 64]["papel"], "coordinador")

    def test_elegir_sin_disco(self):
        nodos = {"a" * 64: {"ram_gb": 16, "disco_gb": 39, "ultima": 1}}
        prop = R.elegir({"modelo": MODELO, "ssh": SSH, "motor": MOTOR}, nodos)
        self.assertNotIn("coordinador", prop)
        self.assertFalse(prop["_propuesta"]["suficiente"])
        self.assertIn("40", prop["_propuesta"]["nota"])


class Revisar(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.lanzados = []
        self._lanzar, self._puede = P.lanzar_fondo, P.puede_prestar
        P.lanzar_fondo = lambda config, d, url, papel="servir": self.lanzados.append(papel)
        P.puede_prestar = lambda config, o, orden: None   # (la RAM y la batería de este Mac no cuentan aquí)

    def tearDown(self):
        P.lanzar_fondo, P.puede_prestar = self._lanzar, self._puede
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _servir(self, orden_para_mi: dict | None, pub: str):
        o = {"v": 1, "activo": True, "ssh": SSH, "motor": MOTOR, "prestamistas": {}}
        if orden_para_mi:
            o["prestamistas"][pub] = orden_para_mi
        s = Servidor({"/presta.json": json.dumps(o).encode()})
        self.addCleanup(s.cerrar)
        return s

    def _estado(self, conf):
        return json.loads((P._d(conf) / "estado.json").read_text())

    def test_tienda_no_hace_nada_salvo_el_motivo(self):
        conf, pub = nodo_falso(self.tmp, sin_descargar_motores=True)
        s = self._servir({"puerto": 50101, "hasta": time.time() + 60}, pub)
        P.revisar(conf, s.url + "/presta.json")
        self.assertEqual(s.pedidas, [])                     # ni siquiera lee presta.json
        self.assertEqual(self.lanzados, [])
        self.assertIn("tienda", self._estado(conf)["motivo"])
        self.assertFalse(self._estado(conf)["prestando"])
        # con el trozo en la app (0.1.6, "rpc_exe") ya sí mira la orden
        conf.write_text(json.dumps({"dir": "datos", "sin_descargar_motores": True, "rpc_exe": "C:/x/ggml-rpc-server.exe"}))
        P.revisar(conf, s.url + "/presta.json")
        self.assertEqual(len(s.pedidas), 1)
        self.assertEqual(self.lanzados, ["servir"])

    def test_tienda_no_coordina_sin_llama(self):
        conf, pub = nodo_falso(self.tmp, sin_descargar_motores=True, rpc_exe="x")
        s = self._servir({"papel": "coordinador", "hasta": time.time() + 60, "modelo": MODELO, "trozos": [50101]}, pub)
        P.revisar(conf, s.url + "/presta.json")
        self.assertEqual(self.lanzados, [])
        self.assertIn("llama.cpp", self._estado(conf)["motivo"])

    def test_sin_orden_no_hace_nada(self):
        conf, pub = nodo_falso(self.tmp)
        s = self._servir(None, pub)
        P.revisar(conf, s.url + "/presta.json")
        self.assertEqual(self.lanzados, [])
        self.assertEqual(len(s.pedidas), 1)

    def test_prestamista(self):
        conf, pub = nodo_falso(self.tmp)
        s = self._servir({"puerto": 50101, "hasta": time.time() + 60}, pub)
        P.revisar(conf, s.url + "/presta.json")
        self.assertEqual(self.lanzados, ["servir"])

    def test_coordinador_sin_disco(self):
        conf, pub = nodo_falso(self.tmp)
        enorme = dict(MODELO, tamaño=2 ** 41)   # 2 TB
        s = self._servir({"papel": "coordinador", "hasta": time.time() + 60, "modelo": enorme, "trozos": [50101]}, pub)
        P.revisar(conf, s.url + "/presta.json")
        self.assertEqual(self.lanzados, [])
        self.assertIn("disco", self._estado(conf)["motivo"])

    def test_coordinador_con_disco(self):
        conf, pub = nodo_falso(self.tmp)
        pequeno = dict(MODELO, tamaño=2 ** 20)
        s = self._servir({"papel": "coordinador", "hasta": time.time() + 60, "modelo": pequeno, "trozos": [50101]}, pub)
        orig = P.motivo_bateria, P.memoria_apretada
        P.motivo_bateria, P.memoria_apretada = (lambda d: None), (lambda: False)
        try:
            P.revisar(conf, s.url + "/presta.json")
        finally:
            P.motivo_bateria, P.memoria_apretada = orig
        self.assertEqual(self.lanzados, ["coordinar"])

    def test_cambio_de_papel_para_el_fondo(self):
        conf, pub = nodo_falso(self.tmp)
        d = P._d(conf)
        hijo = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(hijo.kill)
        (d / "fondo.pid").write_text(str(hijo.pid)); (d / "fondo.papel").write_text("servir")
        s = self._servir({"papel": "coordinador", "hasta": time.time() + 60, "modelo": dict(MODELO, tamaño=2 ** 20), "trozos": [50101]}, pub)
        orig = P.motivo_bateria, P.memoria_apretada
        P.motivo_bateria, P.memoria_apretada = (lambda d: None), (lambda: False)
        try:
            P.revisar(conf, s.url + "/presta.json")
        finally:
            P.motivo_bateria, P.memoria_apretada = orig
        hijo.wait(10)
        self.assertEqual(self.lanzados, ["coordinar"])
        self.assertIn("cambió el papel", (d / "registro.log").read_text())

    def test_nunca_lanza_excepciones(self):
        conf = self.tmp / "no-existe.json"
        P.revisar(conf, "http://127.0.0.1:9/presta.json")   # sin config, sin clave, sin red: nada hacia fuera


class Descarga(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self._parte = P.PARTE
        P.PARTE = 1 << 20
        self.datos = os.urandom(5 * (1 << 20) + 12345)
        self.m = {"nombre": "x", "gguf_url": "", "sha256": hashlib.sha256(self.datos).hexdigest(), "tamaño": len(self.datos)}

    def tearDown(self):
        P.PARTE = self._parte
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _bajar(self, rango=True, cortar_en=None, m=None):
        s = Servidor({"/m.gguf": self.datos}, rango=rango)
        self.addCleanup(s.cerrar)
        m = dict(m or self.m, gguf_url=s.url + "/m.gguf")
        n = {"i": 0}

        def seguir():
            n["i"] += 1
            return "pausa" if cortar_en and n["i"] > cortar_en else None
        return P.bajar_modelo(m, self.tmp, seguir), s

    def test_reanuda_y_comprueba(self):
        with self.assertRaises(RuntimeError):
            self._bajar(cortar_en=2)
        parte = self.tmp / f"{self.m['sha256']}.gguf.parte"
        self.assertEqual(parte.stat().st_size, 2 << 20)
        f, s = self._bajar()
        self.assertEqual(f.read_bytes(), self.datos)
        self.assertFalse(parte.exists())
        self.assertTrue(s.pedidas)
        self.assertEqual(len(s.pedidas), 4)          # solo las 4 partes que faltaban
        f2, s2 = self._bajar()                        # ya está: no baja nada
        self.assertEqual(s2.pedidas, [])

    def test_sha_distinto_se_borra(self):
        with self.assertRaises(RuntimeError):
            self._bajar(m=dict(self.m, sha256="0" * 64))
        self.assertEqual(list(self.tmp.iterdir()), [])

    def test_servidor_sin_rango(self):
        with self.assertRaises(RuntimeError):
            self._bajar(cortar_en=1)
        f, _ = self._bajar(rango=False)              # el servidor ignora Range: empieza de cero y acaba bien
        self.assertEqual(f.read_bytes(), self.datos)


class DescargaPartida(unittest.TestCase):
    """GGUF en varias partes (como unsloth/Qwen4-35B-A3B-GGUF UD-Q4_K_M, 2 ficheros)."""
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self._parte = P.PARTE
        P.PARTE = 1 << 20
        self.d1, self.d2 = os.urandom(3 * (1 << 20) + 7), os.urandom(2 * (1 << 20) + 99)
        self.s = Servidor({"/a-00001-of-00002.gguf": self.d1, "/a-00002-of-00002.gguf": self.d2})
        self.addCleanup(self.s.cerrar)
        self.m = {"nombre": "x", "partes": [
            {"gguf_url": self.s.url + "/a-00001-of-00002.gguf", "sha256": hashlib.sha256(self.d1).hexdigest(), "tamaño": len(self.d1)},
            {"gguf_url": self.s.url + "/a-00002-of-00002.gguf", "sha256": hashlib.sha256(self.d2).hexdigest(), "tamaño": len(self.d2)}]}

    def tearDown(self):
        P.PARTE = self._parte
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_baja_las_dos_y_reanuda(self):
        n = {"i": 0}

        def corta():
            n["i"] += 1
            return "pausa" if n["i"] > 5 else None   # 4 trozos de la 1ª parte + 1 de la 2ª
        with self.assertRaises(RuntimeError):
            P.bajar_modelo(self.m, self.tmp, corta)
        i0 = self.m["partes"][0]["sha256"]
        f1 = self.tmp / f"{i0}-00001-of-00002.gguf"
        self.assertEqual(f1.read_bytes(), self.d1)
        self.assertEqual((self.tmp / f"{i0}-00002-of-00002.gguf.parte").stat().st_size, 1 << 20)
        antes = len(self.s.pedidas)
        f = P.bajar_modelo(self.m, self.tmp)
        self.assertEqual(f, f1)                        # llama-server recibe la primera parte
        self.assertEqual((self.tmp / f"{i0}-00002-of-00002.gguf").read_bytes(), self.d2)
        self.assertEqual(len(self.s.pedidas) - antes, 2)  # solo lo que faltaba de la 2ª
        self.assertEqual(P.tamaño_modelo(self.m), len(self.d1) + len(self.d2))

    def test_validar(self):
        m = dict(self.m, partes=[dict(x, gguf_url="https://huggingface.co/u/r/resolve/c/" + str(i)) for i, x in enumerate(self.m["partes"])])
        self.assertTrue(P.modelo_valido(m))
        malos = [dict(m, partes=[]), dict(m, partes=[m["partes"][0], m["partes"][0]]),
                 dict(m, partes=[dict(m["partes"][0], gguf_url="https://evil.example/x"), m["partes"][1]]),
                 dict(m, partes=[dict(m["partes"][0], tamaño=2 ** 41), dict(m["partes"][1], tamaño=2 ** 41)]),
                 dict(m, partes="x")]
        for x in malos:
            self.assertFalse(P.modelo_valido(x), x)

    def test_elegir_suma_partes(self):
        m = {"nombre": "q", "partes": [{"gguf_url": "u", "sha256": "a" * 64, "tamaño": 30 * 2 ** 30},
                                       {"gguf_url": "u", "sha256": "b" * 64, "tamaño": 20 * 2 ** 30}]}
        si = {"rpc": True, "llama": True}
        nodos = {"c" * 64: {"ram_gb": 16, "disco_gb": 52, "ultima": time.time(), "presta": si},
                 "d" * 64: {"ram_gb": 16, "disco_gb": 60, "ultima": time.time(), "presta": si}}
        prop = R.elegir({"modelo": m, "ssh": SSH, "motor": MOTOR}, nodos)
        self.assertEqual(prop["_propuesta"]["modelo_gb"], 50.0)
        self.assertEqual(prop["coordinador"]["clave"], "d" * 64)   # 52 GB < 50 + 4: solo vale el de 60


class Dispositivos(unittest.TestCase):
    def test_reparto_capas(self):
        devs = [("MTL0", "Apple M1 (5461 MiB, 5460 MiB free)"), ("BLAS", "x"),
                ("RPC0", "127.0.0.1:6001 (5461 MiB, 5460 MiB free)"), ("RPC1", "127.0.0.1:6002 (1 MiB, 1 MiB free)")]
        n, ts = P.reparto_capas(devs, {"127.0.0.1:6001": 11, "127.0.0.1:6002": 3}, 2)
        self.assertEqual((n, ts), (["MTL0", "RPC0", "RPC1"], [2, 11, 3]))
        n, ts = P.reparto_capas(devs, {"127.0.0.1:6002": 3}, 0)
        self.assertEqual((n, ts), (["RPC1"], [3]))


class Enlace(unittest.TestCase):
    """nint_enlace.py sincronizar llama a nint_presta.revisar, y si revisar revienta el ciclo sigue."""

    def _correr(self, cuerpo_presta: str, solo_bajar=False):
        tmp = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, tmp, True)
        for f in ("nint_enlace.py", "nint_nodo.py", "nint_policy_v2.py", "nint_puente_mac.py"):
            shutil.copy(NODO / f, tmp / f)
        (tmp / "nint_presta.py").write_text(cuerpo_presta)
        conf, _ = nodo_falso(tmp / "nodo")
        args = [sys.executable, str(tmp / "nint_enlace.py"), "--config", str(conf), "--url", "http://127.0.0.1:9"]
        if solo_bajar:
            args.append("--solo-bajar")
        r = subprocess.run(args + ["sincronizar"], capture_output=True, text=True, timeout=120)
        return tmp, r

    def test_llama_a_revisar(self):
        tmp, r = self._correr("from pathlib import Path\ndef revisar(c):\n    Path(c).with_name('marca').write_text('si')\n")
        self.assertEqual((tmp / "nodo" / "marca").read_text(), "si")
        self.assertNotIn("Traceback (most recent call last):\n  File \"%s\", line" % (tmp / "nint_presta.py"), r.stderr)

    def test_solo_bajar_no_presta(self):
        tmp, r = self._correr("from pathlib import Path\ndef revisar(c):\n    Path(c).with_name('marca').write_text('si')\n", True)
        self.assertFalse((tmp / "nodo" / "marca").exists())

    def test_revisar_que_revienta_no_para_el_ciclo(self):
        tmp, r = self._correr("raise SystemExit('ROTO-PRESTA al importar')\n")
        tmp2, r2 = self._correr("def revisar(c):\n    raise RuntimeError('ROTO-PRESTA')\n")
        # sigue hasta intentar hablar con el buzón (127.0.0.1:9 no contesta): el error es ese, no el de presta
        for x in (r, r2):
            self.assertNotIn("ROTO-PRESTA", x.stderr + x.stdout)
            self.assertIn("/v1/", x.stderr)   # llegó a hablar con el buzón


if __name__ == "__main__":
    unittest.main(verbosity=2)
