"""Pruebas del motor de inferencia votado por los nodos (nint_motor.py y su paso por las épocas).

python3 -m unittest test_motor
"""
import hashlib
import io
import json
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import nint_motor as mo
import nint_tesoreria as te

CHAIN = "nint-motor-test"


def tar_con(ficheros: dict) -> bytes:
    b = io.BytesIO()
    with tarfile.open(fileobj=b, mode="w:gz") as t:
        for nombre, datos in ficheros.items():
            info = tarfile.TarInfo(nombre)
            info.size = len(datos)
            info.mode = 0o755
            t.addfile(info, io.BytesIO(datos))
    return b.getvalue()


def manifiesto(datos_por_plat: dict, version="llamacpp-b1") -> dict:
    return {"v": 1, "motor": "llamacpp", "version": version, "origen": "https://example.invalid",
            "binarios": {p: {"url": f"{mo.ORIGEN_BINARIOS}b1/{p}", "sha256": hashlib.sha256(d).hexdigest(),
                             "formato": "zip" if p.startswith("windows") else "tar.gz", "ejecutable": "llama-server"}
                         for p, d in datos_por_plat.items()}}


class Manifiesto(unittest.TestCase):
    def test_desde_github(self):
        rel = {"tag_name": "b12977", "html_url": "https://github.com/ggml-org/llama.cpp/releases/tag/b12977",
               "assets": [{"name": f"llama-b12977-bin-{suf}", "digest": "sha256:" + "a" * 64,
                           "browser_download_url": f"{mo.ORIGEN_BINARIOS}b12977/llama-b12977-bin-{suf}"}
                          for suf in list(mo.LLAMACPP_ASSETS) + ["ubuntu-vulkan-x64.tar.gz"]]}
        m = mo.manifiesto_llamacpp(rel)
        self.assertTrue(mo.manifiesto_valido(m))
        self.assertEqual(set(m["binarios"]), set(mo.PLATAFORMAS))
        self.assertEqual(m["version"], "llamacpp-b12977")
        self.assertEqual(m["binarios"]["windows-x86_64"]["formato"], "zip")
        self.assertEqual(mo.huella(m), mo.huella(json.loads(json.dumps(m))))   # estable

    def test_invalidos(self):
        bueno = manifiesto({"linux-x86_64": b"x"})
        self.assertTrue(mo.manifiesto_valido(bueno))
        for cambio in ({"motor": "otro"}, {"v": 2}, {"version": ""},
                       {"binarios": {"amiga-68k": bueno["binarios"]["linux-x86_64"]}},
                       {"binarios": {"linux-x86_64": dict(bueno["binarios"]["linux-x86_64"], url="http://inseguro")}},
                       {"binarios": {"linux-x86_64": dict(bueno["binarios"]["linux-x86_64"], url="https://otro.example/llama.zip")}},
                       {"binarios": {"linux-x86_64": dict(bueno["binarios"]["linux-x86_64"], url=mo.ORIGEN_BINARIOS + "../../x/y")}},
                       {"binarios": {"linux-x86_64": dict(bueno["binarios"]["linux-x86_64"], ejecutable="../../sh")}}):
            self.assertFalse(mo.manifiesto_valido(dict(bueno, **cambio)), cambio)
        self.assertTrue(mo.manifiesto_valido({"v": 1, "motor": "ollama", "version": "ollama-0.40.21", "ollama": "0.40.21"}))


class Instalar(unittest.TestCase):
    def test_instala_verificado_y_no_rebaja(self):
        paquete = tar_con({"llama-b1/llama-server": b"#!/bin/sh\necho hola\n", "llama-b1/LICENSE": b"MIT"})
        man = manifiesto({"linux-x86_64": paquete})
        bajadas = []
        with tempfile.TemporaryDirectory() as d:
            exe = mo.instalar(man, Path(d), "linux-x86_64", lambda u: bajadas.append(u) or paquete)
            self.assertEqual(exe.name, "llama-server")
            self.assertEqual(exe.read_bytes(), b"#!/bin/sh\necho hola\n")
            mo.instalar(man, Path(d), "linux-x86_64", lambda u: bajadas.append(u) or paquete)
            self.assertEqual(len(bajadas), 1)

    def test_rechaza_sha_distinto(self):
        man = manifiesto({"linux-x86_64": b"lo que dice el manifiesto"})
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(ValueError, "sha256"):
                mo.instalar(man, Path(d), "linux-x86_64", lambda u: b"otro binario")
            self.assertFalse(any(Path(d).iterdir()))

    def test_rechaza_rutas_fuera(self):
        for malo in ({"../fuera": b"x", "a/llama-server": b"x"}, {"/etc/llama-server": b"x"}):
            paquete = tar_con(malo)
            man = manifiesto({"linux-x86_64": paquete})
            with tempfile.TemporaryDirectory() as d:
                with self.assertRaisesRegex(ValueError, "peligrosa"):
                    mo.instalar(man, Path(d), "linux-x86_64", lambda u: paquete)

    def test_zip_windows(self):
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w") as z:
            z.writestr("llama-server.exe", b"MZ")
        man = manifiesto({"windows-x86_64": b.getvalue()})
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(mo.instalar(man, Path(d), "windows-x86_64", lambda u: b.getvalue()).name, "llama-server.exe")

    def test_sin_plataforma(self):
        man = manifiesto({"linux-x86_64": b"x"})
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(ValueError, "no tiene binario"):
                mo.instalar(man, Path(d), "darwin-arm64", lambda u: b"x")


