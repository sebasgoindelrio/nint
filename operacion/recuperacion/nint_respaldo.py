"""Copia de seguridad y restauración verificada del estado de un servidor NINT.

Estado esperado (como en /var/lib/nint):
  bundle.json            cierre certificado publicado (reemplazo atómico)
  active.json            plan de la época abierta, si existe
  epoch-N.sqlite         diario de la época abierta (y de épocas anteriores)
  reviewers.txt          claves públicas habilitadas
  inbox/*.json           cola de trabajos (renombrado atómico)
  coordinator.key, local.key   claves privadas: NO se copian salvo --con-claves

Órdenes:
  instantanea ESTADO DESTINO    corte consistente sin detener el servicio
  verificar   COPIA             integridad, certificado, diario y próximo caso
  restaurar   COPIA DESTINO     restaura en un directorio nuevo y verifica

Solo usa la biblioteca estándar y los módulos de nint-testnet (cryptography).
"""

import argparse
from contextlib import closing
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import sys
import time

FORMATO = "nint-respaldo-v1"
CLAVES = ("coordinator.key", "local.key")


def _testnet_dir():
    aqui = Path(__file__).resolve()
    for candidato in (aqui.parents[2] / "outputs" / "nint-testnet", Path("/opt/nint")):
        if (candidato / "continuous.py").is_file():
            return candidato
    raise SystemExit("No encuentro nint-testnet; usa --testnet RUTA")


def cargar_testnet(ruta=None):
    ruta = Path(ruta) if ruta else _testnet_dir()
    if str(ruta) not in sys.path:
        sys.path.insert(0, str(ruta))


