#!/bin/bash
# Construye NINT-<versión>.msix para la Microsoft Store desde un Mac o Linux (sin firmar: la tienda lo firma).
#   bash construir.sh CARPETA_DE_TRABAJO [VERSION] [URL_DEL_BUZON]
# Todo lo que se baja va fijado por sha256. Dentro del paquete:
#   python\      Python 3.12 para Windows + cryptography/certifi (ruedas fijadas por huella)
#   motor\       Ollama para Windows, solo la parte de procesador (sin CUDA/ROCm/Vulkan)
#   app\         nint_store.py (ventana + trabajo de fondo) y app\nodo\ (código del nodo, fijo)
#   assets\      logotipos dorados (app-store/assets, hechos con dibujar_iconos.py)
set -eu
AQUI="$(cd "$(dirname "$0")" && pwd)"; NODO="$(cd "$AQUI/.." && pwd)"
B="$1"; VERSION="${2:-0.1.0.0}"; URL="${3:-https://nint.ch}"
PY_REL=20261201; PY_V=3.12.16
PY_SHA=952f83b16f7e8023bac5e1c48dba9e4c1b9a14d63341eb5433c05869093acb97
OLLAMA_V=v0.40.21; OLLAMA_SHA=fa72024c5efea1161a595d09838e045f2a100feb8ab0c01f4d5b3c9d92c64130
mkdir -p "$B/dl"; cd "$B/dl"
baja() { [ -f "$2" ] || { curl -fsSL -o "$2.parcial" "$1" && mv "$2.parcial" "$2"; }
         [ "$(shasum -a 256 "$2" | awk '{print $1}')" = "$3" ] || { echo "huella distinta: $2" >&2; exit 1; }; }
baja "https://github.com/astral-sh/python-build-standalone/releases/download/$PY_REL/cpython-$PY_V%2B$PY_REL-x86_64-pc-windows-msvc-install_only_stripped.tar.gz" py-win.tgz $PY_SHA
baja "https://github.com/ollama/ollama/releases/download/$OLLAMA_V/ollama-windows-amd64.zip" ollama-win.zip $OLLAMA_SHA

W="$B/paquete"; rm -rf "$W"; mkdir -p "$W/python" "$W/app/nodo" "$W/motor" "$W/assets"
tar xzf py-win.tgz -C "$W/python" --strip-components 1
python3 -m pip install -q --disable-pip-version-check --only-binary=:all: --no-deps --no-compile --require-hashes \
  --platform win_amd64 --python-version 3.12 --implementation cp --target "$W/python/Lib/site-packages" \
  -r "$NODO/app-windows/requisitos-win.txt"
find "$W/python/Lib/site-packages" -name "*.dist-info" -exec rm -f {}/RECORD {}/INSTALLER {}/direct_url.json \;
rm -rf "$W/python/Lib/test" "$W/python/Lib/idlelib" "$W/python/Lib/ensurepip" "$W/python/include" \
       "$W/python/Lib/site-packages/bin" "$W/python/Scripts"
find "$W" -name "__pycache__" -prune -exec rm -rf {} + ; find "$W" -name "*.pyc" -delete
# app\ en sys.path para "pythonw -m nint_store" (la ruta de un .pth es relativa a site-packages).
printf '../../../app\n' > "$W/python/Lib/site-packages/nint-app.pth"

python3 - ollama-win.zip "$W/motor" <<'P'
import sys, zipfile, pathlib
z = zipfile.ZipFile(sys.argv[1]); dest = pathlib.Path(sys.argv[2]).resolve()
for n in z.namelist():
    low = n.lower()
    if any(x in low for x in ("cuda", "rocm", "vulkan", "mlx")) or n.endswith("/"):
        continue
    p = (dest / n).resolve()
    assert str(p).startswith(str(dest)), n
    p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(z.read(n))
P

for f in $(cat "$NODO/app-mac/ficheros"); do cp "$NODO/$f" "$W/app/nodo/"; done
cp "$AQUI/nint_store.py" "$W/app/"
printf '%s' "$URL" > "$W/app/url"; printf '%s' "$VERSION" > "$W/app/version"
cp "$AQUI"/assets/*.png "$W/assets/"        # logotipos dorados (dibujar_iconos.py)
sed "s/__VERSION__/$VERSION/" "$AQUI/AppxManifest.xml" > "$W/AppxManifest.xml"

# Nombres de fichero que la tienda no acepta (espacios y otros raros se codifican, pero mejor saberlo).
( cd "$W" && LC_ALL=C find . -type f | LC_ALL=C grep -n '[^A-Za-z0-9._/+-]' | head -5 ) || true
( cd "$W" && LC_ALL=C find . -type f -print0 | LC_ALL=C sort -z | xargs -0 shasum -a 256 ) > "$B/MANIFIESTO-APP-STORE.txt"
python3 "$AQUI/msix.py" "$W" "$B/NINT-$VERSION.msix"
shasum -a 256 "$B/NINT-$VERSION.msix"
