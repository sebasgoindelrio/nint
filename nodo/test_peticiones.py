"""Retirar la garantía y pedir ser validador: firma, buzón y época (python3 -m unittest test_peticiones)."""
import json, subprocess, sys, threading, unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
import nint_buzon as B, nint_peticiones as pt
from test_sorteo import Base, MODELOS

CID = "nint-definitiva"


class Peticiones(Base):
    def setUp(self):
        super().setUp()
        from nint_nodo import crear_clave, cargar_clave, publica
        p = Path(self.tmp.name) / "consenso.pem"; crear_clave(p)
        self.kc = cargar_clave(p); self.cpub = publica(self.kc)
        self.pop = self.kc.sign(f"NINT:VALIDADOR-POP:1\x00{self.cpub}".encode()).hex()

    def val(self, quien="a", pub=None, pop=None, hora=100):
        return pt.firmar_validador(self.k[quien], CID, self.pub[quien], self.cpub if pub is None else pub,
                                   self.pop if pop is None else pop, hora)

    def test_firmas_validas_y_trampas(self):
        self.assertTrue(pt.valida(self.val(), CID))
        self.assertTrue(pt.valida(pt.firmar_retiro(self.k["a"], CID, self.pub["a"], 0, 5), CID))
        self.assertTrue(pt.valida(self.val(pub="", pop=""), CID))               # dejar de ser validador
        self.assertFalse(pt.valida(self.val(), "otra-cadena"))
        self.assertFalse(pt.valida(dict(self.val(), nodo=self.pub["b"]), CID))  # firmada por otro
        self.assertFalse(pt.valida(dict(pt.firmar_retiro(self.k["a"], CID, self.pub["a"], 5, 5), cantidad=6), CID))
        self.assertFalse(pt.valida(dict(self.val(), pop="zz"), CID))
        self.assertFalse(pt.valida(pt.firmar_retiro(self.k["a"], CID, self.pub["a"], -1, 5), CID))
        self.assertFalse(pt.valida({"tipo": "otra"}, CID))

    def test_una_por_nodo_y_tipo_la_mas_nueva(self):
        base = dict(self.nodos)
        ps = [self.val(hora=100), self.val(hora=200), pt.firmar_retiro(self.k["a"], CID, self.pub["a"], 0, 50),
              self.val("b", hora=1)]
        out = pt.aplicar(base, ps, CID)
        self.assertEqual(len(out), 3)
        self.assertEqual([p["hora"] for p in out if p["tipo"] == "validador" and p["nodo"] == self.pub["a"]], [200])
        self.assertEqual(pt.aplicar({}, ps, CID), [])                            # nodos no admitidos
        self.assertEqual(pt.aplicar(base, ps, None), [])

    def test_resumen_con_el_formato_de_la_cadena(self):
        r = pt.al_resumen(pt.aplicar(self.nodos, [self.val(), pt.firmar_retiro(self.k["b"], CID, self.pub["b"], 7, 9)], CID))
        self.assertEqual(r["deposit_withdrawals"], [{"node": self.pub["b"], "amount": 7, "time": 9,
                                                     "sig": r["deposit_withdrawals"][0]["sig"]}])
        v = r["validator_requests"][0]
        self.assertEqual((v["node"], v["pub_key"], v["pop"], v["time"]), (self.pub["a"], self.cpub, self.pop, 100))

    def test_lo_liquidado_no_se_repite(self):
        t = Path(self.tmp.name); ep, car = t / "eps", t / "car"; (ep / "7").mkdir(parents=True); car.mkdir()
        p = pt.firmar_retiro(self.k["a"], CID, self.pub["a"], 0, 5); (car / "x.json").write_text(json.dumps(p)); (car / "y.json").write_text("{")
        (ep / "7/peticiones.jsonl").write_text(json.dumps(p) + "\n")
        self.assertEqual(pt.pendientes(car, ep), [p])                  # la época 7 aún no está liquidada
        (ep / "7/LIQUIDADA").write_text("")
        self.assertEqual(pt.pendientes(car, ep), [])
        q = pt.firmar_retiro(self.k["a"], CID, self.pub["a"], 0, 6); (car / "x.json").write_text(json.dumps(q))
        self.assertEqual(pt.pendientes(car, ep), [q])                  # una nueva, sí

    def test_epoca_lleva_las_peticiones(self):
        import nint_epoca as E
        ps = pt.aplicar(self.nodos, [self.val(), pt.firmar_retiro(self.k["b"], CID, self.pub["b"], 0, 9)], CID)
        exp, _, _ = E.construir(CID, None, [], self.nodos, {"modelos": [MODELOS["m"]]}, peticiones=ps)
        res = exp["result"]["epochs"][-1]
        self.assertEqual(len(res["validator_requests"]), 1); self.assertEqual(len(res["deposit_withdrawals"]), 1)
        exp0, _, _ = E.construir(CID, None, [], self.nodos, {"modelos": [MODELOS["m"]]})
        self.assertNotIn("validator_requests", exp0["result"]["epochs"][-1])

    def test_buzon_guarda_la_mas_nueva_y_rechaza_ajenos(self):
        t = Path(self.tmp.name)
        (t / "nodos.json").write_text(json.dumps(self.nodos)); (t / "modelos.json").write_text('{"modelos": []}')
        (t / "red.json").write_text(json.dumps({"network": CID, "chain_id": CID, "nodes": {}}))
        b = B.Buzon({"datos": str(t / "buzon"), "red": str(t / "red.json"), "nodos": str(t / "nodos.json"),
                     "modelos": str(t / "modelos.json")})
        self.assertEqual(b.peticion(self.val(hora=200))[0], 200)
        self.assertEqual(b.peticion(self.val(hora=100))[1]["peticion"]["hora"], 200)   # la vieja no la pisa
        self.assertEqual(b.peticion(dict(self.val(), firma="00" * 64))[0], 400)
        self.assertEqual(b.estado_peticion(self.pub["a"])["validador"]["hora"], 200)
        self.assertIsNone(b.estado_peticion(self.pub["a"])["retiro"])
        (t / "nodos.json").write_text("{}")
        self.assertEqual(b.peticion(self.val("b"))[0], 403)                          # no admitido

    def test_app_pide_ser_validador_con_la_ip(self):
        t = Path(self.tmp.name)
        (t / "nodos.json").write_text(json.dumps(self.nodos)); (t / "modelos.json").write_text('{"modelos": []}')
        (t / "red.json").write_text(json.dumps({"network": CID, "chain_id": CID, "nodes": {}}))
        b = B.Buzon({"datos": str(t / "buzon"), "red": str(t / "red.json"), "nodos": str(t / "nodos.json"),
                     "modelos": str(t / "modelos.json")})
        s = ThreadingHTTPServer(("127.0.0.1", 0), B.manejador(b)); threading.Thread(target=s.serve_forever, daemon=True).start()
        # el «servidor validador»: sirve identidad.json como el kit
        import http.server, functools
        web = t / "web"; web.mkdir()
        (web / "identidad.json").write_text(json.dumps({"pub_key_hex": self.cpub, "pop": self.pop}))
        v = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(web)))
        threading.Thread(target=v.serve_forever, daemon=True).start()
        try:
            d = t / "equipo"; (d / "datos").mkdir(parents=True); (d / "datos" / "clave.pem").write_bytes((t / "a.pem").read_bytes())
            (d / "nodo.json").write_text('{"dir": "datos"}')
            app = Path(__file__).resolve().parent / "nint_app.py"
            corre = lambda *x: json.loads(subprocess.run([sys.executable, str(app), "--config", str(d / "nodo.json"), "--url",
                                                          f"http://127.0.0.1:{s.server_port}", *x], capture_output=True, text=True,
                                                         timeout=60).stdout)
            r = corre("validador", "--ip", f"127.0.0.1:{v.server_port}")
            self.assertEqual((r["estado"], r["pub_key"]), ("pendiente", self.cpub))
            self.assertEqual(corre("retirar")["peticion"]["cantidad"], 0)
            st = corre("peticiones")
            self.assertEqual((st["validador"]["pub_key"], st["retiro"]["cantidad"]), (self.cpub, 0))
            self.assertEqual(corre("dejar-validador")["peticion"]["pub_key"], "")
        finally:
            s.shutdown(); s.server_close(); v.shutdown(); v.server_close()


if __name__ == "__main__":
    unittest.main()
