"""Reclamo v2 (código de la app), delegación del voto, votaciones y número de fundador en el buzón."""
import json, tempfile, time, unittest
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import nint_buzon as B
import nint_epoca as E
import nint_reclamo as R
import nint_tesoreria as te
from nint_nodo import publica

CHAIN = "nint-nodos-test"
CUENTA = "cosmos1r7thtz9lxke9v90kcxark2acptc50deav4cprh"


def clave(i):
    return Ed25519PrivateKey.from_private_bytes(bytes([i + 1]) * 32)


class Reclamo2(unittest.TestCase):
    def test_codigo_y_validez(self):
        k = clave(0)
        c = R.codigo_reclamo(k, CHAIN)
        self.assertTrue(c.startswith("NINT1-")) ; self.assertEqual(len(c), 177)
        self.assertEqual(c, R.codigo_reclamo(k, CHAIN))   # determinista
        r = R.reclamo_para_cuenta(c[:40] + "\n " + c[40:], CUENTA, CHAIN)
        self.assertEqual(r["nodo"], publica(k))
        self.assertTrue(E.reclamo_valido(r, CHAIN))
        self.assertFalse(E.reclamo_valido(dict(r, cuenta="cosmos1qqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqnrql8a"), CHAIN))
        self.assertFalse(E.reclamo_valido(r, "otra-cadena"))
        otro = R.reclamo_para_cuenta(R.codigo_reclamo(clave(1), CHAIN), CUENTA, CHAIN)
        self.assertFalse(E.reclamo_valido(dict(r, permiso=otro["permiso"]), CHAIN))
        base = {publica(k): {"prestado": True}}
        nodos, ok = E.aplicar_reclamos(base, [r], CHAIN)
        self.assertEqual(nodos[publica(k)]["cuenta"], CUENTA)
        self.assertEqual(set(ok[0]), set(E.CAMPOS_RECLAMO["reclamo2"]))
        with self.assertRaises(ValueError):
            R.abrir_codigo("NINT1-abc")


