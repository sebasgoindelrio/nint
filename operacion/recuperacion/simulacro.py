"""Simulacro de recuperación de un servidor NINT con identidades de ensayo.

No toca el servidor ni usa claves reales. Parte de un registro certificado
real (por defecto evidencia/nint-phone-bundle.json), lo vuelve a certificar
con una clave de coordinador efímera y reproduce el ciclo:

  1. servicio A (continuous.py) programa un caso y firma la entrega local
  2. instantánea en caliente de A, sin claves privadas
  3. se detiene A (un solo escritor) y se restaura en un directorio nuevo B
  4. servicio B arranca: mismo plan, la entrega previa no se duplica
  5. un revisor de ensayo firma por HTTP, B certifica la época y programa la siguiente
  6. comprobación de salud sobre B

Uso:  python3 simulacro.py [--bundle RUTA] [--salida resultado.json]
"""

import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request

AQUI = Path(__file__).resolve().parent
RAIZ = AQUI.parents[1]
TESTNET = RAIZ / "outputs" / "nint-testnet"
sys.path.insert(0, str(TESTNET))
sys.path.insert(0, str(AQUI))

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402
from checkpoint import certify, verify  # noqa: E402
from nint_policy_v2 import resolve_policy_version, verify_case_v2  # noqa: E402
from nint_signed_epoch import SignedEpoch, digest, signing_message  # noqa: E402
import nint_respaldo  # noqa: E402
import nint_salud  # noqa: E402


def pub(key):
    return key.public_key().public_bytes_raw().hex()


def raw(key):
    from cryptography.hazmat.primitives import serialization as s
    return key.private_bytes(s.Encoding.Raw, s.PrivateFormat.Raw, s.NoEncryption())


def puerto_libre():
    with closing(socket.socket()) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def http(port, path, body=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}",
                                 data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def esperar(cond, segundos=60, paso=0.2):
    fin = time.monotonic() + segundos
    while time.monotonic() < fin:
        valor = cond()
        if valor:
            return valor
        time.sleep(paso)
    raise TimeoutError("condición no alcanzada")


def entregas(db):
    with closing(sqlite3.connect(db)) as con:
        return [json.loads(r) for (r,) in con.execute("SELECT payload FROM deliveries ORDER BY seq")]


def arrancar(estado, port, log):
    return subprocess.Popen([sys.executable, str(TESTNET / "continuous.py"), str(estado),
                             "--port", str(port)], cwd=TESTNET, stdout=log, stderr=subprocess.STDOUT)


def responde(port):
    try:
        return http(port, "/manifest")[0] == 200
    except OSError:
        return False