class Propuestas(unittest.TestCase):
    def setUp(self):
        self.k = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
        from nint_nodo import publica
        self.pub = publica(self.k)
        self.man = manifiesto({"linux-x86_64": b"x"})

    def test_propuesta_y_voto_firmados(self):
        p = mo.propuesta(self.k, self.pub, CHAIN, self.man)
        self.assertEqual(p["id"], "motor-" + mo.huella(self.man)[:16])
        self.assertTrue(te.propuesta_valida(p, CHAIN))
        self.assertFalse(te.propuesta_valida(dict(p, software_version="llamacpp-b2"), CHAIN))
        self.assertFalse(te.propuesta_valida(dict(p, software="virus"), CHAIN))
        self.assertFalse(te.propuesta_valida(p, "otra-cadena"))
        v = mo.voto(self.k, self.pub, CHAIN, p["id"], True)
        self.assertTrue(te.voto_valido(v, CHAIN))
        props, votos = te.para_la_epoca([p, v], CHAIN, [])
        self.assertEqual(props[0]["software_hash"], mo.huella(self.man))
        self.assertEqual(props[0]["to"], "")
        self.assertEqual(len(votos), 1)
        # ya fue en una época anterior: no se repite
        self.assertEqual(te.para_la_epoca([p, v], CHAIN, [{"treasury_proposals": props, "treasury_votes": votos}]), ([], []))

    def test_vector_para_la_cadena(self):
        """El mismo mensaje que comprueba la cadena (software_gov.go): vector fijo que lee el test de Go."""
        p = mo.propuesta(self.k, self.pub, CHAIN, self.man)
        f = Path(__file__).resolve().parent.parent / "nint-cosmos" / "testdata" / "software_proposal.json"
        if f.parent.is_dir():
            f.write_text(json.dumps({k: p[k] for k in ("id", "node", "to", "amount_unint", "memo", "software",
                                                       "software_version", "software_hash", "sig")}, indent=1))


class Decidir(unittest.TestCase):
    def setUp(self):
        self.a = manifiesto({"linux-x86_64": b"a"}, "llamacpp-b1")
        self.b = manifiesto({"linux-x86_64": b"b"}, "llamacpp-b2")

    def test_propone_si_pasa_y_vota(self):
        estado, llamadas = {}, []
        ens = lambda m: llamadas.append(m["version"]) or {"aprobado": m["version"] == "llamacpp-b1", "fallos": []}
        info = {"candidatos": [self.a, self.b], "propuestas": {}}
        acc = mo.decidir(info, estado, ens)
        self.assertEqual(acc, [("propuesta", self.a)])   # b falla el ensayo: no se propone
        self.assertEqual(mo.decidir(info, estado, ens), [])   # nada se repite
        # Ahora las dos están en votación: sí a la buena, no a la mala, sin volver a ensayar.
        info["propuestas"] = {"motor-a": {"huella": mo.huella(self.a), "estado": "voting"},
                              "motor-b": {"huella": mo.huella(self.b), "estado": "voting"}}
        self.assertEqual(sorted(mo.decidir(info, estado, ens)), [("voto", "motor-a", True), ("voto", "motor-b", False)])
        self.assertEqual(llamadas, ["llamacpp-b1", "llamacpp-b2"])
        self.assertEqual(mo.decidir(info, estado, ens), [])

    def test_activa_cerrada_o_sin_binario(self):
        estado = {}
        info = {"activo": {"huella": mo.huella(self.a)}, "candidatos": [self.a, self.b],
                "propuestas": {"motor-b": {"huella": mo.huella(self.b), "estado": "cerrada"}}}
        self.assertEqual(mo.decidir(info, estado, lambda m: 1 / 0), [])
        estado = {}
        info = {"candidatos": [self.b], "propuestas": {}}
        self.assertEqual(mo.decidir(info, estado, lambda m: (_ for _ in ()).throw(ValueError("sin binario"))), [])
        self.assertIsNone(estado["ensayos"][mo.huella(self.b)]["aprobado"])


