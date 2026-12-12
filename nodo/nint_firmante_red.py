"""Firmante automático del comité conectado al buzón público (sin SSH ni cuenta en el servidor).

Cada ciclo: baja las épocas propuestas que aún no tiene, ejecuta nint_firmante.py (que recalcula todo
por su cuenta y solo firma si coincide) y sube sus firmas nuevas. El buzón comprueba que la firma es
de un miembro del comité y válida antes de guardarla.
Uso: nint_firmante_red.py --dir DIR --url https://SERVIDOR-NINT
"""
import argparse, hashlib, json, shutil, ssl, subprocess, sys, time, urllib.error, urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
try:
    import certifi
    CTX = ssl.create_default_context(cafile=certifi.where())
except ImportError:
    CTX = ssl.create_default_context()


def pedir(url, datos: bytes | None = None, timeout=120):
    req = urllib.request.Request(url, datos, {"Content-Type": "application/json"} if datos is not None else {})

    for intento in range(5):
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=CTX) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code != 429 or intento == 4:
                raise
            time.sleep(15 * (intento + 1))   # el buzón pide calma: esperar y reintentar


CODIGO = ("nint_codigo_firmado.py", "nint_epoca.py", "nint_sorteo.py", "nint_emision.py", "nint_escalada.py", "nint_tesoreria.py",
          "nint_clientes.py", "nint_generador.py", "nint_generador_ia.py", "nint_nodo.py", "nint_policy_v2.py", "nint_firmante.py",
          "nint_firmante_red.py", "nint_peticiones.py", "nint_prestamo.py", "modelos.json")


ESTADO_SERIE = "codigo-serie"   # última serie de SHA256SUMS.firma aceptada (no se vuelve atrás)


def _modulo_firma():
    """nint_codigo_firmado (comprueba SHA256SUMS.firma con la llave de código de NINT, que no está en el
    servidor). Un firmante que venía de una versión vieja aún no lo tiene: se baja UNA vez con la huella
    del buzón (la misma confianza que tenía hasta hoy) y desde entonces todo exige firma."""
    if not (HERE / "nint_codigo_firmado.py").exists():
        raise RuntimeError("falta nint_codigo_firmado.py")
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    import nint_codigo_firmado
    return nint_codigo_firmado


def arranque_firma(url: str):
    if (HERE / "nint_codigo_firmado.py").exists():
        return
    sumas = {p[1]: p[0] for p in (l.split() for l in pedir(url + "/archivos/SHA256SUMS").decode().splitlines()) if len(p) >= 2}
    datos = pedir(url + "/archivos/nint_codigo_firmado.py")
    if "nint_codigo_firmado.py" not in sumas or hashlib.sha256(datos).hexdigest() != sumas["nint_codigo_firmado.py"]:
        raise RuntimeError("nint_codigo_firmado.py del buzón no cuadra con su huella")
    tmp = HERE / "nint_codigo_firmado.py.nuevo"
    tmp.write_bytes(datos)
    tmp.replace(HERE / "nint_codigo_firmado.py")
    print(json.dumps({"estado": "comprobación de firma instalada"}))


def sumas_red(url: str, d: Path) -> dict:
    """Huellas del buzón SOLO si SHA256SUMS va firmado con la llave de código de NINT (si no, excepción
    y no se cambia nada: ni código, ni red.json, ni lista de modelos)."""
    F = _modulo_firma()
    return F.bajar_sumas_firmadas(url, d / ESTADO_SERIE, pedir=pedir)


def actualizar_codigo(url: str, d: Path):
    """Pone al día el programa del firmante con el del buzón: todo o nada, y solo si SHA256SUMS va firmado
    con la llave de código de NINT y cada fichero coincide con su huella. Así no hay que reinstalar."""
    sumas = sumas_red(url, d)
    nuevos = {}
    for f in CODIGO:
        local = HERE / f
        if f not in sumas or (local.exists() and hashlib.sha256(local.read_bytes()).hexdigest() == sumas[f]):
            continue
        datos = pedir(f"{url}/archivos/{f}")
        if hashlib.sha256(datos).hexdigest() != sumas[f]:
            print(json.dumps({"estado": "código no actualizado", "motivo": f"huella distinta en {f}"}))
            return
        nuevos[f] = datos
    for f, datos in nuevos.items():
        tmp = HERE / (f + ".nuevo")
        tmp.write_bytes(datos)
        tmp.replace(HERE / f)
    if nuevos:
        print(json.dumps({"estado": "código actualizado", "ficheros": sorted(nuevos)}))


