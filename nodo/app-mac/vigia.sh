#!/bin/bash
# Consulta de la orden de préstamo (0.5.1): cada minuto (tarea org.nint.presta-vigia). nint_presta.py vigia
# hace como mucho una consulta pequeña por minuto (el servidor contesta 304 si nada cambió) y solo arranca
# o para el préstamo cuando la orden cambia. Respeta lo mismo que el ciclo: pausa, batería y «no prestar».
set -u
R="$(cd "$(dirname "$0")" && pwd)"
DATA="${NINT_DATOS:-$HOME/Library/Application Support/NINT}"; C="$DATA/codigo"
case "$(uname -m)" in arm64) PY="$R/python-arm64/bin/python3" ;; *) PY="$R/python-x86_64/bin/python3" ;; esac
[ -f "$C/nint_presta.py" ] && [ -f "$DATA/nodo.json" ] || exit 0
[ -f "$DATA/pausa" ] || [ -f "$DATA/no-prestar" ] || [ -f "$DATA/datos/no-prestar" ] && exit 0
BAT="$(pmset -g batt 2>/dev/null)"
if printf '%s' "$BAT" | grep -q "'Battery Power'"; then
  [ -f "$DATA/solo-enchufado" ] && exit 0
  PCT="$(printf '%s' "$BAT" | grep -Eo '[0-9]+%' | head -1 | tr -d '%')"
  [ -n "$PCT" ] && [ "$PCT" -lt 40 ] && exit 0
fi
cd "$DATA" && exec "$PY" "$C/nint_presta.py" vigia --config "$DATA/nodo.json"
