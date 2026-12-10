#!/bin/bash
# Construye NINT-Windows.zip (Windows 10/11, 64 bits): Python propio, el código del nodo y los
# scripts de instalación, ciclo y desinstalación. Se construye en un Mac o en Linux. Uso:
#   bash construir.sh CARPETA_DE_TRABAJO [URL_DEL_BUZON]
# Descargas fijadas por huella. El zip sale idéntico byte a byte en dos construcciones (fechas fijas,
# orden fijo), y su lista de ficheros (MANIFIESTO-APP-WINDOWS.txt) da la huella de la app.
set -eu
AQUI="$(cd "$(dirname "$0")" && pwd)"; NODO="$(cd "$AQUI/.." && pwd)"
B="$1"; URL="${2:?falta la URL del servidor NINT}"
PY_REL=20261201; PY_V=3.12.16
PY_SHA=952f83b16f7e8023bac5e1c48dba9e4c1b9a14d63341eb5433c05869093acb97
OLLAMA_V=v0.40.21; OLLAMA_SHA=fa72024c5efea1161a595d09838e045f2a100feb8ab0c01f4d5b3c9d92c64130
VERSION=0.1
mkdir -p "$B/dl"; cd "$B/dl"
baja() { [ -f "$2" ] || curl -fsSL -o "$2" "$1"; [ "$(shasum -a 256 "$2" | awk '{print $1}')" = "$3" ] || { echo "huella distinta: $2" >&2; exit 1; }; }
baja "https://github.com/astral-sh/python-build-standalone/releases/download/$PY_REL/cpython-$PY_V%2B$PY_REL-x86_64-pc-windows-msvc-install_only_stripped.tar.gz" py-win.tgz $PY_SHA
W="$B/NINT"; rm -rf "$W"; mkdir -p "$W/python" "$W/nodo"
tar xzf py-win.tgz -C "$W/python" --strip-components 1
PIP="$(command -v python3)"
"$PIP" -m pip install -q --disable-pip-version-check --only-binary=:all: --no-deps --no-compile --require-hashes \
  --platform win_amd64 --python-version 3.12 --implementation cp --target "$W/python/Lib/site-packages" \
  -r "$AQUI/requisitos-win.txt"
find "$W/python/Lib/site-packages" -name "*.dist-info" -exec rm -f {}/RECORD {}/INSTALLER {}/direct_url.json \;
rm -rf "$W/python/Lib/test" "$W/python/include" "$W/python/Lib/site-packages/bin"
find "$W" -name "__pycache__" -prune -exec rm -rf {} + ; find "$W" -name "*.pyc" -delete
FICHEROS="$(cat "$NODO/app-mac/ficheros")"
for f in $FICHEROS; do cp "$NODO/$f" "$W/nodo/"; done
( cd "$W/nodo" && shasum -a 256 $FICHEROS > SHA256SUMS.app )
echo "$FICHEROS" > "$W/ficheros"
cp "$AQUI/ciclo_app.py" "$AQUI/desinstalar.ps1" "$AQUI/Instalar NINT.cmd" "$W/"
sed -e "s/__OLLAMA_V__/$OLLAMA_V/" -e "s/__OLLAMA_SHA__/$OLLAMA_SHA/" "$AQUI/instalar.ps1" > "$W/instalar.ps1"
printf '%s' "$URL" > "$W/url"; printf '%s' "$VERSION" > "$W/version"
( cd "$W" && LC_ALL=C find . -type f -print0 | LC_ALL=C sort -z | xargs -0 shasum -a 256 ) > "$B/MANIFIESTO-APP-WINDOWS.txt"
shasum -a 256 "$B/MANIFIESTO-APP-WINDOWS.txt" | awk '{print "huella de la app de Windows: " $1}'
python3 - "$B" <<'P'
import os, sys, zipfile
b = sys.argv[1]; raiz = os.path.join(b, "NINT")
with zipfile.ZipFile(os.path.join(b, "NINT-Windows.zip"), "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
    for d, dirs, fs in os.walk(raiz):
        dirs.sort()
        for f in sorted(fs):
            p = os.path.join(d, f)
            i = zipfile.ZipInfo(os.path.relpath(p, b).replace(os.sep, "/"), (2026, 1, 1, 0, 0, 0))
            i.compress_type, i.external_attr = zipfile.ZIP_DEFLATED, 0o644 << 16
            z.writestr(i, open(p, "rb").read())
P
du -sh "$B/NINT-Windows.zip"
