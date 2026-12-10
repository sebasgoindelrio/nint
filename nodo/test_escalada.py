"""Pruebas de las escaladas del preparador (nint_escalada.procesar) y vector para la cadena.
Uso: python3 test_escalada.py [--vector salida.json]"""
import json, sys, unittest

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import nint_escalada as es

CHAIN = "nint-escalada-test"
CLAVES = [Ed25519PrivateKey.from_private_bytes(bytes([i + 1]) + bytes(31)) for i in range(5)]
NODOS = [k.public_key().public_bytes_raw().hex() for k in CLAVES]
PROD = NODOS[4]
PESOS = {"cuentas": {es.cuenta_nodo(n): 100 for n in NODOS}, "nodos": {}}


def voto(i, recibo, acepta):
    d = "digest-" + NODOS[i][:8]
    return {"tipo": "voto_escalada", "clave_publica": NODOS[i], "recibo": recibo, "acepta": acepta, "digest": d,
            "firma": es.firmar(CLAVES[i], es.mensaje_voto(CHAIN, recibo, acepta, d))}


def pedido(i, recibo, r_e):
    return {"tipo": "pedido_escalada", "clave_publica": NODOS[i], "recibo": recibo, "r_e": r_e,
            "firma": es.firmar(CLAVES[i], es.mensaje_pedido(CHAIN, recibo, r_e))}


def escenario():
    detalle = {"r1": {"autor": PROD, "u": 10, "completo": False, "decision": "pendiente", "disputa": True},
               "r2": {"autor": PROD, "u": 7, "completo": True, "decision": "valida", "disputa": False},
               "r3": {"autor": PROD, "u": 5, "completo": False, "decision": "valida", "disputa": False}}
    malo = pedido(1, "r3", 5)
    malo["firma"] = pedido(2, "r3", 5)["firma"]
    e10 = es.procesar(10, None, detalle, [pedido(0, "r2", 7), malo, pedido(1, "r3", 4)], PESOS, CHAIN, None, lambda d: d["u"])
    votos = [voto(0, "r1", True), voto(1, "r1", True), voto(2, "r1", True), voto(3, "r1", False),
             voto(1, "r2", False), voto(2, "r2", False), voto(3, "r2", False), voto(4, "r2", True)]
    e11 = es.procesar(11, e10["abiertas"], {}, votos, PESOS, CHAIN, None, lambda d: d["u"])
    return e10, e11


class Escaladas(unittest.TestCase):
    def test_flujo(self):
        e10, e11 = escenario()
        self.assertEqual(sorted(e10["abiertas"]), ["r1", "r2"])           # r3: pedido falso o r_e distinto
        self.assertEqual(e10["escaladas"], {"r1", "r2"})
        self.assertEqual([r["receipt"] for r in e10["requests"]], ["r2"])
        self.assertEqual(e10["decisions"], [])                              # se vota en las épocas siguientes
        self.assertEqual(e11["abiertas"], {})
        out = {d["receipt"]: d["outcome"] for d in e11["decisions"]}
        self.assertEqual(out, {"r1": "valid", "r2": "false"})
        # r1 válido: productor 10, y cobran los que aceptaron (0,1,2); r2 falso: cobran 1,2,3 (7 cada uno)
        self.assertEqual(e11["creditos"], {PROD: 10, NODOS[0]: 10, NODOS[1]: 17, NODOS[2]: 17, NODOS[3]: 7})
        self.assertEqual(e11["faltas"], [(PROD, 7, True)])

    def test_pendiente_y_anulada(self):
        detalle = {"r9": {"autor": PROD, "u": 3, "completo": False, "decision": "pendiente", "disputa": True}}
        e = es.procesar(1, None, detalle, [], PESOS, CHAIN, None, lambda d: d["u"])
        for n in (2, 3):
            e = es.procesar(n, e["abiertas"], {}, [voto(0, "r9", True)], PESOS, CHAIN, None, lambda d: d["u"])
            self.assertEqual(e["decisions"][0]["outcome"], "pending")
        e = es.procesar(4, e["abiertas"], {}, [], PESOS, CHAIN, None, lambda d: d["u"])
        self.assertEqual(e["decisions"][0]["outcome"], "annulled")
        self.assertEqual((e["creditos"], e["faltas"], e["abiertas"]), ({}, [], {}))

    def test_doble_voto_y_productor(self):
        detalle = {"r5": {"autor": PROD, "u": 3, "completo": False, "decision": "pendiente", "disputa": True}}
        e = es.procesar(1, None, detalle, [], PESOS, CHAIN, None, lambda d: d["u"])
        votos = [voto(0, "r5", True), voto(0, "r5", False), voto(1, "r5", True), voto(2, "r5", True), voto(4, "r5", True)]
        e = es.procesar(2, e["abiertas"], {}, votos, PESOS, CHAIN, None, lambda d: d["u"])
        self.assertEqual(e["decisions"][0]["outcome"], "pending")   # cuentan 1 y 2: faltan votantes


