#!/bin/bash
# Instala el nodo pasivo en el servidor Linux (ejecutar como root en el servidor).
# No toca nint-audit ni nint-generator. Uso: instalar-servidor.sh <carpeta-con-los-archivos> [clave-publica-del-par-mac]
# Desinstalar: systemctl disable --now nint-nodo.timer; rm /etc/systemd/system/nint-nodo.*; rm -r /opt/nint-nodo
set -eu
SRC="$1"; PAR="${2:-}"
id nintnodo >/dev/null 2>&1 || useradd --system --home-dir /var/lib/nint-nodo --shell /usr/sbin/nologin nintnodo
install -d -o root -g root -m 755 /opt/nint-nodo
install -m 644 "$SRC"/{nint_nodo.py,nint_policy_v2.py,casos.json,modelos.json} /opt/nint-nodo/
install -d -o nintnodo -g nintnodo -m 750 /var/lib/nint-nodo /var/lib/nint-nodo/ajenos /var/lib/nint-nodo/ajenos/mac
PARES='{}'; [ -n "$PAR" ] && PARES="{\"mac\": \"$PAR\"}"
cat > /var/lib/nint-nodo/nodo.json <<J
{"nodo": "servidor", "dir": ".", "casos": "/opt/nint-nodo/casos.json", "modelos": "/opt/nint-nodo/modelos.json",
 "por_ciclo": 2, "verificar_por_ciclo": 4, "umbral": 1.2, "pares": $PARES}
J
chown nintnodo:nintnodo /var/lib/nint-nodo/nodo.json
[ -f /var/lib/nint-nodo/clave.pem ] || sudo -u nintnodo /opt/nint/.venv/bin/python /opt/nint-nodo/nint_nodo.py --config /var/lib/nint-nodo/nodo.json clave >/dev/null
install -d /etc/systemd/system/ollama.service.d
install -m 644 "$SRC/ollama-limites.conf" /etc/systemd/system/ollama.service.d/limites.conf
install -m 644 "$SRC"/nint-nodo.{service,timer} /etc/systemd/system/
systemctl daemon-reload
systemctl restart ollama
systemctl enable --now nint-nodo.timer
echo "CLAVE_PUBLICA_SERVIDOR=$(sudo -u nintnodo /opt/nint/.venv/bin/python /opt/nint-nodo/nint_nodo.py --config /var/lib/nint-nodo/nodo.json clave)"
