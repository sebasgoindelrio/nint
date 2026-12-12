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

# 1. Código al día: se baja a una carpeta aparte y solo se cambia si la lista de huellas va FIRMADA con la
# llave de código de NINT (0.6; la llave no está en el servidor, la parte pública va en esta app firmada por
# Apple: $R/nint_codigo_firmado.py) y todas las huellas cuadran. Sin firma válida se sigue con lo que había.
FICHEROS="$(cat "$R/ficheros")"
N="$DATA/codigo.nuevo"; rm -rf "$N"; mkdir -p "$N"
if curl -fsSL --proto =https -o "$N/SHA256SUMS" "$URL/archivos/SHA256SUMS" 2>/dev/null \
   && ! cmp -s "$N/SHA256SUMS" "$C/SHA256SUMS" \
   && { curl -fsSL --proto =https -o "$N/SHA256SUMS.firma" "$URL/archivos/SHA256SUMS.firma" 2>/dev/null \
        && "$PY" "$R/nint_codigo_firmado.py" verificar "$N/SHA256SUMS" "$N/SHA256SUMS.firma" --estado "$DATA/codigo-serie" >/dev/null \
        || { log "lista de huellas sin firma válida: el código no se actualiza"; false; }; }; then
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

# 1b. Nodo pasado a otro equipo (Copia y traspaso, nint_copia.py): este equipo ya no trabaja para él.
if [ -f "$DATA/datos/trasladado.json" ]; then log "este nodo funciona ahora en otro equipo: este ciclo no trabaja"; exit 0; fi

# 2. Motor: si no responde, se relanza; modelo de la red descargado si falta.
# (Variante llama.cpp: no hay Ollama; nint_nodo.py arranca llama-server y baja el modelo él mismo.)
if [ -f "$R/motor_local" ]; then :
elif ! curl -fsS "$OL/api/version" >/dev/null 2>&1; then
  launchctl kickstart -k "gui/$(id -u)/org.nint.motor" 2>/dev/null || (nohup "$R/motor/ollama" serve >> "$DATA/datos/motor.log" 2>&1 &)
  for _ in $(seq 1 30); do curl -fsS "$OL/api/version" >/dev/null 2>&1 && break; sleep 2; done
fi
[ -f "$R/motor_local" ] || for m in $("$PY" -c 'import json,sys; g=round(int(sys.argv[2])/1024**3); [print(x["nombre"]) for x in json.load(open(sys.argv[1]))["modelos"] if g >= float(x.get("min_ram_gb") or 0)]' "$C/modelos.json" "$(sysctl -n hw.memsize)"); do
  "$R/motor/ollama" show "$m" >/dev/null 2>&1 || { log "descargando el modelo $m"; "$R/motor/ollama" pull "$m" >/dev/null 2>&1 || log "no se pudo descargar $m"; }
done

# 3. Trabajo del nodo (NINT_SOLO_BAJAR=1: prueba sin subir nada a la red).
cd "$DATA"
SB=""; [ -n "${NINT_SOLO_BAJAR:-}" ] && SB="--solo-bajar"
"$PY" "$C/nint_enlace.py" --config "$DATA/nodo.json" --url "$URL" $SB sincronizar || log "sin conexión con el buzón (se reintenta en el siguiente ciclo)"
"$PY" "$C/nint_nodo.py" --config "$DATA/nodo.json" ciclo
"$PY" "$C/nint_enlace.py" --config "$DATA/nodo.json" --url "$URL" $SB sincronizar || true

# 4. Número de nodo fundador e invitados (una vez por hora; la app lo enseña al abrirla).
F="$DATA/fundador.json"
if [ -f "$C/nint_app.py" ] && { [ ! -f "$F" ] || [ -n "$(find "$F" -mmin +55 2>/dev/null)" ]; }; then
  "$PY" "$C/nint_app.py" --config "$DATA/nodo.json" --url "$URL" fundador 2>/dev/null | tail -1 > "$F.tmp"
  grep -q '"orden"' "$F.tmp" && mv "$F.tmp" "$F" || rm -f "$F.tmp"
fi