class Buzon(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); d = Path(self.tmp.name)
        self.k = [clave(i) for i in range(5)]
        self.pub = [publica(x) for x in self.k]
        (d / "red.json").write_text(json.dumps({"network": "t", "chain_id": CHAIN, "nodes": {self.pub[1]: "mac", self.pub[0]: "servidor"}}))
        (d / "nodos.json").write_text(json.dumps({p: {} for p in self.pub}))
        (d / "modelos.json").write_text(json.dumps({"modelos": []}))
        ep = d / "epocas"
        for n, lista, altas in ((1, self.pub[:2], []), (2, self.pub[:4], [(3, "2026-12-01T10"), (2, "2026-12-01T11")])):
            e = ep / str(n); e.mkdir(parents=True)
            (e / "nodos.json").write_text(json.dumps({p: {} for p in lista}))
            (e / "altas.jsonl").write_text("".join(json.dumps({"clave_publica": self.pub[i], "hora": h}) + "\n" for i, h in altas))
            (e / "LIQUIDADA").write_text("")
        self.d = d
        self.res = [{"epoch": 1}, {"epoch": 2, "treasury_proposals": [{"id": "g1", "node": self.pub[0], "generator": "ia-2",
                    "generator_hash": "0" * 64, "memo": "atacante nuevo", "to": "", "amount_unint": 0}]}]
        self.escribir_export()
        self.b = B.Buzon({"red": str(d / "red.json"), "nodos": str(d / "nodos.json"), "modelos": str(d / "modelos.json"),
                          "datos": str(d / "datos"), "epocas": str(ep)})

    def escribir_export(self):
        (self.d / "epocas" / "2" / "export.json").write_text(json.dumps({"epochs": [{}, {}], "result": {"epochs": self.res}}))

    def tearDown(self):
        self.tmp.cleanup()

    def test_orden_fundador(self):
        o = [self.b.estado_alta(p) for p in self.pub]
        self.assertEqual([x.get("orden") for x in o], [2, 1, 4, 3, 5])   # génesis por red.json, luego por hora del alta
        self.assertEqual(o[0]["total"], 5)
        self.assertEqual(o[0]["invitados"], 0)
        (self.d / "nodos.json").write_text(json.dumps({p: ({"invitado_por": self.pub[0]} if i in (2, 3) else {}) for i, p in enumerate(self.pub)}))
        self.assertEqual(self.b.estado_alta(self.pub[0])["invitados"], 2)
        (self.d / "nodos.json").write_text(json.dumps({p: ({"invitado_por": self.pub[0]} if i in (2, 3) else
                                                           {"invitado_por": self.pub[2]} if i == 4 else {}) for i, p in enumerate(self.pub)}))
        c, inv = self.b.invitados(self.pub[0])
        self.assertEqual((c, inv["total"], inv["segundo_nivel"], len(inv["entradas"])), (200, 2, 1, 2))
        self.assertTrue(inv["entradas"][0]["hora"].endswith(":00:00Z"))
        self.assertEqual([e["trabajando"] for e in inv["entradas"]], [False, False])   # aún no recibieron nada
        self.assertIsNone(inv["entradas"][0]["ultima_vez"])
        self.res[1]["credits"] = {self.pub[3]: 500, self.pub[1]: 9}   # el invitado 3 (entró antes) trabajó en la época 2
        self.escribir_export()
        inv = self.b.invitados(self.pub[0])[1]
        self.assertEqual([e["trabajando"] for e in inv["entradas"]], [False, True])   # el 2 entró a las 11, el 3 a las 10
        self.assertTrue(inv["entradas"][1]["ultima_vez"].endswith(":00:00Z"))
        self.assertNotIn(self.pub[3], json.dumps(inv))   # nunca se dan claves
        ids = [e["id"] for e in inv["entradas"]]
        self.assertEqual(len(set(ids)), 2)
        self.assertEqual(ids, [e["id"] for e in self.b.invitados(self.pub[0])[1]["entradas"]])   # fijos entre visitas
        self.assertEqual(self.b.invitados("ab" * 32)[0], 404)
        self.assertEqual(self.b.estado_alta("ab" * 32)["estado"], "desconocida")
        self.assertEqual(self.b.red()["nuevos_7d"], 2)   # los 2 admitidos en la época 2 (no los del génesis)
        import os
        os.utime(self.d / "epocas" / "2" / "LIQUIDADA", (0, time.time() - 8 * 86400))
        self.b._orden = None
        self.assertEqual(self.b.red()["nuevos_7d"], 0)

    def test_reclamo2_en_buzon(self):
        r = R.reclamo_para_cuenta(R.codigo_reclamo(self.k[2], CHAIN), CUENTA, CHAIN)
        self.assertEqual(self.b.reclamo(r), (200, {"estado": "pendiente"}))
        self.assertEqual(self.b.estado_reclamo(self.pub[2])["estado"], "pendiente")
        self.assertEqual(self.b.reclamo(dict(r, cuenta="cosmos1qqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqnrql8a"))[0], 400)

    def delegar(self, i, j, hora):
        dl = self.pub[j] if j is not None else ""
        return {"tipo": "delegacion", "node": self.pub[i], "delegado": dl, "hora": hora,
                "sig": self.k[i].sign(te.mensaje_delegacion(CHAIN, self.pub[i], dl, hora)).hex()}

    def votar(self, i, si):
        return {"tipo": "voto_tesoreria", "id": "g1", "node": self.pub[i], "yes": si,
                "sig": self.k[i].sign(te.mensaje_voto(CHAIN, "g1", si)).hex()}

    def test_delegacion_y_votaciones(self):
        h = int(time.time())
        self.assertEqual(self.b.delegacion(self.delegar(3, 0, h))[0], 200)
        self.assertEqual(self.b.delegacion(self.delegar(3, 0, h))[0], 409)          # misma hora
        self.assertEqual(self.b.delegacion(self.delegar(3, 0, h - 90000))[0], 400)   # hora lejana
        malo = self.delegar(4, 0, h); malo["delegado"] = self.pub[1]
        self.assertEqual(self.b.delegacion(malo)[0], 400)
        self.assertEqual(self.b.estado_delegacion(self.pub[3]), {"estado": "pendiente", "delegado": self.pub[0]})
        # El preparador la reenvía a la cadena; una vez liquidada queda "hecho" y no se repite.
        ent = B.leer_json  # noqa
        entradas = [json.loads(f.read_text()) for f in (self.d / "datos" / "tesoreria").glob("*.json")]
        dl = te.delegaciones_para_la_epoca(entradas, CHAIN, self.res)
        self.assertEqual([x["node"] for x in dl], [self.pub[3]])
        self.res.append({"epoch": 3, "delegations": dl, "treasury_votes": [
            {k: v[k] for k in ("id", "node", "yes", "sig")} for v in (self.votar(0, True), self.votar(1, False))]})
        self.escribir_export()
        self.assertEqual(te.delegaciones_para_la_epoca(entradas, CHAIN, self.res), [])
        self.assertEqual(self.b.estado_delegacion(self.pub[3])["estado"], "hecho")
        # Votaciones: 5 nodos con 1 voto cada uno (sin pesos de la cadena: aproximado). Tope 21 % = 1.
        v = self.b.votaciones(self.pub[3])
        self.assertFalse(v["exacto"]) ; self.assertEqual(v["mi_delegado"], self.pub[0])
        g = v["votaciones"][0]
        self.assertEqual((g["tipo"], g["mi_voto"], g["via_delegado"], g["si_pct"], g["no_pct"]), ("generador", True, True, 40.0, 20.0))
        self.assertIn("generador", g["titulo_es"])
        # Voto directo que acaba de llegar: manda sobre la delegación.
        self.assertEqual(self.b.tesoreria(self.votar(3, False))[0], 200)
        g = self.b.votaciones(self.pub[3])["votaciones"][0]
        self.assertEqual((g["mi_voto"], g["via_delegado"], g["si_pct"], g["no_pct"]), (False, False, 20.0, 40.0))


if __name__ == "__main__":
    unittest.main()


class Comite(unittest.TestCase):
    def test_cambio_de_comite_una_vez(self):
        cu = {"committee": ["a" * 64, "b" * 64, "c" * 64], "threshold": 2}
        modelos = {"modelos": []}
        e1, _, _ = E.construir("t", None, [], {}, modelos, comite=cu)
        self.assertEqual(e1["result"]["epochs"][-1]["committee_update"], cu)
        e2, _, _ = E.construir("t", {"epochs": e1["epochs"], "result": e1["result"]}, [], {}, modelos, comite=cu)
        self.assertNotIn("committee_update", e2["result"]["epochs"][-1])
        for malo in ({"committee": ["a" * 64], "threshold": 2}, {"committee": ["a" * 64, "a" * 64], "threshold": 2},
                     {"committee": ["x"] * 2, "threshold": 2}, dict(cu, threshold=1)):
            with self.assertRaises(ValueError):
                E.construir("t", None, [], {}, modelos, comite=malo)


class Saldo(unittest.TestCase):
    def test_cuenta_derivada_igual_que_la_cadena(self):
        # NodeAccount("ab"*32) calculada con la cadena Go
        self.assertEqual(B.cuenta_de_nodo("ab" * 32), "cosmos1k27wch73vlv5rpynmy3akwz2prhsckc7dtpeng")
        self.assertEqual(B.bech32("cosmos", B.bech32_bytes(CUENTA)), CUENTA)