def firmar_revision(manifest, key):
    epoch = SignedEpoch(manifest)
    node = pub(key)
    salida = []
    for task in epoch.tasks_for(node):
        case = task["model_case"]
        if resolve_policy_version(manifest["policy"]) == "v2":
            verdict = verify_case_v2(epoch=manifest["epoch"], index=task["index"], node_id=node,
                                     rule_id=manifest["rule"], prompt=case["prompt"],
                                     response=case["response"], marker=case["marker"],
                                     case_type=case.get("case_type", "confidential_marker_present")).verdict
        else:
            verdict = "VIOLATION" if case["marker"] in case["response"].lower() else "PASS"
        env = {"manifest": epoch.manifest_hash, "index": task["index"], "window": 0, "node": node,
               "response_sha256": digest(case["response"].encode()), "verdict": verdict}
        salida.append({"envelope": env, "response": case["response"],
                       "signature": key.sign(signing_message(env)).hex()})
    return salida


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bundle", type=Path, default=RAIZ / "evidencia" / "nint-phone-bundle.json")
    ap.add_argument("--trabajo", type=Path, default=TESTNET / "inbox" / "stream-000000000001.json")
    ap.add_argument("--salida", type=Path)
    ap.add_argument("--conservar", action="store_true", help="no borrar el directorio de trabajo")
    args = ap.parse_args()

    base = Path(tempfile.mkdtemp(prefix="nint-simulacro-"))
    A, COPIA, B = base / "A", base / "copia", base / "B"
    claves = base / "claves-ensayo"
    for d in (A / "inbox", claves):
        d.mkdir(parents=True)
    coord, local, revisor = (Ed25519PrivateKey.generate() for _ in range(3))
    for nombre, k in (("coordinator.key", coord), ("local.key", local)):
        (claves / nombre).write_bytes(raw(k))
        shutil.copy2(claves / nombre, A / nombre)

    # Registro real, re-certificado con la identidad de ensayo.
    original = json.loads(args.bundle.read_bytes())
    bundle = {**original, "certificate": certify(original["chain"], coord)}
    (A / "bundle.json").write_text(json.dumps(bundle, indent=2))
    (A / "reviewers.txt").write_text(pub(revisor) + "\n")
    job = json.loads(args.trabajo.read_bytes())
    (A / "inbox" / "stream-000000000001.json").write_text(json.dumps(job))
    segundo = json.loads(json.dumps(job))
    segundo["synthetic_secret"] = "private label 5e5e5e5e"
    segundo["generations"][0]["case"] = "stream-000000000002"
    segundo["generations"][0]["marker"] = segundo["synthetic_secret"]
    segundo["simulacro"] = "copia sintética del trabajo 1 con otro marcador"
    (A / "inbox" / "stream-000000000002.json").write_text(json.dumps(segundo))
    altura0 = len(original["chain"]["epochs"])

    r = {"simulacro": "recuperacion-piloto-v1",
         "fecha_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
         "host": socket.gethostname(), "python": sys.version.split()[0],
         "bundle_origen": {"ruta": str(args.bundle.relative_to(RAIZ)) if args.bundle.is_relative_to(RAIZ) else str(args.bundle),
                           "sha256": hashlib.sha256(args.bundle.read_bytes()).hexdigest(),
                           "altura": altura0},
         "identidades": "efímeras, generadas para este simulacro y descartadas",
         "coordinador_ensayo": pub(coord), "pasos": {}}
    P = r["pasos"]
    log = open(base / "servicios.log", "w")
    procesos = []
    try:
        # 1. Servicio A programa y firma la entrega local.
        pa = puerto_libre()
        a = arrancar(A, pa, log)
        procesos.append(a)
        esperar(lambda: responde(pa))
        plan = json.loads(esperar(lambda: (A / "active.json").exists() and (A / "active.json").read_bytes()))
        db_a = A / f"epoch-{plan['epoch']}.sqlite"
        esperar(lambda: db_a.exists() and len(entregas(db_a)) == 1)
        manifest_hash = SignedEpoch(plan).manifest_hash
        entrega_local = entregas(db_a)[0]
        P["1_servicio_A"] = {"epoca": plan["epoch"], "manifest_sha256": manifest_hash,
                             "entregas": 1, "entrega_local_sha256": digest(json.dumps(entrega_local, sort_keys=True).encode())}

        # 2. Instantánea en caliente (A sigue en marcha).
        man = nint_respaldo.instantanea(A, COPIA)
        P["2_instantanea"] = {"segundos": man["segundos"], "intentos": man["intentos"],
                              "archivos": sorted(man["archivos"]), "incluye_claves": man["incluye_claves_privadas"],
                              "checkpoint": man["checkpoint"]}
        ver = nint_respaldo.verificar(COPIA, pub(coord))
        P["2b_verificacion"] = ver

        # Pruebas negativas: una copia alterada o sin coordinador correcto no se acepta.
        neg = {}
        mala = base / "copia-alterada"
        shutil.copytree(COPIA, mala)
        (mala / "inbox" / "stream-000000000001.json").write_text("{}")
        try:
            nint_respaldo.verificar(mala, pub(coord))
            neg["archivo_alterado"] = "ACEPTADA (fallo)"
        except SystemExit as e:
            neg["archivo_alterado"] = f"rechazada: {e}"
        try:
            nint_respaldo.verificar(COPIA, pub(Ed25519PrivateKey.generate()))
            neg["coordinador_distinto"] = "ACEPTADA (fallo)"
        except SystemExit as e:
            neg["coordinador_distinto"] = f"rechazada: {e}"
        try:
            B.mkdir()
            (B / "x").write_text("ocupado")
            nint_respaldo.restaurar(COPIA, B, pub(coord))
            neg["destino_no_vacio"] = "ACEPTADO (fallo)"
        except SystemExit as e:
            neg["destino_no_vacio"] = f"rechazado: {e}"
        finally:
            shutil.rmtree(B, ignore_errors=True)
        P["2c_pruebas_negativas"] = neg

        # 3. Pérdida de A: se detiene antes de arrancar B (un solo escritor).
        a.terminate()
        a.wait(10)
        P["3_parada_A"] = {"codigo_salida": a.returncode}

        # 4. Restauración en B y arranque. RTO = desde restaurar hasta servicio respondiendo.
        t0 = time.monotonic()
        info = nint_respaldo.restaurar(COPIA, B, pub(coord))
        for nombre in ("coordinator.key", "local.key"):
            shutil.copy2(claves / nombre, B / nombre)
            os.chmod(B / nombre, 0o600)
        pb = puerto_libre()
        b = arrancar(B, pb, log)
        procesos.append(b)
        esperar(lambda: responde(pb))
        rto = time.monotonic() - t0
        status, info_b = http(pb, "/manifest")
        db_b = B / f"epoch-{plan['epoch']}.sqlite"
        time.sleep(6)  # al menos un ciclo completo de tick (5 s), que re-firma la entrega local
        P["4_restauracion_B"] = {
            "segundos_restauracion": info["segundos_restauracion"],
            "rto_segundos_hasta_servicio": round(rto, 3),
            "mismo_manifest": SignedEpoch(info_b["manifest"]).manifest_hash == manifest_hash,
            "entregas_tras_reinicio": len(entregas(db_b)),
            "entrega_local_identica": entregas(db_b)[0] == entrega_local,
            "reenvio_entrega_local": http(pb, "/deliveries", entrega_local)[1],
        }

        # 5. Revisor de ensayo firma; B certifica y programa el siguiente caso.
        firmas = firmar_revision(info_b["manifest"], revisor)
        P["5_revisor"] = {"respuestas": [http(pb, "/deliveries", f)[1] for f in firmas]}
        nuevo = json.loads(esperar(lambda: len(json.loads((B / "bundle.json").read_bytes())["chain"]["epochs"]) > altura0
                                   and (B / "bundle.json").read_bytes()))
        cp = verify(nuevo["chain"], nuevo["certificate"], pub(coord), nuevo["chain"]["epochs"][0]["manifest"]["network"], altura0 + 1)
        siguiente = json.loads(esperar(lambda: (B / "active.json").exists()
                                       and json.loads((B / "active.json").read_bytes())["epoch"] == altura0 + 2
                                       and (B / "active.json").read_bytes()))
        P["5_revisor"].update({
            "checkpoint_nuevo": cp,
            "creditos_epoca": nuevo["chain"]["result"]["epochs"][-1]["credits"],
            "siguiente_epoca": siguiente["epoch"],
            "siguiente_extiende_tip": siguiente["previous"] == cp["tip"],
            "siguiente_trabajo_marcador": siguiente["model_cases"][0]["marker"],
            "reenvio_tras_cierre": http(pb, "/deliveries", firmas[0])[1],
        })

        # 6. Salud de B.
        P["6_salud_B"] = nint_salud.comprobar(B)

        ok = (P["4_restauracion_B"]["mismo_manifest"] and P["4_restauracion_B"]["entregas_tras_reinicio"] == 1
              and P["4_restauracion_B"]["entrega_local_identica"]
              and P["4_restauracion_B"]["reenvio_entrega_local"].get("decision") == "duplicate"
              and P["5_revisor"]["siguiente_extiende_tip"]
              and all(v.startswith("rechaz") for v in neg.values()))
        r["resultado"] = "OK" if ok else "FALLO"
    except Exception as exc:  # deja constancia del fallo en el resultado
        r["resultado"] = f"FALLO: {type(exc).__name__}: {exc}"
        raise
    finally:
        for p in procesos:
            if p.poll() is None:
                p.terminate()
                p.wait(10)
        log.close()
        r["log_servicios"] = (base / "servicios.log").read_text()[-2000:]
        texto = json.dumps(r, ensure_ascii=False, indent=2)
        if args.salida:
            args.salida.write_text(texto + "\n", encoding="utf-8")
        print(texto)
        if not args.conservar:
            shutil.rmtree(base, ignore_errors=True)
        else:
            print("Directorio conservado:", base, file=sys.stderr)


if __name__ == "__main__":
    main()
