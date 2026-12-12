#!/bin/bash
# Construye NINT-<versión>.msix para la Microsoft Store desde un Mac o Linux (sin firmar: la tienda lo firma).
#   bash construir.sh CARPETA_DE_TRABAJO [VERSION] [URL_DEL_BUZON]
# Todo lo que se baja va fijado por sha256. Dentro del paquete:
#   python\      Python 3.12 para Windows + cryptography/certifi (ruedas fijadas por huella)
#   motor\       Ollama para Windows: procesador + Vulkan (tarjetas NVIDIA, AMD e Intel, ~41 MB); sin CUDA (~2 GB) ni ROCm
#   trozo\       llama.cpp oficial b12977 (CPU): ggml-rpc-server.exe para prestar memoria y llama-server.exe
#                para coordinar un modelo partido (0.1.7), con sus DLL y el runtime de Visual C++
#   app\         nint_store.py (ventana + trabajo de fondo) y app\nodo\ (código del nodo, fijo)
#   assets\      logotipos dorados (app-store/assets, hechos con dibujar_iconos.py)
set -eu
AQUI="$(cd "$(dirname "$0")" && pwd)"; NODO="$(cd "$AQUI/.." && pwd)"
B="$1"; VERSION="${2:-0.1.0.0}"; URL="${3:-https://nint.ch}"
PY_REL=20261201; PY_V=3.12.16
PY_SHA=952f83b16f7e8023bac5e1c48dba9e4c1b9a14d63341eb5433c05869093acb97
OLLAMA_V=v0.40.21; OLLAMA_SHA=fa72024c5efea1161a595d09838e045f2a100feb8ab0c01f4d5b3c9d92c64130
# llama.cpp: la misma versión y el mismo zip que fija la red en presta.json ("motor" → windows-x86_64)
LLAMA_V=b12977; LLAMA_SHA=1c61e1b217253870cd32b1f8b066c8d9873776b30a3f26720f33468361dd78f8
mkdir -p "$B/dl"; cd "$B/dl"
baja() { [ -f "$2" ] || { curl -fsSL -o "$2.parcial" "$1" && mv "$2.parcial" "$2"; }
         [ "$(shasum -a 256 "$2" | awk '{print $1}')" = "$3" ] || { echo "huella distinta: $2" >&2; exit 1; }; }
baja "https://github.com/astral-sh/python-build-standalone/releases/download/$PY_REL/cpython-$PY_V%2B$PY_REL-x86_64-pc-windows-msvc-install_only_stripped.tar.gz" py-win.tgz $PY_SHA
baja "https://github.com/ollama/ollama/releases/download/$OLLAMA_V/ollama-windows-amd64.zip" ollama-win.zip $OLLAMA_SHA
baja "https://github.com/ggml-org/llama.cpp/releases/download/$LLAMA_V/llama-$LLAMA_V-bin-win-cpu-x64.zip" llama-win.zip $LLAMA_SHA

W="$B/paquete"; rm -rf "$W"; mkdir -p "$W/python" "$W/app/nodo" "$W/motor" "$W/assets" "$W/trozo"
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
    if any(x in low for x in ("cuda", "rocm", "mlx")) or n.endswith("/"):
        continue
    p = (dest / n).resolve()
    assert str(p).startswith(str(dest)), n
    p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(z.read(n))
P

# Trozo de llama.cpp (prestar memoria, 0.1.7): solo los ficheros que hacen falta, todos en trozo\.
python3 - llama-win.zip ollama-win.zip "$W/trozo" <<'P'
import sys, zipfile, pathlib
z = zipfile.ZipFile(sys.argv[1]); ol = zipfile.ZipFile(sys.argv[2]); dest = pathlib.Path(sys.argv[3])
por_nombre = {pathlib.PurePosixPath(n).name.lower(): n for n in z.namelist() if not n.endswith("/")}
quiero = ["ggml-rpc-server.exe", "ggml.dll", "ggml-base.dll", "ggml-rpc.dll", "libomp.dll",       # prestar
          "llama-server.exe", "llama-server-impl.dll", "llama.dll", "llama-common.dll", "mtmd.dll"]  # coordinar
quiero += sorted(n for n in por_nombre if n.startswith("ggml-cpu-") and n.endswith(".dll"))      # una por procesador
faltan = [n for n in quiero if n not in por_nombre]
assert not faltan, f"el zip de llama.cpp no trae: {faltan}"
assert sum(n.startswith("ggml-cpu-") for n in quiero) >= 10, "faltan las ggml-cpu-*.dll"
for n in quiero:
    (dest / n).write_bytes(z.read(por_nombre[n]))