class MismoDueno(unittest.TestCase):
    """10 dic (Grok, punto 14): el comité ya cuenta por cuenta de cobro, igual que la cadena
    (escalations.go: voters/tally con rewardAccount). Un nodo con la misma cuenta que el productor no vota,
    y varios nodos de una misma cuenta valen como un solo miembro."""
    CUENTA_A, CUENTA_B = "aa" * 20, "bb" * 20

    def pesos(self, nodos):
        cuentas = {es.cuenta_nodo(n): 100 for n in NODOS if n not in nodos}
        cuentas.update({c: 100 for c in set(nodos.values())})
        return {"cuentas": cuentas, "nodos": nodos}

    def abrir(self, pesos, recibo="r7"):
        detalle = {recibo: {"autor": PROD, "u": 4, "completo": False, "decision": "pendiente", "disputa": True}}
        return es.procesar(1, None, detalle, [], pesos, CHAIN, None, lambda d: d["u"])

    def test_misma_cuenta_que_el_productor_no_vota(self):
        p = self.pesos({PROD: self.CUENTA_A, NODOS[0]: self.CUENTA_A})
        e = self.abrir(p)
        votos = [voto(0, "r7", True), voto(1, "r7", True), voto(2, "r7", True)]
        e = es.procesar(2, e["abiertas"], {}, votos, p, CHAIN, None, lambda d: d["u"])
        self.assertNotIn(self.CUENTA_A, e["abiertas"]["r7"]["pesos"])   # fuera del comité
        self.assertEqual(e["decisions"][0]["outcome"], "pending")       # solo cuentan 1 y 2
        e = es.procesar(3, e["abiertas"], {}, votos + [voto(3, "r7", True)], p, CHAIN, None, lambda d: d["u"])
        self.assertEqual(e["decisions"][0]["outcome"], "valid")
        self.assertNotIn(NODOS[0], e["creditos"])                       # y no cobra por votar

    def test_dos_nodos_misma_cuenta_un_solo_miembro(self):
        p = self.pesos({NODOS[1]: self.CUENTA_B, NODOS[2]: self.CUENTA_B})
        e = self.abrir(p)
        votos = [voto(0, "r7", True), voto(1, "r7", True), voto(2, "r7", True)]
        e = es.procesar(2, e["abiertas"], {}, votos, p, CHAIN, None, lambda d: d["u"])
        self.assertEqual(e["decisions"][0]["outcome"], "pending")       # 2 cuentas votantes, no 3
        e = es.procesar(3, e["abiertas"], {}, votos + [voto(3, "r7", True)], p, CHAIN, None, lambda d: d["u"])
        self.assertEqual(e["decisions"][0]["outcome"], "valid")
        pagos = [n for n in (NODOS[1], NODOS[2]) if n in e["creditos"]]
        self.assertEqual(len(pagos), 1)                                  # la cuenta cobra un asiento, no dos


if __name__ == "__main__":
    if "--vector" in sys.argv:
        e10, e11 = escenario()
        out = sys.argv[sys.argv.index("--vector") + 1]
        json.dump({"chain_id": CHAIN, "pesos": PESOS, "nodos": NODOS, "requests": e10["requests"],
                   "decisions": e11["decisions"]}, open(out, "w"), indent=1)
        print("vector escrito en", out)
    else:
        unittest.main()
