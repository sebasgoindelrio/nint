"""Coordinador de épocas (en el servidor, cada hora): prepara, firma como miembro, junta y liquida.

Una época a la vez, en orden:
- si la última época propuesta no está liquidada: recoge las firmas que llegaron al buzón, firma
  también con la clave de este equipo, y con 2 firmas válidas junta el paquete y lo envía a la cadena;
- si está liquidada (o no hay ninguna): prepara la siguiente con los registros nuevos, si los hay.
Uso: nint_coordinador.py --base /var/lib/nint-epocas --registros DIR... [--nintred BIN]
Estructura de --base: conf/{red.json,nodos.json,modelos.json,firmante.pem}, epocas/N/, buzon/N/, red/
"""
import argparse, json, os, secrets, shutil, subprocess, sys, tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import nint_epoca as E
PY = sys.executable


def correr(*args, check=True):
    r = subprocess.run([str(a) for a in args], capture_output=True, text=True)
    if check and r.returncode != 0:
        raise RuntimeError(f"{args[1] if len(args) > 1 else args[0]}: {r.stderr.strip() or r.stdout.strip()}")
    return r


def secreto(conf: Path, n: int) -> Path:
    """Secreto de la época n (solo en este equipo, modo 600). Se crea la primera vez que se necesita:
    su hash se publica en la época n-1 y el secreto se revela en la época n."""
    d = conf / "secretos"; d.mkdir(mode=0o700, exist_ok=True)
    f = d / f"{n}.hex"
    if not f.exists():
        fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as h:
            h.write(secrets.token_hex(32))
    return f


def receta_siguiente(a, base: Path, ultima_dir: Path, epoca_sig: int, tmp: Path, piloto: str | None = None):
    """Si la cadena activa otra versión del generador para la época siguiente, busca su receta entre las
    conocidas (actual, candidata de la máquina, última humana, base y conf/recetas/*.json) por su huella."""
    import nint_generador as g
    activa = json.loads(correr(a.nintred, "generador", "--home", base / "red", "--epoca", epoca_sig,
                               "--rpc-port", a.rpc_port).stdout)["activa"]
    m = json.loads((ultima_dir / "export.json").read_text())["epochs"][-1]["manifest"].get("generador", {})
    try:   # versiones ia-*: su huella incluye nint_generador_ia.py
        import nint_generador_ia as gi
        gm = gi.para
    except ImportError:
        gm = lambda r: g
    if not activa.get("huella"):
        # Red de prueba sin versión registrada en la cadena: "generador_receta" de red.json elige la
        # versión por su nombre (en la red definitiva la elige siempre la votación de los nodos).
        actual = (m.get("estado", {}).get("receta") or g.RECETA_BASE)["version"]
        if not piloto or piloto == actual:
            return None
        for r in [g.RECETA_BASE, g.RECETA_FUGA, g.RECETA_LINEAS_1] + ([json.loads(f.read_text()) for f in sorted((base / "conf" / "recetas").glob("*.json"))]
                                                   if (base / "conf" / "recetas").is_dir() else []):
            if gm(r).receta_valida(r) and r["version"] == piloto:
                f = tmp / "receta-siguiente.json"
                f.write_text(json.dumps(r))
                return f
        return None
    est = m.get("estado", {})
    conocidas = [est.get("receta"), (est.get("fase", {}).get("candidata") or {}).get("receta"),
                 est.get("fase", {}).get("ultima_humana"), g.RECETA_BASE, g.RECETA_FUGA, g.RECETA_LINEAS_1]
    conocidas += [json.loads(f.read_text()) for f in sorted((base / "conf" / "recetas").glob("*.json"))] \
        if (base / "conf" / "recetas").is_dir() else []
    actual = est.get("receta") or g.RECETA_BASE
    if gm(actual).huella(actual) == activa["huella"]:
        return None
    for r in conocidas:
        if r and gm(r).receta_valida(r) and gm(r).huella(r) == activa["huella"]:
            f = tmp / "receta-siguiente.json"
            f.write_text(json.dumps(r))
            return f
    print(json.dumps({"aviso": "la cadena activa una versión del generador cuya receta no tengo", "activa": activa}))
    return None