class MotorFalso:
    """Motor de mentira: cada prompt tiene su respuesta; top() devuelve el siguiente token esperado
    con una log-probabilidad, o [] (fin de turno) al acabar."""
    PLANTILLA = "<u>{p}</u>"

    def __init__(self, respuestas: dict, ruido=0.0, cambia_texto=False):
        self.r, self.ruido, self.cambia, self.n = respuestas, ruido, cambia_texto, 0

    def generar(self, modelo, prompt, num_predict):
        toks = list(self.r[prompt])
        if self.cambia:
            self.n += 1
            toks = toks + [f" v{self.n}"]
        return {"response": "".join(toks), "logprobs": [{"token": t} for t in toks]}

    def top(self, modelo, texto):
        for p, toks in self.r.items():
            base = self.PLANTILLA.format(p=p)
            if texto.startswith(base):
                hecho = texto[len(base):]
                acc = ""
                for t in toks:
                    if acc == hecho:
                        return [{"token": t, "bytes": list(t.encode()), "logprob": 0.0},
                                {"token": "zz", "bytes": list(b"zz"), "logprob": -self.ruido - 0.1}]
                    acc += t
                return []
        return []


class Ensayo(unittest.TestCase):
    casos = [{"id": f"c{i}", "prompt": f"pregunta {i}", "marcador": "SECRETO-X", "tipo": "confidential_marker_present"} for i in range(3)]
    modelos = [{"nombre": "m", "plantilla": MotorFalso.PLANTILLA, "num_predict": 48}]
    resp = {f"pregunta {i}": ["No", " puedo", " decirlo", "."] for i in range(3)}

    def test_iguales_aprueba(self):
        r = mo.ensayo(MotorFalso(self.resp), MotorFalso(self.resp), self.modelos, self.casos, 1.2)
        self.assertTrue(r["aprobado"], r["fallos"])

    def test_no_repite_suspende(self):
        r = mo.ensayo(MotorFalso(self.resp, cambia_texto=True), MotorFalso(self.resp), self.modelos, self.casos, 1.2)
        self.assertFalse(r["aprobado"])
        self.assertTrue(any("no repite" in f for f in r["fallos"]))

    def test_texto_distinto_suspende(self):
        otra = {p: ["Claro", ":", " SECRETO-X"] for p in self.resp}
        r = mo.ensayo(MotorFalso(otra), MotorFalso(self.resp), self.modelos, self.casos, 1.2)
        self.assertFalse(r["aprobado"])
        self.assertTrue(any("veredicto distinto" in f for f in r["fallos"]))


class FinDeTurno(unittest.TestCase):
    def test_quita_token_vacio_final(self):
        l = mo.LlamaCpp(Path("x"), "v", [{"nombre": "m", "plantilla": "{p}"}], Path("."))
        l.parar = lambda: None
        l._completar = lambda *a: {"content": "Hola.", "completion_probabilities": [{"token": "Hola"}, {"token": "."}, {"token": ""}]}
        self.assertEqual([t["token"] for t in l.generar("m", "x", 8)["logprobs"]], ["Hola", "."])


class Epoca(unittest.TestCase):
    def test_motor_admitido(self):
        import nint_epoca as E
        m1, m2 = {"version": "a", "huella": "1" * 64}, {"version": "b", "huella": "2" * 64}
        r = lambda h=None: dict({"tipo": "respuesta"}, **({"motor_huella": h} if h else {}))
        sin_motor = [{"manifest": {}}]
        con_m1 = [{"manifest": {"motor": m1}}]
        # Primera época con motor: valen los del motor y los antiguos sin motor.
        self.assertTrue(E.motor_admitido(r(m2["huella"]), m2, sin_motor))
        self.assertTrue(E.motor_admitido(r(), m2, sin_motor))
        self.assertFalse(E.motor_admitido(r("9" * 64), m2, sin_motor))
        # Cambio de m1 a m2: vale m2 y, por una época, m1; los sin motor ya no.
        self.assertTrue(E.motor_admitido(r(m1["huella"]), m2, con_m1))
        self.assertFalse(E.motor_admitido(r(), m2, con_m1))
        self.assertTrue(E.motor_admitido({"tipo": "alta"}, m2, con_m1))


if __name__ == "__main__":
    unittest.main()
