#!/bin/bash
# Un ciclo de un nodo NINT instalado con instalar-nodo.sh (cada 20 minutos, baja prioridad):
# trae lo de los demás nodos del buzón, verifica y genera, y sube lo propio.
set -u
DIR="$(cd "$(dirname "$0")" && pwd)"
URL="$(cat "$DIR/url")"
PY="$DIR/venv/bin/python"
log() { echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) $*" >> "$DIR/datos/ciclo.log"; }
sha() { (shasum -a 256 "$1" 2>/dev/null || sha256sum "$1") | awk '{print $1}'; }
# Código al día (como la app del Mac): se baja aparte y solo se cambia si la lista de huellas SHA256SUMS va
# FIRMADA con la llave de código de NINT (que no está en el servidor; la parte pública va en
# nint_codigo_firmado.py, ya instalado aquí) y TODAS las huellas cuadran. Sin firma válida, nada cambia.
# Entran los módulos nint_*.py nuevos que publique la red (p. ej. nint_presta.py) y este ciclo.
N="$DIR/codigo.nuevo"; rm -rf "$N"; mkdir -p "$N"
if curl -fsSL --proto =https -o "$N/SHA256SUMS" "$URL/archivos/SHA256SUMS" 2>/dev/null && ! cmp -s "$N/SHA256SUMS" "$DIR/SHA256SUMS" \
   && { [ -f "$DIR/nint_codigo_firmado.py" ] \
        && curl -fsSL --proto =https -o "$N/SHA256SUMS.firma" "$URL/archivos/SHA256SUMS.firma" 2>/dev/null \
        && "$PY" "$DIR/nint_codigo_firmado.py" verificar "$N/SHA256SUMS" "$N/SHA256SUMS.firma" --estado "$DIR/datos/codigo-serie" >/dev/null \
        || { log "lista de huellas sin firma válida: el código no se actualiza"; false; }; }; then
  ok=1
  for f in $(awk '$2 ~ /^nint_[a-z0-9_]+\.py$/ || $2 == "casos.json" || $2 == "modelos.json" || $2 == "ciclo-nodo.sh" {print $2}' "$N/SHA256SUMS"); do
    curl -fsSL --proto =https -o "$N/$f" "$URL/archivos/$f" 2>/dev/null || { ok=0; break; }
    [ "$(awk -v f="$f" '$2==f {print $1}' "$N/SHA256SUMS")" = "$(sha "$N/$f")" ] || { ok=0; log "huella distinta en $f: no se actualiza"; break; }
  done
  # mv (no cp): este mismo ciclo-nodo.sh se está ejecutando y bash lo lee a trozos; mv lo cambia sin tocarlo.
  [ $ok = 1 ] && { chmod 700 "$N/ciclo-nodo.sh" 2>/dev/null; for f in "$N/"*; do mv -f "$f" "$DIR/"; done; log "código del nodo actualizado"; }
fi
rm -rf "$N"
# Vigía del préstamo (una vez): cada minuto una consulta barata a la orden de préstamo (304 si no cambió), para
# que el préstamo empiece en 1-2 minutos y no en el siguiente ciclo. Mismo modo que el ciclo (systemd, launchd o cron).
if [ -f "$DIR/nint_presta.py" ] && [ ! -f "$DIR/datos/vigia-instalada" ]; then
  V="$PY $DIR/nint_presta.py vigia --config $DIR/nodo.json"
  UD="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"; PL="$HOME/Library/LaunchAgents/org.nint.nodo-red.plist"
  if [ -f "$UD/nint-nodo-red.timer" ]; then
    printf '[Unit]\nDescription=Nodo NINT: orden de préstamo\n[Service]\nType=oneshot\nNice=10\nIOSchedulingClass=idle\nExecStart=%s\n' "$V" > "$UD/nint-presta-vigia.service"
    printf '[Unit]\nDescription=Nodo NINT: orden de préstamo cada minuto\n[Timer]\nOnBootSec=3min\nOnUnitActiveSec=1min\n[Install]\nWantedBy=timers.target\n' > "$UD/nint-presta-vigia.timer"
    systemctl --user daemon-reload && systemctl --user enable --now nint-presta-vigia.timer >/dev/null 2>&1 \
      && { echo "systemctl --user disable --now nint-presta-vigia.timer; rm -f \"$UD\"/nint-presta-vigia.*" >> "$DIR/desinstalar.sh"; touch "$DIR/datos/vigia-instalada"; }
  elif [ -f "$PL" ]; then
    VP="$HOME/Library/LaunchAgents/org.nint.presta-vigia.plist"
    printf '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n<plist version="1.0"><dict><key>Label</key><string>org.nint.presta-vigia</string><key>ProgramArguments</key><array><string>%s</string><string>%s/nint_presta.py</string><string>vigia</string><string>--config</string><string>%s/nodo.json</string></array><key>StartInterval</key><integer>60</integer><key>ProcessType</key><string>Background</string><key>Nice</key><integer>10</integer><key>StandardOutPath</key><string>/dev/null</string><key>StandardErrorPath</key><string>/dev/null</string></dict></plist>\n' "$PY" "$DIR" "$DIR" > "$VP"
    launchctl bootstrap "gui/$(id -u)" "$VP" 2>/dev/null \
      && { echo "launchctl bootout gui/\$(id -u)/org.nint.presta-vigia 2>/dev/null; rm -f \"$VP\"" >> "$DIR/desinstalar.sh"; touch "$DIR/datos/vigia-instalada"; }
  elif crontab -l 2>/dev/null | grep -q nint-nodo/ciclo-nodo.sh; then
    ( crontab -l 2>/dev/null | grep -v "nint_presta.py vigia"; echo "* * * * * nice -n 10 $V >/dev/null 2>&1" ) | crontab - \
      && { echo "crontab -l | grep -v 'nint_presta.py vigia' | crontab -" >> "$DIR/desinstalar.sh"; touch "$DIR/datos/vigia-instalada"; }
  fi
  [ -f "$DIR/datos/vigia-instalada" ] && log "vigía del préstamo instalada (cada minuto)"
fi
"$PY" "$DIR/nint_enlace.py" --config "$DIR/nodo.json" --url "$URL" sincronizar >> "$DIR/datos/ciclo.log" 2>&1 || log "sin conexión con el buzón (se reintenta en el siguiente ciclo)"
"$PY" "$DIR/nint_nodo.py" --config "$DIR/nodo.json" ciclo >> "$DIR/datos/ciclo.log" 2>&1
"$PY" "$DIR/nint_enlace.py" --config "$DIR/nodo.json" --url "$URL" sincronizar >> "$DIR/datos/ciclo.log" 2>&1 || true
