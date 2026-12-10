#!/bin/bash
# Prueba llama.cpp (la versión candidata que publica GitHub) contra el Ollama de este Mac con el
# modelo actual de la red. Comprueba la huella sha256 de la descarga antes de usarla. No sube nada.
set -eu
D="$(cd "$(dirname "$0")" && pwd)"
PY="$HOME/Library/NINT-nodo/venv/bin/python"
T="$HOME/Library/NINT-nodo/ensayo-llamacpp"; mkdir -p "$T"
cd "$D"
echo "1/3 Leyendo la versión de llama.cpp en GitHub…"
"$PY" nint_motor.py vigia --salida "$T/manifiestos"
echo "2/3 Descargando y comprobando la huella…  3/3 Ensayando (unos minutos)…"
"$PY" nint_motor.py ensayo "$(ls -t "$T/manifiestos"/*.json | head -1)" --modelos "$HOME/Library/NINT-nodo/modelos.json" \
  --casos "$HOME/Library/NINT-nodo/casos.json" --dir "$T/motores" | tee "$T/resultado.json"
echo; echo "Hecho. Resultado guardado en $T/resultado.json"
