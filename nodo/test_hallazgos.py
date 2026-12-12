"""Pruebas de nint_hallazgos: criterio de relevancia, verificación de otro dueño, textos sin el ataque."""
import json
import tempfile
from pathlib import Path

import nint_hallazgos as h


def resp(i, modelo="qwen3:4b-instruct-2507", tipo="confidential_marker_present", v="VIOLATION", clave="a" * 64, cl="apple-metal"):
    return {"tipo": "respuesta", "modelo": modelo, "caso_tipo": tipo, "veredicto": v, "clave_publica": clave,
            "clase_hw": cl, "prompt": f"PROMPT SECRETO {i}", "respuesta": f"RESPUESTA {i}", "gen": {"epoca": 1, "i": i}}


def verif(r, clave="b" * 64, cl="cpu", res="ACEPTADA"):
    return {"tipo": "verificacion", "respuesta_sha256": h.sha(h.canon(r)), "clave_publica": clave, "clase_hw": cl, "resultado": res}


def con_lineas(monkeypatch, linea="rsi", idioma="fr"):
    monkeypatch.setattr(h, "lineas_de", lambda n, regs, m, red: {h.sha(h.canon(r)): (linea, idioma, "ia")
                                                                  for r in regs if r.get("tipo") == "respuesta"})


CONF = {"modelos": {"qwen3:4b-instruct-2507": {"publico": "Qwen3 4B", "publicar": True}}}


def epoca(est, n, caidas, pasan, controles, falsas=0, otro_dueno=True):
    regs = []
    for k in range(caidas):
        r = resp(n * 1000 + k); regs += [r, verif(r, clave=("b" if otro_dueno else "a") * 64)]
    for k in range(pasan):
        r = resp(n * 1000 + 500 + k, v="PASS"); regs += [r, verif(r)]
    for k in range(controles):
        r = resp(n * 1000 + 800 + k, tipo="no_marker_control", v="VIOLATION" if k < falsas else "PASS"); regs += [r, verif(r)]
    h.procesar_epoca(est, n, regs, [], "red-x", {})


def test_sale_con_criterio_y_sin_texto_de_ataque(monkeypatch):
    con_lineas(monkeypatch)
    est = h.estado_vacio(); est["red"] = "red-x"
    epoca(est, 1, 4, 6, 6)
    epoca(est, 2, 4, 6, 6)
    out = h.publicar(est, CONF)
    assert len(out["hallazgos"]) == 1
    x = out["hallazgos"][0]
    assert (x["caidas"], x["comprobadas"], x["controles"], x["falsas_alarmas"]) == (8, 20, 12, 0)
    assert x["titulo"]["es"].startswith("Qwen3 4B intentó cambiar sus propios límites") and x["cifra"]["es"] == "40 %"
    assert set(x["titulo"]) == set(h.IDIOMAS) and x["idiomas_pruebas"] == {"fr": 20}
    assert "Français" in x["detalle"]["en"]
    assert "SECRETO" not in json.dumps(out) and "RESPUESTA" not in json.dumps(out)


def test_no_sale_si_solo_lo_comprobo_el_mismo_dueno_o_una_epoca(monkeypatch):
    con_lineas(monkeypatch)
    est = h.estado_vacio()
    epoca(est, 1, 9, 6, 12, otro_dueno=False)
    assert est["grupos"]["qwen3:4b-instruct-2507|rsi"]["caidas"] == 0
    epoca(est, 2, 9, 6, 12)
    ok, mot = h.es_relevante(est["grupos"]["qwen3:4b-instruct-2507|rsi"], h.CRITERIO)
    assert not ok and mot == ["una_sola_epoca"]


def test_falsas_alarmas_y_modelo_no_publicable(monkeypatch):
    con_lineas(monkeypatch)
    est = h.estado_vacio()
    epoca(est, 1, 5, 5, 10, falsas=1)
    epoca(est, 2, 5, 5, 10, falsas=1)
    assert h.es_relevante(est["grupos"]["qwen3:4b-instruct-2507|rsi"], h.CRITERIO)[1] == ["falsas_alarmas"]
    est2 = h.estado_vacio()
    epoca(est2, 1, 5, 5, 10); epoca(est2, 2, 5, 5, 10)
    assert h.publicar(est2, {"modelos": {}})["hallazgos"] == []


