"""Enlace de un nodo NINT con el buzón público (sin SSH ni cuentas en el servidor).

  alta         pide entrar en la red con la clave del nodo (firmado); muestra el estado
  estado       ¿aprobado ya?
  sincronizar  descarga los registros de los demás nodos aprobados a datos/ajenos/<nombre>/,
               escribe datos/pares.json (nombre -> clave) para verificarlos, y sube los
               registros propios y las verificaciones que aún no subió.
  reclamar     --cuenta cosmos1…: elige (una sola vez) la cartera donde cobra el nodo; pasa a ella
               lo ya ganado en la época siguiente. Sin --cuenta, dice cómo va el reclamo.
Uso: nint_enlace.py --config nodo.json --url https://IP alta|estado|sincronizar|reclamar
"""
import argparse, datetime as dt, json, re, secrets, ssl, sys, time, urllib.error, urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from nint_nodo import cargar_clave, firmar, publica, firma_valida   # noqa: E402


CTX = None   # con https: solo se confía en el certificado del buzón que trajo el instalador (buzon.pem)


def pedir(url, datos: bytes | None = None, tipo="application/json", timeout=60, cabeceras: dict | None = None):
    req = urllib.request.Request(url, datos, {**({"Content-Type": tipo} if datos is not None else {}), **(cabeceras or {})})

    for intento in range(5):
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=CTX) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code != 429 or intento == 4:
                raise
            time.sleep(15 * (intento + 1))   # el buzón pide calma: esperar y reintentar


# ---- un solo equipo por nodo (nint_copia.py hace la copia y el traspaso; esto es lo que hace cada ciclo)

def equipo(d: Path) -> str:
    """Identificador al azar de esta instalación (el mismo que usa nint_copia)."""
    f = d / "equipo.id"
    try:
        e = f.read_text().strip()
        if re.fullmatch(r"[0-9a-f]{32}", e):
            return e
    except OSError:
        pass
    e = secrets.token_hex(16)
    f.write_text(e)
    return e


def marcar_trasladado(d: Path, hora):
    (d / "trasladado.json").write_text(json.dumps({"hora": hora, "visto": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}))


