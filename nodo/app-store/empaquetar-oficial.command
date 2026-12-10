#!/bin/bash
# Empaqueta NINT para la Microsoft Store con la herramienta oficial de Microsoft (makemsix, del SDK de
# código abierto microsoft/msix-packaging). La primera vez la compila (5-15 minutos); después tarda poco.
# Deja el paquete en Escritorio/NINT-Store/NINT-SUBIR-ESTE.msix.
set -eu
W="$HOME/Documents/Codex/2026-11-28/op/work"
SDK="$W/msix-packaging"; PAQ="$W/app-store-v2/paquete"; OUT="$HOME/Desktop/NINT-Store/NINT-SUBIR-ESTE.msix"
[ -d "$PAQ" ] || { echo "No encuentro la carpeta del paquete: $PAQ"; exit 1; }
command -v cmake >/dev/null || brew install cmake
M="$(find "$SDK/.vs" -type f -name makemsix -perm -u+x 2>/dev/null | head -1)"
if [ -z "$M" ]; then
  echo "1/2 Compilando la herramienta oficial de Microsoft (la primera vez, 5-15 minutos)…"
  ( cd "$SDK" && ./makemac.sh --pack --skip-samples --skip-tests -arch "$(uname -m)" > "$W/msix-build.log" 2>&1 ) \
    || { echo "Falló la compilación. Últimas líneas:"; tail -20 "$W/msix-build.log"; exit 1; }
  M="$(find "$SDK/.vs" -type f -name makemsix -perm -u+x | head -1)"
fi
echo "2/2 Empaquetando…"
rm -f "$OUT"; mkdir -p "$(dirname "$OUT")"
"$M" pack -d "$PAQ" -p "$OUT"
ls -lh "$OUT" && shasum -a 256 "$OUT"
echo; echo "LISTO: sube $OUT en Partner Center (Packages)."