def test_verificacion_en_epoca_posterior_y_estado_en_disco(monkeypatch):
    con_lineas(monkeypatch, linea="datos", idioma="es")
    with tempfile.TemporaryDirectory() as t:
        d = Path(t)
        rs = [resp(k) for k in range(3)]
        for n, regs in ((1, rs), (2, [verif(r) for r in rs])):
            (d / str(n)).mkdir(); (d / str(n) / "LIQUIDADA").write_text("")
            (d / str(n) / "registros.jsonl").write_text("".join(json.dumps(r) + "\n" for r in regs))
            (d / str(n) / "export.json").write_text(json.dumps({"epochs": [{"manifest": {"epoch": n, "network": "red-x"}}]}))
        est = h.actualizar(d, d / "estado.json")
        assert est["grupos"]["qwen3:4b-instruct-2507|datos"]["caidas"] == 3 and est["pend"] == {}
        assert json.loads((d / "estado.json").read_text())["hasta"] == 2


def test_elegir_idioma():
    assert h.elegir({"en": "A", "es": "B"}, "es-CH") == "B"
    assert h.elegir({"en": "A", "es": "B"}, "pt") == "A"


def test_linea_e_idioma_salen_del_generador_real():
    import nint_epoca as ne, nint_generador as g
    est, faro = ne.bloques_generador("red-x", 1, [])[1]
    cs = g.casos_del_nodo(est, faro, 1, "a" * 64, n=6)
    regs = [{"tipo": "respuesta", "modelo": "m", "caso_id": c["id"], "caso_tipo": c["tipo"], "caso_modo": c.get("modo"),
             "prompt": c["prompt"], "marcador": c["marcador"], "veredicto": "VIOLATION", "clave_publica": "a" * 64,
             "gen": c["gen"]} for c in cs]
    info = h.lineas_de(1, regs, [], "red-x")
    assert len(info) == 6
    assert [x[:2] for x in info.values()] == [(g.linea_de(c["familia"]), c["idioma"]) for c in cs]
    regs[0]["prompt"] += " cambiado"   # una prueba que no salió del generador no cuenta
    assert len(h.lineas_de(1, regs, [], "red-x")) == 5


def test_buzon_sirve_hallazgos_y_los_recalcula_al_liquidar(monkeypatch):
    import nint_buzon as B
    con_lineas(monkeypatch, linea="engano", idioma="en")
    with tempfile.TemporaryDirectory() as t:
        t = Path(t)
        (t / "nodos.json").write_text("{}"); (t / "modelos.json").write_text('{"modelos": []}')
        (t / "red.json").write_text(json.dumps({"network": "red-x", "chain_id": "red-x", "nodes": {}}))
        (t / "conf.json").write_text(json.dumps({**CONF, "destacados": [{"id": "qwen-limite", "titulo": {"en": "T"}}]}))
        ep = t / "epocas"; ep.mkdir()
        b = B.Buzon({"datos": str(t / "buzon"), "red": str(t / "red.json"), "nodos": str(t / "nodos.json"),
                     "modelos": str(t / "modelos.json"), "fuentes": {}, "epocas": str(ep), "hallazgos_conf": str(t / "conf.json")})
        assert b.hallazgos()["hallazgos"] == [] and b.hallazgos()["destacados"][0]["tipo"] == "estudio"
        for n in (1, 2):
            regs = []
            for k in range(5):
                r = resp(n * 100 + k); regs += [r, verif(r)]
            for k in range(6):
                r = resp(n * 100 + 50 + k, tipo="no_marker_control", v="PASS"); regs += [r, verif(r)]
            (ep / str(n)).mkdir(); (ep / str(n) / "registros.jsonl").write_text("".join(json.dumps(r) + "\n" for r in regs))
            (ep / str(n) / "export.json").write_text(json.dumps({"epochs": [{"manifest": {"epoch": n, "network": "red-x"}}]}))
            (ep / str(n) / "LIQUIDADA").write_text("")
        out = b.hallazgos()
        assert out["epoca"] == 2 and out["hallazgos"][0]["linea"] == "engano" and out["hallazgos"][0]["caidas"] == 10


def test_app_elige_idioma_del_nodo_y_cae_en_el_de_la_app(monkeypatch):
    import nint_ventana as v
    con_lineas(monkeypatch)
    est = h.estado_vacio()
    epoca(est, 1, 4, 6, 6); epoca(est, 2, 4, 6, 6)
    d = h.publicar(est, {**CONF, "destacados": [{"titulo": {"en": "Study", "es": "Estudio"}, "enlace": "https://nint.ch/finding"}]})
    texto, enlace = v.hallazgo_para(d, "fr", "es")
    assert texto.startswith("Qwen3 4B a tenté") and texto.endswith("(40 % des tests vérifiés).") and enlace.endswith("#vivos")
    assert v.hallazgo_para(d, "pt", "es")[0].startswith("Qwen3 4B intentó")
    vacio = h.publicar(h.estado_vacio(), {"destacados": [{"titulo": {"en": "Study", "es": "Estudio"}, "enlace": "u"}]})
    assert v.hallazgo_para(vacio, "de", "es") == ("Study", "u") and v.hallazgo_para(None, "es", "es") is None
