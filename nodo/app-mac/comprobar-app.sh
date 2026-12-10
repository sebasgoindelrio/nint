#!/bin/bash
# Lista de la app NINT: una línea por fichero con su sha256 (y "enlace -> destino" por cada enlace),
# ordenada. Su sha256 es la huella de la app, la que aprueban los nodos en la cadena.
# Uso: bash comprobar-app.sh /Applications/NINT.app | shasum -a 256
# Debe salir lo mismo que la huella publicada para esa versión (`nintred software`, lista "app").
# La huella no depende de la firma: de cada binario se mide una copia sin firma (codesign
# --remove-signature) y no se cuentan los sellos de la firma (_CodeSignature). Así la app firmada y
# notarizada que se descarga y la que cualquiera construye con construir.sh dan la misma huella.
set -eu
APP="${1:-/Applications/NINT.app}"
cd "$APP"
export LC_ALL=C
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
find . -type f ! -name ".DS_Store" ! -path "*/__pycache__/*" ! -name "*.pyc" ! -path "*/_CodeSignature/*" \
  ! -path "./Contents/CodeResources" -print0 | sort -z | while IFS= read -r -d '' f; do
  if [ "$(head -c 4 "$f" | od -An -tx1 | tr -d ' \n')" = cafebabe ] || head -c 4 "$f" | od -An -tx1 | tr -d ' \n' | grep -qE '^(cffaedfe|cefaedfe|feedfacf|feedface)$'; then
    cp "$f" "$T/b"; codesign --remove-signature "$T/b" 2>/dev/null || true
    echo "$(shasum -a 256 < "$T/b" | awk '{print $1}')  $f"
  else
    shasum -a 256 "$f"
  fi
done
find . -type l -print0 | sort -z | while IFS= read -r -d '' l; do echo "enlace $l -> $(readlink "$l")"; done
