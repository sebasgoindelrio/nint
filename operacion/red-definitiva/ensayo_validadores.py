"""Ensayo en un solo equipo de la red definitiva con 4 validadores (sin servidores reales).

Uso: python3 ensayo_validadores.py ruta/a/nintred [carpeta]

Hace lo mismo que el kit del validador, pero en local:
  1. `nintred identidad` en 4 carpetas (como cada servidor al crearse);
  2. red-definitiva.json con crear_red_definitiva.py (la misma lista de peers para todos, incluido él mismo);
  3. arranca los 4 y comprueba:
     - que hacen bloques y cada bloque lleva las 4 firmas;
     - que con 1 apagado la red sigue;
     - que con 2 apagados se para, y vuelve sola al encender uno;
     - que al apagar y encender los 4 sigue desde donde estaba.
Resultado del 12 dic 2026: todo OK.
"""
import datetime, json, os, shutil, signal, subprocess, sys, time, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from crear_red_definitiva import crear  # noqa: E402

N, RPC, P2P = 4, 28000, 28100


def estado(i):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{RPC + i}/block", timeout=2) as r:
            b = json.load(r)["result"]["block"]
        return int(b["header"]["height"]), sum(s["block_id_flag"] == 2 for s in b["last_commit"]["signatures"])
    except Exception:
        return None


def main():
    nintred = os.path.abspath(sys.argv[1])
    base = os.path.abspath(sys.argv[2] if len(sys.argv) > 2 else "/tmp/nint-ensayo-validadores")
    shutil.rmtree(base, ignore_errors=True)
    ids = []
    for i in range(N):
        h = f"{base}/v{i}"
        os.makedirs(h)
        d = json.loads(subprocess.check_output([nintred, "identidad", "--home", h]))
        d.update(ip="127.0.0.1", nombre=f"val{i}", firmante=os.urandom(32).hex())  # en el kit: clave del firmante automático
        ids.append(d)
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives import serialization as s
    comite = Ed25519PrivateKey.generate().public_key().public_bytes(s.Encoding.Raw, s.PublicFormat.Raw).hex()
    cuentas = {"relayer": ids[0]["cuenta_relayer"], **{f"val{i}": ids[i]["cuenta_relayer"] for i in range(N)}}
    plantilla = {"chain_id": "nint-ensayo", "network": "ensayo", "committee": [comite], "threshold": 1,
                 "nodes": {("%02d" % i) * 32: f"val{i}" for i in range(N)}, "accounts": cuentas,
                 "policy": {"treasury_bps": 700, "treasury_account": cuentas["val0"], "bridge_debt_unint": 70_000_000_000,
                            "bridge_fund_unint": 70_000_000_000, "loan_unint": 1_500_000_000, "phi_bps": 2900,
                            "open_validators": True}}
    hora = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=15)).strftime("%Y-%m-%dT%H:%M:%SZ")
    red = crear(plantilla, ids, hora)
    procs = {}

    def arrancar(i):
        # En local cada uno necesita su puerto; en los servidores todos usan 26656.
        c = dict(red, p2p_listen=f"tcp://127.0.0.1:{P2P + i}",
                 peers=[p.replace(":26656", f":{P2P + j}") for j, p in enumerate(red["peers"])])
        json.dump(c, open(f"{base}/red{i}.json", "w"))
        procs[i] = subprocess.Popen([nintred, "run", "--home", f"{base}/v{i}", "--config", f"{base}/red{i}.json",
                                     "--rpc-port", str(RPC + i)], stdout=open(f"{base}/log{i}.txt", "a"), stderr=subprocess.STDOUT)

    def parar(i):
        procs[i].send_signal(signal.SIGTERM)
        procs[i].wait(30)

    def altura(i=0, espera=0):
        time.sleep(espera)
        e = estado(i)
        return e[0] if e else None

    fallos = []

    def comprobar(nombre, ok):
        print(("OK   " if ok else "MAL  ") + nombre, flush=True)
        if not ok:
            fallos.append(nombre)

    try:
        for i in range(N):
            arrancar(i)
        time.sleep(45)
        e = [estado(i) for i in range(N)]
        comprobar("los 4 hacen bloques", all(x and x[0] > 3 for x in e))
        comprobar("cada bloque lleva las 4 firmas", estado(0) and estado(0)[1] == N)
        parar(3)
        h = altura(0, 5)
        comprobar("con 1 apagado la red sigue", (altura(0, 20) or 0) > (h or 0))
        parar(2)
        time.sleep(15)
        h = altura(0)
        comprobar("con 2 apagados la red se para", altura(0, 20) == h)
        arrancar(3)
        comprobar("al encender uno vuelve sola", (altura(0, 40) or 0) > (h or 0))
        arrancar(2)
        time.sleep(20)
        for i in range(N):
            parar(i)
        for i in range(N):
            arrancar(i)
        time.sleep(30)
        e = [estado(i) for i in range(N)]
        comprobar("apagar y encender los 4: sigue desde donde estaba", all(x and x[0] > 20 for x in e))
    finally:
        for p in procs.values():
            if p.poll() is None:
                p.send_signal(signal.SIGTERM)
    sys.exit(1 if fallos else 0)


if __name__ == "__main__":
    main()
