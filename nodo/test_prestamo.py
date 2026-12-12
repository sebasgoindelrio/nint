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
    def partida(self, autor="a", i=0, hora=HORA, pesos=PESOS):
        return firmar(self.k[autor], {"tipo": "respuesta", "clave_publica": self.pub[autor], "modelo": "m", "clase_hw": "x86",
                                      "prompt": f"caso {i}", "tokens": ["a"] * 10, "p_tokens": 20, "partido": True,
                                      "hora": hora, "pesos_sha256": pesos})

    def papel(self, quien, coord="a", gb=12, gb_coord=4, desde=T0, hasta=T0 + 86400, red=RED, pesos=PESOS):
        return pr.papel(self.k[quien], red, self.pub[coord], pesos, gb, gb_coord, desde, hasta)

    def test_hora_de_prueba_en_ventana(self):
        self.assertTrue(T0 <= pr.hora_unix({"hora": HORA}) <= T0 + 86400)

    def test_reparto_por_memoria_sin_crear_nint(self):
        r = self.partida()
        pap = pr.validos([self.papel("b", gb=12), self.papel("c", gb=4)], RED, self.nodos)
        out = s.liquidar([r], [], "faro", self.nodos, MODELOS, forzadas=frozenset(), prestamos=pap)
        u = s.unidades(CFG, 20, 10)
        cr = out["resumen"]["credits"]
        rid = self.rid(r)
        if out["detalle"][rid]["decision"] != "valida":
            self.skipTest("la respuesta cayó en la muestra con este faro")
        self.assertEqual(sum(cr.values()), u)                       # la misma U, repartida
        self.assertEqual(cr[self.pub["b"]], u * 12 // 20)
        self.assertEqual(cr[self.pub["c"]], u * 4 // 20)
        self.assertEqual(cr[self.pub["a"]], u - u * 12 // 20 - u * 4 // 20)

    def test_sin_reparto_en_el_piloto(self):
        r = self.partida()
        pap = pr.validos([self.papel("b")], RED, self.nodos)
        piloto = s.liquidar([r], [], "faro", self.nodos, MODELOS)
        con = s.liquidar([r], [], "faro", self.nodos, MODELOS, prestamos=pap)
        if piloto["detalle"][self.rid(r)]["decision"] == "valida":
            self.assertEqual(list(piloto["resumen"]["credits"]), [self.pub["a"]])
            self.assertIn(self.pub["b"], con["resumen"]["credits"])

    def test_multa_solo_al_coordinador(self):
        rs = [self.partida(i=i) for i in range(400)]
        muestra = [r for r in rs if s.en_muestra("faro", self.rid(r))]
        pap = pr.validos([self.papel("b")], RED, self.nodos)
        out = s.liquidar(rs, [self.verif("c", muestra[0], "RECHAZADA")], "faro", self.nodos, MODELOS, prestamos=pap)
        self.assertEqual(list(out["resumen"]["fines"]), [self.pub["a"]])
        self.assertNotIn(self.pub["b"], out["resumen"]["fines"])

    def test_papeles_que_no_cuentan(self):
        r = self.partida()
        malos = [self.papel("b", red="otra-red"),                     # otra red
                 self.papel("b", coord="c"),                          # otro coordinador
                 self.papel("b", pesos="cd" * 32),                    # otro modelo
                 self.papel("b", desde=T0 + 2 * 86400, hasta=T0 + 3 * 86400),   # no cubre la hora
                 self.papel("a"),                                     # el coordinador no se presta a sí mismo
                 dict(self.papel("b"), memoria_gb=999),               # firma rota
                 self.papel("b", gb=0)]                               # sin memoria
        self.assertIsNone(pr.pesos(r, pr.validos(malos, RED, self.nodos)))

    def test_nodo_desconocido_no_cobra(self):
        from nint_nodo import crear_clave, cargar_clave
        from pathlib import Path
        p = Path(self.tmp.name) / "x.pem"; crear_clave(p); kx = cargar_clave(p)
        papel = pr.papel(kx, RED, self.pub["a"], PESOS, 12, 4, T0, T0 + 86400)
        self.assertEqual(pr.validos([papel], RED, self.nodos), [])

    def test_memoria_del_coordinador_la_menor(self):
        r = self.partida()
        w = pr.pesos(r, pr.validos([self.papel("b", gb_coord=30), self.papel("c", gb_coord=2)], RED, self.nodos))
        self.assertEqual(w[self.pub["a"]], 2)

    def test_un_papel_por_clave_el_mas_reciente(self):
        r = self.partida()
        w = pr.pesos(r, pr.validos([self.papel("b", gb=8, desde=T0), self.papel("b", gb=16, desde=T0 + 60)], RED, self.nodos))
        self.assertEqual(w[self.pub["b"]], 16)

    def test_respuesta_no_partida_ignora_papeles(self):
        r = self.resp("a", 1)
        self.assertIsNone(pr.pesos(r, pr.validos([self.papel("b")], RED, self.nodos)))

    def test_dividir_reparte_todo(self):
        for u in (0, 1, 7, 1000003):
            d = pr.dividir(u, {"x": 3, "y": 5, "z": 7}, "z")
            self.assertEqual(sum(d.values()), u)

    def test_papeles_caducados_se_cierran(self):
        idsha = lambda r: hashlib.sha256(canon(r)).hexdigest()
        viejo = self.papel("b", desde=T0 - 3 * 86400, hasta=T0 - 2 * 86400)
        vivo = self.papel("c")
        r = self.partida()
        self.assertEqual(pr.papeles_cerrados([viejo, vivo, r], set(), idsha), {idsha(viejo)})
        # una respuesta abierta (pendiente) que aún lo usa lo mantiene
        r_vieja = self.partida(i=9, hora="2026-12-09T12:00:00Z")
        self.assertTrue(T0 - 3 * 86400 <= pr.hora_unix(r_vieja) <= T0 - 2 * 86400)
        self.assertEqual(pr.papeles_cerrados([viejo, vivo, r, r_vieja], {idsha(r_vieja)}, idsha), set())

    def test_epoca_con_y_sin_pago_partido(self):
        import nint_epoca as E
        r = self.partida()
        papel = self.papel("b")
        nodos = self.nodos
        modelos = {"modelos": [MODELOS["m"]]}
        _, _, sin = E.construir(RED, None, [r, papel], nodos, modelos)
        _, _, con = E.construir(RED, None, [r, papel], nodos, modelos, pago_partido=True)
        if sin["detalle"][self.rid(r)]["decision"] != "valida":
            self.skipTest("en la muestra")
        self.assertEqual(list(sin["resumen"]["credits"]), [self.pub["a"]])
        self.assertEqual(set(con["resumen"]["credits"]), {self.pub["a"], self.pub["b"]})
        self.assertEqual(sum(con["resumen"]["credits"].values()), sum(sin["resumen"]["credits"].values()))

    def test_epoca_con_emision_reparte_el_pago(self):
        import nint_epoca as E
        r, papel = self.partida(), self.papel("b", gb=12, gb_coord=4)
        em = {"tope_1_nint": 1_000_000, "inicio_hora": 0, "tau_bps": 700}
        modelos = {"modelos": [MODELOS["m"]]}
        _, _, sin = E.construir(RED, None, [r, papel], self.nodos, modelos, emision=em, hora=0)
        _, _, con = E.construir(RED, None, [r, papel], self.nodos, modelos, emision=em, hora=0, pago_partido=True)
        if sin["detalle"][self.rid(r)]["decision"] != "valida":
            self.skipTest("en la muestra")
        cs, cc = sin["resumen"]["credits"], con["resumen"]["credits"]
        self.assertEqual(set(cc), {self.pub["a"], self.pub["b"]})
        # mismo pago de la época salvo el redondeo por nodo del calendario (nunca más: no se crea NINT)
        self.assertLessEqual(sum(cs.values()) - sum(cc.values()), len(cc))
        self.assertLessEqual(sum(cc.values()), sum(cs.values()))
        self.assertGreater(cc[self.pub["b"]], cc[self.pub["a"]])      # presta 12 GB frente a 4


if __name__ == "__main__":
    unittest.main()
