"""Crea red-definitiva.json: la configuración que leen todos los validadores para arrancar la red.

Uso:
  python3 crear_red_definitiva.py plantilla.json identidad1.json identidad2.json ... \
      --hora 2026-12-17T11:00:00Z > red-definitiva.json

- plantilla.json: lo común (chain_id, network, committee = claves del servidor de NINT, nodes, accounts, policy, nintred).
- identidadN.json: lo que publica cada servidor del kit en http://IP/identidad.json
  (pub_key, node_id, ip, firmante). Cada uno pasa a "validators" con poder 10 y a "peers" (node_id@ip:26656).
  Su "firmante" (clave del firmante automático del kit) entra en el comité que certifica las épocas,
  junto a las claves de la plantilla (el servidor de NINT). El umbral es la mayoría del comité: nadie
  certifica solo y ningún equipo concreto (ni el Mac de nadie) hace falta para cerrar una época.
- --hora: genesis_time en UTC (RFC 3339). Todos los validadores escriben el mismo génesis con ella.

Comprueba lo que hace fallar el arranque (lo encontró el ensayo con 4 validadores del 12 dic 2026):
tesorería sin cuenta, etiquetas sin cuenta, claves repetidas, menos de 4 validadores.
"""
import argparse, base64, datetime, json, re, sys

PUERTO_P2P = 26656
PODER = 10


def bech32_ok(a):
    return isinstance(a, str) and re.fullmatch(r"cosmos1[02-9ac-hj-np-z]{38}", a) is not None


def crear(plantilla, identidades, hora, minimo=4, puerto=PUERTO_P2P):
    red = json.loads(json.dumps(plantilla))
    errores = []
    for campo in ("chain_id", "network", "committee", "nodes", "accounts", "policy"):
        if not red.get(campo):
            errores.append("falta " + campo)
    try:
        t = datetime.datetime.strptime(hora, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        errores.append("hora en formato 2026-12-17T11:00:00Z (UTC)")
        t = None
    vals, peers, vistas = [], [], set()
    comite = [k for k in (red.get("committee") or [])]
    for i, d in enumerate(identidades):
        pub, nid, ip = d.get("pub_key", ""), d.get("node_id", ""), d.get("ip", "")
        nombre = d.get("nombre") or f"validador-{i + 1}"
        try:
            ok = len(base64.b64decode(pub, validate=True)) == 32
        except Exception:
            ok = False
        if not ok:
            errores.append(f"{nombre}: pub_key inválida")
        if not re.fullmatch(r"[0-9a-f]{40}", nid):
            errores.append(f"{nombre}: node_id inválido")
        if not re.fullmatch(r"[0-9.]+|[0-9a-zA-Z.-]+", ip or ""):
            errores.append(f"{nombre}: falta la IP")
        if pub in vistas or nid in vistas:
            errores.append(f"{nombre}: validador repetido")
        vistas.update((pub, nid))
        fir = d.get("firmante", "")
        if not re.fullmatch(r"[0-9a-f]{64}", fir or ""):
            errores.append(f"{nombre}: falta la clave del firmante (kit v3)")
        elif fir in comite:
            errores.append(f"{nombre}: firmante repetido")
        else:
            comite.append(fir)
        vals.append({"name": nombre, "pub_key": pub, "power": PODER})
        peers.append(f"{nid}@{ip}:{puerto}")
    if len(vals) < minimo:
        errores.append(f"hacen falta al menos {minimo} validadores (hay {len(vals)}): con menos, uno caído para la red")
    pol = red.get("policy") or {}
    if pol.get("treasury_bps") and not bech32_ok(pol.get("treasury_account")):
        errores.append("policy.treasury_account: la tesorería necesita una cuenta cosmos1…")
    acc = red.get("accounts") or {}
    for etiqueta in ["relayer"] + sorted(set((red.get("nodes") or {}).values())):
        if not bech32_ok(acc.get(etiqueta)):
            errores.append(f"accounts.{etiqueta}: falta la cuenta cosmos1…")
    if red.get("test_balances"):
        errores.append("la red definitiva empieza con saldos a cero: quita test_balances")
    n = red.get("nintred") or {}
    if n and (not str(n.get("url", "")).startswith("https://nint.ch/") or not re.fullmatch(r"[0-9a-f]{64}", n.get("sha256", ""))):
        errores.append("nintred: url en https://nint.ch/ y sha256 de 64 hex")
    if errores:
        raise ValueError("\n".join(errores))
    red["committee"] = comite
    red["threshold"] = len(comite) // 2 + 1
    red.pop("p2p_listen", None)  # cada validador escucha en 0.0.0.0:26656 (lo pone nintred)
    red["genesis_time"] = t.strftime("%Y-%m-%dT%H:%M:%SZ")
    red["validators"] = vals
    red["peers"] = peers
    return red


def main():
    p = argparse.ArgumentParser()
    p.add_argument("plantilla")
    p.add_argument("identidades", nargs="+")
    p.add_argument("--hora", required=True)
    a = p.parse_args()
    ids = [json.load(open(f)) for f in a.identidades]
    try:
        red = crear(json.load(open(a.plantilla)), ids, a.hora)
    except ValueError as e:
        sys.exit("red-definitiva.json NO creada:\n" + str(e))
    json.dump(red, sys.stdout, indent=1, ensure_ascii=False)
    print()


if __name__ == "__main__":
    main()
