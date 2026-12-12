"""Firmante automático de épocas (en el equipo de cada miembro del comité).

Recorre las épocas propuestas en orden. Para cada una que no haya firmado, la vuelve a calcular
desde los registros con SU época anterior, SUS nodos y SUS modelos (nint_epoca.py firmar), y solo
si coincide la firma. Guarda una copia de lo que firmó; nunca firma dos versiones de la misma época.
Ponerse al día (firmante nuevo o equipo apagado): lo ya cerrado por el comité no se recalcula. Busca la
época más nueva con el umbral de firmas válidas del comité y la toma, con toda la historia que encadena
hasta ella; solo recalcula y firma las que siguen abiertas. Antes volvía a calcular las antiguas con las
reglas de hoy, y bastaba un cambio de la lista de modelos para atascarse ahí para siempre.
Uso: nint_firmante.py --dir DIR   (DIR: clave.pem, nodos.json, modelos.json, red.json, propuestas/, firmadas/, salida/)
"""
import argparse, json, shutil, subprocess, sys
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import nint_epoca as E


def comite_de(export: dict, red: dict) -> tuple[set, int]:
    """Comité y umbral con los que se cerró la última época de este export: el del último cambio de comité
    anterior a ella que conste en su historia. Nunca vale una llave que no esté también en MI red.json ni un
    umbral menor que el mío: una historia inventada no puede traer su propio comité."""
    llaves, umbral = set(red["committee"]), int(red["threshold"])
    for r in reversed(export["result"]["epochs"][:-1]):   # un cambio vale desde la época siguiente
        cu = r.get("committee_update")
        if cu:
            return llaves & set(cu["committee"]), max(umbral, int(cu["threshold"]))
    return llaves, umbral


def certificada(d: Path, red: dict):
    """El export de la época si está cerrada por el comité (paquete con el umbral de firmas válidas de llaves
    distintas) y sus listas son las del manifiesto firmado; si no, None."""
    try:
        cp = json.loads((d / "checkpoint.json").read_text())
        firmas = json.loads((d / "paquete.json").read_text())["signatures"]
        export = json.loads((d / "export.json").read_text())
        if not E.historia_valida(export, cp):   # la historia que se guarda tiene que ser la firmada
            return None
        m = export["epochs"][-1]["manifest"]
        if str(m["epoch"]) != d.name or m["network"] != red["network"]:
            return None
        if E.sha(E.canonical(json.loads((d / "nodos.json").read_text()))) != m["nodos_sha256"]:
            return None
        if "pendientes_sha256" in m and E.sha(E.canonical(sorted(json.loads((d / "pendientes.json").read_text())))) != m["pendientes_sha256"]:
            return None
        llaves, umbral = comite_de(export, red)
        validas = set()
        for f in firmas:
            if f.get("signer") in llaves:
                try:
                    Ed25519PublicKey.from_public_bytes(bytes.fromhex(f["signer"])).verify(bytes.fromhex(f["signature"]), E.DOMINIO + E.canonical(cp))
                    validas.add(f["signer"])
                except Exception:
                    pass
        return export if len(validas) >= umbral else None
    except (OSError, KeyError, ValueError, TypeError, AttributeError):
        return None


def tip_de(d: Path):
    try:
        return json.loads((d / "checkpoint.json").read_text())["tip"]
    except (OSError, KeyError, ValueError, TypeError):
        return None


def ponerse_al_dia(prop: Path, firm: Path, red: dict) -> bool:
    """Acepta por su certificado la época cerrada más nueva y, con ella, las anteriores que encadenan hasta
    ella (cada tip lleva dentro el de la anterior). False si contradice algo que yo ya tenía por bueno."""
    mias = {int(p.name) for p in firm.iterdir() if p.name.isdigit()}
    vistas = sorted(int(p.name) for p in prop.iterdir() if p.name.isdigit())
    for n in reversed(vistas):
        if n <= max(mias, default=0):
            return True
        export = certificada(prop / str(n), red)
        if export is None:
            continue
        tips = {r["epoch"]: r["history_sha256"] for r in export["result"]["epochs"]}
        for m in sorted(mias):
            if tip_de(firm / str(m)) != tips.get(m):
                print(json.dumps({"epoca": m, "estado": "ALERTA: lo cerrado por el comité no es lo que yo tenía por bueno; no firmo nada",
                                  "segun_epoca": n}, ensure_ascii=False))
                return False
        nuevas = [m for m in vistas if m <= n and m not in mias and tip_de(prop / str(m)) == tips.get(m)]
        for m in nuevas:   # la última, al final: si se corta a medias, el siguiente ciclo lo termina
            guardar(prop / str(m), firm / str(m))
        print(json.dumps({"epoca": n, "estado": "aceptada por certificado", "desde": nuevas[0], "cerradas": len(nuevas)}))
        return True
    return True


def guardar(origen: Path, destino: Path):
    """Copia entera o nada: una carpeta en firmadas/ significa «esta época la doy por buena»."""
    tmp = destino.with_name(destino.name + ".tmp")
    tmp.mkdir(parents=True, exist_ok=True)
    for nombre in ("export.json", "checkpoint.json", "incluidos.json", "nodos.json", "pendientes.json"):
        if (origen / nombre).exists():
            shutil.copy(origen / nombre, tmp / nombre)
    tmp.rename(destino)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    d = Path(ap.parse_args().dir)
    red = json.loads((d / "red.json").read_text())
    prop, firm, sal = d / "propuestas", d / "firmadas", d / "salida"
    for x in (prop, firm, sal):
        x.mkdir(exist_ok=True)
    mia = E.publica_hex(E.cargar_clave(d / "clave.pem"))
    # modelos.json: el de DIR; si no está (la app de Windows guarda el código, con su modelos.json, en
    # DIR/codigo), el que va junto a este programa, que nint_firmante_red.py mantiene al día con su huella.
    modelos = d / "modelos.json" if (d / "modelos.json").exists() else HERE / "modelos.json"
    if not ponerse_al_dia(prop, firm, red):
        return
    hecha = max((int(p.name) for p in firm.iterdir() if p.name.isdigit()), default=0)
    for n in sorted(int(p.name) for p in prop.iterdir() if p.name.isdigit()):
        if n <= hecha or (firm / str(n)).exists():
            continue
        if n == 1:
            anterior = "-"
        elif (firm / str(n - 1)).exists():
            anterior = firm / str(n - 1)
        else:
            print(json.dumps({"epoca": n, "estado": "sin época anterior comprobada; espero"}, ensure_ascii=False))
            break
        r = subprocess.run([sys.executable, str(HERE / "nint_epoca.py"), "firmar", "--epoca", str(prop / str(n)), "--anterior", str(anterior),
                            "--clave", str(d / "clave.pem"), "--nodos", str(d / "nodos.json"), "--modelos", str(modelos),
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