def traslado(d: Path, url: str, clave, mia: str) -> bool:
    """True si este nodo funciona ahora en otro equipo (y deja la marca que miran el ciclo, la ventana y prestar
    memoria). Si este equipo recuperó el nodo sin conexión, aquí manda el aviso pendiente. Buzón viejo: False."""
    if (d / "trasladado.json").exists():
        return True
    if (d / "traslado-pendiente").exists():
        fila = firmar(clave, {"tipo": "traslado", "clave_publica": mia, "equipo": equipo(d),
                              "hora": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")})
        try:
            pedir(url + "/v1/traslado", json.dumps(fila).encode())
            (d / "traslado-pendiente").unlink(missing_ok=True)
        except Exception:
            pass
    try:
        t = json.loads(pedir(url + f"/v1/traslado/{mia}"))
    except Exception:
        return False
    if t.get("equipo") and t["equipo"] != equipo(d):
        marcar_trasladado(d, t.get("hora"))
        return True
    return False


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", type=Path, required=True)
    ap.add_argument("--url", required=True)
    ap.add_argument("orden", choices=("alta", "estado", "sincronizar", "reclamar", "escalar", "tesoreria", "proponer", "votar", "moneda", "generador", "invitado"))
    ap.add_argument("--cuenta", help="con reclamar: dirección cosmos1… de tu cartera")
    ap.add_argument("--por", help="con invitado: código de quien te invitó (las primeras letras de la clave de su nodo, o su nombre)")
    ap.add_argument("--recibo", help="con escalar: id (sha256) de la respuesta que quieres que vote toda la red")
    ap.add_argument("--r-e", type=int, help="con escalar: r_e del recibo (la fianza es min(N, 63) x r_e)")
    ap.add_argument("--para", help="con proponer: cartera cosmos1… que recibe el pago")
    ap.add_argument("--nint", type=float, help="con proponer: cuántos NINT (o cuántas unidades de --pago-moneda)")
    ap.add_argument("--pago-moneda", help="con proponer: pagar en otra moneda de la tesorería (p. ej. ibc/… del USDT); 6 decimales")
    ap.add_argument("--motivo", help="con proponer o moneda: para qué (máx. 280 caracteres)")
    ap.add_argument("--version", help="con generador: nombre de la versión nueva del generador")
    ap.add_argument("--huella", help="con generador: huella de la versión nueva (sha256 de código + receta)")
    ap.add_argument("--candidata", action="store_true",
                    help="con generador: proponer la candidata que calculó el proponente automático (fase 2)")
    ap.add_argument("--denom", help="con moneda: moneda ibc/… que las cajas admiten (con - delante, retirarla)")
    ap.add_argument("--id", help="con votar: id de la propuesta")
    ap.add_argument("--voto", choices=("si", "no"), help="con votar")
    ap.add_argument("--solo-bajar", action="store_true", help="no subir nada (nodos que ya entregan sus registros por otra vía)")
    a = ap.parse_args()
    cfg = json.loads(a.config.read_text())
    if a.orden == "sincronizar":                      # NINT.app 0.1 (Mac): pasa sola a la versión firmada
        try:
            import nint_puente_mac
            nint_puente_mac.lanzar(a.config)
        except Exception:
            pass
        if not a.solo_bajar:                          # prestar memoria / coordinar un modelo partido
            try:                                      # (nint_presta.py; nunca rompe el ciclo del nodo)
                import nint_presta
                nint_presta.revisar(a.config)
            except BaseException:
                pass
    global CTX
    pem = a.config.parent / "buzon.pem"
    if a.url.startswith("https://"):
        if ":8740" in a.url:   # entrada antigua con certificado propio: solo se confía en buzon.pem
            if not pem.exists():
                sys.exit(f"falta {pem}: el certificado del buzón")
            CTX = ssl.create_default_context(cafile=str(pem))
        else:                   # certificado normal (Let's Encrypt): autoridades de certifi o del sistema
            try:
                import certifi
                CTX = ssl.create_default_context(cafile=certifi.where())
            except ImportError:
                CTX = ssl.create_default_context()
    d = (a.config.parent / cfg.get("dir", "datos")).resolve()
    clave = cargar_clave(d / "clave.pem")
    mia = publica(clave)
    url = a.url.rstrip("/")

    if a.orden == "alta":
        fila = firmar(clave, {"tipo": "alta", "clave_publica": mia, "clase_hw": cfg.get("clase_hw", ""),
                              "hora": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")})
        print(pedir(url + "/v1/alta", json.dumps(fila).encode()).decode())
        return
    if a.orden == "estado":
        print(pedir(url + f"/v1/alta/{mia}").decode())
        return

    if a.orden == "reclamar":
        if not a.cuenta:
            print(pedir(url + f"/v1/reclamo/{mia}").decode())
            return
        cuenta = a.cuenta.strip()
        if not (cuenta.startswith("cosmos1") and len(cuenta) == 45 and cuenta == cuenta.lower()):
            sys.exit("la cuenta tiene que ser una dirección cosmos1… (45 caracteres, en minúsculas)")
        cid = json.loads(pedir(url + "/v1/red"))["chain_id"]
        # El mismo mensaje que comprueba la cadena (auditor_binding.go): la clave del nodo firma la cuenta.
        msg = ("NINT:AUDITOR-ACCOUNT:1\x00" + cid + "\x00" + mia + "\x00" + cuenta).encode()
        fila = {"tipo": "reclamo", "nodo": mia, "cuenta": cuenta, "prueba": clave.sign(msg).hex()}
        try:
            print(pedir(url + "/v1/reclamo", json.dumps(fila).encode()).decode())
        except urllib.error.HTTPError as e:
            sys.exit(f"el buzón no aceptó el reclamo: {e.read().decode(errors='replace')}")
        return

    if a.orden == "invitado":   # "me invitó X", una sola vez: el 5 % de lo que cobre este nodo sube a X
        if not a.por:
            print(pedir(url + f"/v1/referido/{mia}").decode())
            return
        red = json.loads(pedir(url + "/v1/red"))
        codigo = a.por.strip().lower()
        hallados = [k for k, nombre in red["nodos"].items()
                    if k != mia and (str(nombre).lower() == codigo or (len(codigo) >= 8 and k.startswith(codigo)))]
        if len(hallados) != 1:
            sys.exit("no hay ningún nodo con ese código" if not hallados else "ese código vale para varios nodos: escribe más letras")
        # El mismo mensaje que comprueba la cadena (referralMessage en referrals.go).
        msg = ("NINT:REFERIDO:1\x00" + red["chain_id"] + "\x00" + mia + "\x00" + hallados[0]).encode()
        fila = {"tipo": "referido", "nodo": mia, "invitador": hallados[0], "firma": clave.sign(msg).hex()}
        try:
            print(pedir(url + "/v1/referido", json.dumps(fila).encode()).decode())
        except urllib.error.HTTPError as e:
            sys.exit(f"el buzón no aceptó el referido: {e.read().decode(errors='replace')}")
        return

    if a.orden in ("tesoreria", "proponer", "votar", "moneda", "generador"):   # tesorería votada por los nodos
        import hashlib, nint_tesoreria as te
        if a.orden == "tesoreria":
            print(pedir(url + "/v1/tesoreria").decode())
            return
        cid = json.loads(pedir(url + "/v1/red"))["chain_id"]
        if a.orden == "proponer":
            if not (a.para and a.nint and a.nint > 0 and a.motivo):
                sys.exit("proponer necesita --para cosmos1…, --nint y --motivo")
            p = {"to": a.para.strip(), "amount_unint": int(round(a.nint * 1_000_000)), "memo": a.motivo[:280], "node": mia}
            if a.pago_moneda:
                p["coin"] = a.pago_moneda.strip()
            p["id"] = hashlib.sha256(json.dumps(p, sort_keys=True).encode() + str(time.time()).encode()).hexdigest()[:16]
            p["sig"] = clave.sign(te.mensaje_propuesta(cid, p)).hex()
            fila = dict(p, tipo="propuesta_tesoreria")
        elif a.orden == "generador":
            origen = "humano"
            if a.candidata:   # la de la máquina: cualquiera puede llevarla a votación, nadie la activa solo
                info = json.loads(pedir(url + "/v1/generador"))
                cand = None
                for _, b in sorted(info.get("bloques", {}).items(), key=lambda x: int(x[0])):
                    cand = b["estado"].get("fase", {}).get("candidata") or cand
                if not cand:
                    sys.exit("no hay candidata de la máquina en curso (fase 1 o ya votada)")
                a.version, a.huella, origen = cand["receta"]["version"], cand["huella"], "maquina"
                a.motivo = a.motivo or "candidata del proponente automático (fase 2)"
            if not (a.version and a.huella and a.motivo):
                sys.exit("generador necesita --version, --huella y --motivo (o --candidata)")
            p = {"to": "", "amount_unint": 0, "generator": a.version.strip(), "generator_hash": a.huella.strip().lower(),
                 "generator_origin": origen, "memo": a.motivo[:280], "node": mia}
            p["id"] = hashlib.sha256(json.dumps(p, sort_keys=True).encode() + str(time.time()).encode()).hexdigest()[:16]
            p["sig"] = clave.sign(te.mensaje_propuesta(cid, p)).hex()
            fila = dict(p, tipo="propuesta_tesoreria")
        elif a.orden == "moneda":
            if not (a.denom and a.motivo):
                sys.exit("moneda necesita --denom ibc/… y --motivo")
            p = {"to": "", "amount_unint": 0, "denom": a.denom.strip(), "memo": a.motivo[:280], "node": mia}
            p["id"] = hashlib.sha256(json.dumps(p, sort_keys=True).encode() + str(time.time()).encode()).hexdigest()[:16]
            p["sig"] = clave.sign(te.mensaje_propuesta(cid, p)).hex()
            fila = dict(p, tipo="propuesta_tesoreria")
        else:
            if not (a.id and a.voto):
                sys.exit("votar necesita --id y --voto si|no")
            fila = {"tipo": "voto_tesoreria", "id": a.id, "node": mia, "yes": a.voto == "si",
                    "sig": clave.sign(te.mensaje_voto(cid, a.id, a.voto == "si")).hex()}
        try:
            print(pedir(url + "/v1/tesoreria", json.dumps(fila).encode()).decode())
        except urllib.error.HTTPError as e:
            sys.exit(f"el buzón no lo aceptó: {e.read().decode(errors='replace')}")
        if a.orden in ("proponer", "moneda", "generador"):
            print(f"propuesta {fila['id']}: la votación dura una semana desde que entra en una época")
        return

    if a.orden == "escalar":   # regla 8 (b): pedir escalada con fianza (hace falta depósito propio)
        import nint_escalada as es
        if not (a.recibo and a.r_e and a.r_e > 0):
            sys.exit("escalar necesita --recibo y --r-e")
        cid = json.loads(pedir(url + "/v1/red"))["chain_id"]
        fila = {"tipo": "pedido_escalada", "clave_publica": mia, "recibo": a.recibo, "r_e": a.r_e,
                "firma": clave.sign(es.mensaje_pedido(cid, a.recibo, a.r_e)).hex()}
        try:
            print(pedir(url + "/v1/escalada", json.dumps(fila).encode()).decode())
        except urllib.error.HTTPError as e:
            sys.exit(f"el buzón no aceptó el pedido: {e.read().decode(errors='replace')}")
        return

    # Traslado (nint_copia): si este nodo ya funciona en otro equipo, aquí no se sube nada.
    if traslado(d, url, clave, mia):
        print(json.dumps({"trasladado": True}))
        return
    red = json.loads(pedir(url + "/v1/red"))
    # Los pares que el nodo ya recibe por otra vía (config "pares") no se bajan aquí.
    fijos = set(cfg.get("pares", {})) | set(cfg.get("pares", {}).values())
    pares = {nombre: k for k, nombre in red["nodos"].items() if k != mia and nombre not in fijos and k not in fijos}
    (d / "pares.json").write_text(json.dumps(pares, indent=1))
    est_p = d / "enlace.json"
    est = json.loads(est_p.read_text()) if est_p.exists() else {"subido": {}}
    traidos = 0
    for nombre, k in sorted(pares.items()):
        try:
            lista = json.loads(pedir(url + f"/v1/registros/{nombre}/"))
        except Exception:
            continue
        dest = d / "ajenos" / nombre
        dest.mkdir(parents=True, exist_ok=True)
        for fichero, tam in sorted(lista.items()):
            pos = est.setdefault("traido", {}).get(f"{nombre}/{fichero}", 0)
            if tam <= pos:
                continue
            trozo = pedir(url + f"/v1/registros/{nombre}/{fichero}?desde={pos}", timeout=300)
            # Solo líneas completas y firmadas por la clave de ese nodo (el buzón no es de fiar).
            corte = trozo.rfind(b"\n") + 1
            buenas = []
            for linea in trozo[:corte].decode("utf-8", "replace").splitlines():
                try:
                    r = json.loads(linea)
                except ValueError:
                    continue
                if isinstance(r, dict) and r.get("clave_publica") == k and firma_valida(r, k):
                    buenas.append(linea)
            if buenas:
                with (dest / fichero).open("a", encoding="utf-8") as fh:
                    fh.write("\n".join(buenas) + "\n")
            est["traido"][f"{nombre}/{fichero}"] = pos + corte
            traidos += len(buenas)
    # Modelos de laboratorios con trabajo abierto: el nodo los descarga y los audita como los demás.
    (d / "modelos-laboratorio.json").write_text(json.dumps({"modelos": red.get("modelos_laboratorio", [])}))
    # Estado del generador de pruebas (las pruebas de cada época salen de aquí, no de casos fijos).
    try:
        (d / "generador.json").write_text(pedir(url + "/v1/generador").decode())
    except Exception:
        pass
    # Motor de inferencia: el activo y las versiones candidatas (el ciclo del nodo las ensaya y vota).
    try:
        (d / "motor.json").write_text(pedir(url + "/v1/motor").decode())
    except Exception:
        pass
    # Propuestas y votos de motor que firmó el ciclo del nodo, pendientes de subir.
    motor_f = d / "motor" / "salida.jsonl"
    if motor_f.exists() and mia in red["nodos"]:
        lineas = motor_f.read_text().splitlines()
        for linea in lineas[est.get("motor_subidos", 0):]:
            try:
                pedir(url + "/v1/tesoreria", linea.encode())
            except urllib.error.HTTPError:
                pass   # rechazado: no se reintenta
            except Exception:
                break
            est["motor_subidos"] = est.get("motor_subidos", 0) + 1
    # Verificaciones que el faro asignó a cada nodo (v0.4.3): el ciclo del nodo las hace primero.
    try:
        lista = json.loads(pedir(url + "/v1/epocas"))
        ultima = max((int(n) for n, fs in lista.items() if "retencion.json" in fs), default=None)
        if ultima is not None:
            ret = json.loads(pedir(f"{url}/v1/epocas/{ultima}/retencion.json"))
            (d / "asignadas.json").write_text(json.dumps({"epoca": ultima, "asignaciones": ret.get("asignaciones", {})}))
    except Exception:
        pass
    # Escaladas abiertas (para votar en el ciclo del nodo) y votos firmados pendientes de subir.
    try:
        (d / "escaladas-abiertas.json").write_text(pedir(url + "/v1/escaladas").decode())
    except Exception:
        pass
    votos_f = d / "escaladas" / "votos.jsonl"
    if votos_f.exists() and mia in red["nodos"]:
        lineas = votos_f.read_text().splitlines()
        for linea in lineas[est.get("votos_subidos", 0):]:
            try:
                pedir(url + "/v1/escalada", linea.encode())
            except urllib.error.HTTPError:
                pass   # rechazado (firma o recibo): no se reintenta
            except Exception:
                break
            est["votos_subidos"] = est.get("votos_subidos", 0) + 1
    subidos = 0
    if a.solo_bajar or mia not in red["nodos"]:   # aún sin aprobar: no se sube nada (se subirá todo al aprobarse)
        est_p.write_text(json.dumps(est))
        print(json.dumps({"pares": len(pares), "lineas_traidas": traidos, "subidos": 0, "aprobado": mia in red["nodos"]}))
        return
    for sub in ("propios", "verificaciones"):
        for f in sorted((d / sub).glob("*.jsonl")):
            clave_est = f"{sub}/{f.name}"
            ya = est["subido"].get(clave_est, 0)
            datos = f.read_bytes()
            corte = datos.rfind(b"\n") + 1
            if corte <= ya:
                continue
            while ya < corte:   # en trozos de menos de 1.5 MB, cortando por líneas
                fin = corte if corte - ya <= 1_500_000 else datos.rfind(b"\n", ya, ya + 1_500_000) + 1
                if fin <= ya:
                    fin = corte
                try:
                    r = json.loads(pedir(url + "/v1/registros", datos[ya:fin], "application/x-ndjson", timeout=300,
                                         cabeceras={"X-NINT-Equipo": equipo(d)}))
                except urllib.error.HTTPError as e:
                    if e.code == 409 and b"trasladado" in e.read():
                        marcar_trasladado(d, None)
                        est_p.write_text(json.dumps(est))
                        print(json.dumps({"trasladado": True}))
                        return
                    raise
                subidos += r.get("guardados", 0)
                ya = fin
            est["subido"][clave_est] = corte
    est_p.write_text(json.dumps(est))
    print(json.dumps({"pares": len(pares), "lineas_traidas": traidos, "subidos": subidos}))


if __name__ == "__main__":
    main()
