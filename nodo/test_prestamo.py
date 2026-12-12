"""Pago del préstamo de memoria (modelo partido), solo en la red definitiva (python3 -m unittest test_prestamo)."""
import hashlib, unittest
from nint_nodo import canon, firmar
import nint_prestamo as pr
import nint_sorteo as s
from test_sorteo import Base, CFG, MODELOS

RED = "nint-definitiva"
PESOS = "ab" * 32
T0 = 1_797_000_000
HORA = "2026-12-12T12:00:00Z"   # dentro de [T0, T0 + 1 día]


class Prestamo(Base):
    def setUp(self):
        super().setUp()
        from nint_nodo import crear_clave, cargar_clave
        from pathlib import Path
        p = Path(self.tmp.name) / "red.pem"; crear_clave(p)
        self.kred = cargar_clave(p)
        from nint_nodo import publica
        self.firmante = publica(self.kred)

    def asig(self, memorias=None, gb_coord=4, coord="a", desde=T0, hasta=T0 + 86400, pesos=PESOS, red=RED, clave=None):
        memorias = memorias if memorias is not None else {"b": 12, "c": 4}
        return pr.asignacion(clave or self.kred, red, self.pub[coord], pesos, {self.pub[k]: v for k, v in memorias.items()},
                             gb_coord, desde, hasta)

    def val(self, regs):
        return pr.validos(regs, RED, self.nodos, self.firmante)

    def partida(self, autor="a", i=0, hora=HORA, pesos=PESOS):
        return firmar(self.k[autor], {"tipo": "respuesta", "clave_publica": self.pub[autor], "modelo": "m", "clase_hw": "x86",
                                      "prompt": f"caso {i}", "tokens": ["a"] * 10, "p_tokens": 20, "partido": True,
                                      "hora": hora, "pesos_sha256": pesos})

    def papel(self, quien, coord="a", gb=12, gb_coord=4, desde=T0, hasta=T0 + 86400, red=RED, pesos=PESOS):
        return pr.papel(self.k[quien], red, self.pub[coord], pesos, gb, gb_coord, desde, hasta)

    def test_hora_de_prueba_en_ventana(self):
        self.assertTrue(T0 <= pr.hora_unix({"hora": HORA}) <= T0 + 86400)

    def liq(self, rs, regs, vs=()):
        return s.liquidar(rs, list(vs), "faro", self.nodos, MODELOS, prestamos=self.val(regs))

    def test_reparto_por_memoria_asignada_sin_crear_nint(self):
        r = self.partida()
        out = self.liq([r], [self.asig({"b": 12, "c": 4}, gb_coord=4), self.papel("b"), self.papel("c")])
        if out["detalle"][self.rid(r)]["decision"] != "valida":
            self.skipTest("la respuesta cayó en la muestra con este faro")
        u, cr = s.unidades(CFG, 20, 10), out["resumen"]["credits"]
        self.assertEqual(sum(cr.values()), u)                       # la misma U, repartida
        self.assertEqual(cr[self.pub["b"]], u * 12 // 20)
        self.assertEqual(cr[self.pub["c"]], u * 4 // 20)
        self.assertEqual(cr[self.pub["a"]], u - u * 12 // 20 - u * 4 // 20)

    def test_quien_presta_no_puede_decir_que_presto_mas(self):
        r = self.partida()
        w = pr.pesos(r, self.val([self.asig({"b": 4}), self.papel("b", gb=999)]))
        self.assertEqual(w[self.pub["b"]], 4)                      # cuenta lo asignado, no lo que dice el papel

    def test_coordinador_no_puede_quitar_su_parte(self):
        # la respuesta del coordinador no dice nada de los prestadores: lo fija la asignación de la red
        r = self.partida()
        w = pr.pesos(r, self.val([self.asig({"b": 12}, gb_coord=4), self.papel("b")]))
        self.assertEqual(w, {self.pub["a"]: 4, self.pub["b"]: 12})

    def test_sin_papel_no_cobra(self):
        r = self.partida()
        w = pr.pesos(r, self.val([self.asig({"b": 12, "c": 4}), self.papel("b")]))
        self.assertNotIn(self.pub["c"], w)                          # asignado pero sin demostrar que prestó

    def test_sin_asignacion_de_la_red_no_hay_reparto(self):
        r = self.partida()
        self.assertIsNone(pr.pesos(r, self.val([self.papel("b")])))
        falsa = self.asig(clave=self.k["a"])                        # firmada por el coordinador, no por la red
        self.assertIsNone(pr.pesos(r, self.val([falsa, self.papel("b")])))
        self.assertEqual(pr.validos([self.asig(), self.papel("b")], RED, self.nodos, None)["asignaciones"], [])

    def test_asignaciones_que_no_cuentan(self):
        r = self.partida()
        for a in (self.asig(red="otra-red"), self.asig(coord="c"), self.asig(pesos="cd" * 32),
                  self.asig(desde=T0 + 2 * 86400, hasta=T0 + 3 * 86400), dict(self.asig(), memoria_coordinador_gb=99),
                  self.asig({"a": 8})):                             # el coordinador no se asigna a sí mismo
            self.assertIsNone(pr.pesos(r, self.val([a, self.papel("b"), self.papel("c")])), a)

    def test_vale_la_asignacion_mas_reciente(self):
        r = self.partida()
        w = pr.pesos(r, self.val([self.asig({"b": 8}), self.asig({"b": 16}, desde=T0 + 60), self.papel("b")]))
        self.assertEqual(w[self.pub["b"]], 16)

    def test_sin_reparto_en_el_piloto(self):
        r = self.partida()
        regs = [self.asig({"b": 12}), self.papel("b")]
        piloto = s.liquidar([r], [], "faro", self.nodos, MODELOS)
        con = self.liq([r], regs)
        if piloto["detalle"][self.rid(r)]["decision"] != "valida":
            self.skipTest("en la muestra")
        self.assertEqual(list(piloto["resumen"]["credits"]), [self.pub["a"]])
        self.assertIn(self.pub["b"], con["resumen"]["credits"])

    def test_multa_solo_al_coordinador(self):
        rs = [self.partida(i=i) for i in range(400)]
        muestra = [r for r in rs if s.en_muestra("faro", self.rid(r))]
        out = self.liq(rs, [self.asig({"b": 12}), self.papel("b")], [self.verif("c", muestra[0], "RECHAZADA")])
        self.assertEqual(list(out["resumen"]["fines"]), [self.pub["a"]])

    def test_papeles_que_no_cuentan(self):
        r = self.partida()
        for p in (self.papel("b", red="otra-red"), self.papel("b", coord="c"), self.papel("b", pesos="cd" * 32),
                  self.papel("b", desde=T0 + 2 * 86400, hasta=T0 + 3 * 86400), dict(self.papel("b"), memoria_gb=999),
                  self.papel("b", gb=0)):
            self.assertIsNone(pr.pesos(r, self.val([self.asig({"b": 12}), p])), p)

    def test_nodo_desconocido_no_cobra(self):
        from nint_nodo import crear_clave, cargar_clave
        from pathlib import Path
        p = Path(self.tmp.name) / "x.pem"; crear_clave(p); kx = cargar_clave(p)
        papel = pr.papel(kx, RED, self.pub["a"], PESOS, 12, 4, T0, T0 + 86400)
        self.assertEqual(self.val([papel])["papeles"], [])

    def test_respuesta_no_partida_ignora_papeles(self):
        self.assertIsNone(pr.pesos(self.resp("a", 1), self.val([self.asig(), self.papel("b")])))

    def test_dividir_reparte_todo(self):
        for u in (0, 1, 7, 1000003):
            self.assertEqual(sum(pr.dividir(u, {"x": 3, "y": 5, "z": 7}, "z").values()), u)

    def test_papeles_y_asignaciones_caducados_se_cierran(self):
        idsha = lambda r: hashlib.sha256(canon(r)).hexdigest()
        viejo = self.papel("b", desde=T0 - 3 * 86400, hasta=T0 - 2 * 86400)
        asig_vieja = self.asig(desde=T0 - 3 * 86400, hasta=T0 - 2 * 86400)
        vivo, r = self.papel("c"), self.partida()
        self.assertEqual(pr.papeles_cerrados([viejo, asig_vieja, vivo, r], set(), idsha), {idsha(viejo), idsha(asig_vieja)})
        r_vieja = self.partida(i=9, hora="2026-12-09T12:00:00Z")   # abierta: los mantiene
        self.assertEqual(pr.papeles_cerrados([viejo, asig_vieja, vivo, r, r_vieja], {idsha(r_vieja)}, idsha), set())

    def test_epoca_con_y_sin_pago_partido(self):
        import nint_epoca as E
        r, regs = self.partida(), [self.asig({"b": 12}), self.papel("b")]
        modelos = {"modelos": [MODELOS["m"]]}
        _, _, sin = E.construir(RED, None, [r] + regs, self.nodos, modelos)
        _, _, con = E.construir(RED, None, [r] + regs, self.nodos, modelos, pago_partido=True, presta_firmante=self.firmante)
        if sin["detalle"][self.rid(r)]["decision"] != "valida":
            self.skipTest("en la muestra")
        self.assertEqual(list(sin["resumen"]["credits"]), [self.pub["a"]])
        self.assertEqual(set(con["resumen"]["credits"]), {self.pub["a"], self.pub["b"]})
        self.assertEqual(sum(con["resumen"]["credits"].values()), sum(sin["resumen"]["credits"].values()))

    def test_epoca_con_emision_reparte_el_pago(self):
        import nint_epoca as E
        r, regs = self.partida(), [self.asig({"b": 12}, gb_coord=4), self.papel("b")]
        em = {"tope_1_nint": 1_000_000, "inicio_hora": 0, "tau_bps": 700}
        modelos = {"modelos": [MODELOS["m"]]}
        _, _, sin = E.construir(RED, None, [r] + regs, self.nodos, modelos, emision=em, hora=0)
        _, _, con = E.construir(RED, None, [r] + regs, self.nodos, modelos, emision=em, hora=0, pago_partido=True,
                                presta_firmante=self.firmante)
        if sin["detalle"][self.rid(r)]["decision"] != "valida":
            self.skipTest("en la muestra")
        cs, cc = sin["resumen"]["credits"], con["resumen"]["credits"]
        self.assertEqual(set(cc), {self.pub["a"], self.pub["b"]})
        # mismo pago de la época salvo el redondeo por nodo del calendario (nunca más: no se crea NINT)
        self.assertLessEqual(sum(cs.values()) - sum(cc.values()), len(cc))
        self.assertLessEqual(sum(cc.values()), sum(cs.values()))
        self.assertGreater(cc[self.pub["b"]], cc[self.pub["a"]])      # 12 GB frente a 4


if __name__ == "__main__":
    unittest.main()
