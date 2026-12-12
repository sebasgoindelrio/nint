"""Copia y traspaso del nodo (nint_copia.py) y la regla del buzón «un solo equipo por llave»."""
import json, os, tempfile, threading, time, unittest
os.environ["NO_PROXY"] = os.environ["no_proxy"] = "127.0.0.1,localhost"   # el buzón de prueba es local
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import nint_buzon as B
import nint_copia as C
import nint_enlace as EN
from nint_nodo import firmar, publica

CHAIN = "nint-nodos-test"


def clave(i):
    return Ed25519PrivateKey.from_private_bytes(bytes([i + 1]) * 32)


def pem(k):
    return k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())


def nodo(base: Path, nombre: str, k=None) -> Path:
    """Carpeta de un nodo como la de las apps: nodo.json + datos/clave.pem."""
    d = base / nombre
    (d / "datos").mkdir(parents=True)
    if k is not None:
        (d / "datos" / "clave.pem").write_bytes(pem(k))
    (d / "nodo.json").write_text(json.dumps({"nodo": publica(k)[:16] if k else "nuevo", "dir": "datos"}))
    return d / "nodo.json"


def respuesta(k, n=0):
    return firmar(k, {"v": 1, "tipo": "respuesta", "nodo": publica(k)[:16], "clave_publica": publica(k), "n": n,
                      "hora": C.ahora()})


class Cifrado(unittest.TestCase):
    def test_ida_y_vuelta(self):
        k = clave(0)
        copia = C.cifrar(pem(k), "contraseña larga", C.N_CODIGO)
        self.assertEqual(copia["clave_publica"], publica(k))
        self.assertNotIn("PRIVATE", json.dumps(copia))
        self.assertEqual(C.descifrar(copia, "contraseña larga"), pem(k))

    def test_contrasena_mala_y_cabecera_tocada(self):
        copia = C.cifrar(pem(clave(0)), "una contraseña", C.N_CODIGO)
        with self.assertRaises(C.ErrorCopia) as e:
            C.descifrar(copia, "otra contraseña")
        self.assertEqual(e.exception.codigo, "contrasena")
        with self.assertRaises(C.ErrorCopia) as e:     # cambiar la clave pública anunciada rompe el cifrado
            C.descifrar(dict(copia, clave_publica=publica(clave(1))), "una contraseña")
        self.assertEqual(e.exception.codigo, "contrasena")
        with self.assertRaises(C.ErrorCopia) as e:     # parámetros raros (p. ej. scrypt débil): fuera
            C.descifrar(dict(copia, kdf=dict(copia["kdf"], n=2)), "una contraseña")
        self.assertEqual(e.exception.codigo, "archivo")
        with self.assertRaises(C.ErrorCopia):
            C.descifrar({"formato": "otra cosa"}, "x")

    def test_codigo(self):
        self.assertEqual(C.normalizar("abcd-efgh-jklm-npqr-stuv"), "ABCDEFGHJKLMNPQRSTUV")
        for malo in ("ABCD", "ABCD-EFGH-JKLM-NPQR-STU0", "ABCD-EFGH-IJKL-NPQR-STUV"):
            with self.assertRaises(C.ErrorCopia):
                C.normalizar(malo)
        self.assertEqual(C.bonito("ABCDEFGHJKLMNPQRSTUV"), "ABCD-EFGH-JKLM-NPQR-STUV")


