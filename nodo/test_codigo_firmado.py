import json, tempfile, unittest
from pathlib import Path
import nint_codigo_firmado as F

class T(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.llave = self.d / "k" / "llave.pem"
        self.pub = F.crear_llave(self.llave)
        self.s = self.d / "SHA256SUMS"
        self.s.write_text("a"*64 + "  nint_nodo.py\n" + "b"*64 + "  modelos.json\n")

    def test_ok_y_vuelta_atras(self):
        F.firmar(self.s, self.llave, serie=100)
        est = self.d / "serie"
        r = F.sumas_firmadas(self.s.read_bytes(), (self.d/"SHA256SUMS.firma").read_bytes(), est, [self.pub])
        self.assertEqual(r["nint_nodo.py"], "a"*64)
        self.assertEqual(est.read_text(), "100")
        viejo = (self.d/"SHA256SUMS.firma").read_bytes()
        F.firmar(self.s, self.llave, serie=200)
        F.sumas_firmadas(self.s.read_bytes(), (self.d/"SHA256SUMS.firma").read_bytes(), est, [self.pub])
        with self.assertRaises(F.FirmaInvalida):
            F.sumas_firmadas(self.s.read_bytes(), viejo, est, [self.pub])

    def test_lista_cambiada(self):
        F.firmar(self.s, self.llave, serie=5)
        otra = self.s.read_bytes().replace(b"a"*64, b"c"*64)
        with self.assertRaises(F.FirmaInvalida):
            F.sumas_firmadas(otra, (self.d/"SHA256SUMS.firma").read_bytes(), None, [self.pub])

    def test_firma_falsa_con_hash_recalculado(self):
        import hashlib, base64
        otra = b"c"*64 + b"  nint_nodo.py\n"
        f = json.loads((F.firmar(self.s, self.llave, serie=5)).read_text())
        f["sumas_sha256"] = hashlib.sha256(otra).hexdigest()
        with self.assertRaises(F.FirmaInvalida):
            F.comprobar(otra, json.dumps(f).encode(), [self.pub])
        f["serie"] = 6
        with self.assertRaises(F.FirmaInvalida):
            F.comprobar(self.s.read_bytes(), json.dumps(f).encode(), [self.pub])

    def test_otra_llave(self):
        otra = self.d / "k2" / "l.pem"; F.crear_llave(otra)
        F.firmar(self.s, otra, serie=5)
        with self.assertRaises(F.FirmaInvalida):
            F.comprobar(self.s.read_bytes(), (self.d/"SHA256SUMS.firma").read_bytes(), [self.pub])

    def test_sin_llave_en_app(self):
        F.firmar(self.s, self.llave, serie=5)
        with self.assertRaises(F.FirmaInvalida):
            F.comprobar(self.s.read_bytes(), (self.d/"SHA256SUMS.firma").read_bytes(), ["__LLAVE_PUBLICA__"])

    def test_basura(self):
        with self.assertRaises(F.FirmaInvalida):
            F.comprobar(self.s.read_bytes(), b"<html>404</html>", [self.pub])

unittest.main()
