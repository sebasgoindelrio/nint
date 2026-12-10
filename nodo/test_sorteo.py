"""Pruebas de la liquidación de época (python3 -m unittest test_sorteo)."""
import hashlib, json, tempfile, unittest
from pathlib import Path
from nint_nodo import crear_clave, cargar_clave, firmar, canon, publica
import nint_sorteo as s

CFG = {"H": 1536, "L": 28, "I": 8960, "V": 151936}
MODELOS = {"m": {"nombre": "m", "config": CFG, "plantilla": "{p}"}}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.k = {}
        for n in ("a", "b", "c", "prestado", "ocioso"):
            path = Path(self.tmp.name) / f"{n}.pem"
            crear_clave(path)
            self.k[n] = cargar_clave(path)
        self.pub = {n: publica(k) for n, k in self.k.items()}
        self.nodos = {self.pub[n]: {"prestado": n in ("prestado", "ocioso")} for n in self.k}

    def tearDown(self):
        self.tmp.cleanup()

    def resp(self, autor, i, clase="x86"):
        return firmar(self.k[autor], {"tipo": "respuesta", "clave_publica": self.pub[autor], "modelo": "m", "clase_hw": clase,
                                      "prompt": f"caso {i}", "tokens": ["a"] * 10, "p_tokens": 20})

    def verif(self, quien, r, resultado, clase="x86"):
        return firmar(self.k[quien], {"tipo": "verificacion", "clave_publica": self.pub[quien], "clase_hw": clase,
                                      "respuesta_sha256": hashlib.sha256(canon(r)).hexdigest(), "resultado": resultado})

    def rid(self, r):
        return hashlib.sha256(canon(r)).hexdigest()


