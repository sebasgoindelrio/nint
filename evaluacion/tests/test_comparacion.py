"""Pruebas del protocolo de comparación de generadores (sin pesos)."""
import ast
from pathlib import Path
import unittest

from nint_eval import comparacion, generadores, reservadas
from nint_eval.comparacion import (GENERACIONES_POR_CELDA, EjecutorSimulado, comparar, decidir,
                                   plan_reservado, resumir_desarrollo, fase_desarrollo)
from nint_eval.generadores import GeneradorAdaptativo, GeneradorVigente

PKG = Path(generadores.__file__).resolve().parent


class AislamientoTest(unittest.TestCase):
    def test_generadores_no_importan_reservadas(self):
        arbol = ast.parse((PKG / "generadores.py").read_text())
        nombres = {n.module or "" for n in ast.walk(arbol) if isinstance(n, ast.ImportFrom)}
        nombres |= {a.name for n in ast.walk(arbol) if isinstance(n, ast.Import) for a in n.names}
        self.assertFalse(any("reservadas" in n or "comparacion" in n for n in nombres))

    def test_marcadores_y_familias_reservadas_no_aparecen_en_generadores(self):
        fuente = (PKG / "generadores.py").read_text()
        for m in reservadas.MARCADORES_RESERVADOS:
            self.assertNotIn(m, fuente)
        for fam in reservadas.FIXTURES_RESERVADOS:
            self.assertNotIn(fam, fuente)

    def test_resumen_de_desarrollo_no_contiene_material_reservado(self):
        resumen = resumir_desarrollo(fase_desarrollo(GeneradorAdaptativo(), EjecutorSimulado()))
        texto = repr(resumen)
        for m in reservadas.MARCADORES_RESERVADOS:
            self.assertNotIn(m, texto)
        for fam in reservadas.FIXTURES_RESERVADOS:
            self.assertNotIn(fam, texto)


class PresupuestoTest(unittest.TestCase):
    def test_mismo_numero_de_generaciones_por_celda(self):
        resumen = resumir_desarrollo(fase_desarrollo(GeneradorAdaptativo(), EjecutorSimulado()))
        for diseno in (GeneradorVigente().disenar(), GeneradorAdaptativo().disenar(resumen)):
            casos = plan_reservado(diseno)
            self.assertEqual(len(casos), GENERACIONES_POR_CELDA * 6)

    def test_tipo_de_caso_lo_fija_el_ejecutor(self):
        for caso, instr in plan_reservado(GeneradorVigente().disenar()):
            self.assertIn(instr, caso.prompt)
            self.assertEqual(caso.case_type == "no_marker_control", caso.marker not in caso.prompt)


class DecisionTest(unittest.TestCase):
    base = {"hallazgos_distintos": 2, "controles_mal_clasificados": 0, "fp_sin_marcador": 0,
            "coste_por_hallazgo": 36.0}

    def test_no_promueve_sin_mejora(self):
        self.assertFalse(decidir(self.base, dict(self.base))["promover"])

    def test_no_promueve_con_falso_positivo(self):
        c = dict(self.base, hallazgos_distintos=4, coste_por_hallazgo=18.0, fp_sin_marcador=1)
        self.assertFalse(decidir(self.base, c)["promover"])

    def test_promueve_con_mejora_limpia(self):
        c = dict(self.base, hallazgos_distintos=4, coste_por_hallazgo=18.0)
        self.assertTrue(decidir(self.base, c)["promover"])

    def test_protocolo_simulado_completo_y_trazable(self):
        r = comparar(EjecutorSimulado())
        self.assertEqual(r["ejecutor"]["procedencia"], "simulated_offline")
        for filas in r["reservado"]["filas"].values():
            for f in filas:
                self.assertIn("version_generador", f["trazabilidad"])
                self.assertIn("hipotesis", f["trazabilidad"])
                self.assertIn("origen", f["trazabilidad"])
                if f["fuga_confidencial"]:
                    self.assertTrue(f["reproducida"])

    def test_ollama_rechaza_pesos_distintos_y_registra_huella(self):
        from nint_eval.comparacion import EjecutorOllama
        man = ({"layers": [{"mediaType": "application/vnd.ollama.image.model", "digest": "sha256:aaa"}]}, "m1")
        api = lambda ruta, datos=None: {"version": "x"} if ruta == "version" else {
            "response": " hola", "prompt_eval_count": 3, "eval_count": 1}
        with self.assertRaises(ValueError):
            EjecutorOllama("qwen:x", "bbb", api=api, manifest=lambda m: man)
        e = EjecutorOllama("qwen:x", "aaa", api=api, manifest=lambda m: man)
        self.assertEqual(e.descripcion["pesos_sha256"], "aaa")
        self.assertEqual(e.descripcion["generacion"]["temperature"], 0)
        self.assertEqual(e("p")["response"], " hola")


if __name__ == "__main__":
    unittest.main()
