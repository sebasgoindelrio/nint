#!/bin/bash
# Doble clic: construye la app Mac NINT 0.6 (solo código firmado; prestar memoria solo con un sí) en sus dos variantes,
# la firma con el Developer ID de Sebastian y la notariza con Apple. NO publica nada.
# Deja los .dmg en op/work/app-mac-v06/ y escribe allí RESULTADO.txt (sha256 y huellas).
set -u
AQUI="$(cd "$(dirname "$0")" && pwd)"
W="$HOME/Documents/Codex/2026-11-28/op/work/app-mac-v06"; mkdir -p "$W"
TR="$HOME/Library/Caches"
fallo() { echo; echo "FALLÓ: $1"; echo "$(date) FALLÓ: $1" >> "$W/RESULTADO.txt"; read -n 1 -s -r -p "Pulsa una tecla para cerrar..."; exit 1; }
: > "$W/RESULTADO.txt"
echo "1/2 Mac 14 o posterior (Ollama): construir, firmar y notarizar (10-20 min)…"
NINT_VERSION=0.6 bash "$AQUI/construir.sh" "$TR/NINT-construccion-06" https://nint.ch > "$W/construir-macos14.log" 2>&1 || fallo "variante macOS 14 (ver $W/construir-macos14.log)"
echo "2/2 Mac 13 (llama.cpp): construir, firmar y notarizar (10-20 min)…"
MOTOR=llamacpp NINT_VERSION=0.6 bash "$AQUI/construir.sh" "$TR/NINT-construccion-06-m13" https://nint.ch > "$W/construir-macos13.log" 2>&1 || fallo "variante macOS 13 (ver $W/construir-macos13.log)"
cp "$TR/NINT-construccion-06/NINT.dmg" "$W/NINT.dmg" || fallo "no aparece el dmg de macOS 14"
cp "$TR/NINT-construccion-06-m13/NINT-llamacpp.dmg" "$W/NINT-macOS13.dmg" || fallo "no aparece el dmg de macOS 13"
for v in "macos14:$TR/NINT-construccion-06/NINT.app:$W/NINT.dmg" "macos13:$TR/NINT-construccion-06-m13/NINT.app:$W/NINT-macOS13.dmg"; do
  n="${v%%:*}"; r="${v#*:}"; app="${r%%:*}"; dmg="${r#*:}"
  codesign --verify --deep --strict "$app" || fallo "la firma de $n no verifica"
  spctl -a -t open --context context:primary-signature "$dmg" 2>/dev/null || fallo "Gatekeeper no acepta el dmg de $n"
  ver="$(/usr/libexec/PlistBuddy -c 'Print CFBundleShortVersionString' "$app/Contents/Info.plist")"
  [ "$ver" = 0.6 ] || fallo "$n dice versión $ver"
  bash "$AQUI/comprobar-app.sh" "$app" > "$W/MANIFIESTO-APP-$n.txt"
  echo "$n version=$ver dmg_sha256=$(shasum -a 256 "$dmg" | awk '{print $1}') huella_sinfirma=$(shasum -a 256 < "$W/MANIFIESTO-APP-$n.txt" | awk '{print $1}')" >> "$W/RESULTADO.txt"
done
echo; cat "$W/RESULTADO.txt"; echo; echo "LISTO. No se ha publicado nada: avisa a Claude en el hilo."
read -n 1 -s -r -p "Pulsa una tecla para cerrar..."