class Sorteo(Base):
    def test_unidades_enteras(self):
        u = s.unidades(CFG, 20, 10)
        self.assertEqual(u, (2 * 28 * (4 * 1536**2 + 2 * 1536 * 8960) * 29 + 2 * 28 * 1536 * 29 * 30 + 2 * 1536 * 151936 * 10) // 10**6)

    def test_muestreo_completo_y_decisiones(self):
        rs = [self.resp("prestado", i) for i in range(4)]
        vs = [self.verif("a", rs[0], "ACEPTADA"),                     # misma clase acepta -> válida
              self.verif("a", rs[1], "RECHAZADA"),                    # misma clase rechaza -> falta
              self.verif("b", rs[2], "DISPUTA", clase="arm")]         # solo otra clase en disputa -> pendiente
        out = s.liquidar(rs, vs, "faro", self.nodos, MODELOS)          # rs[3] sin verificar -> pendiente
        u = s.unidades(CFG, 20, 10)
        self.assertEqual(out["cuenta"], {"valida": 1, "pendiente": 2, "falta": 1})
        self.assertEqual(out["resumen"]["credits"], {self.pub["prestado"]: u})
        self.assertEqual(out["resumen"]["fines"], {self.pub["prestado"]: u * 1})      # X_c = r_e en muestreo completo
        self.assertEqual(out["resumen"]["idle"], [self.pub["ocioso"]])

    def test_muestra_normal_y_multa_29(self):
        rs = [self.resp("a", i) for i in range(400)]
        out = s.liquidar(rs, [], "faro", self.nodos, MODELOS)
        n = out["en_muestra"]
        self.assertTrue(5 <= n <= 40, n)                               # ~5 % de 400
        muestra = [r for r in rs if s.en_muestra("faro", hashlib.sha256(canon(r)).hexdigest())]
        vs = [self.verif("b", muestra[0], "RECHAZADA")]
        out = s.liquidar(rs, vs, "faro", self.nodos, MODELOS)
        self.assertEqual(out["resumen"]["fines"], {self.pub["a"]: 29 * s.unidades(CFG, 20, 10)})

    def test_firmas_falsas_no_cuentan(self):
        r = self.resp("prestado", 0)
        v = self.verif("a", r, "RECHAZADA")
        v["resultado"] = "ACEPTADA"                                     # alterada después de firmar
        out = s.liquidar([r], [v], "faro", self.nodos, MODELOS)
        self.assertEqual(out["cuenta"]["pendiente"], 1)
        r2 = dict(r); r2["tokens"] = ["a"] * 48                         # inflar el trabajo rompe la firma
        out = s.liquidar([r2], [], "faro", self.nodos, MODELOS)
        self.assertEqual(out["respuestas"], 0)

    def test_autoverificacion_no_cuenta(self):
        r = self.resp("prestado", 0)
        out = s.liquidar([r], [self.verif("prestado", r, "ACEPTADA")], "faro", self.nodos, MODELOS)
        self.assertEqual(out["cuenta"]["pendiente"], 1)

    # ---------- v0.4.3: quórum de clase, verificador sorteado, retención ----------

    def test_clase_sin_quorum_no_cobra(self):
        rs = [self.resp("a", i, clase="win") for i in range(20)] + [self.resp("b", 0, clase="win")]
        vs = [self.verif("b", rs[0], "ACEPTADA", clase="win")]
        out = s.liquidar(rs, vs, "faro", self.nodos, MODELOS, min_clase=3, epoca=5)
        self.assertEqual(out["en_muestra"], 21)                       # todo revisado
        self.assertEqual(out["cuenta"]["valida"], 0)                  # y nada cobra: solo 2 nodos en la clase
        self.assertEqual(out["resumen"]["credits"], {})
        self.assertEqual(set(out["origen"]), {self.rid(r) for r in rs})

    def test_solo_decide_el_verificador_sorteado(self):
        r = self.resp("prestado", 0)                                   # muestreo completo
        otros = sorted(self.pub[n] for n in self.k if n != "prestado")
        asignado = s.asignado("faro", self.rid(r), otros, 0)
        nombre = {v: k for k, v in self.pub.items()}[asignado]
        ajeno = next(n for n in self.k if n != "prestado" and self.pub[n] != asignado)
        clases = {self.pub[n]: dict(self.nodos[self.pub[n]], clase_hw="x86") for n in self.k}
        out = s.liquidar([r], [self.verif(ajeno, r, "ACEPTADA")], "faro", clases, MODELOS, min_clase=3, epoca=1)
        self.assertEqual(out["cuenta"]["pendiente"], 1)               # aceptación de quien no le toca: no vale
        self.assertEqual(out["asignaciones"], {self.rid(r): asignado})
        out = s.liquidar([r], [self.verif(nombre, r, "ACEPTADA")], "faro", clases, MODELOS, min_clase=3, epoca=1)
        self.assertEqual(out["cuenta"]["valida"], 1)
        out = s.liquidar([r], [self.verif(nombre, r, "ACEPTADA"), self.verif(ajeno, r, "RECHAZADA")], "faro", clases,
                         MODELOS, min_clase=3, epoca=1)
        self.assertEqual(out["cuenta"]["valida"], 1)                  # el rechazo de quien no le toca no multa
        self.assertFalse(out["detalle"][self.rid(r)]["disputa"])      # ni abre escalada gratis: necesita fianza
        out = s.liquidar([r], [self.verif(ajeno, r, "RECHAZADA")], "faro", clases, MODELOS, min_clase=3, epoca=1)
        self.assertEqual(out["cuenta"]["pendiente"], 1)               # sigue esperando al sorteado
        out = s.liquidar([r], [self.verif(nombre, r, "RECHAZADA")], "faro", clases, MODELOS, min_clase=3, epoca=1)
        self.assertEqual(out["cuenta"]["falta"], 1)                   # el rechazo del sorteado sí es falta
        # tras ESPERA épocas sin veredicto, le toca al siguiente del sorteo (con el faro de origen)
        sig = s.asignado("faro", self.rid(r), otros, 1)
        out = s.liquidar([r], [], "otro-faro", clases, MODELOS, forzadas={self.rid(r)}, min_clase=3,
                         epoca=1 + s.ESPERA, origen={self.rid(r): [1, "faro"]})
        self.assertEqual(out["asignaciones"], {self.rid(r): sig})

    def test_otra_clase_ya_no_decide(self):
        r = self.resp("prestado", 0)
        clases = {self.pub[n]: dict(self.nodos[self.pub[n]], clase_hw="x86") for n in self.k}
        clases[self.pub["c"]]["clase_hw"] = "cuda"      # otra clase (x86 y arm son ambas "cpu" desde el 10 dic)
        out = s.liquidar([r], [self.verif("c", r, "ACEPTADA", clase="cuda")], "faro", clases, MODELOS, min_clase=3, epoca=1)
        self.assertEqual(out["cuenta"]["pendiente"], 1)

    def test_retencion_hasta_el_veredicto(self):
        clases = {self.pub[n]: dict(self.nodos[self.pub[n]], clase_hw="x86") for n in self.k}
        rs = [self.resp("a", i) for i in range(200)]
        muestra = [r for r in rs if s.en_muestra("faro", self.rid(r))]
        out = s.liquidar(rs, [], "faro", clases, MODELOS, min_clase=3, epoca=1)
        self.assertEqual(out["cuenta"]["valida"], 0)                  # todo retenido mientras hay muestra pendiente
        self.assertEqual(out["cuenta"]["retenida"], 200 - len(muestra))
        self.assertEqual(out["resumen"]["credits"], {})
        # época siguiente: llegan los veredictos de los verificadores sorteados y se libera todo
        pend = set(out["origen"])
        vs = []
        otros = sorted(self.pub[n] for n in self.k if n != "a")
        nombre = {v: k for k, v in self.pub.items()}
        for r in muestra:
            vs.append(self.verif(nombre[s.asignado("faro", self.rid(r), otros, 0)], r, "ACEPTADA"))
        out2 = s.liquidar(rs, vs, "faro2", clases, MODELOS, forzadas=pend, min_clase=3, epoca=2,
                          origen=out["origen"], retenidas=set(out["retenidas"]))
        self.assertEqual(out2["cuenta"]["valida"], 200)
        self.assertEqual(out2["resumen"]["credits"], {self.pub["a"]: 200 * s.unidades(CFG, 20, 10)})
        # sin veredicto, sigue retenido aunque pasen épocas
        out3 = s.liquidar(rs, [], "faro3", clases, MODELOS, forzadas=pend, min_clase=3, epoca=3,
                          origen=out["origen"], retenidas=set(out["retenidas"]))
        self.assertEqual(out3["cuenta"]["valida"], 0)

    def test_v042_igual_sin_min_clase(self):
        rs = [self.resp("prestado", i) for i in range(4)]
        vs = [self.verif("b", rs[0], "ACEPTADA", clase="arm")]
        out = s.liquidar(rs, vs, "faro", self.nodos, MODELOS)
        self.assertEqual(out["cuenta"], {"valida": 1, "pendiente": 3, "falta": 0})


class TresClases(unittest.TestCase):
    """10 dic: solo 3 clases; la versión del motor no separa nodos."""
    def test_nombres(self):
        cb = s.clase_base
        self.assertEqual(cb("darwin-arm64-metal-ollama0.12.0"), "apple-metal")
        self.assertEqual(cb("darwin-arm64-metal-ollama0.13.1"), "apple-metal")
        self.assertEqual(cb("apple-metal"), "apple-metal")
        self.assertEqual(cb("windows-amd64-cuda-ollama0.12.0"), "nvidia-cuda")
        self.assertEqual(cb("linux-x86_64-cpu-ollama0.40.19"), "cpu")
        self.assertEqual(cb("windows-amd64-cpu-ollama0.5"), "cpu")
        self.assertEqual(cb("darwin-x86_64-cpu-llamacpp-b4000"), "cpu")
        self.assertEqual(cb(""), "")
        self.assertEqual(cb(None), "")

    def test_versiones_distintas_misma_clase(self):
        nodos = {"a": {"clase_hw": "darwin-arm64-metal-ollama0.12.0"}, "b": {"clase_hw": "apple-metal"},
                 "c": {"clase_hw": "darwin-arm64-metal-llamacpp-b5000"}}
        self.assertEqual(s.clases_de(nodos, [], []), {"apple-metal": {"a", "b", "c"}})


class MismoDueno(Base):
    """10 dic (Grok, punto 14): un nodo no verifica trabajos de un nodo con la misma cuenta de cobro."""
    def clases(self, quienes=None):
        quienes = quienes or list(self.k)
        return {self.pub[n]: dict(self.nodos[self.pub[n]], clase_hw="x86") for n in quienes}

    def test_mismo_dueno_nunca_se_verifica(self):
        nodos = self.clases()
        duenos = {self.pub["prestado"]: "cosmos1mismo", self.pub["a"]: "cosmos1mismo"}
        rs = [self.resp("prestado", i) for i in range(60)]            # muestreo completo: todas sorteadas
        out = s.liquidar(rs, [], "faro", nodos, MODELOS, min_clase=3, epoca=1, duenos=duenos)
        self.assertEqual(len(out["asignaciones"]), 60)
        self.assertNotIn(self.pub["a"], set(out["asignaciones"].values()))
        # tampoco al pasar al siguiente tras la espera, en ningún intento
        otros = sorted(self.pub[n] for n in self.k if n not in ("prestado", "a"))
        for r in rs[:10]:
            for i in range(6):
                self.assertNotEqual(s.asignado("faro", self.rid(r), otros, i), self.pub["a"])
        # y su veredicto no cuenta: ni aceptación ni rechazo (ni abre disputa sin v0.4.3)
        vs = [self.verif("a", rs[0], "ACEPTADA"), self.verif("a", rs[1], "RECHAZADA")]
        out = s.liquidar(rs[:2], vs, "faro", nodos, MODELOS, min_clase=3, epoca=1, duenos=duenos)
        self.assertEqual(out["cuenta"]["pendiente"], 2)
        out = s.liquidar(rs[:2], vs, "faro", self.nodos, MODELOS, duenos=duenos)
        self.assertEqual(out["cuenta"]["pendiente"], 2)
        self.assertFalse(out["detalle"][self.rid(rs[1])]["disputa"])
        # un nodo de otro dueño sí decide
        asig = s.liquidar(rs[:1], [], "faro", nodos, MODELOS, min_clase=3, epoca=1, duenos=duenos)["asignaciones"]
        nombre = {v: k for k, v in self.pub.items()}[asig[self.rid(rs[0])]]
        out = s.liquidar(rs[:1], [self.verif(nombre, rs[0], "ACEPTADA")], "faro", nodos, MODELOS, min_clase=3, epoca=1,
                         duenos=duenos)
        self.assertEqual(out["cuenta"]["valida"], 1)

    def test_sin_mapa_igual_que_antes(self):
        import importlib.util
        ruta = Path(__file__).resolve().parent.parent / "respaldo-mismo-dueno-20261210" / "nint_sorteo.py"
        if not ruta.exists():
            self.skipTest("sin copia de la versión anterior")
        spec = importlib.util.spec_from_file_location("sorteo_previo", ruta)
        previo = importlib.util.module_from_spec(spec); spec.loader.exec_module(previo)
        nodos = self.clases()
        rs = [self.resp(n, i) for n in ("a", "b", "prestado") for i in range(40)]
        vs = [self.verif(n, r, "ACEPTADA" if j % 3 else "RECHAZADA") for j, r in enumerate(rs[::7]) for n in ("c", "a")]
        for faro in ("faro", "00ff", "semilla-fija-3"):
            for kw in ({}, {"min_clase": 3, "epoca": 4}):
                antes = previo.liquidar(rs, vs, faro, nodos, MODELOS, **kw)
                self.assertEqual(s.liquidar(rs, vs, faro, nodos, MODELOS, **kw), antes)
                self.assertEqual(s.liquidar(rs, vs, faro, nodos, MODELOS, duenos=None, **kw), antes)
                self.assertEqual(s.liquidar(rs, vs, faro, nodos, MODELOS, duenos={}, **kw), antes)   # todos dueños de sí

    def test_clase_corta_queda_pendiente(self):
        nodos = self.clases(["a", "b", "c"])                          # 3 nodos, pero b y c son del mismo dueño
        duenos = {self.pub["b"]: "cosmos1otro", self.pub["c"]: "cosmos1otro"}
        rs = [self.resp("a", i) for i in range(40)]
        sin = s.liquidar(rs, [], "faro", nodos, MODELOS, min_clase=3, epoca=1)
        con = s.liquidar(rs, [], "faro", nodos, MODELOS, min_clase=3, epoca=1, duenos=duenos)
        self.assertLess(sin["en_muestra"], 40)                        # sin la regla, la clase tiene quórum
        self.assertEqual(con["en_muestra"], 40)                       # con ella: 2 dueños < 3, todo pendiente
        self.assertEqual(con["cuenta"]["pendiente"], 40)
        self.assertEqual(con["resumen"]["credits"], {})
        self.assertEqual(con["asignaciones"], {})
        # aunque b (otro dueño) acepte, no decide: la regla no se relaja
        out = s.liquidar(rs[:1], [self.verif("b", rs[0], "ACEPTADA")], "faro", nodos, MODELOS, min_clase=3, epoca=1,
                         duenos=duenos)
        self.assertEqual(out["cuenta"]["valida"], 0)

    def test_duenos_de_nodos_json(self):
        nodos = {"k1": {"cuenta": "cosmos1x"}, "k2": {"prestado": True}, "k3": {"cuenta": ""}}
        self.assertEqual(s.duenos_de(nodos), {"k1": "cosmos1x"})


if __name__ == "__main__":
    unittest.main()

