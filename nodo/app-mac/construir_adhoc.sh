#!/bin/bash
# Construye NINT.app y NINT.dmg (Mac, Apple Silicon e Intel) con todo dentro: Python propio,
# motor del modelo (Ollama, versión fijada) y el código del nodo. Uso:
#   bash construir.sh CARPETA_DE_TRABAJO [URL_DEL_BUZON]
# Descargas fijadas por huella (se comprueban antes de usarlas).
set -eu
AQUI="$(cd "$(dirname "$0")" && pwd)"; NODO="$(cd "$AQUI/.." && pwd)"
B="$1"; URL="${2:?falta la URL del servidor NINT}"
# MOTOR=llamacpp: variante sin Ollama (Ollama con logprobs pide macOS 14). Lleva llama.cpp oficial
# (b12977, macOS 13.3 o posterior), el mismo binario que ya aprobó la red para el motor llama.cpp.
MOTOR="${MOTOR:-ollama}"
LLAMA_V=b12977
LLAMA_SHA_arm64=3eca6041c3a4e1a42c56136c34b88c55f5dc52028b8947f3e688548de1d7b1c9
LLAMA_SHA_x64=3c8fd1a9910907f13bb47481499222bad2ad47d23772347cb1c16663ace83a0f
OLLAMA_V=v0.40.21; OLLAMA_SHA=f6eb3742fafa6ed9bfe337ddcb8047a4fc369bb75f4eb4097761624e19c012ac
PY_REL=20261201; PY_V=3.12.16
PY_SHA_aarch64=36a3944fac60849b70a557f7b3ae6bbe71ffd8776a903b836e9517067de83f65
PY_SHA_x86_64=67787e702e1deee0e5b718668371b122ae3df669298890c47a5a1b03874b1607
mkdir -p "$B/dl"; cd "$B/dl"
baja() { [ -f "$2" ] || curl -fsSL -o "$2" "$1"; [ "$(shasum -a 256 "$2" | awk '{print $1}')" = "$3" ] || { echo "huella distinta: $2" >&2; exit 1; }; }
if [ "$MOTOR" = llamacpp ]; then
  for a in arm64 x64; do v="LLAMA_SHA_$a"
    baja "https://github.com/ggml-org/llama.cpp/releases/download/$LLAMA_V/llama-$LLAMA_V-bin-macos-$a.tar.gz" llama-$a.tgz "${!v}"
  done
else
  baja "https://github.com/ollama/ollama/releases/download/$OLLAMA_V/ollama-darwin.tgz" ollama-darwin.tgz $OLLAMA_SHA
fi
for a in aarch64 x86_64; do
  v="PY_SHA_$a"
  baja "https://github.com/astral-sh/python-build-standalone/releases/download/$PY_REL/cpython-$PY_V%2B$PY_REL-$a-apple-darwin-install_only_stripped.tar.gz" py-$a.tgz "${!v}"
done
APP="$B/NINT.app"; R="$APP/Contents/Resources"
rm -rf "$APP"; mkdir -p "$APP/Contents/MacOS" "$R/motor" "$R/nodo"
if [ "$MOTOR" = llamacpp ]; then
  for a in arm64 x64; do
    d="$R/motor/$([ $a = arm64 ] && echo arm64 || echo x86_64)"; mkdir -p "$d"
    tar xzf llama-$a.tgz -C "$d" --strip-components 1
    find "$d" -type f ! -name "llama-server" ! -name "*.dylib" ! -name "LICENSE*" -delete
  done
  echo "$LLAMA_V" > "$R/motor_local"
else
  tar xzf ollama-darwin.tgz -C "$R/motor"
  rm -rf "$R/motor/mlx_metal_v"*   # motor MLX de Ollama: no hace falta para modelos GGUF (ahorra 440 MB)