def refrescar_red(d: Path, url: str, cadena: str):
    """Misma cadena, red.json nuevo (p. ej. se activa el calendario de emisión): se toma el publicado
    si coincide con su huella y es de esta cadena. Las épocas ya firmadas no cambian."""
    try:
        sumas = sumas_red(url, d)
        local = d / "red.json"
        if hashlib.sha256(local.read_bytes()).hexdigest() == sumas.get("red.json"):
            return
        datos = pedir(f"{url}/archivos/red.json")
        if hashlib.sha256(datos).hexdigest() != sumas.get("red.json") or json.loads(datos).get("chain_id") != cadena:
            return
        tmp = d / "red.json.nuevo"
        tmp.write_bytes(datos)
        tmp.replace(local)
        print(json.dumps({"estado": "red.json actualizado", "chain_id": cadena}))
    except Exception as ex:
        print(json.dumps({"estado": "red.json no actualizado", "motivo": str(ex)}))


def refrescar_modelos(d: Path, url: str) -> bool:
    """La lista de modelos publicada en el buzón, si coincide con su huella en SHA256SUMS y es una lista
    válida. Sin esto, el firmante rechaza («la lista de modelos no es la mía») cada época tras añadir un
    modelo hasta que alguien copie el fichero a mano. Deja copia de la anterior y avisa en el registro."""
    try:
        sumas = sumas_red(url, d)
        local = d / "modelos.json"
        if "modelos.json" not in sumas or (local.exists() and hashlib.sha256(local.read_bytes()).hexdigest() == sumas["modelos.json"]):
            return False
        datos = pedir(f"{url}/archivos/modelos.json")
        if hashlib.sha256(datos).hexdigest() != sumas["modelos.json"]:
            return False
        nuevos = json.loads(datos)["modelos"]
        if not nuevos or not all(isinstance(m, dict) and m.get("nombre") and m.get("pesos_sha256") and m.get("config")
                                 for m in nuevos):
            return False
        antes = [m["nombre"] for m in json.loads(local.read_text())["modelos"]] if local.exists() else []
        if local.exists():
            shutil.copy2(local, d / "modelos.json.anterior")
        tmp = d / "modelos.json.nuevo"
        tmp.write_bytes(datos)
        tmp.replace(local)
        print(json.dumps({"estado": "modelos.json actualizado", "antes": antes, "ahora": [m["nombre"] for m in nuevos]},
                         ensure_ascii=False))
        return True
    except Exception as ex:
        print(json.dumps({"estado": "modelos.json no actualizado", "motivo": str(ex)}, ensure_ascii=False))
        return False