class Archivo(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.base = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_guardar_y_recuperar_en_otro_equipo(self):
        k = clave(0)
        viejo = nodo(self.base, "viejo", k)
        nuevo = nodo(self.base, "nuevo", clave(5))        # la app nueva ya creó su propia llave
        d_nuevo = nuevo.parent / "datos"
        (d_nuevo / "propios").mkdir(); (d_nuevo / "propios" / "x.jsonl").write_text("{}\n")
        (d_nuevo / "estado.json").write_text("{}")
        archivo = self.base / "NINT-nodo.nint"
        with self.assertRaises(C.ErrorCopia):
            C.guardar(viejo, archivo, "corta")
        self.assertEqual(C.guardar(viejo, archivo, "mi contraseña"), publica(k))
        with self.assertRaises(C.ErrorCopia):
            C.recuperar(nuevo, archivo, "otra", None)
        self.assertEqual(publica(serialization.load_pem_private_key((d_nuevo / "clave.pem").read_bytes(), None)), publica(clave(5)))
        r = C.recuperar(nuevo, archivo, "mi contraseña", None)
        self.assertEqual(r["clave"], publica(k))
        self.assertEqual((d_nuevo / "clave.pem").read_bytes(), pem(k))
        if os.name != "nt":
            self.assertEqual((d_nuevo / "clave.pem").stat().st_mode & 0o777, 0o600)
        apartadas = list(d_nuevo.glob("clave-anterior-*.pem"))
        self.assertEqual(len(apartadas), 1)              # la llave que había no se borra
        self.assertEqual(apartadas[0].read_bytes(), pem(clave(5)))
        aparte = next(d_nuevo.glob("antes-de-recuperar-*"))
        self.assertTrue((aparte / "propios" / "x.jsonl").exists() and (aparte / "estado.json").exists())
        self.assertFalse((d_nuevo / "propios").exists())
        self.assertEqual(json.loads(nuevo.read_text())["nodo"], publica(k)[:16])

    def test_nombre_propio_se_respeta_y_mismo_equipo(self):
        k = clave(0)
        cfg = nodo(self.base, "srv", k)
        cfg.write_text(json.dumps({"nodo": "servidor", "dir": "datos"}))
        d = cfg.parent / "datos"
        e1 = C.equipo(d)
        C.instalar(cfg, pem(k))                          # la misma llave: no aparta nada, equipo nuevo
        self.assertEqual(list(d.glob("clave-anterior-*")), [])
        self.assertNotEqual(C.equipo(d), e1)
        self.assertEqual(json.loads(cfg.read_text())["nodo"], "servidor")


class ConBuzon(unittest.TestCase):
    """Buzón de verdad en 127.0.0.1: traslado, registros de otro equipo y traspaso con código."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); d = self.base = Path(self.tmp.name)
        self.k = [clave(i) for i in range(3)]
        self.pub = [publica(x) for x in self.k]
        (d / "red.json").write_text(json.dumps({"network": "t", "chain_id": CHAIN,
                                                "nodes": {self.pub[0]: "a", self.pub[1]: "b"}}))
        (d / "modelos.json").write_text(json.dumps({"modelos": []}))
        (d / "nodos.json").write_text(json.dumps({self.pub[0]: {}, self.pub[1]: {}}))
        self.b = B.Buzon({"red": str(d / "red.json"), "nodos": str(d / "nodos.json"), "modelos": str(d / "modelos.json"),
                          "datos": str(d / "datos")})
        self.srv = B.servidor(self.b, "127.0.0.1", 0, None)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        EN.CTX = None

    def tearDown(self):
        self.srv.shutdown(); self.srv.server_close()
        self.tmp.cleanup()

    def subir(self, filas, equipo=""):
        return self.b.registros("".join(json.dumps(f) + "\n" for f in filas).encode(), equipo)

    def test_traslado_firmado(self):
        k, pub = self.k[0], self.pub[0]
        t = firmar(k, {"tipo": "traslado", "clave_publica": pub, "equipo": "a" * 32, "hora": C.ahora()})
        self.assertEqual(self.b.traslado(dict(t, equipo="b" * 32))[0], 400)      # firma rota
        self.assertEqual(self.b.traslado(firmar(self.k[2], {"tipo": "traslado", "clave_publica": self.pub[2],
                                                            "equipo": "a" * 32, "hora": C.ahora()}))[0], 403)
        vieja = firmar(k, {"tipo": "traslado", "clave_publica": pub, "equipo": "c" * 32, "hora": "2020-01-01T00:00:00Z"})
        self.assertEqual(self.b.traslado(vieja)[0], 400)                         # hora fuera de plazo
        self.assertEqual(self.b.traslado(t)[0], 200)
        self.assertEqual(self.b.estado_traslado(pub)["equipo"], "a" * 32)
        self.assertEqual(self.b.estado_traslado(self.pub[1])["equipo"], None)
        # Sin traslado, todo como antes (también sin cabecera); con traslado, solo el equipo nuevo.
        self.assertEqual(self.subir([respuesta(self.k[1])])[1]["guardados"], 1)
        c, r = self.subir([respuesta(k, 1)], "z" * 32)
        self.assertEqual((c, r.get("trasladado")), (409, True))
        c, r = self.subir([respuesta(k, 2)])                                    # app vieja sin cabecera
        self.assertEqual(c, 409)
        c, r = self.subir([respuesta(k, 3), respuesta(self.k[1], 4)], "z" * 32)  # mezcla: se guarda lo bueno
        self.assertEqual((c, r["guardados"], r["otro_equipo"]), (200, 1, 1))
        self.assertEqual(self.subir([respuesta(k, 5)], "a" * 32)[1]["guardados"], 1)
        # Reinicio del buzón: los traslados se leen del disco.
        b2 = B.Buzon(self.b.conf)
        self.assertEqual(b2.estado_traslado(pub)["equipo"], "a" * 32)

    def test_traspaso_con_codigo_apaga_el_viejo(self):
        viejo = nodo(self.base, "viejo", self.k[0])
        nuevo = nodo(self.base, "nuevo", self.k[2])
        dv, dn = viejo.parent / "datos", nuevo.parent / "datos"
        # El viejo trabaja con normalidad.
        self.assertFalse(EN.traslado(dv, self.url, self.k[0], self.pub[0]))
        envio = C.enviar(viejo, self.url)
        self.assertRegex(envio["codigo"], r"^[A-Z2-9]{4}(-[A-Z2-9]{4}){4}$")
        self.assertTrue(envio["caduca"])
        guardado = next((self.base / "datos" / "traspasos").glob("*.json")).read_text()
        self.assertNotIn("PRIVATE", guardado)                                   # el buzón no puede abrirla
        with self.assertRaises(C.ErrorCopia) as e:
            C.recibir(nuevo, self.url, "AAAA-AAAA-AAAA-AAAA-AAAA")
        self.assertEqual(e.exception.codigo, "caducado")
        r = C.recibir(nuevo, self.url, envio["codigo"].lower())
        self.assertEqual(r["clave"], self.pub[0])
        self.assertEqual(r["anuncio"]["estado"], "hecho")
        self.assertEqual(self.b.estado_traslado(self.pub[0])["equipo"], C.equipo(dn))
        with self.assertRaises(C.ErrorCopia) as e:                              # una sola vez
            C.recibir(nuevo, self.url, envio["codigo"])
        self.assertEqual(e.exception.codigo, "caducado")
        # El viejo se entera en su siguiente ciclo y deja la marca; el nuevo sigue trabajando.
        self.assertTrue(EN.traslado(dv, self.url, self.k[0], self.pub[0]))
        self.assertTrue(C.trasladado(dv))
        self.assertFalse(EN.traslado(dn, self.url, self.k[0], self.pub[0]))
        self.assertIsNone(C.trasladado(dn))

    def test_recuperar_sin_red_avisa_despues(self):
        viejo = nodo(self.base, "viejo", self.k[1])
        nuevo = nodo(self.base, "nuevo")
        archivo = self.base / "copia.nint"
        C.guardar(viejo, archivo, "contraseña buena")
        r = C.recuperar(nuevo, archivo, "contraseña buena", "http://127.0.0.1:9")   # sin red
        self.assertIn("error", r["anuncio"])
        dn = nuevo.parent / "datos"
        self.assertTrue((dn / "traslado-pendiente").exists())
        self.assertFalse(EN.traslado(dn, self.url, self.k[1], self.pub[1]))       # el ciclo lo manda
        self.assertFalse((dn / "traslado-pendiente").exists())
        self.assertEqual(self.b.estado_traslado(self.pub[1])["equipo"], C.equipo(dn))
        self.assertTrue(EN.traslado(viejo.parent / "datos", self.url, self.k[1], self.pub[1]))

    def test_traspaso_caduca(self):
        envio = C.enviar(nodo(self.base, "viejo", self.k[0]), self.url)
        f = next((self.base / "datos" / "traspasos").glob("*.json"))
        hace = time.time() - B.TRASPASO_SEG - 5
        os.utime(f, (hace, hace))
        with self.assertRaises(C.ErrorCopia) as e:
            C.recibir(nodo(self.base, "nuevo"), self.url, envio["codigo"])
        self.assertEqual(e.exception.codigo, "caducado")
        self.assertFalse(f.exists())
        self.assertEqual(self.b.traspaso({"id": "0" * 32, "copia": {"formato": "nint-copia-nodo", "clave_publica": self.pub[2]}})[0], 403)
        self.assertEqual(self.b.traspaso({"id": "xyz", "copia": {}})[0], 400)

    def test_ciclo_del_viejo_no_trabaja(self):
        import nint_nodo
        cfg = nodo(self.base, "viejo", self.k[0])
        d = cfg.parent / "datos"
        (d / C.MARCA).write_text("{}")
        n = nint_nodo.Nodo.__new__(nint_nodo.Nodo)
        n.dir = d
        self.assertEqual(n.ciclo()["saltado"], "trasladado a otro equipo")


if __name__ == "__main__":
    unittest.main()
