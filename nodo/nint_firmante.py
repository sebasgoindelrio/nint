"""Firmante automático de épocas (en el equipo de cada miembro del comité).

Recorre las épocas propuestas en orden. Para cada una que no haya firmado, la vuelve a calcular
desde los registros con SU época anterior, SUS nodos y SUS modelos (nint_epoca.py firmar), y solo
si coincide la firma. Guarda una copia de lo que firmó; nunca firma dos versiones de la misma época.
Si se perdió una época (equipo apagado), acepta como anterior la que ya tiene 2 firmas válidas del comité.
Uso: nint_firmante.py --dir DIR   (DIR: clave.pem, nodos.json, modelos.json, red.json, propuestas/, firmadas/, salida/)
"""
import argparse, json, shutil, subprocess, sys
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import nint_epoca as E


def certificada(d: Path, red: dict) -> bool:
    """La época tiene paquete con al menos 'threshold' firmas válidas de miembros del comité."""
    try:
        cp = json.loads((d / "checkpoint.json").read_text())
        firmas = json.loads((d / "paquete.json").read_text())["signatures"]
        export = json.loads((d / "export.json").read_text())
    except (OSError, KeyError, ValueError):
        return False
    if not E.historia_valida(export, cp):   # la historia que se guarda tiene que ser la firmada
        return False
    validas = set()
    for f in firmas:
        if f.get("signer") in red["committee"]:
            try:
                Ed25519PublicKey.from_public_bytes(bytes.fromhex(f["signer"])).verify(bytes.fromhex(f["signature"]), E.DOMINIO + E.canonical(cp))
                validas.add(f["signer"])
            except Exception:
                pass
    return len(validas) >= red["threshold"]


def guardar(origen: Path, destino: Path):
    destino.mkdir(parents=True, exist_ok=True)
    for nombre in ("export.json", "checkpoint.json", "incluidos.json", "nodos.json", "pendientes.json"):
        if (origen / nombre).exists():
            shutil.copy(origen / nombre, destino / nombre)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    d = Path(ap.parse_args().dir)
    red = json.loads((d / "red.json").read_text())
    prop, firm, sal = d / "propuestas", d / "firmadas", d / "salida"
    for x in (prop, firm, sal):
        x.mkdir(exist_ok=True)
    mia = E.publica_hex(E.cargar_clave(d / "clave.pem"))
    for n in sorted(int(p.name) for p in prop.iterdir() if p.name.isdigit()):
        if (firm / str(n)).exists():
            continue
        # Punto de partida de un firmante que se une tarde: las épocas hasta "firmantes_confian_hasta"
        # se aceptan por su certificado del comité (sin recalcular); desde ahí, todo se recalcula.
        if n <= int(red.get("firmantes_confian_hasta", 0)) and certificada(prop / str(n), red):
            guardar(prop / str(n), firm / str(n))
            print(json.dumps({"epoca": n, "estado": "aceptada por certificado"}))
            continue
        if n == 1:
            anterior = "-"
        elif (firm / str(n - 1)).exists():
            anterior = firm / str(n - 1)
        elif certificada(prop / str(n - 1), red):
            guardar(prop / str(n - 1), firm / str(n - 1))
            anterior = firm / str(n - 1)
        else:
            print(json.dumps({"epoca": n, "estado": "sin época anterior comprobada; espero"}))
            break
        r = subprocess.run([sys.executable, str(HERE / "nint_epoca.py"), "firmar", "--epoca", str(prop / str(n)), "--anterior", str(anterior),
                            "--clave", str(d / "clave.pem"), "--nodos", str(d / "nodos.json"), "--modelos", str(d / "modelos.json"),
                            "--red-conf", str(d / "red.json")],
                           capture_output=True, text=True)
        if r.returncode != 0:
            print(json.dumps({"epoca": n, "estado": "NO firmada", "motivo": (r.stderr or r.stdout).strip()}, ensure_ascii=False))
            break
        guardar(prop / str(n), firm / str(n))
        (sal / str(n)).mkdir(exist_ok=True)
        shutil.copy(prop / str(n) / f"firma-{mia[:16]}.json", sal / str(n) / f"firma-{mia[:16]}.json")
        print(json.dumps({"epoca": n, "estado": "firmada"}))


if __name__ == "__main__":
    main()
