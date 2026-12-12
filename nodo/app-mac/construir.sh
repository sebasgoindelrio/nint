#!/bin/bash
# Construye NINT.app y NINT.dmg (Mac, Apple Silicon e Intel) con todo dentro: Python propio,
# motor del modelo (Ollama, versión fijada) y el código del nodo. Uso:
#   bash construir.sh CARPETA_DE_TRABAJO [URL_DEL_BUZON]
# Descargas fijadas por huella (se comprueban antes de usarlas).
set -eu
AQUI="$(cd "$(dirname "$0")" && pwd)"; NODO="$(cd "$AQUI/.." && pwd)"
B="$1"; URL="${2:-https://SERVIDOR-NINT}"
# MOTOR=llamacpp: variante sin Ollama (Ollama con logprobs pide macOS 14). Lleva llama.cpp oficial
# (b12977, macOS 13.3 o posterior), el mismo binario que ya aprobó la red para el motor llama.cpp.
MOTOR="${MOTOR:-ollama}"
VERSION="${NINT_VERSION:-0.2}"   # versión de la app (la que compara la actualización automática)
LLAMA_V=b12977
LLAMA_SHA_arm64=3eca6041c3a4e1a42c56136c34b88c55f5dc52028b8947f3e688548de1d7b1c9
LLAMA_SHA_x64=3c8fd1a9910907f13bb47481499222bad2ad47d23772347cb1c16663ace83a0f
OLLAMA_V=v0.40.21; OLLAMA_SHA=f6eb3742fafa6ed9bfe337ddcb8047a4fc369bb75f4eb4097761624e19c012ac
PY_REL=20261201; PY_V=3.12.16
PY_SHA_aarch64=36a3944fac60849b70a557f7b3ae6bbe71ffd8776a903b836e9517067de83f65
PY_SHA_x86_64=67787e702e1deee0e5b718668371b122ae3df669298890c47a5a1b03874b1607
mkdir -p "$B/dl"; cd "$B/dl"
baja() { [ -f "$2" ] || curl -fsSL -o "$2" "$1"; [ "$(shasum -a 256 "$2" | awk '{print $1}')" = "$3" ] || { echo "huella distinta: $2" >&2; exit 1; }; }
# llama.cpp oficial en las dos variantes (0.5.1): en la de macOS 13 es el motor; en las dos, el trozo
# (ggml-rpc-server) y llama-server para prestar memoria o dirigir un modelo partido (nint_presta.py).
for a in arm64 x64; do v="LLAMA_SHA_$a"
  baja "https://github.com/ggml-org/llama.cpp/releases/download/$LLAMA_V/llama-$LLAMA_V-bin-macos-$a.tar.gz" llama-$a.tgz "${!v}"
done
if [ "$MOTOR" != llamacpp ]; then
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
    find "$d" -type f ! -name "llama-server" ! -name "ggml-rpc-server" ! -name "*.dylib" ! -name "LICENSE*" -delete
  done
  echo "$LLAMA_V" > "$R/motor_local"
else
  tar xzf ollama-darwin.tgz -C "$R/motor"
  rm -rf "$R/motor/mlx_metal_v"*   # motor MLX de Ollama: no hace falta para modelos GGUF (ahorra 440 MB)
  for a in arm64 x64; do
    d="$R/motor/llama/$([ $a = arm64 ] && echo arm64 || echo x86_64)"; mkdir -p "$d"
    tar xzf llama-$a.tgz -C "$d" --strip-components 1
    find "$d" -type f ! -name "llama-server" ! -name "ggml-rpc-server" ! -name "*.dylib" ! -name "LICENSE*" -delete
  done
fi
echo "$LLAMA_V" > "$R/llama_version"
for a in aarch64 x86_64; do
  d="$R/python-$([ $a = aarch64 ] && echo arm64 || echo x86_64)"; mkdir -p "$d"
  tar xzf py-$a.tgz -C "$d" --strip-components 1
  plat=$([ $a = aarch64 ] && echo macosx_11_0_arm64 || echo macosx_10_13_x86_64)
  # Versiones exactas y sha256 de cada rueda (requisitos-*.txt): dos construcciones dan lo mismo.
  "$R/python-arm64/bin/python3" -m pip install -q --disable-pip-version-check --only-binary=:all: --no-deps \
    --no-compile --require-hashes --platform "$plat" --platform macosx_13_0_$([ $a = aarch64 ] && echo arm64 || echo x86_64) --platform macosx_10_9_universal2 --python-version 3.12 \
    --implementation cp --target "$d/lib/python3.12/site-packages" \
    -r "$AQUI/requisitos-$([ $a = aarch64 ] && echo arm64 || echo x86_64).txt"
  rm -rf "$d/lib/python3.12/test" "$d/include" "$d/share" "$d/lib/python3.12/site-packages/bin"
  find "$d/lib/python3.12/site-packages" -name "*.dist-info" -exec rm -f {}/RECORD {}/INSTALLER {}/direct_url.json \;
