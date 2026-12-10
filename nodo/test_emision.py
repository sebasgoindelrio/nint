import unittest
import nint_emision as M

TOPE = 1_000_000 * 10**6   # 1,000,000 NINT en unint (ejemplo de la v0.7.4)


class Emision(unittest.TestCase):
    def test_una_hora_un_nodo(self):
        e = M.estado_inicial(TOPE, inicio=100)
        p, e2 = M.pagar(e, 100, {"a": M.R})                     # 1 h_ref
        self.assertEqual(p["a"], TOPE * 80 // (100 * 13_140) + 2_000_000)
        self.assertEqual(e2["h"], M.R)
        with self.assertRaises(ValueError):
            M.pagar(e2, 100, {"a": 1})

    def test_reparto_proporcional_y_faltas_no_acunan(self):
        e = M.estado_inicial(TOPE, inicio=0)
        p, _ = M.pagar(e, 0, {"a": 3 * M.R // 1000, "b": M.R // 1000}, faltas_u=M.R // 1000)
        base = TOPE * 80 // (100 * 13_140)
        self.assertEqual(p["a"] - p["b"] * 3 <= 3, True)
        self.assertLessEqual(p["a"] + p["b"], base * 4 // 5 + 2_000_000 * 4 // 1000 + 2)

    def test_tramo_sin_llegar_a_N_cierra_en_13140(self):
        e = M.estado_inicial(TOPE, inicio=0)
        _, e = M.pagar(e, 0, {"a": M.R})
        _, e = M.pagar(e, 13_140, {"a": M.R})                  # primera hora del tramo 2
        self.assertEqual((e["k"], e["inicio"], e["tope"]), (2, 13_140, TOPE * 9 // 10))
        self.assertEqual(e["N"], M.N_MIN)                       # 1 h_ref en 13,140 horas: recortado a 50,000

    def test_N_temprano_cierra_en_4380_con_excedentes(self):
        e = M.estado_inicial(TOPE, inicio=0, n_1_href=10)
        _, e = M.pagar(e, 0, {"a": 10 * M.R})                   # llega a N en la hora 0
        self.assertEqual(e["hora_N"], 0)
        p, e = M.pagar(e, 10, {"a": M.R})                       # después de N, antes de 4,380: base + tarifa de excedentes
        tarifa = TOPE * 20 // 100 * M.R // (10 * M.R)
        self.assertEqual(p["a"], TOPE * 80 // (100 * 13_140) + tarifa)
        _, e = M.pagar(e, 4_380, {"a": M.R})
        self.assertEqual((e["k"], e["inicio"]), (2, 4_380))

    def test_nunca_pasa_del_tope(self):
        e = M.estado_inicial(TOPE, inicio=0, n_1_href=1_000)
        total = 0
        for h in range(0, 13_140, 7):
            p, e = M.pagar(e, h, {"a": 5 * M.R, "b": 2 * M.R})
            if e["k"] > 1:
                break
            total += sum(p.values())
        self.assertLessEqual(total, TOPE)

    def test_cruce_de_N_despues_de_4380_sin_bono_extra(self):
        e = M.estado_inicial(TOPE, inicio=0, n_1_href=10)
        _, e = M.pagar(e, 5_000, {"a": 6 * M.R})
        p, e = M.pagar(e, 5_001, {"a": 6 * M.R})                # cruza N en la hora 5,001: solo 4 h_ref con bono
        tarifa = TOPE * 20 // 100 * M.R // (10 * M.R)
        self.assertEqual(p["a"], TOPE * 80 // (100 * 13_140) + tarifa * 4)
        self.assertEqual(M.fin_del_tramo(e), 5_001)


if __name__ == "__main__":
    unittest.main()
