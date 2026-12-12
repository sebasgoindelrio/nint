"""El firmante de la app de Mac en su propia tarea (app-mac/firmante.sh): firma aunque el nodo esté ocupado,
nunca hay dos a la vez y respeta lo mismo que el ciclo (python3 -m unittest test_firmante_mac; solo en un Mac)."""
import http.server, json, os, shutil, signal, ssl, subprocess, sys, threading, time, unittest
from pathlib import Path

import test_firmante

AQUI = Path(__file__).resolve().parent
LENTO = '\nif __name__ == "__main__" and "ciclo" in sys.argv:\n    Path("ocupado").write_text("x"); time.sleep(600)\n'


@unittest.skipUnless(sys.platform == "darwin", "solo en un Mac")
class FirmanteMac(unittest.TestCase):
    base = test_firmante.Firmante

    def setUp(self):
        self.b = b = self.base("test_primera_epoca_abierta"); b.setUp(); self.addCleanup(b.tearDown)
        t = self.t = b.t
        self.firmas, self.espera, self.vistos = [], 0, []
        self.buzon()
        # La app, como la deja construir.sh, con este Python en lugar del suyo.
        self.r = r = t / "app"; (r / "nodo").mkdir(parents=True); (r / "motor_local").write_text("x")
        for f in ("firmante.sh", "ciclo.sh", "ficheros"):
            shutil.copy(AQUI / "app-mac" / f, r)
        for f in AQUI.glob("nint_*.py"):
            shutil.copy(f, r / "nodo")
        for f in ("casos.json", "modelos.json"):
            shutil.copy(AQUI / f, r / "nodo")
        shutil.copy(AQUI / "nint_codigo_firmado.py", r)
        for a in ("arm64", "x86_64"):
            p = r / f"python-{a}/bin/python3"; p.parent.mkdir(parents=True)
            p.write_text(f'#!/bin/bash\nexec "{sys.executable}" "$@"\n'); p.chmod(0o755)
        # Los datos del nodo: la llave «c» está en el comité y ya firmaba (como un equipo en marcha).
        self.d = d = t / "datos con espacio"; (d / "datos").mkdir(parents=True); shutil.copytree(r / "nodo", d / "codigo")
        (d / "url").write_text(self.url); (d / "app").write_text("x")
        (d / "nodo.json").write_text(json.dumps({"nodo": "c", "dir": "datos", "casos": "codigo/casos.json", "modelos": "codigo/modelos.json"}))
        shutil.copy(t / "c.pem", d / "datos/clave.pem")
        self.f = f = d / "firmante"; f.mkdir()
        for x in ("nodos.json", "red.json"):
            shutil.copy(t / x, f)
        (f / "modelos.json").write_text(json.dumps(test_firmante.NUEVOS)); (f / "cadena.txt").write_text("def")
        # Entorno: sin batería, y que curl y Python se fíen del buzón de prueba.
        e = t / "bin"; e.mkdir(); self.pmset("'AC Power'")
        (t / "py").mkdir(); (t / "py/certifi.py").write_text(f"def where():\n    return {str(t / 'cert.pem')!r}\n")
        self.env = dict(os.environ, NINT_DATOS=str(d), PATH=f"{e}:{os.environ['PATH']}", PYTHONPATH=str(t / "py"),
                        CURL_CA_BUNDLE=str(t / "cert.pem"))
        self.env.pop("NINT_FIRMANTE_CERROJO", None)

    def pmset(self, txt):
        p = self.t / "bin/pmset"; p.write_text(f'#!/bin/bash\necho "Now drawing from {txt}"\n'); p.chmod(0o755)

    def buzon(self):
        t, yo = self.t, self
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", "-keyout", t / "k.pem", "-out", t / "cert.pem",
                        "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"], check=True, capture_output=True)

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a): pass

            def da(self, datos, n=200):
                self.send_response(n); self.send_header("Content-Length", str(len(datos))); self.end_headers(); self.wfile.write(datos)

            def do_GET(self):
                p = self.path.strip("/").split("/"); yo.vistos.append(self.path)
                if p[-1] == "red.json":
                    return self.da((t / "red.json").read_bytes())
                if p == ["v1", "red"]:
                    return self.da(b'{"chain_id": "def"}')
                if p == ["v1", "epocas"]:
                    time.sleep(yo.espera)
                    return self.da(json.dumps({x.name: sorted(f.name for f in x.iterdir()) for x in (t / "ep").iterdir()}).encode())
                if p[:2] == ["v1", "epocas"] and (t / "ep" / p[2] / p[3]).is_file():
                    return self.da((t / "ep" / p[2] / p[3]).read_bytes())
                self.da(b"{}", 404)

            def do_POST(self):
                yo.firmas.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))["signer"])); self.da(b"{}")
        s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        c = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); c.load_cert_chain(t / "cert.pem", t / "k.pem")
        s.socket = c.wrap_socket(s.socket, server_side=True)
        threading.Thread(target=s.serve_forever, daemon=True).start(); self.addCleanup(s.server_close); self.addCleanup(s.shutdown)
        self.url = f"https://localhost:{s.server_port}"

    def lanza(self, guion="firmante.sh"):
        return subprocess.Popen(["/bin/bash", str(self.r / guion)], env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, start_new_session=True)

    def corre(self):
        p = self.lanza(); o = p.communicate(timeout=120)[0]
        self.assertEqual(p.returncode, 0, o); return o

    def hasta(self, que, seg=30):
        fin = time.time() + seg
        while not que():
            self.assertLess(time.time(), fin, "no llegó a tiempo"); time.sleep(0.05)

    def bien(self):
        log = self.f / "firmante.log"
        self.assertEqual(self.firmas, [("/v1/firmas/5", self.b.pub["c"])], log.read_text() if log.exists() else "sin registro")

    def test_firma_con_el_nodo_ocupado(self):
        n = self.d / "codigo/nint_nodo.py"; n.write_text(n.read_text().replace('\nif __name__ == "__main__":', LENTO + '\nif __name__ == "__main__":'))
        ciclo = self.lanza("ciclo.sh")
        try:
            self.hasta((self.d / "ocupado").exists); t0 = time.time(); self.corre()
            self.assertIsNone(ciclo.poll(), "el nodo tenía que seguir ocupado"); self.bien(); self.assertLess(time.time() - t0, 60)
        finally:
            os.killpg(ciclo.pid, signal.SIGKILL); ciclo.communicate()

    def test_no_hay_dos_a_la_vez(self):
        self.espera = 4; uno = self.lanza()
        self.hasta(lambda: "/v1/epocas" in self.vistos)
        t0 = time.time(); self.assertEqual(self.corre(), ""); self.assertLess(time.time() - t0, 3)
        self.assertEqual(self.vistos.count("/v1/epocas"), 1); uno.communicate(timeout=60); self.bien()

    def test_el_cerrojo_se_suelta_si_muere(self):
        self.espera = 60; uno = self.lanza(); self.hasta(lambda: "/v1/epocas" in self.vistos)
        os.killpg(uno.pid, signal.SIGKILL); uno.communicate(); self.espera = 0
        self.corre(); self.bien()

    def test_no_trabaja_si_el_ciclo_tampoco(self):
        for fich in ("pausa", "datos/trasladado.json"):
            (self.d / fich).write_text("{}"); self.corre(); (self.d / fich).unlink()
        self.pmset("'Battery Power' 30%;"); self.corre()
        self.pmset("'Battery Power' 80%;"); (self.d / "solo-enchufado").touch(); self.corre()
        self.assertEqual(self.vistos, []); (self.d / "solo-enchufado").unlink(); self.corre(); self.bien()

    def test_fuera_del_comite(self):
        shutil.copy(self.t / "x.pem", self.d / "datos/clave.pem"); self.corre(); self.corre()
        self.assertEqual(self.vistos, ["/archivos/red.json"])          # lo mira una vez, no cada 4 minutos
        self.assertFalse((self.f / "clave.pem").exists()); self.assertEqual(self.firmas, [])

    def test_aparta_la_llave_ajena(self):
        shutil.copy(self.t / "x.pem", self.f / "clave.pem"); self.corre(); self.bien()
        self.assertEqual(len(list(self.f.glob("clave-anterior-*.pem"))), 1)
        self.assertEqual((self.f / "clave.pem").read_bytes(), (self.t / "c.pem").read_bytes())
        self.assertEqual((self.f / "clave.pem").stat().st_mode & 0o77, 0)

    def test_codigo_a_medio_cambiar(self):
        self.corre(); antes = (self.f / "codigo/nint_epoca.py").read_bytes()
        (self.d / "codigo/SHA256SUMS").write_text("0" * 64 + "  nint_epoca.py\n")
        (self.d / "codigo/nint_epoca.py").write_text("a medias")
        self.assertIn("no cuadra", self.corre()); self.assertEqual((self.f / "codigo/nint_epoca.py").read_bytes(), antes); self.bien()


if __name__ == "__main__":
    unittest.main()
