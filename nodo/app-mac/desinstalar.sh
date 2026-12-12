#!/bin/bash
# Desinstala el nodo NINT de este Mac: para y quita sus tareas en segundo plano (motor, ciclo, préstamo y firmante) y
# la app. Los datos del nodo (su clave, sus registros y el modelo descargado) se quedan en
# ~/Library/Application Support/NINT salvo que se pida borrarlos con --borrar-datos: sin la clave, el
# nodo no puede volver a cobrar lo que tenga pendiente. Se puede reinstalar cuando se quiera.
# Uso: bash desinstalar.sh [--borrar-datos]
set -u
U="gui/$(id -u)"; LA="$HOME/Library/LaunchAgents"
DATA="${NINT_DATOS:-$HOME/Library/Application Support/NINT}"
for l in nodo motor presta-vigia firmante; do
  launchctl bootout "$U/org.nint.$l" 2>/dev/null || true
  rm -f "$LA/org.nint.$l.plist"
done
APP="$(cat "$DATA/app" 2>/dev/null || echo /Applications/NINT.app)"
case "$APP" in */NINT.app) [ -d "$APP" ] && mv "$APP" "$HOME/.Trash/" 2>/dev/null || true ;; esac
# Copias que deja la actualización automática junto a la app (la anterior, para volver atrás).
for v in .NINT-anterior.app .NINT-nuevo.app .NINT-fallida.app; do
  [ -d "$(dirname "$APP")/$v" ] && mv "$(dirname "$APP")/$v" "$HOME/.Trash/NINT-$v-$(date +%s)" 2>/dev/null || true
done
if [ "${1:-}" = "--borrar-datos" ] && [ -d "$DATA" ]; then
  mv "$DATA" "$HOME/.Trash/NINT-datos-$(date +%Y%m%d%H%M%S)"
  echo "NINT desinstalado. Los datos (con la clave del nodo) están en la Papelera hasta que la vacíes."
else
  echo "NINT desinstalado. Los datos del nodo siguen en: $DATA"
fi