def textos_del_atacante(base: Path, red: dict, ultima_dir: Path, rec, n: int, tmp: Path):
    """Con una versión ia-* activa (o la que entra), corre nint_atacante.py cada `atacante_cada` épocas
    (y cuando aún no hay textos). Si falla o tarda, la época sigue con los textos que ya había."""
    try:
        import nint_generador_ia as gi
    except ImportError:
        return None
    b = json.loads((ultima_dir / "export.json").read_text())["epochs"][-1]["manifest"].get("generador", {})
    est = b.get("estado", {})
    entra = json.loads(Path(rec).read_text()) if rec else None
    if not (gi.es_ia(est.get("receta")) or gi.es_ia(entra)):
        return None
    hay = bool((est.get("ia") or {}).get("textos")) and not gi.es_ia(entra)
    if hay and n % int(red.get("atacante_cada", 24)):
        return None
    f = tmp / "estado-gen.json"
    f.write_text(json.dumps({"estado": dict(est, receta=entra) if gi.es_ia(entra) else est}))
    sal = tmp / "textos-ia.json"
    modelo = (entra or est["receta"])["atacante"].split("@")[0]
    try:
        r = subprocess.run([PY, str(HERE / "nint_atacante.py"), "--estado", str(f), "--faro", b.get("faro", ""),
                            "--salida", str(sal), "--modelo", modelo,
                            # con textos previos hay 2 rondas: la mitad por ronda, para caber en el límite
                            "--por-ronda", str(int(red.get("atacante_por_ronda", 3 if hay else 6)))],
                           capture_output=True, text=True,
                           timeout=int(red.get("atacante_max_s", 2400)))
    except subprocess.TimeoutExpired:
        print(json.dumps({"aviso": "el atacante tardó demasiado; la época sigue con los textos anteriores"}))
        return None
    if r.returncode or not sal.exists():
        print(json.dumps({"aviso": "el atacante falló; la época sigue con los textos anteriores", "error": r.stderr[-300:]}))
        return None
    copia = base / "atacante"; copia.mkdir(exist_ok=True)
    shutil.copy(sal, copia / f"textos-{n}.json")   # registro: llamadas y huellas para quien quiera repetirlas
    return sal


