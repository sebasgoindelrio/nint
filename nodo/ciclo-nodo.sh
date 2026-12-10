#!/bin/bash
# Un ciclo de un nodo NINT instalado con instalar-nodo.sh (cada 20 minutos, baja prioridad):
# trae lo de los demás nodos del buzón, verifica y genera, y sube lo propio.
set -u
DIR="$(cd "$(dirname "$0")" && pwd)"
URL="$(cat "$DIR/url")"
PY="$DIR/venv/bin/python"
log() { echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) $*" >> "$DIR/datos/ciclo.log"; }
"$PY" "$DIR/nint_enlace.py" --config "$DIR/nodo.json" --url "$URL" sincronizar >> "$DIR/datos/ciclo.log" 2>&1 || log "sin conexión con el buzón (se reintenta en el siguiente ciclo)"
"$PY" "$DIR/nint_nodo.py" --config "$DIR/nodo.json" ciclo >> "$DIR/datos/ciclo.log" 2>&1
"$PY" "$DIR/nint_enlace.py" --config "$DIR/nodo.json" --url "$URL" sincronizar >> "$DIR/datos/ciclo.log" 2>&1 || true