fi
for a in aarch64 x86_64; do
  d="$R/python-$([ $a = aarch64 ] && echo arm64 || echo x86_64)"; mkdir -p "$d"
  tar xzf py-$a.tgz -C "$d" --strip-components 1
  plat=$([ $a = aarch64 ] && echo macosx_11_0_arm64 || echo macosx_10_13_x86_64)
  # Versiones exactas y sha256 de cada rueda (requisitos-*.txt): dos construcciones dan lo mismo.
  "$R/python-arm64/bin/python3" -m pip install -q --disable-pip-version-check --only-binary=:all: --no-deps \
    --no-compile --require-hashes --platform "$plat" --platform macosx_10_9_universal2 --python-version 3.12 \
    --implementation cp --target "$d/lib/python3.12/site-packages" \
    -r "$AQUI/requisitos-$([ $a = aarch64 ] && echo arm64 || echo x86_64).txt"
  rm -rf "$d/lib/python3.12/test" "$d/include" "$d/share" "$d/lib/python3.12/site-packages/bin"
  find "$d/lib/python3.12/site-packages" -name "*.dist-info" -exec rm -f {}/RECORD {}/INSTALLER {}/direct_url.json \;
done
for f in $(cat "$AQUI/ficheros"); do cp "$NODO/$f" "$R/nodo/"; done
( cd "$R/nodo" && shasum -a 256 $(cat "$AQUI/ficheros") > SHA256SUMS.app )
cp "$AQUI/NINT" "$APP/Contents/MacOS/NINT"; cp "$AQUI/ciclo.sh" "$AQUI/ficheros" "$AQUI/desinstalar.sh" "$AQUI/comprobar-app.sh" "$R/"
chmod 755 "$APP/Contents/MacOS/NINT" "$R/ciclo.sh" "$R/desinstalar.sh" "$R/comprobar-app.sh"
echo "$URL" > "$R/url"
[ -f /Applications/Ollama.app/Contents/Resources/icon.icns ] || true
cat > "$APP/Contents/Info.plist" <<P
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>NINT</string>
  <key>CFBundleDisplayName</key><string>NINT</string>
  <key>CFBundleIdentifier</key><string>org.nint.nodo</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>CFBundleShortVersionString</key><string>0.1</string>
  <key>CFBundleExecutable</key><string>NINT</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>LSMinimumSystemVersion</key><string>$([ "$MOTOR" = llamacpp ] && echo 13.3 || echo 14.0)</string>
  <key>LSUIElement</key><true/>
</dict></plist>
P
# Firma local (sin cuenta de desarrollador de Apple: el primer arranque pide "Abrir" a mano).
find "$APP" -name "__pycache__" -prune -exec rm -rf {} + ; find "$APP" -name "*.pyc" -delete
firmar() { xattr -cr "$APP"; codesign --force --deep --sign - "$APP" >/dev/null 2>&1; }
firmar || { sleep 2; firmar; } || echo "aviso: no se pudo firmar en local"
# Huella de la app: sha256 de cada fichero (y destino de cada enlace) de NINT.app, en orden. Cualquiera
# que construya la misma versión del código con este script obtiene la misma huella, y puede
# compararla con la que aprobaron los nodos en la cadena (software "app"). Ver comprobar-app.sh.
bash "$AQUI/comprobar-app.sh" "$APP" > "$B/MANIFIESTO-APP.txt"
shasum -a 256 "$B/MANIFIESTO-APP.txt" | awk '{print "huella de la app: " $1}'

DMG="$B/NINT$([ "$MOTOR" = llamacpp ] && echo -llamacpp).dmg"; rm -f "$DMG"
mkdir -p "$B/dmg"; rm -rf "$B/dmg/"*; cp -R "$APP" "$B/dmg/"; ln -s /Applications "$B/dmg/Aplicaciones"
hdiutil create -quiet -volname NINT -srcfolder "$B/dmg" -ov -format UDZO "$DMG"
du -sh "$APP" "$DMG"
