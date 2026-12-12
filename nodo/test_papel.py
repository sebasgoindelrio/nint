"""El papel del préstamo, de punta a punta: lo firma quien presta y lo acepta el buzón (python3 -m unittest test_papel)."""
import hashlib, json, threading, time, unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
import nint_buzon as B, nint_presta as P, nint_prestamo as pr
from nint_nodo import firmar
from test_sorteo import Base

MODELO = {"nombre": "qwen4", "partes": [{"gguf_url": "https://huggingface.co/x/a.gguf", "sha256": "ab" * 32, "tamaño": 10},
                                        {"gguf_url": "https://huggingface.co/x/b.gguf", "sha256": "cd" * 32, "tamaño": 10}]}


class Papel(Base):
    def setUp(self):
        super().setUp()
        self.t = Path(self.tmp.name); self.ahora = int(time.time())
        (self.t / "nodos.json").write_text(json.dumps(self.nodos)); (self.t / "modelos.json").write_text('{"modelos": []}')
        self.red(True); self.orden()
        self.b = B.Buzon({"datos": str(self.t / "buzon"), "red": str(self.t / "red.json"), "nodos": str(self.t / "nodos.json"),
                          "modelos": str(self.t / "modelos.json"), "presta_publico": str(self.t / "presta.json")})
        self.s = ThreadingHTTPServer(("127.0.0.1", 0), B.manejador(self.b)); self.url = f"http://127.0.0.1:{self.s.server_port}"
        threading.Thread(target=self.s.serve_forever, daemon=True).start()
        d = self.t / "equipo"; (d / "datos").mkdir(parents=True); (d / "datos" / "clave.pem").write_bytes((self.t / "b.pem").read_bytes())
        self.cfg = d / "nodo.json"; self.cfg.write_text('{"dir": "datos"}')

    def tearDown(self):
        self.s.shutdown(); self.s.server_close(); super().tearDown()

    def red(self, paga):
        (self.t / "red.json").write_text(json.dumps({"network": "def", "chain_id": "def", "nodes": {}, "pago_partido": paga, "presta_firmante": self.pub["prestado"]}))

    def orden(self, gb=11, hasta=None, coord=True):
        hasta = hasta or self.ahora + 6 * 3600
        o = {"v": 1, "activo": True, "prestamistas": {self.pub["b"]: {"puerto": 50101, "hasta": hasta}}}
        if coord:
            o["prestamistas"][self.pub["a"]] = {"papel": "coordinador", "hasta": hasta, "modelo": MODELO,
                                                "trozos": [{"puerto": 50101, "memoria_gb": gb}], "memoria_local_gb": 26}
        (self.t / "presta.json").write_text(json.dumps(o)); self.o = o

    def firma(self):
        return P.firmar_papel(self.cfg, self.o, self.url)

    def guardados(self):
        return [json.loads(l) for f in (self.t / "buzon" / "publico").rglob("*.jsonl") for l in f.read_text().splitlines()]

    def manda(self, quien="b", **k):
        que = dict(P.datos_papel(self.o, self.pub["b"]), desde=self.ahora, red="def"); que.update(k)
        r = pr.papel(self.k[quien], que["red"], que["coordinador"], que["pesos_sha256"], que["memoria_gb"],
                     que["memoria_coordinador_gb"], que["desde"], que["hasta"])
        return self.b.registros(json.dumps(r).encode())[1]["guardados"]

    def test_firma_envia_una_vez_y_renueva(self):
        self.assertEqual([self.firma(), self.firma()], ["enviado", "igual"])
        g = self.guardados(); self.assertEqual(len(g), 1)
        self.assertTrue(pr.papel_valido(g[0], "def", self.nodos))
        self.assertEqual((g[0]["coordinador"], g[0]["memoria_gb"], g[0]["memoria_coordinador_gb"]), (self.pub["a"], 11, 26))
        self.assertEqual(g[0]["pesos_sha256"], hashlib.sha256(("ab" * 32 + ":" + "cd" * 32).encode()).hexdigest())
        self.orden(hasta=self.ahora + 9 * 3600)
        self.assertEqual(self.firma(), "enviado"); self.assertEqual(len(self.guardados()), 2)

    def test_piloto_no_firma_ni_acepta(self):
        self.red(False)
        self.assertEqual(self.firma(), "no_paga"); self.assertEqual(self.manda(), 0)
        self.assertNotIn("pago_partido", self.b.red()); self.assertFalse((self.cfg.parent / "datos/presta/papel.json").exists())

    def test_sin_coordinador_no_hay_papel(self):
        self.orden(coord=False); self.assertEqual(self.firma(), "nada")

    def test_corte_reintenta_el_mismo_papel(self):
        def roto(req):
            if req.full_url.endswith("/v1/registros"):
                raise OSError("sin red")
            import urllib.request; return urllib.request.urlopen(req, timeout=5)
        self.assertEqual(P.firmar_papel(self.cfg, self.o, self.url, roto), "reintentar")
        f = self.cfg.parent / "datos/presta/papel.json"; antes = json.loads(f.read_text())["papel"]
        self.assertEqual(self.firma(), "enviado"); self.assertEqual(self.guardados(), [antes])

    def test_buzon_rechaza_trampas(self):
        self.assertEqual(self.manda(memoria_gb=12), 0)                      # más de lo asignado
        self.assertEqual(self.manda(memoria_gb=4096), 0)
        self.assertEqual(self.manda("c"), 0)                                # no está en el reparto
        self.assertEqual(self.manda(coordinador=self.pub["c"]), 0)
        self.assertEqual(self.manda(pesos_sha256="ee" * 32), 0)
        self.assertEqual(self.manda(memoria_coordinador_gb=0), 0)           # quitarle parte al coordinador
        self.assertEqual(self.manda(desde=self.ahora - 7200), 0)            # cobrar por antes de prestar
        self.assertEqual(self.manda(hasta=self.ahora + 5 * 86400), 0)
        self.assertEqual(self.manda(red="otra"), 0)
        r = pr.papel(self.k["b"], "def", self.pub["a"], "ab" * 32, 1, 26, self.ahora, self.ahora + 60); r["memoria_gb"] = 11
        self.assertEqual(self.b.registros(json.dumps(r).encode())[1]["guardados"], 0)   # firma rota
        self.assertEqual(self.guardados(), []); self.assertEqual(self.manda(), 1)

    def test_campos_raros_no_tumban_el_buzon(self):
        for k, v in (("hasta", "x"), ("memoria_gb", None), ("coordinador", []), ("desde", True)):
            r = pr.papel(self.k["b"], "def", self.pub["a"], "ab" * 32, 1, 26, self.ahora, self.ahora + 60); r.pop("firma"); r[k] = v
            self.assertEqual(self.b.registros(json.dumps(firmar(self.k["b"], r)).encode())[0], 200)
        (self.t / "presta.json").write_text("roto"); self.assertEqual(self.manda(), 0)

    def asigna(self, quien="prestado", gb=11, coord=None, red="def", presta="b"):
        que = P.datos_papel(self.o, self.pub["b"])
        a = pr.asignacion(self.k[quien], red, coord or self.pub["a"], que["pesos_sha256"], {self.pub[presta]: gb}, 26,
                          self.ahora, que["hasta"])
        return self.b.registros(json.dumps(a).encode())[1]["guardados"]

    def test_asignacion_solo_de_la_red(self):
        self.assertEqual([self.asigna("b"), self.asigna("a"), self.asigna(red="otra"), self.asigna(coord="ff" * 32)], [0] * 4)
        self.assertEqual(self.asigna(), 1)
        self.red(False); self.assertEqual(self.asigna(gb=10), 0)

    def test_del_papel_al_pago(self):
        """Papel y asignación entran por el buzón, los lee el preparador y la respuesta partida se reparte."""
        import datetime as dt, nint_sorteo as s
        self.assertEqual(self.firma(), "enviado"); self.assertEqual(self.asigna(), 1)
        que = P.datos_papel(self.o, self.pub["b"])
        r = firmar(self.k["a"], {"tipo": "respuesta", "clave_publica": self.pub["a"], "partido": True, "pesos_sha256": que["pesos_sha256"],
                                 "hora": dt.datetime.fromtimestamp(time.time() + 5, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")})
        self.assertEqual(self.b.registros(json.dumps(r).encode())[1]["guardados"], 1)
        w = pr.pesos(r, pr.validos(s.leer([self.t / "buzon" / "publico"]), "def", self.nodos, self.pub["prestado"]))
        self.assertEqual(w, dict(sorted({self.pub["a"]: 26, self.pub["b"]: 11}.items())))

    def test_registros_desde_no_tira_los_papeles(self):
        """Una red con "registros_desde" prepara la época con los papeles dentro (no llevan "hora")."""
        import subprocess, sys
        self.assertEqual(self.firma(), "enviado"); self.assertEqual(self.asigna(), 1)
        red = json.loads((self.t / "red.json").read_text())
        (self.t / "red.json").write_text(json.dumps(dict(red, registros_desde="2026-01-01T00:00:00Z")))
        r = subprocess.run([sys.executable, str(Path(P.__file__).parent / "nint_epoca.py"), "preparar", "--red", "def", "--anterior", "-",
                            "--nodos", str(self.t / "nodos.json"), "--modelos", str(self.t / "modelos.json"), "--red-conf",
                            str(self.t / "red.json"), "--salida", str(self.t / "ep"), str(self.t / "buzon" / "publico")],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        tipos = sorted(json.loads(l)["tipo"] for l in (self.t / "ep" / "registros.jsonl").read_text().splitlines())
        self.assertEqual(tipos, ["asignacion_presta", "prestamo"])


if __name__ == "__main__":
    unittest.main()
