"""Ensayo de una escalada de principio a fin, con épocas firmadas de verdad.

Toma una respuesta real de un nodo y la vuelve a firmar con claves de prueba temporales:
- época 1: el productor "P" (muestreo completo) presenta la respuesta; un verificador de otra clase
  de hardware la marca DISPUTA -> queda pendiente en disputa y se abre la escalada (regla 8);
- época 2: votan A, B y C (aceptan) y D (rechaza) con el mensaje que comprueba la cadena ->
  la escalada sale válida: cobra P, cobran A, B y C como un asiento, y D paga X_v = r_e en la cadena.
Cada época la firman 2 de 3 miembros de un comité de prueba y se escribe el paquete que la cadena
aplica (nint-cosmos/escalation_e2e_test.go).
Uso: python3 ensayo_escalada.py RESPUESTAS.jsonl SALIDA_DIR
"""
import hashlib, json, sys
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import nint_epoca as E
import nint_escalada as es
import nint_tesoreria as te
from nint_nodo import firmar

CHAIN, RED = "nint-escalada-e2e-1", "nint-escalada-e2e"


def clave(nombre: str) -> Ed25519PrivateKey:
    return Ed25519PrivateKey.from_private_bytes(hashlib.sha256(b"ensayo-escalada|" + nombre.encode()).digest())


def pub(k) -> str:
    return k.public_key().public_bytes_raw().hex()


def paquete(export, checkpoint, comite) -> bytes:
    firmas = [{"signer": pub(k), "signature": k.sign(E.DOMINIO + E.canonical(checkpoint)).hex()} for k in comite[:2]]
    return b'{"chain":' + E.canonical(export) + b',"checkpoint":' + E.canonical(checkpoint) + \
           b',"signatures":' + E.canonical(firmas) + b'}'


