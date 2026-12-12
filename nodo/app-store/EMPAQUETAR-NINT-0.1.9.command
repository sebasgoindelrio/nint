#!/bin/bash
# Doble clic: construye NINT 0.1.9.0 para la Microsoft Store y lo deja en Escritorio/NINT-Store/NINT-SUBIR-ESTE.msix.
#   1) construir.sh: prepara la carpeta del paquete (Python, motor, código del nodo, logotipos dorados)
#   2) empaquetar-oficial.command: la empaqueta con la herramienta oficial de Microsoft (makemsix)
set -eu
AQUI="$(cd "$(dirname "$0")" && pwd)"
W="$HOME/Documents/Codex/2026-11-28/op/work"
echo "1/2 Preparando la carpeta del paquete 0.1.9.0 (descarga el zip de llama.cpp, 25 MB, si no está)…"
bash "$AQUI/construir.sh" "$W/app-store-v2" 0.1.9.0 https://nint.ch
echo "2/2 Empaquetando con la herramienta oficial…"
bash "$AQUI/empaquetar-oficial.command"
echo; echo "LISTO. Sube Escritorio/NINT-Store/NINT-SUBIR-ESTE.msix en Partner Center (Packages) como versión 0.1.9.0."