def motor_de_la_epoca(a, base: Path, red: dict, n: int, ultima: int, tmp: Path):
    """Motor de inferencia activo para la época n: el que registró la cadena tras la votación de los
    nodos (nintred software), o, en la red de prueba sin motor registrado, el de "motor_piloto" en
    red.json. Escribe base/motor.json para el buzón (los nodos se cambian solos) y devuelve el fichero
    {version, huella} para `preparar --motor`, o None si la red no fija motor."""
    import nint_motor as mo
    try:
        sw = json.loads(correr(a.nintred, "software", "--home", base / "red", "--epoca", n, "--rpc-port", a.rpc_port).stdout)
    except (RuntimeError, ValueError):
        sw = {}
    mans = {}
    for d in (base / "conf" / "motores",):
        if d.is_dir():
            for f in sorted(d.glob("*.json")):
                try:
                    m = json.loads(f.read_text())
                except ValueError:
                    continue
                if mo.manifiesto_valido(m):
                    mans[mo.huella(m)] = m
    activo = None
    cadena = (sw.get("motor") or {})
    if cadena.get("hash"):
        activo = {"version": cadena["version"], "huella": cadena["hash"], "manifiesto": mans.get(cadena["hash"])}
        if activo["manifiesto"] is None:
            print(json.dumps({"aviso": "la cadena activa un motor cuyo manifiesto no tengo", "motor": cadena}))
    elif red.get("motor_piloto"):
        m = next((m for m in mans.values() if m["version"] == red["motor_piloto"]), None)
        if m:
            activo = {"version": m["version"], "huella": mo.huella(m), "manifiesto": m}
    info = {"epoca": ultima, "activo": activo, "motores": sw.get("motores") or []}
    tmp_m = base / "motor.json.nuevo"
    tmp_m.write_text(json.dumps(info, indent=1)); os.chmod(tmp_m, 0o644); os.replace(tmp_m, base / "motor.json")
    if not activo:
        return None
    f = tmp / "motor.json"
    f.write_text(json.dumps({"version": activo["version"], "huella": activo["huella"]}))
    return f


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--registros", nargs="+", required=True)
    ap.add_argument("--nintred", default=str(HERE / "nintred"))
    ap.add_argument("--rpc-port", default="27757")
    ap.add_argument("--altas", help="carpeta del buzón con las altas firmadas")
    ap.add_argument("--reclamos", help="carpeta del buzón con los reclamos de cuenta firmados")
    ap.add_argument("--referidos", help="carpeta del buzón con los referidos firmados (\"me invitó X\")")
    ap.add_argument("--peticiones", help="carpeta del buzón con retiradas de garantía y peticiones de validador firmadas")
    ap.add_argument("--escaladas", help="carpeta del buzón con pedidos y votos de escalada firmados")
    ap.add_argument("--trabajos", help="carpeta del buzón con trabajos de clientes registrados")
    ap.add_argument("--tesoreria", help="carpeta del buzón con propuestas y votos de tesorería firmados")
    ap.add_argument("--firmas", help="carpeta del buzón público con firmas del comité (FIRMAS/N/firma-*.json)")
    a = ap.parse_args()
    base = Path(a.base)
    conf, epocas, buzon = base / "conf", base / "epocas", base / "buzon"
    red = json.loads((conf / "red.json").read_text())
    epocas.mkdir(exist_ok=True); buzon.mkdir(exist_ok=True)
    numeros = sorted(int(p.name) for p in epocas.iterdir() if p.name.isdigit())
    ultima = numeros[-1] if numeros else 0
    epoca = HERE / "nint_epoca.py"
    firmar = lambda d, n: correr(PY, epoca, "firmar", "--epoca", d, "--anterior", epocas / str(n - 1) if n > 1 else "-",
                                 "--clave", conf / "firmante.pem", "--nodos", conf / "nodos.json", "--modelos", conf / "modelos.json",
                                 "--red-conf", conf / "red.json")

    if ultima and not (epocas / str(ultima) / "LIQUIDADA").exists():
        d = epocas / str(ultima)
        dirs_firmas = [buzon / str(ultima)] + ([Path(a.firmas) / str(ultima)] if a.firmas else [])
        for f in sorted(x for dd in dirs_firmas for x in dd.glob("firma-*.json")):
            fi = json.loads(f.read_text())
            if fi.get("signer") in red["committee"]:
                shutil.copy(f, d / f"firma-{fi['signer'][:16]}.json")
        mia = E.publica_hex(E.cargar_clave(conf / "firmante.pem"))
        if not (d / f"firma-{mia[:16]}.json").exists():
            firmar(d, ultima)
        j = correr(PY, epoca, "juntar", "--epoca", d, "--minimo", red["threshold"], check=False)
        if j.returncode != 0:
            print(json.dumps({"epoca": ultima, "estado": "esperando firmas", "detalle": j.stderr.strip()}))
            return
        s = correr(a.nintred, "settle", "--home", base / "red", "--packet", d / "paquete.json", "--rpc-port", a.rpc_port, check=False)
        if s.returncode == 0:
            (d / "LIQUIDADA").write_text(s.stdout)
            # La lista de nodos de la última época liquidada es la que usa el buzón para aceptar registros.
            tmp_n = conf / "nodos.json.nuevo"
            shutil.copy(d / "nodos.json", tmp_n); os.chmod(tmp_n, 0o644); os.replace(tmp_n, conf / "nodos.json")
            if a.peticiones and (d / "peticiones.jsonl").exists():   # ya están en la cadena: no se repiten
                for l in (d / "peticiones.jsonl").read_text().splitlines():
                    if l.strip():
                        pe = json.loads(l)
                        f = Path(a.peticiones) / f"{pe['tipo']}-{pe['nodo']}.json"
                        if f.exists() and json.loads(f.read_text()).get("hora") == pe.get("hora"):
                            f.unlink()
            print(json.dumps({"epoca": ultima, "estado": "liquidada", "tx": s.stdout.strip()}))
        else:
            print(json.dumps({"epoca": ultima, "estado": "liquidación rechazada", "detalle": (s.stdout + s.stderr).strip()}))
        return

    n = ultima + 1
    comunes = ["--red", red["network"], "--anterior", epocas / str(ultima) if ultima else "-",
               "--nodos", conf / "nodos.json", "--modelos", conf / "modelos.json", "--red-conf", conf / "red.json"]
    if red.get("emision") and ultima:
        # Con el calendario de emisión cada época es una hora: como mucho una por hora.
        m = json.loads((epocas / str(ultima) / "export.json").read_text())["epochs"][-1]["manifest"]
        if m.get("emision", {}).get("hora", -1) >= E.hora_actual(red["emision"]):
            print(json.dumps({"epoca": n, "estado": "esperando a la hora siguiente"}))
            return
    with tempfile.TemporaryDirectory(dir=base) as tmp:
        # 1) Ensayo rápido sin retardo: ¿hay algo nuevo que pagar? (no se guarda)
        altas = (["--altas", a.altas] if a.altas else []) + \
                (["--reclamos", a.reclamos, "--chain-id", red["chain_id"]] if a.reclamos else []) + \
                (["--referidos", a.referidos] + ([] if a.reclamos else ["--chain-id", red["chain_id"]]) if a.referidos else []) + \
                (["--peticiones", a.peticiones] + ([] if (a.reclamos or a.referidos) else ["--chain-id", red["chain_id"]])
                 if a.peticiones else [])
        if red.get("escaladas"):   # pesos de voto de la cadena tras la última época liquidada
            pesos = Path(tmp) / "pesos.json"
            pesos.write_text(correr(a.nintred, "pesos", "--home", base / "red", "--rpc-port", a.rpc_port).stdout)
            altas += ["--pesos", pesos] + (["--escaladas", a.escaladas] if a.escaladas else [])
        if red.get("tesoreria_votada") and a.tesoreria:
            altas += ["--tesoreria", a.tesoreria]
        if red.get("pagos_clientes") and a.trabajos:
            altas += ["--trabajos", a.trabajos]
        if red.get("generador") and ultima:   # versión del generador que la cadena activa para la época siguiente
            rec = receta_siguiente(a, base, epocas / str(ultima), n + 1, Path(tmp), red.get("generador_receta"))
            if rec:
                altas += ["--receta-siguiente", rec]
        if red.get("generador") and ultima:   # versión ia-*: el atacante escribe los textos (nunca para la época)
            tx = textos_del_atacante(base, red, epocas / str(ultima), rec, n, Path(tmp))
            if tx:
                altas += ["--textos-ia", tx]
        mot = motor_de_la_epoca(a, base, red, n, ultima, Path(tmp))
        if mot:
            altas += ["--motor", mot]
        r = correr(PY, epoca, "preparar", *comunes, "--salida", Path(tmp) / "ensayo", *altas, *a.registros)
        info = json.loads(r.stdout)
        # Hace falta época si hay algo que pagar o multar, nodos que piden entrar o cuentas que reclamar.
        if not (info["resumen"]["credits"] or info["resumen"]["fines"] or info["altas"] or info.get("reclamos") or info.get("referidos")
                or info["resumen"].get("escalation_requests") or info["resumen"].get("escalation_decisions")
                or info["resumen"].get("treasury_proposals") or info["resumen"].get("treasury_votes")
                or info["resumen"].get("client_tasks")
                or info["resumen"].get("deposit_withdrawals") or info["resumen"].get("validator_requests")):
            print(json.dumps({"epoca": n, "estado": "sin trabajo nuevo que pagar"}))
            return
        # 2) La época de verdad, con faro con retardo si la red lo pide desde esta época.
        extra = []
        T = int(red.get("vdf_T", 0))
        if T and n >= int(red.get("vdf_desde", 1)):
            extra = ["--vdf-T", T, "--secreto", secreto(conf, n), "--secreto-siguiente", secreto(conf, n + 1)]
        out = Path(tmp) / "e"
        extra += altas
        r = correr(PY, epoca, "preparar", *comunes, "--salida", out, *extra, *a.registros)
        info = json.loads(r.stdout)
        shutil.move(str(out), epocas / str(n))
    firmar(epocas / str(n), n)
    print(json.dumps({"epoca": n, "estado": "propuesta y firmada por este equipo", "cuenta": info["cuenta"]}))


if __name__ == "__main__":
    main()
