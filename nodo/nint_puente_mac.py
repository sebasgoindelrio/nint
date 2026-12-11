"""Puente de NINT.app 0.1 (Mac) a la versión firmada que se actualiza sola.

La app 0.1 no sabe actualizarse, pero sí baja del buzón los nint_*.py nuevos y llama a nint_enlace.py
en cada ciclo. nint_enlace.py llama a lanzar() y, solo si este equipo corre una NINT.app sin
actualizar.sh (es decir, la 0.1), se lanza en segundo plano el mismo procedimiento que usa la 0.2
(app-mac/actualizar.sh, copiado abajo): baja el .dmg de nint.ch/descargas/mac.json, comprueba sha256,
firma completa del equipo 8ZTUXET6Z6 y Gatekeeper, cambia la app y guarda la anterior. Como mucho una
vez cada 6 horas. En Windows, Linux, el nodo de operador y las apps 0.2+ no hace nada.
"""
import os, subprocess, sys
from pathlib import Path

SCRIPT = r'''#!/bin/bash
# Actualización automática de NINT.app (la llama ciclo.sh; como mucho una vez cada 6 horas).
# Lee $URL/descargas/mac.json: {"macos14": {"version", "url", "sha256"}, "macos13": {...}}.
# Si hay una versión mayor que la instalada: baja el .dmg, comprueba su sha256, lo monta y verifica la
# app (firma completa, Developer ID del equipo 8ZTUXET6Z6, aceptada por Gatekeeper, mismo identificador
# y la versión anunciada). Solo si todo pasa, cambia la app de una vez (copia al lado y mv), conserva la
# anterior para volver atrás si la nueva no arranca y vuelve a cargar las tareas en segundo plano.
# Sin ventanas ni contraseñas: si no hay permiso para escribir donde está la app, solo lo apunta.
# Pruebas: NINT_ACTUALIZACION_JSON=fichero local (permite url de fichero), NINT_ACTUALIZAR_YA=1 (sin las 6 h).
set -u
R="$NINT_R"; APP="$(cd "$R/../.." && pwd)"
DATA="${NINT_DATOS:-$HOME/Library/Application Support/NINT}"
URL="$(cat "$DATA/url" 2>/dev/null || cat "$R/url")"
EQUIPO="8ZTUXET6Z6"; REQ="anchor apple generic and certificate leaf[subject.OU] = \"$EQUIPO\""
log() { echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) actualización: $*"; }
case "$(uname -m)" in arm64) PY="$R/python-arm64/bin/python3" ;; *) PY="$R/python-x86_64/bin/python3" ;; esac
VAR=macos14; [ -f "$R/motor_local" ] && VAR=macos13
A="$DATA/actualizacion"; mkdir -p "$A"
AHORA="$(date +%s)"; ULT="$(cat "$A/ultima" 2>/dev/null || echo 0)"
[ -n "${NINT_ACTUALIZAR_YA:-}" ] || [ $((AHORA - ULT)) -ge 21600 ] || exit 0
echo "$AHORA" > "$A/ultima"

PROTO="=https"; [ -n "${NINT_ACTUALIZACION_JSON:-}" ] && PROTO="=https,file"
if [ -n "${NINT_ACTUALIZACION_JSON:-}" ]; then cp "$NINT_ACTUALIZACION_JSON" "$A/mac.json" || exit 0
else curl -fsS --proto "$PROTO" --max-time 60 -o "$A/mac.json" "$URL/descargas/mac.json" 2>/dev/null || { log "no se pudo leer mac.json"; exit 0; }; fi
INST="$(/usr/libexec/PlistBuddy -c "Print CFBundleShortVersionString" "$APP/Contents/Info.plist" 2>/dev/null)"
# Una línea: versión, url y sha256 de esta variante si es mayor que la instalada; nada si no.
read -r NUEVA DURL DSHA < <("$PY" - "$A/mac.json" "$VAR" "$INST" <<'P'
import json, re, sys
try:
    v = json.load(open(sys.argv[1]))[sys.argv[2]]
    num = lambda s: [int(x) for x in re.findall(r"\d+", s)]
    if (re.fullmatch(r"\d+(\.\d+){0,3}", v["version"]) and re.fullmatch(r"[0-9a-f]{64}", v["sha256"])
            and num(v["version"]) > num(sys.argv[3] or "0")):
        print(v["version"], v["url"], v["sha256"])
except Exception:
    pass
P
)
[ -n "${NUEVA:-}" ] || exit 0
log "hay una versión nueva: $INST -> $NUEVA ($VAR)"
D="$A/NINT-$NUEVA.dmg"
curl -fsS --proto "$PROTO" --max-time 1800 -o "$D" "$DURL" 2>/dev/null || { log "no se pudo bajar $DURL"; rm -f "$D"; exit 0; }
[ "$(shasum -a 256 "$D" | awk '{print $1}')" = "$DSHA" ] || { log "sha256 distinto: se descarta"; rm -f "$D"; exit 0; }
M="$(mktemp -d "$A/montaje.XXXX")"
quitar() { hdiutil detach -quiet "$M" 2>/dev/null || hdiutil detach -quiet -force "$M" 2>/dev/null; rmdir "$M" 2>/dev/null; rm -f "$D"; }
hdiutil attach -quiet -nobrowse -readonly -noautoopen -mountpoint "$M" "$D" 2>/dev/null || { log "no se pudo montar el .dmg"; rmdir "$M"; rm -f "$D"; exit 0; }
N="$M/NINT.app"
NV="$(/usr/libexec/PlistBuddy -c "Print CFBundleShortVersionString" "$N/Contents/Info.plist" 2>/dev/null)"
NID="$(/usr/libexec/PlistBuddy -c "Print CFBundleIdentifier" "$N/Contents/Info.plist" 2>/dev/null)"
if ! { [ "$NV" = "$NUEVA" ] && [ "$NID" = "org.nint.nodo" ] \
       && codesign --verify --deep --strict "$N" 2>/dev/null \
       && codesign --verify -R="$REQ" "$N" 2>/dev/null \
       && spctl -a -t exec "$N" 2>/dev/null; }; then
  log "la app nueva no pasa la comprobación (versión $NV, firma o Gatekeeper): se descarta"; quitar; exit 0
fi
DIR="$(dirname "$APP")"
if [ ! -w "$DIR" ] || [ ! -w "$APP" ]; then log "sin permiso para escribir en $DIR: hay que instalar $NUEVA a mano"; quitar; exit 0; fi
NUEVO="$DIR/.NINT-nuevo.app"; ANT="$DIR/.NINT-anterior.app"
rm -rf "$NUEVO"
ditto "$N" "$NUEVO" || { log "no se pudo copiar la app nueva"; rm -rf "$NUEVO"; quitar; exit 0; }
quitar
codesign --verify --deep --strict "$NUEVO" 2>/dev/null || { log "la copia no verifica: se descarta"; rm -rf "$NUEVO"; exit 0; }
U="gui/$(id -u)"
launchctl bootout "$U/org.nint.motor" 2>/dev/null
rm -rf "$ANT"; mv "$APP" "$ANT" && mv "$NUEVO" "$APP" || { log "no se pudo cambiar la app"; [ -d "$APP" ] || mv "$ANT" "$APP"; exit 0; }
# ¿Arranca la nueva? Python con lo que usa el nodo, y el motor.
NPY="$APP/Contents/Resources/python-$([ "$(uname -m)" = arm64 ] && echo arm64 || echo x86_64)/bin/python3"
MOT="$APP/Contents/Resources/motor/ollama"; [ "$VAR" = macos13 ] && MOT="$APP/Contents/Resources/motor/$([ "$(uname -m)" = arm64 ] && echo arm64 || echo x86_64)/llama-server"
if "$NPY" -c "import ssl, sqlite3, json, cryptography" 2>/dev/null && "$MOT" --version >/dev/null 2>&1; then
  log "NINT actualizada a $NUEVA (la anterior queda en $ANT)"
  # La app nueva reescribe y recarga las tareas (sin ventanas). La del ciclo no se recarga desde aquí:
  # este mismo proceso es esa tarea; su ruta no cambia y su contenido nuevo vale desde el próximo arranque.
  NINT_DESDE_CICLO=1 NINT_SIN_VENTANAS=1 NINT_FUERA_DE_APLICACIONES=1 "$APP/Contents/MacOS/NINT" >/dev/null 2>&1 \
    || log "aviso: no se pudieron recargar las tareas"
else
  log "la versión $NUEVA no arranca: se vuelve a la anterior"
  rm -rf "$DIR/.NINT-fallida.app"; mv "$APP" "$DIR/.NINT-fallida.app"; mv "$ANT" "$APP"
  launchctl bootstrap "$U" "$HOME/Library/LaunchAgents/org.nint.motor.plist" 2>/dev/null
fi
'''


def lanzar(config: Path) -> bool:
    try:
        if sys.platform != "darwin":
            return False
        data = Path(config).resolve().parent
        app_txt = data / "app"
        if not app_txt.exists():
            return False
        app = Path(app_txt.read_text().strip())
        r = app / "Contents" / "Resources"
        if not (r / "ciclo.sh").exists() or (r / "actualizar.sh").exists():
            return False                                   # no es una NINT.app, o ya sabe actualizarse
        a = data / "actualizacion"; a.mkdir(parents=True, exist_ok=True)
        s = a / "puente.sh"; s.write_text(SCRIPT)
        log = open(data / "datos" / "ciclo.log", "a")
        subprocess.Popen(["/bin/bash", str(s)], env=dict(os.environ, NINT_R=str(r), NINT_DATOS=str(data)),
                         stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True)
        return True
    except Exception:
        return False
