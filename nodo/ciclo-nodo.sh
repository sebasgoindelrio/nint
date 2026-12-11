#!/bin/bash
# Un ciclo de un nodo NINT instalado con instalar-nodo.sh (cada 20 minutos, baja prioridad):
# trae lo de los demás nodos del buzón, verifica y genera, y sube lo propio.
set -u
DIR="$(cd "$(dirname "$0")" && pwd)"
URL="$(cat "$DIR/url")"
PY="$DIR/venv/bin/python"
log() { echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) $*" >> "$DIR/datos/ciclo.log"; }
sha() { (shasum -a 256 "$1" 2>/dev/null || sha256sum "$1") | awk '{print $1}'; }
# Código al día (como la app del Mac): se baja aparte y solo se cambia si TODAS las huellas cuadran con
# SHA256SUMS. Entran los módulos nint_*.py nuevos que publique la red (p. ej. nint_presta.py) y este ciclo.
N="$DIR/codigo.nuevo"; rm -rf "$N"; mkdir -p "$N"
if curl -fsSL --proto =https -o "$N/SHA256SUMS" "$URL/archivos/SHA256SUMS" 2>/dev/null && ! cmp -s "$N/SHA256SUMS" "$DIR/SHA256SUMS"; then
  ok=1
  for f in $(awk '$2 ~ /^nint_[a-z0-9_]+\.py$/ || $2 == "casos.json" || $2 == "modelos.json" || $2 == "ciclo-nodo.sh" {print $2}' "$N/SHA256SUMS"); do
    curl -fsSL --proto =https -o "$N/$f" "$URL/archivos/$f" 2>/dev/null || { ok=0; break; }
    [ "$(awk -v f="$f" '$2==f {print $1}' "$N/SHA256SUMS")" = "$(sha "$N/$f")" ] || { ok=0; log "huella distinta en $f: no se actualiza"; break; }
  done
  # mv (no cp): este mismo ciclo-nodo.sh se está ejecutando y bash lo lee a trozos; mv lo cambia sin tocarlo.
  [ $ok = 1 ] && { chmod 700 "$N/ciclo-nodo.sh" 2>/dev/null; for f in "$N/"*; do mv -f "$f" "$DIR/"; done; log "código del nodo actualizado"; }
fi
rm -rf "$N"
"$PY" "$DIR/nint_enlace.py" --config "$DIR/nodo.json" --url "$URL" sincronizar >> "$DIR/datos/ciclo.log" 2>&1 || log "sin conexión con el buzón (se reintenta en el siguiente ciclo)"
"$PY" "$DIR/nint_nodo.py" --config "$DIR/nodo.json" ciclo >> "$DIR/datos/ciclo.log" 2>&1
"$PY" "$DIR/nint_enlace.py" --config "$DIR/nodo.json" --url "$URL" sincronizar >> "$DIR/datos/ciclo.log" 2>&1 || true