done
# 0.5.1: nodo-051/ trae el código del nodo tal como está en la distribución de la red (nint_nodo con la
# clase por acelerador y _presta, nint_presta con la consulta de cada minuto); lo demás, de la carpeta del nodo.
for f in $(cat "$AQUI/ficheros"); do if [ -f "$AQUI/nodo-051/$f" ]; then cp -X "$AQUI/nodo-051/$f" "$R/nodo/"; else cp -X "$NODO/$f" "$R/nodo/"; fi; done
# Firmante del comité (0.4): su código va también en la app; solo trabaja si la llave del nodo está en el comité.
for f in nint_epoca.py nint_sorteo.py nint_emision.py nint_clientes.py nint_prestamo.py nint_firmante.py nint_firmante_red.py nint_codigo_firmado.py; do cp -X "$NODO/$f" "$R/nodo/"; done
( cd "$R/nodo" && shasum -a 256 $(cat "$AQUI/ficheros") > SHA256SUMS.app )
cp -X "$AQUI/NINT" "$APP/Contents/MacOS/NINT"; cp -X "$AQUI/actualizar.sh" "$AQUI/ciclo.sh" "$AQUI/vigia.sh" "$AQUI/firmante.sh" "$AQUI/ficheros" "$AQUI/desinstalar.sh" "$AQUI/comprobar-app.sh" "$R/"
chmod 755 "$APP/Contents/MacOS/NINT" "$R/actualizar.sh" "$R/ciclo.sh" "$R/vigia.sh" "$R/firmante.sh" "$R/desinstalar.sh" "$R/comprobar-app.sh"
# Ventana (0.4): la común (nint_ventana.py), su capa Mac y el logotipo dorado de la app de Windows.
# 0.7: nint_copia.py (Copia y traspaso del nodo) va con la ventana.
cp -X "$NODO/nint_ventana.py" "$AQUI/nint_ventana_mac.py" "$NODO/nint_codigo_firmado.py" "$NODO/nint_copia.py" "$R/"; cp -X "$NODO/app-store/assets/icono-ventana.png" "$R/"
echo "$URL" > "$R/url"
[ -f /Applications/Ollama.app/Contents/Resources/icon.icns ] || true
cat > "$APP/Contents/Info.plist" <<P
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>NINT</string>
  <key>CFBundleDisplayName</key><string>NINT</string>
  <key>CFBundleIdentifier</key><string>org.nint.nodo</string>
  <key>CFBundleVersion</key><string>2</string>
  <key>CFBundleShortVersionString</key><string>$VERSION</string>
  <key>CFBundleExecutable</key><string>NINT</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>LSMinimumSystemVersion</key><string>$([ "$MOTOR" = llamacpp ] && echo 13.3 || echo 14.0)</string>
  <key>LSUIElement</key><true/>
</dict></plist>
P
# Firma. Con la identidad Developer ID en el llavero: firma real (runtime endurecido + sello de tiempo),
# de dentro hacia fuera, y después notarización del .dmg. Sin ella: firma ad hoc como antes
# (el primer arranque pide "Abrir" a mano). construir_adhoc.sh es la versión anterior, solo ad hoc.
#   NINT_IDENTIDAD="Developer ID Application: ..."  (por defecto la de 8ZTUXET6Z6)
#   NINT_PERFIL=NINT   perfil de notarytool guardado en el llavero
#   NOTARIZAR=0        firma con Developer ID pero no envía a Apple
IDENT="${NINT_IDENTIDAD:-Developer ID Application: Sebastian Goin (8ZTUXET6Z6)}"
PERFIL="${NINT_PERFIL:-NINT}"
find "$APP" -name "__pycache__" -prune -exec rm -rf {} + ; find "$APP" -name "*.pyc" -delete
xattr -cr "$APP"
# codesign no admite atributos extendidos (p. ej. los que pone iCloud Drive a todo lo de ~/Documents).
if [ -n "$(xattr -lr "$APP" 2>/dev/null | head -1)" ]; then
  echo "aviso: quedan atributos extendidos en la app (¿carpeta de trabajo en iCloud Drive?):" >&2
  xattr -lr "$APP" | awk -F': ' '{print "  " $1 ": " $2}' | sort -u | head -5 >&2
  echo "usa una carpeta de trabajo fuera de ~/Documents y ~/Desktop, p. ej. ~/Library/Caches/NINT-construccion" >&2
