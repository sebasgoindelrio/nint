"""El firmante se pone al día sin recalcular lo ya cerrado, y no firma de más (python3 -m unittest test_firmante)."""
import json, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path

from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import nint_epoca as E, nint_firmante as F

AQUI = Path(__file__).resolve().parent
VIEJOS, NUEVOS = {"modelos": [{"nombre": "m1"}]}, {"modelos": [{"nombre": "m1"}, {"nombre": "m2"}]}


class Firmante(unittest.TestCase):
    """Épocas 1-5: comité {s, a}; la 3 trae el cambio a {s, a, c}; desde la 4, otra lista de modelos; la 5 está abierta."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.t = t = Path(self.tmp.name)
        self.pub = {}
        for n in "sacx":
            k = Ed25519PrivateKey.generate(); self.pub[n] = E.publica_hex(k)
            (t / f"{n}.pem").write_bytes(k.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption()))
        (t / "nodos.json").write_text(json.dumps({self.pub["s"]: {"cuenta": "a", "prestado": False}})); (t / "reg").mkdir()
        self.comite = {"committee": sorted(self.pub[n] for n in "sac"), "threshold": 2}
        (t / "red0.json").write_text(json.dumps({"network": "def", "chain_id": "def", "vdf_desde": 99}))
        (t / "red3.json").write_text(json.dumps({"network": "def", "chain_id": "def", "vdf_desde": 99, "comite_nuevo": self.comite}))
        (t / "red.json").write_text(json.dumps({"network": "def", "chain_id": "def", "vdf_desde": 99, **self.comite}))
        for n in range(1, 6):
            self.prepara(n)
            for q in "sa" if n < 5 else "s":
                self.firma(n, q)
            if n < 5:
                self.junta(n)

    def tearDown(self):
        self.tmp.cleanup()

    def epoca(self, *a, ok=True):
        r = subprocess.run([sys.executable, str(AQUI / "nint_epoca.py"), *map(str, a)], capture_output=True, text=True)
        if ok:
            self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def comun(self, n):
        m = self.t / f"modelos{n}.json"; m.write_text(json.dumps(VIEJOS if n < 4 else NUEVOS))
        return ["--anterior", self.t / "ep" / str(n - 1) if n > 1 else "-", "--nodos", self.t / "nodos.json", "--modelos", m,
                "--red-conf", self.t / ("red3.json" if n == 3 else "red0.json")]

    def prepara(self, n):
        self.epoca("preparar", "--red", "def", *self.comun(n), "--salida", self.t / "ep" / str(n), self.t / "reg")

    def firma(self, n, q):
        self.epoca("firmar", "--epoca", self.t / "ep" / str(n), *self.comun(n), "--clave", self.t / f"{q}.pem")

    def junta(self, n):
        self.epoca("juntar", "--epoca", self.t / "ep" / str(n), "--minimo", 2)

    def equipo(self, epocas=range(1, 6), modelos=NUEVOS, llave="c"):
        d = self.t / "eq"; (d / "propuestas").mkdir(parents=True)
        for n in epocas:
            shutil.copytree(self.t / "ep" / str(n), d / "propuestas" / str(n))
        shutil.copy(self.t / f"{llave}.pem", d / "clave.pem"); shutil.copy(self.t / "nodos.json", d); shutil.copy(self.t / "red.json", d)
        (d / "modelos.json").write_text(json.dumps(modelos))
        self.d = d

    def corre(self):
        r = subprocess.run([sys.executable, str(AQUI / "nint_firmante.py"), "--dir", str(self.d)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return [json.loads(l) for l in r.stdout.splitlines()]

    def salida(self):
        return sorted(p.parent.name for p in (self.d / "salida").glob("*/firma-*.json"))

    def cambia(self, n, fichero, f):
        p = self.d / "propuestas" / str(n) / fichero; x = json.loads(p.read_text()); f(x); p.write_text(json.dumps(x))

    def test_nuevo_llega_a_la_abierta(self):
        for desde in (1, 2, 4):
            with self.subTest(desde=desde):
                self.equipo(range(desde, 6))
                o = self.corre()
                self.assertEqual([(x["epoca"], x["estado"]) for x in o], [(4, "aceptada por certificado"), (5, "firmada")])
                self.assertEqual(self.salida(), ["5"])            # de lo ya cerrado no firma nada
                self.assertEqual(self.corre(), [])                # y no repite
                shutil.rmtree(self.d)

    def test_atascado_se_recupera(self):
        self.equipo()
        F.guardar(self.d / "propuestas/1", self.d / "firmadas/1")   # como quedó el equipo que se paró en la siguiente
        self.assertEqual(self.corre()[-1], {"epoca": 5, "estado": "firmada"})

    def test_abierta_con_otros_modelos_no_se_firma(self):
        self.equipo(modelos=VIEJOS)
        o = self.corre()
        self.assertEqual((o[-1]["epoca"], o[-1]["estado"]), (5, "NO firmada")); self.assertIn("modelos", o[-1]["motivo"])
        self.assertEqual(self.salida(), [])

    def test_certificado_malo_no_vale(self):
        firma_x = lambda p: p["signatures"].__setitem__(0, dict(p["signatures"][0], signer=self.pub["x"]))
        repetida = lambda p: p["signatures"].__setitem__(1, p["signatures"][0])
        una = lambda p: p["signatures"].pop()
        for nombre, fich, f in (("llave ajena", "paquete.json", firma_x), ("repetida", "paquete.json", repetida), ("una sola", "paquete.json", una),
                                ("nodos cambiados", "nodos.json", lambda x: x.update({self.pub["x"]: {"cuenta": "z", "prestado": False}})),
                                ("historia cambiada", "export.json", lambda x: x["result"]["epochs"][0].update(idle=["z"])),
                                ("checkpoint cambiado", "checkpoint.json", lambda x: x.update(tip="0" * 64))):
            with self.subTest(nombre):
                self.equipo([4, 5]); self.cambia(4, fich, f)
                self.assertIn("espero", self.corre()[-1]["estado"]); self.assertEqual(self.salida(), [])
                shutil.rmtree(self.d)

    def test_comite_de_cada_epoca(self):
        red = json.loads((self.t / "red.json").read_text())
        ex = {n: json.loads((self.t / "ep" / str(n) / "export.json").read_text()) for n in (3, 4)}
        self.assertEqual(F.comite_de(ex[4], red), (set(self.comite["committee"]), 2))
        ex[4]["result"]["epochs"][2]["committee_update"] = {"committee": [self.pub["s"], self.pub["x"]], "threshold": 1}
        self.assertEqual(F.comite_de(ex[4], red), ({self.pub["s"]}, 2))   # ni llaves ajenas ni umbral más bajo

    def test_no_contradice_lo_que_ya_firmo(self):
        self.equipo(); F.guardar(self.d / "propuestas/2", self.d / "firmadas/2")
        p = self.d / "firmadas/2/checkpoint.json"; x = json.loads(p.read_text()); x["tip"] = "0" * 64; p.write_text(json.dumps(x))
        self.assertIn("ALERTA", self.corre()[-1]["estado"]); self.assertEqual(self.salida(), [])

    def test_primera_epoca_abierta(self):
        self.equipo([1], VIEJOS); (self.d / "propuestas/1/paquete.json").unlink()
        shutil.copy(self.t / "red0.json", self.d / "red.json")
        x = json.loads((self.d / "red.json").read_text()); x.update(self.comite); (self.d / "red.json").write_text(json.dumps(x))
        self.assertEqual(self.corre(), [{"epoca": 1, "estado": "firmada"}])


if __name__ == "__main__":
    unittest.main()