# 5. Firmante del comité (0.4), como en la app de Windows: solo si la llave de este nodo está en el comité
# de la red (red.json del buzón). Usa la llave del nodo; su código vive en firmante/codigo y se pone al
# 0.6: su código es el del nodo, ya comprobado con firma en el paso 1 (se copia en cada ciclo y el firmante
# no se pone al día por su cuenta). Si no está en el comité, no hace nada (ni baja épocas).
F="$DATA/firmante"; RN="$R/nodo"
MIA="$("$PY" "$C/nint_nodo.py" --config "$DATA/nodo.json" clave 2>/dev/null)"
if [ ${#MIA} = 64 ] && [ -f "$RN/nint_firmante_red.py" ] \
   && curl -fsS --proto =https --max-time 60 "$URL/archivos/red.json" 2>/dev/null \
      | "$PY" -c 'import json,sys; sys.exit(0 if sys.argv[1] in json.load(sys.stdin).get("committee", []) else 1)' "$MIA"; then
  mkdir -p "$F/codigo"; chmod 700 "$F"
  # Si el nodo se recuperó de una copia (otra llave), el firmante pasa a la llave nueva; la vieja se aparta.
  if [ -f "$F/clave.pem" ] && [ "$("$PY" -c 'import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); from nint_nodo import cargar_clave, publica; print(publica(cargar_clave(Path(sys.argv[2]))))' "$C" "$F/clave.pem" 2>/dev/null)" != "$MIA" ]; then
    mv "$F/clave.pem" "$F/clave-anterior-$(date +%s).pem"
  fi
  [ -f "$F/clave.pem" ] || { cp "$DATA/datos/clave.pem" "$F/clave.pem"; chmod 600 "$F/clave.pem"; log "firmante: esta llave está en el comité; empieza a firmar"; }
  for f in nint_epoca.py nint_sorteo.py nint_emision.py nint_escalada.py nint_tesoreria.py nint_clientes.py nint_generador.py \
           nint_generador_ia.py nint_nodo.py nint_policy_v2.py nint_firmante.py nint_firmante_red.py nint_codigo_firmado.py modelos.json; do
    cp "$C/$f" "$F/codigo/" 2>/dev/null || cp "$RN/$f" "$F/codigo/" 2>/dev/null
  done
  cp "$R/nint_codigo_firmado.py" "$F/codigo/"         # la comprobación de firma siempre la de la app
  "$PY" "$F/codigo/nint_firmante_red.py" --dir "$F" --url "$URL" --log "$F/firmante.log" --sin-actualizar-codigo || log "firmante: ciclo con error (ver firmante/firmante.log)"
fi

# 6. Votaciones nuevas (0.5): una notificación del sistema por votación, solo si no votó ni delega.
# Al abrir NINT después, la ventana va directa a Votar (fichero «abrir-votar»).
if [ -f "$C/nint_app.py" ]; then
  IDI="$("$PY" -c 'import json,sys; print(json.load(open(sys.argv[1])).get("idioma",""))' "$DATA/ajustes.json" 2>/dev/null)"
  [ -n "$IDI" ] || IDI="$(defaults read -g AppleLanguages 2>/dev/null | tr -d ' "(),\n' | cut -c1-2)"
  "$PY" "$C/nint_app.py" --config "$DATA/nodo.json" --url "$URL" votaciones 2>/dev/null | tail -1 \
  | "$PY" -c '
import json, sys, subprocess
from pathlib import Path
data, idi = Path(sys.argv[1]), ("es" if sys.argv[2] == "es" else "en")
d = json.loads(sys.stdin.read() or "{}")
if d.get("error") or d.get("mi_delegado"):
    sys.exit(0)
p = data / "votos-avisados.json"
vistas = json.loads(p.read_text()) if p.exists() else []
for x in d.get("votaciones") or []:
    if x.get("id") in vistas or x.get("mi_voto") is not None:
        continue
    t = (x.get("titulo_es" if idi == "es" else "titulo_en") or x.get("id", "")).replace(chr(34), chr(39)).replace(chr(92), "/")
    msg = ("Hay una votación nueva en NINT: " + t + ". Abre NINT para votar.") if idi == "es" else ("There is a new vote in NINT: " + t + ". Open NINT to vote.")
    subprocess.run(["osascript", "-e", "display notification \"" + msg + "\" with title \"NINT\""], capture_output=True)
    vistas.append(x.get("id")); (data / "abrir-votar").touch()
p.write_text(json.dumps(vistas[-200:]))
' "$DATA" "$IDI" || true
fi