def cambio_de_cadena(d: Path, url: str):
    """Si la red se relanzó (otro chain_id), guarda el estado de la cadena anterior en una carpeta
    aparte y empieza de cero con el red.json y los nodos iniciales nuevos (comprobados por su huella)."""
    nueva = json.loads(pedir(url + "/v1/red"))["chain_id"]
    sello = d / "cadena.txt"
    local = json.loads((d / "red.json").read_text()).get("chain_id") if (d / "red.json").exists() else None
    previa = sello.read_text().strip() if sello.exists() else None
    hay_estado = any((d / x).exists() and any((d / x).iterdir()) for x in ("propuestas", "firmadas", "salida"))
    # Al día: el sello dice esta cadena, o es una instalación nueva sin nada firmado todavía.
    if local == nueva and (previa == nueva or (previa is None and not hay_estado)):
        sello.write_text(nueva)
        refrescar_red(d, url, nueva)
        refrescar_modelos(d, url)
        return
    if True:
        sumas = sumas_red(url, d)
        nuevos = {}
        for f in ("red.json", "nodos-inicio.json"):
            datos = pedir(f"{url}/archivos/{f}")
            if hashlib.sha256(datos).hexdigest() != sumas.get(f):
                raise SystemExit(f"{f} del buzón no coincide con su huella: no se cambia de cadena")
            nuevos[f] = datos
        if json.loads(nuevos["red.json"]).get("chain_id") != nueva:
            raise SystemExit("el red.json publicado aún no es el de la cadena nueva: se reintenta luego")
        if hay_estado:
            arch = d / f"cadena-{previa or local or 'anterior'}-{int(time.time())}"
            arch.mkdir(exist_ok=True)
            for x in ("propuestas", "firmadas", "salida", "subidas.json", "nodos.json", "red.json"):
                if (d / x).exists():
                    shutil.move(str(d / x), str(arch / x))
        for f, datos in nuevos.items():
            (d / f).write_bytes(datos)
        shutil.copy(d / "nodos-inicio.json", d / "nodos.json")
        print(json.dumps({"estado": "cadena nueva", "chain_id": nueva, "anterior": previa}))
    sello.write_text(nueva)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", required=True)
    ap.add_argument("--url", required=True)
    ap.add_argument("--log", help="escribir la salida en este fichero (para tareas sin consola)")
    ap.add_argument("--solo-modelos", action="store_true", help="solo poner al día modelos.json y salir")
    ap.add_argument("--sin-actualizar-codigo", action="store_true",
                    help="no cambiar el programa (app de la Microsoft Store: el código solo cambia con la tienda)")
    a = ap.parse_args()
    if a.log:
        sys.stdout = sys.stderr = open(a.log, "a", encoding="utf-8")
    d, url = Path(a.dir), a.url.rstrip("/")
    if a.solo_modelos:   # para firmantes que no usan este programa (ciclo-mac.sh)
        refrescar_modelos(d, url)
        return
    if not a.sin_actualizar_codigo:
        try:
            arranque_firma(url)
            actualizar_codigo(url, d)
        except Exception as ex:
            print(json.dumps({"estado": "código no actualizado", "motivo": str(ex)}, ensure_ascii=False))
    cambio_de_cadena(d, url)
    prop, sal, firm = d / "propuestas", d / "salida", d / "firmadas"
    for x in (prop, sal, firm):
        x.mkdir(exist_ok=True)
    lista = json.loads(pedir(url + "/v1/epocas"))
    bajadas = 0
    for n, ficheros in sorted(lista.items(), key=lambda x: int(x[0])):
        if (firm / n).exists() or "checkpoint.json" not in ficheros:
            continue
        e = prop / n
        e.mkdir(exist_ok=True)
        for f in ficheros:
            # Lo que ya se bajó no se vuelve a bajar (una propuesta no puede cambiar bajo los pies);
            # paquete.json sí, porque aparece cuando la época junta sus firmas.
            if f == "paquete.json" or not (e / f).exists():
                (e / f).write_bytes(pedir(f"{url}/v1/epocas/{n}/{f}"))
                bajadas += 1
    r = subprocess.run([sys.executable, str(HERE / "nint_firmante.py"), "--dir", str(d)], capture_output=True, text=True)
    sys.stdout.write(r.stdout); sys.stderr.write(r.stderr)
    est_p = d / "subidas.json"
    subidas = set(json.loads(est_p.read_text())) if est_p.exists() else set()
    for f in sorted(sal.glob("*/firma-*.json")):
        clave = f"{f.parent.name}/{f.name}"
        if clave in subidas:
            continue
        try:
            pedir(f"{url}/v1/firmas/{f.parent.name}", f.read_bytes())
            subidas.add(clave)
        except Exception as ex:
            print(json.dumps({"epoca": f.parent.name, "estado": "firma no subida", "motivo": str(ex)}))
    est_p.write_text(json.dumps(sorted(subidas)))
    print(json.dumps({"ficheros_bajados": bajadas, "firmas_subidas": len(subidas)}))


if __name__ == "__main__":
    main()
