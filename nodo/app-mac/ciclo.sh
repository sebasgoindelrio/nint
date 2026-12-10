#!/bin/bash
# Un ciclo del nodo de NINT.app (cada 20 minutos, baja prioridad): pone al día el código con el
# buzón (solo si cada fichero coincide con su huella), comprueba el motor y el modelo, trae lo de los
# demás nodos, verifica y genera, y sube lo propio.
set -u
R="$(cd "$(dirname "$0")" && pwd)"
DATA="${NINT_DATOS:-$HOME/Library/Application Support/NINT}"
URL="$(cat "$DATA/url")"; C="$DATA/codigo"
case "$(uname -m)" in arm64) PY="$R/python-arm64/bin/python3" ;; *) PY="$R/python-x86_64/bin/python3" ;; esac
log() { echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) $*"; }
OL="http://127.0.0.1:11435"
export OLLAMA_HOST=127.0.0.1:11435 OLLAMA_MODELS="$DATA/modelos"

# 0. Cuándo no trabaja (como en Windows): en pausa desde la app, o con batería por debajo del 40 %
# (o con batería a secas si se eligió «solo enchufado»). Se apunta y se sigue en el siguiente ciclo.
if [ -f "$DATA/pausa" ]; then log "en pausa (desde la app): este ciclo no trabaja"; exit 0; fi
BAT="$(pmset -g batt 2>/dev/null)"
if printf '%s' "$BAT" | grep -q "'Battery Power'"; then
  PCT="$(printf '%s' "$BAT" | grep -Eo '[0-9]+%' | head -1 | tr -d '%')"
  if [ -f "$DATA/solo-enchufado" ]; then log "con batería (${PCT:-?} %) y «solo enchufado»: espera a que se enchufe"; exit 0; fi
  if [ -n "$PCT" ] && [ "$PCT" -lt 40 ]; then log "con batería al $PCT %: no trabaja hasta que se enchufe o pase del 40 %"; exit 0; fi
fi
# 0b. ¿Hay una versión nueva de la app? (como mucho una vez cada 6 horas; ver actualizar.sh)
[ -f "$R/actualizar.sh" ] && bash "$R/actualizar.sh"

# 1. Código al día: se baja a una carpeta aparte y solo se cambia si todas las huellas cuadran.
FICHEROS="$(cat "$R/ficheros")"
N="$DATA/codigo.nuevo"; rm -rf "$N"; mkdir -p "$N"
if curl -fsSL --proto =https -o "$N/SHA256SUMS" "$URL/archivos/SHA256SUMS" 2>/dev/null \
   && ! cmp -s "$N/SHA256SUMS" "$C/SHA256SUMS"; then
  # Los módulos nuevos del nodo (nint_*.py) que publique la red también se bajan, con su huella.
  FICHEROS="$(printf '%s\n' $FICHEROS $(awk '$2 ~ /^nint_[a-z0-9_]+\.py$/ {print $2}' "$N/SHA256SUMS") | sort -u)"
  ok=1
  for f in $FICHEROS; do
    curl -fsSL --proto =https -o "$N/$f" "$URL/archivos/$f" 2>/dev/null || { ok=0; break; }
    e="$(awk -v f="$f" '$2==f {print $1}' "$N/SHA256SUMS")"; r="$(shasum -a 256 "$N/$f" | awk '{print $1}')"
    [ -n "$e" ] && [ "$e" = "$r" ] || { ok=0; log "huella distinta en $f: no se actualiza"; break; }
  done
  [ $ok = 1 ] && { cp "$N/"* "$C/"; log "código del nodo actualizado"; }
fi
rm -rf "$N"

# 2. Motor: si no responde, se relanza; modelo de la red descargado si falta.
# (Variante llama.cpp: no hay Ollama; nint_nodo.py arranca llama-server y baja el modelo él mismo.)
if [ -f "$R/motor_local" ]; then :
elif ! curl -fsS "$OL/api/version" >/dev/null 2>&1; then
  launchctl kickstart -k "gui/$(id -u)/org.nint.motor" 2>/dev/null || (nohup "$R/motor/ollama" serve >> "$DATA/datos/motor.log" 2>&1 &)
  for _ in $(seq 1 30); do curl -fsS "$OL/api/version" >/dev/null 2>&1 && break; sleep 2; done
fi
[ -f "$R/motor_local" ] || for m in $("$PY" -c 'import json,sys; [print(x["nombre"]) for x in json.load(open(sys.argv[1]))["modelos"]]' "$C/modelos.json"); do
  "$R/motor/ollama" show "$m" >/dev/null 2>&1 || { log "descargando el modelo $m"; "$R/motor/ollama" pull "$m" >/dev/null 2>&1 || log "no se pudo descargar $m"; }
done

# 3. Trabajo del nodo (NINT_SOLO_BAJAR=1: prueba sin subir nada a la red).
cd "$DATA"
SB=""; [ -n "${NINT_SOLO_BAJAR:-}" ] && SB="--solo-bajar"
"$PY" "$C/nint_enlace.py" --config "$DATA/nodo.json" --url "$URL" $SB sincronizar || log "sin conexión con el buzón (se reintenta en el siguiente ciclo)"
"$PY" "$C/nint_nodo.py" --config "$DATA/nodo.json" ciclo
"$PY" "$C/nint_enlace.py" --config "$DATA/nodo.json" --url "$URL" $SB sincronizar || true