def sha256_archivo(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for bloque in iter(lambda: f.read(1 << 20), b""):
            h.update(bloque)
    return h.hexdigest()


def escribir_json(path, valor):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(valor, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    with open(tmp, "rb") as f:
        os.fsync(f.fileno())
    tmp.replace(path)


def _copiar_sqlite(origen, destino):
    # La API de backup de SQLite da una imagen consistente aunque el
    # coordinador esté escribiendo en ese momento.
    with closing(sqlite3.connect(f"file:{origen}?mode=ro", uri=True, timeout=10)) as src, \
            closing(sqlite3.connect(destino)) as dst:
        src.backup(dst)


def _leer_bytes_estables(path):
    return path.read_bytes() if path.exists() else None


def instantanea(estado, destino, con_claves=False, intentos=5):
    estado, destino = Path(estado), Path(destino)
    if not (estado / "bundle.json").is_file():
        raise SystemExit(f"{estado} no contiene bundle.json")
    if destino.exists() and any(destino.iterdir()):
        raise SystemExit(f"{destino} ya existe y no está vacío")
    inicio = time.monotonic()
    for intento in range(1, intentos + 1):
        tmp = destino.with_name(destino.name + ".parcial")
        shutil.rmtree(tmp, ignore_errors=True)
        (tmp / "inbox").mkdir(parents=True)
        bundle_antes = _leer_bytes_estables(estado / "bundle.json")
        plan_antes = _leer_bytes_estables(estado / "active.json")
        # El generador escribe la cola bajo este cerrojo; lo tomamos un
        # instante para que la cola copiada sea un prefijo coherente.
        lock_cola = estado / "inbox" / ".generator.lock"
        with (open(lock_cola, "a") if lock_cola.parent.is_dir() else open(os.devnull)) as lock:
            if lock_cola.parent.is_dir():
                fcntl.flock(lock, fcntl.LOCK_EX)
            for job in sorted((estado / "inbox").glob("*.json")):
                shutil.copy2(job, tmp / "inbox" / job.name)
        for db in sorted(estado.glob("epoch-*.sqlite")):
            _copiar_sqlite(db, tmp / db.name)
        for nombre in ("reviewers.txt",):
            if (estado / nombre).exists():
                shutil.copy2(estado / nombre, tmp / nombre)
        bundle_despues = _leer_bytes_estables(estado / "bundle.json")
        plan_despues = _leer_bytes_estables(estado / "active.json")
        if bundle_antes == bundle_despues and plan_antes == plan_despues:
            break
        # Una época se cerró mientras copiábamos: repetir.
        shutil.rmtree(tmp)
    else:
        raise SystemExit("El estado cambió en cada intento; reintenta más tarde")
    (tmp / "bundle.json").write_bytes(bundle_antes)
    if plan_antes is not None:
        (tmp / "active.json").write_bytes(plan_antes)
    if con_claves:
        for nombre in CLAVES:
            if (estado / nombre).exists():
                shutil.copy2(estado / nombre, tmp / nombre)
                os.chmod(tmp / nombre, 0o600)
    bundle = json.loads(bundle_antes)
    archivos = {str(p.relative_to(tmp)): sha256_archivo(p)
                for p in sorted(tmp.rglob("*")) if p.is_file()}
    manifiesto = {
        "formato": FORMATO,
        "creado_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "origen": {"host": socket.gethostname(), "ruta": str(estado.resolve())},
        "intentos": intento,
        "segundos": round(time.monotonic() - inicio, 3),
        "checkpoint": bundle["certificate"]["checkpoint"],
        "plan_activo": plan_antes is not None,
        "incluye_claves_privadas": bool(con_claves),
        "archivos": archivos,
    }
    escribir_json(tmp / "MANIFIESTO.json", manifiesto)
    tmp.rename(destino)
    return manifiesto


def verificar(copia, coordinador=None, red=None, altura_minima=1, testnet=None):
    """Devuelve un informe; lanza SystemExit si la copia no es utilizable."""
    cargar_testnet(testnet)
    from checkpoint import verify
    from continuous import next_assignment
    from coordinator import Journal
    from nint_signed_epoch import SignedEpoch, Rejected

    copia = Path(copia)
    errores = []
    man = json.loads((copia / "MANIFIESTO.json").read_text(encoding="utf-8"))
    if man.get("formato") != FORMATO:
        raise SystemExit("formato de copia desconocido")
    presentes = {str(p.relative_to(copia)) for p in copia.rglob("*")
                 if p.is_file() and p.name != "MANIFIESTO.json"}
    for nombre, esperado in man["archivos"].items():
        if not (copia / nombre).is_file():
            errores.append(f"falta {nombre}")
        elif sha256_archivo(copia / nombre) != esperado:
            errores.append(f"huella distinta en {nombre}")
    extra = presentes - set(man["archivos"])
    if extra:
        errores.append(f"archivos no inventariados: {sorted(extra)}")
    if errores:
        raise SystemExit("Integridad: " + "; ".join(errores))

    bundle = json.loads((copia / "bundle.json").read_bytes())
    chain = bundle["chain"]
    if coordinador is None:
        if (copia / "coordinator.key").exists():
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
            coordinador = Ed25519PrivateKey.from_private_bytes(
                (copia / "coordinator.key").read_bytes()).public_key().public_bytes_raw().hex()
        else:
            raise SystemExit("Indica --coordinador CLAVE_PUBLICA para verificar el certificado")
    red = red or chain["epochs"][0]["manifest"]["network"]
    try:
        cp = verify(chain, bundle["certificate"], coordinador, red, altura_minima)
    except Rejected as exc:
        raise SystemExit(f"Certificado inválido: {exc}")
    informe = {"checkpoint": cp, "coordinador": coordinador}

    reviewers = (copia / "reviewers.txt").read_text().split() if (copia / "reviewers.txt").exists() else []
    trabajos = sorted((copia / "inbox").glob("*.json"))
    for job in trabajos:
        json.loads(job.read_bytes())
    informe["cola"] = {"trabajos": len(trabajos), "ultimo": trabajos[-1].stem if trabajos else None}

    if (copia / "active.json").exists():
        plan = json.loads((copia / "active.json").read_bytes())
        epoch = SignedEpoch(plan)
        if plan["epoch"] != cp["height"] + 1 or plan["previous"] != cp["tip"]:
            # Si el plan ya está certificado, el servicio lo retirará al arrancar.
            ultimo = chain["epochs"][-1]["manifest"]
            if ultimo != plan:
                raise SystemExit("El plan activo no extiende el cierre certificado")
        db = copia / f"epoch-{plan['epoch']}.sqlite"
        if not db.exists():
            raise SystemExit(f"Falta el diario {db.name} del plan activo")
        # Journal reproduce y valida cada entrega persistida.
        estado = Journal(db, plan).apply("manifest")
        with closing(sqlite3.connect(db)) as con:
            filas = [json.loads(r) for (r,) in con.execute("SELECT payload FROM deliveries ORDER BY seq")]
        informe["epoca_abierta"] = {
            "epoca": plan["epoch"], "manifest_sha256": epoch.manifest_hash,
            "cerrada": estado["closed"], "entregas": len(filas),
            "entregas_sha256": [hashlib.sha256(json.dumps(f, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
                                for f in filas],
            "vence_utc": datetime.fromtimestamp(plan["deadline_unix"], timezone.utc).isoformat()
            if "deadline_unix" in plan else None,
        }
    else:
        locales = []
        if (copia / "local.key").exists():
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
            locales.append(Ed25519PrivateKey.from_private_bytes(
                (copia / "local.key").read_bytes()).public_key().public_bytes_raw().hex())
        siguiente = next_assignment(bundle, copia / "inbox", reviewers, locales[0] if locales else None)
        informe["siguiente"] = None if siguiente is None else {
            "trabajo": siguiente[0]["generations"][0]["case"], "revisor": siguiente[1]}
    return informe


def restaurar(copia, destino, coordinador=None, testnet=None):
    copia, destino = Path(copia), Path(destino)
    if destino.exists() and any(destino.iterdir()):
        raise SystemExit(f"{destino} ya existe y no está vacío: restaura en un directorio nuevo")
    inicio = time.monotonic()
    informe = verificar(copia, coordinador, testnet=testnet)
    tmp = destino.with_name(destino.name + ".restaurando")
    shutil.rmtree(tmp, ignore_errors=True)
    shutil.copytree(copia, tmp)
    (tmp / "MANIFIESTO.json").rename(tmp / "RESTAURADO-DE.json")
    os.chmod(tmp, 0o700)
    for nombre in CLAVES:
        if (tmp / nombre).exists():
            os.chmod(tmp / nombre, 0o600)
    if destino.exists():
        destino.rmdir()
    tmp.rename(destino)
    informe["segundos_restauracion"] = round(time.monotonic() - inicio, 3)
    faltan = [n for n in CLAVES if not (destino / n).exists()]
    informe["claves_faltantes"] = faltan
    return informe


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--testnet", help="ruta a nint-testnet (por defecto, la del paquete)")
    sub = p.add_subparsers(dest="orden", required=True)
    a = sub.add_parser("instantanea")
    a.add_argument("estado")
    a.add_argument("destino")
    a.add_argument("--con-claves", action="store_true",
                   help="incluir claves privadas (solo para traslado del único escritor)")
    b = sub.add_parser("verificar")
    b.add_argument("copia")
    b.add_argument("--coordinador")
    b.add_argument("--altura-minima", type=int, default=1)
    c = sub.add_parser("restaurar")
    c.add_argument("copia")
    c.add_argument("destino")
    c.add_argument("--coordinador")
    args = p.parse_args()
    if args.orden == "instantanea":
        r = instantanea(args.estado, args.destino, args.con_claves)
    elif args.orden == "verificar":
        r = verificar(args.copia, args.coordinador, altura_minima=args.altura_minima, testnet=args.testnet)
    else:
        r = restaurar(args.copia, args.destino, args.coordinador, testnet=args.testnet)
    print(json.dumps(r, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
