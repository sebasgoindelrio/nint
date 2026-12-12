"""Comprobación de salud de un servidor NINT: "active" no basta para demostrar avance.

Uso en el servidor (solo lectura):
  python3 nint_salud.py /var/lib/nint --servicio nint-audit --servicio nint-generator

Sale con 0 si todo está bien, 1 si hay avisos y 2 si hay alertas. Imprime JSON.
Pensado para un temporizador systemd o cron que notifique cuando el código no sea 0.
"""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import subprocess
import time


def edad_h(path, ahora):
    return round((ahora - path.stat().st_mtime) / 3600, 2)


def comprobar(estado, servicios=(), max_trabajo_h=6.0, max_cierre_h=48.0, min_libre_gb=2.0,
              reserva=2, ahora=None, epocas=None, max_firma_h=3.0):
    estado = Path(estado)
    ahora = ahora or time.time()
    alertas, avisos, datos = [], [], {}

    for s in servicios:
        r = subprocess.run(["systemctl", "is-active", s], capture_output=True, text=True)
        datos[f"servicio:{s}"] = r.stdout.strip() or r.stderr.strip()
        if r.stdout.strip() != "active":
            alertas.append(f"servicio {s} no activo ({datos[f'servicio:{s}']})")

    bundle = estado / "bundle.json"
    if not bundle.exists():
        alertas.append("falta bundle.json")
    else:
        cp = json.loads(bundle.read_bytes())["certificate"]["checkpoint"]
        datos["altura"] = cp["height"]
        datos["tip"] = cp["tip"]
        datos["edad_cierre_h"] = edad_h(bundle, ahora)

    inbox = estado / "inbox"
    trabajos = sorted(inbox.glob("*.json")) if inbox.is_dir() else []
    nuevos = [t for t in trabajos if t.name.startswith("stream-")]
    if nuevos:
        ultimo = max(nuevos, key=lambda p: p.stat().st_mtime)
        datos["ultimo_trabajo"] = ultimo.stem
        datos["edad_ultimo_trabajo_h"] = edad_h(ultimo, ahora)
    else:
        datos["ultimo_trabajo"] = None

    plan = estado / "active.json"
    if plan.exists():
        manifest = json.loads(plan.read_bytes())
        datos["epoca_abierta"] = manifest["epoch"]
        if "deadline_unix" in manifest:
            restante = (manifest["deadline_unix"] - ahora) / 3600
            datos["horas_hasta_vencimiento"] = round(restante, 2)
            if restante < -0.25:
                alertas.append("la época abierta venció hace más de 15 min y no se ha cerrado")

    # El generador se detiene a propósito cuando la reserva está llena; en ese
    # caso un trabajo antiguo no es un fallo, pero un cierre antiguo sí avisa
    # de que faltan revisores.
    reserva_llena = False
    if nuevos:
        con_eval = [t for t in nuevos if "local_evaluation" in json.loads(t.read_bytes())]
        datos["trabajos_con_evaluacion"] = len(con_eval)
    if "edad_ultimo_trabajo_h" in datos and datos["edad_ultimo_trabajo_h"] > max_trabajo_h:
        reserva_llena = plan.exists() or datos.get("trabajos_con_evaluacion", 0) >= reserva
        (avisos if reserva_llena else alertas).append(
            f"último trabajo hace {datos['edad_ultimo_trabajo_h']} h"
            + (" (reserva llena: esperando revisión)" if reserva_llena else ""))
    if "edad_cierre_h" in datos and datos["edad_cierre_h"] > max_cierre_h:
        avisos.append(f"último cierre certificado hace {datos['edad_cierre_h']} h")

    # Red de nodos: la última época propuesta tiene que liquidarse en pocas horas.
    if epocas:
        ep = Path(epocas)
        nums = sorted(int(d.name) for d in ep.iterdir() if d.name.isdigit()) if ep.is_dir() else []
        if nums:
            ult = ep / str(nums[-1])
            datos["epoca_red"] = nums[-1]
            datos["epoca_red_liquidada"] = (ult / "LIQUIDADA").exists()
            if not datos["epoca_red_liquidada"]:
                h = edad_h(ult, ahora)
                datos["epoca_red_sin_liquidar_h"] = h
                if h > max_firma_h:
                    alertas.append(f"la época {nums[-1]} de la red lleva {h} h sin liquidarse (faltan firmas)")

    libre = shutil.disk_usage(estado).free / 2**30
    datos["libre_gb"] = round(libre, 2)
    if libre < min_libre_gb:
        alertas.append(f"solo {datos['libre_gb']} GB libres")

    nivel = "alerta" if alertas else "aviso" if avisos else "ok"
    return {"nivel": nivel, "alertas": alertas, "avisos": avisos, "datos": datos,
            "comprobado_utc": datetime.fromtimestamp(ahora, timezone.utc).isoformat(timespec="seconds")}


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("estado")
    p.add_argument("--servicio", action="append", default=[])
    p.add_argument("--max-trabajo-h", type=float, default=6.0)
    p.add_argument("--max-cierre-h", type=float, default=48.0)
    p.add_argument("--min-libre-gb", type=float, default=2.0)
    p.add_argument("--epocas", help="carpeta de épocas de la red de nodos")
    p.add_argument("--max-firma-h", type=float, default=3.0)
    a = p.parse_args()
    r = comprobar(a.estado, a.servicio, a.max_trabajo_h, a.max_cierre_h, a.min_libre_gb,
                  epocas=a.epocas, max_firma_h=a.max_firma_h)
    print(json.dumps(r, ensure_ascii=False, indent=2))
    raise SystemExit({"ok": 0, "aviso": 1, "alerta": 2}[r["nivel"]])


if __name__ == "__main__":
    main()