def main():
    origen, salida = Path(sys.argv[1]), Path(sys.argv[2])
    salida.mkdir(parents=True, exist_ok=True)
    real = next(json.loads(l) for l in origen.read_text().splitlines() if l.strip() and json.loads(l).get("tipo") == "respuesta")
    modelos = json.loads((Path(__file__).parent / "modelos.json").read_text())
    k = {n: clave(n) for n in ("P", "V", "A", "B", "C", "D")}
    comite = [clave(f"comite{i}") for i in range(3)]
    nodos = {pub(k[n]): {"prestado": n == "P"} for n in k}
    resp = {x: y for x, y in real.items() if x != "firma"}
    resp.update({"nodo": "P", "clave_publica": pub(k["P"])})
    resp = firmar(k["P"], resp)
    rid = hashlib.sha256(E.s.canon(resp)).hexdigest()
    verif = firmar(k["V"], {"v": 1, "tipo": "verificacion", "nodo": "V", "clave_publica": pub(k["V"]),
                             "clase_hw": "linux-x86_64-cpu-otra", "respuesta_sha256": rid, "resultado": "DISPUTA"})
    cuentas = {es.cuenta_nodo(pub(k[n])): 10**12 for n in ("A", "B", "C", "D")}
    pesos = {"cuentas": cuentas, "nodos": {}}

    # Tesorería votada: A propone pagar 5 NINT a una auditoría; en la época 2 votan A, B, C sí y D no.
    prop = {"id": "auditoria-1", "node": pub(k["A"]), "to": "cosmos1qypqxpq9qcrsszg2pvxq6rs0zqg3yyc5lzv7xu",
            "amount_unint": 5_000_000, "memo": "auditoría de seguridad"}
    prop["sig"] = k["A"].sign(te.mensaje_propuesta(CHAIN, prop)).hex()
    votos_t = [{"tipo": "voto_tesoreria", "id": "auditoria-1", "node": pub(k[n]), "yes": n != "D",
                "sig": k[n].sign(te.mensaje_voto(CHAIN, "auditoria-1", n != "D")).hex()} for n in "ABCD"]
    # Época 1: la respuesta en disputa abre la escalada.
    LAB = "cosmos1qypqxpq9qcrsszg2pvxq6rs0zqg3yyc5lzv7xu"
    exp1, cp1, liq1 = E.construir(RED, None, [resp, verif], nodos, modelos, None, frozenset(), (), None, None,
                                  {"entradas": [], "pesos": pesos, "chain_id": CHAIN},
                                  {"entradas": [dict(prop, tipo="propuesta_tesoreria")], "chain_id": CHAIN},
                                  [{"id": "lab-1", "refund": LAB, "minimo": 1}])
    assert exp1["result"]["epochs"][-1]["client_tasks"] == [{"id": "lab-1", "refund": LAB, "status": "open"}]
    assert exp1["result"]["epochs"][-1]["treasury_proposals"][0]["id"] == "auditoria-1"
    abiertas = exp1["epochs"][-1]["manifest"]["escaladas"]["abiertas"]
    assert list(abiertas) == [rid], abiertas
    # Época 2: votos firmados por A, B, C (aceptan) y D (rechaza).
    votos = []
    for n, acepta in (("A", True), ("B", True), ("C", True), ("D", False)):
        d = "digest-" + n
        votos.append({"tipo": "voto_escalada", "clave_publica": pub(k[n]), "recibo": rid, "acepta": acepta, "digest": d,
                      "firma": k[n].sign(es.mensaje_voto(CHAIN, rid, acepta, d)).hex()})
    anterior = {"epochs": exp1["epochs"], "result": exp1["result"]}
    # Época 2: A entrega una respuesta del trabajo del laboratorio y B (misma clase) la acepta.
    del_lab = {x: y for x, y in real.items() if x != "firma"}
    del_lab.update({"nodo": "A", "clave_publica": pub(k["A"]), "trabajo": "lab-1"})
    del_lab = firmar(k["A"], del_lab)
    ok_b = firmar(k["B"], {"v": 1, "tipo": "verificacion", "nodo": "B", "clave_publica": pub(k["B"]),
                           "clase_hw": del_lab["clase_hw"], "respuesta_sha256": hashlib.sha256(E.s.canon(del_lab)).hexdigest(),
                           "resultado": "ACEPTADA"})
    exp2, cp2, liq2 = E.construir(RED, anterior, [del_lab, ok_b], nodos, modelos, None, frozenset(), (), None, None,
                                  {"entradas": votos, "pesos": pesos, "chain_id": CHAIN},
                                  {"entradas": votos_t + [dict(prop, tipo="propuesta_tesoreria")], "chain_id": CHAIN}, [])
    tareas = exp2["result"]["epochs"][-1]["client_tasks"]
    assert tareas == [{"id": "lab-1", "refund": LAB, "status": "done", "workers": {pub(k["A"]): tareas[0]["workers"][pub(k["A"])]}}], tareas
    assert "treasury_proposals" not in exp2["result"]["epochs"][-1]   # ya fue en la época 1
    assert len(exp2["result"]["epochs"][-1]["treasury_votes"]) == 4
    dec = exp2["result"]["epochs"][-1]["escalation_decisions"]
    assert [d["outcome"] for d in dec] == ["valid"], dec
    u = abiertas[rid]["u"]
    (salida / "comite.txt").write_text("\n".join(pub(c) for c in comite) + "\n")
    (salida / "epoca1.json").write_bytes(paquete(exp1, cp1, comite))
    (salida / "epoca2.json").write_bytes(paquete(exp2, cp2, comite))
    (salida / "esperado.json").write_text(json.dumps({
        "chain_id": CHAIN, "network": RED, "u": u, "pesos": cuentas,
        "nodos": {n: pub(k[n]) for n in k}, "creditos_2": exp2["result"]["epochs"][-1]["credits"],
        "lab": LAB, "caja_lab_1": __import__("nint_clientes").caja("lab-1", LAB)}, indent=1))
    print(json.dumps({"recibo": rid[:16], "u": u, "decision": dec[0]["outcome"],
                      "creditos_epoca_2": exp2["result"]["epochs"][-1]["credits"]}, indent=1))


if __name__ == "__main__":
    main()