fi
DEVID=0; security find-identity -v -p codesigning | grep -qF "\"$IDENT\"" && DEVID=1
# Huella de la app: sha256 de cada fichero (y destino de cada enlace) de NINT.app, en orden. Cualquiera
# que construya la misma versión del código con este script obtiene la misma huella, y puede
# compararla con la que aprobaron los nodos en la cadena (software "app"). Ver comprobar-app.sh.
# La firma Developer ID lleva sello de tiempo y no se repite entre construcciones: comprobar-app.sh
# mide cada binario sin su firma, así que la huella es la misma firmada o sin firmar.
if [ $DEVID = 1 ]; then
  echo "firmando con: $IDENT"
  # Todos los Mach-O, de los más profundos a los menos (dylib, .so, python, ollama/llama-server...).
  find "$APP/Contents" -type f -print0 | xargs -0 file -h | awk -F: '/Mach-O/ {print $1}' \
    | sed 's/ (for architecture [^)]*)$//' | sort -u | awk -F/ '{print NF "\t" $0}' | sort -rn | cut -f2- > "$B/macho.txt"
  echo "$(wc -l < "$B/macho.txt" | tr -d ' ') binarios Mach-O"
  while IFS= read -r f; do
    codesign --force --sign "$IDENT" --options runtime --timestamp \
      --entitlements "$AQUI/entitlements.plist" "$f" >/dev/null 2>&1 \
      || codesign --force --sign "$IDENT" --options runtime --timestamp \
           --entitlements "$AQUI/entitlements.plist" "$f" || { echo "no se pudo firmar: $f" >&2; exit 1; }
  done < "$B/macho.txt"
  codesign --force --sign "$IDENT" --options runtime --timestamp --entitlements "$AQUI/entitlements.plist" "$APP"
  codesign --verify --deep --strict "$APP" || { echo "la firma de la app no verifica" >&2; exit 1; }
else
  echo "aviso: no está la identidad \"$IDENT\": firma ad hoc (sin notarizar)"
  firmar() { codesign --force --deep --sign - "$APP" >/dev/null 2>&1; }
  firmar || { sleep 2; firmar; } || echo "aviso: no se pudo firmar en local"
fi
bash "$AQUI/comprobar-app.sh" "$APP" > "$B/MANIFIESTO-APP.txt"
shasum -a 256 "$B/MANIFIESTO-APP.txt" | awk '{print "huella de la app (sin firmas, reproducible): " $1}'

DMG="$B/NINT$([ "$MOTOR" = llamacpp ] && echo -llamacpp || true).dmg"; rm -f "$DMG"
mkdir -p "$B/dmg"; rm -rf "$B/dmg/"*; ditto "$APP" "$B/dmg/NINT.app"; ln -s /Applications "$B/dmg/Aplicaciones"
hdiutil create -quiet -volname NINT -srcfolder "$B/dmg" -ov -format UDZO "$DMG"
if [ $DEVID = 1 ]; then
  codesign --force --sign "$IDENT" --timestamp "$DMG"
  if [ "${NOTARIZAR:-1}" = 1 ]; then
    xcrun notarytool submit "$DMG" --keychain-profile "$PERFIL" --wait --output-format json > "$B/notarizacion.json"
    cat "$B/notarizacion.json"; echo
    ID="$(/usr/bin/plutil -extract id raw "$B/notarizacion.json")"
    ESTADO="$(/usr/bin/plutil -extract status raw "$B/notarizacion.json")"
    xcrun notarytool log "$ID" --keychain-profile "$PERFIL" "$B/notarizacion-log.json" || true
    [ "$ESTADO" = Accepted ] || { echo "notarización: $ESTADO (ver $B/notarizacion-log.json)" >&2; exit 1; }
    xcrun stapler staple "$DMG"
    spctl -a -vvv -t install "$DMG" || true
  fi
fi
du -sh "$APP" "$DMG"