# Runtime de Visual C++ (MSVCP140 / VCRUNTIME140): el del zip si lo trae; si no, el que trae Ollama (Microsoft).
ol_nombres = {pathlib.PurePosixPath(n).name.lower(): n for n in ol.namelist() if "/vulkan/" in n.lower()}
for n in ("msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll"):
    if n in por_nombre:
        (dest / n).write_bytes(z.read(por_nombre[n]))
    elif n in ol_nombres:
        (dest / n).write_bytes(ol.read(ol_nombres[n]))
    else:
        raise SystemExit(f"no encuentro {n} (runtime de Visual C++) en ningún zip")
print("trozo:", len(quiero) + 3, "ficheros,", sum(f.stat().st_size for f in dest.iterdir()) // 2 ** 20, "MB")
P

# Código del nodo (0.1.7): EXACTAMENTE el que distribuye hoy la red (no las copias locales, que pueden llevar
# cambios sin desplegar), bajado del buzón y comprobado contra su SHA256SUMS. Incluye el firmante del comité
# (0.1.4), nint_presta.py (prestar memoria) y, desde la 0.1.9, nint_trozos.py (cada nodo baja solo su trozo). Si algo no cuadra, se para aquí.
# 0.1.8: además, la lista de huellas tiene que ir FIRMADA con la llave de código de NINT (no está en el servidor);
# se comprueba con la llave pública que lleva nint_codigo_firmado.py de este Mac. Sin firma válida no hay paquete.
curl -fsSL --proto =https -o "$B/SHA256SUMS.red" "$URL/archivos/SHA256SUMS"
curl -fsSL --proto =https -o "$B/SHA256SUMS.red.firma" "$URL/archivos/SHA256SUMS.firma" || { echo "la red no publica SHA256SUMS.firma" >&2; exit 1; }
python3 "$NODO/nint_codigo_firmado.py" verificar "$B/SHA256SUMS.red" "$B/SHA256SUMS.red.firma" || { echo "SHA256SUMS sin firma válida: no se construye" >&2; exit 1; }
for f in $(cat "$NODO/app-mac/ficheros") nint_epoca.py nint_sorteo.py nint_emision.py nint_clientes.py nint_firmante.py nint_firmante_red.py nint_presta.py nint_trozos.py nint_codigo_firmado.py; do
  e="$(awk -v f="$f" '$2==f {print $1}' "$B/SHA256SUMS.red")"
  [ -n "$e" ] || { echo "la red no publica $f" >&2; exit 1; }
  curl -fsSL --proto =https -o "$W/app/nodo/$f" "$URL/archivos/$f"
  [ "$(shasum -a 256 "$W/app/nodo/$f" | awk '{print $1}')" = "$e" ] || { echo "huella distinta: $f" >&2; exit 1; }
done
cp "$B/SHA256SUMS.red" "$W/app/nodo/SHA256SUMS"
cp "$B/SHA256SUMS.red.firma" "$W/app/nodo/SHA256SUMS.firma"
# El código que va en el paquete no se baja nunca más de la red desde la app: lo que no es del paquete se borra.
cp "$AQUI/nint_store.py" "$W/app/"
cp "$NODO/nint_copia.py" "$W/app/"            # 0.1.10: Copia y traspaso del nodo (lo usa la ventana)
printf '%s' "$URL" > "$W/app/url"; printf '%s' "$VERSION" > "$W/app/version"
cp "$AQUI"/assets/*.png "$W/assets/"        # logotipos dorados (dibujar_iconos.py)
sed "s/__VERSION__/$VERSION/" "$AQUI/AppxManifest.xml" > "$W/AppxManifest.xml"

# Nombres de fichero que la tienda no acepta (espacios y otros raros se codifican, pero mejor saberlo).
( cd "$W" && LC_ALL=C find . -type f | LC_ALL=C grep -n '[^A-Za-z0-9._/+-]' | head -5 ) || true
( cd "$W" && LC_ALL=C find . -type f -print0 | LC_ALL=C sort -z | xargs -0 shasum -a 256 ) > "$B/MANIFIESTO-APP-STORE.txt"
python3 "$AQUI/msix.py" "$W" "$B/NINT-$VERSION.msix"
shasum -a 256 "$B/NINT-$VERSION.msix"
