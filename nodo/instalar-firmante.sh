#!/bin/bash
# Firmante automático del comité NINT (Mac o Linux). Un solo comando:
#   curl -fsSL https://SERVIDOR-NINT/instalar-firmante.sh | bash
# Crea una clave de firma propia (se queda en este equipo; no lleva contraseña para poder firmar sola),
# y cada 10 minutos baja las épocas propuestas, las recalcula por su cuenta y solo firma si coinciden.
# Al terminar muestra la CLAVE PÚBLICA: hay que mandársela a Sebastian para que entre en el comité.
set -eu
URL="${NINT_URL:-__URL__}"
SO="$(uname -s)"
say() { printf '\n\033[1m%s\033[0m\n' "$*"; }
falla() { printf '\nNo se pudo instalar: %s\n' "$*" >&2; exit 1; }
# Firma (12 dic 2026): la lista de huellas solo vale si va firmada con la llave de código de NINT, que no
# está en el servidor. El verificador va fijado aquí por su huella (lleva dentro la llave pública), así que
# un servidor tomado no puede colar ni el verificador ni la lista. Usa Python sin bibliotecas extra.
VERIF_SHA="7536700e0abe3de6a19d3319b079e37f373594be268c615c47f6d1dbb450a168"
comprobar_firma() {  # $1 = carpeta con SHA256SUMS.nuevo, SHA256SUMS.firma.nuevo y nint_codigo_firmado.py.nuevo
  local real; real="$( (shasum -a 256 "$1/nint_codigo_firmado.py.nuevo" 2>/dev/null || sha256sum "$1/nint_codigo_firmado.py.nuevo") | awk '{print $1}')"
  [ "$real" = "$VERIF_SHA" ] || falla "el verificador de firmas descargado no es el esperado"
  mkdir -p "$1/datos"
  "$PYBASE" -I "$1/nint_codigo_firmado.py.nuevo" verificar "$1/SHA256SUMS.nuevo" "$1/SHA256SUMS.firma.nuevo" --estado "$1/datos/codigo-serie" >/dev/null \
    || falla "la lista de huellas no lleva una firma válida de NINT: no se instala nada"
}
case "$SO" in
  Darwin) DIR="$HOME/Library/NINT-firmante-red" ;;
  Linux)  DIR="${XDG_DATA_HOME:-$HOME/.local/share}/nint-firmante" ;;
  *) falla "sistema no soportado ($SO)" ;;
esac
[ "$SO" = Darwin ] && [ "$(uname -m)" != arm64 ] && falla "en Mac con Intel aún no hay paquete del cálculo de retardo (chiavdf); usa un Mac con Apple Silicon, Linux o Windows"

say "1/4 Python"
PYBASE=""
for c in python3.14 python3.13 python3.12 python3.11 python3.10 python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys,venv; sys.exit(0 if sys.version_info >= (3,10) else 1)' 2>/dev/null; then PYBASE="$(command -v "$c")"; break; fi
done
[ -n "$PYBASE" ] || falla "hace falta Python 3.10 o más nuevo"

say "2/4 Programa del firmante"
mkdir -p "$DIR"; chmod 700 "$DIR"
F="nint_epoca.py nint_sorteo.py nint_emision.py nint_escalada.py nint_tesoreria.py nint_clientes.py nint_generador.py nint_generador_ia.py nint_nodo.py nint_policy_v2.py nint_firmante.py nint_firmante_red.py modelos.json red.json nodos-inicio.json"
# Desde el zip: si los ficheros están junto a este script, se usan esos (nada se descarga salvo las
# bibliotecas de Python). Si no, se bajan del buzón.
AQUI="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || echo /nonexistent)"
if [ -f "$AQUI/nint_firmante.py" ] && [ -f "$AQUI/SHA256SUMS" ]; then
  for f in $F SHA256SUMS; do cp "$AQUI/$f" "$DIR/$f.nuevo"; done
else
  for f in $F SHA256SUMS SHA256SUMS.firma nint_codigo_firmado.py; do curl -fsSL --proto =https -o "$DIR/$f.nuevo" "$URL/archivos/$f" || falla "no se pudo descargar $f"; done
  comprobar_firma "$DIR"
fi
( cd "$DIR" && for f in $F; do
    esperado="$(awk -v f="$f" '$2==f {print $1}' SHA256SUMS.nuevo)"
    real="$( (shasum -a 256 "$f.nuevo" 2>/dev/null || sha256sum "$f.nuevo") | awk '{print $1}')"
    [ -n "$esperado" ] && [ "$esperado" = "$real" ] || { echo "huella distinta: $f" >&2; exit 1; }
  done ) || falla "un fichero descargado no coincide con su huella"
for f in $F SHA256SUMS; do mv "$DIR/$f.nuevo" "$DIR/$f"; done
for f in SHA256SUMS.firma nint_codigo_firmado.py; do [ -f "$DIR/$f.nuevo" ] && mv "$DIR/$f.nuevo" "$DIR/$f"; done
[ -f "$DIR/nodos.json" ] || cp "$DIR/nodos-inicio.json" "$DIR/nodos.json"
[ -x "$DIR/venv/bin/python" ] || "$PYBASE" -m venv "$DIR/venv"
"$DIR/venv/bin/python" -m pip install -q --disable-pip-version-check --only-binary=:all: "cryptography>=42,<52" certifi "chiavdf==1.2.3" \
  || falla "no se pudieron instalar las bibliotecas (cryptography, chiavdf)"

say "3/4 Clave de firma"
[ -f "$DIR/clave.pem" ] || "$DIR/venv/bin/python" -c "import sys; sys.path.insert(0, sys.argv[1]); from nint_nodo import crear_clave; from pathlib import Path; crear_clave(Path(sys.argv[1]) / 'clave.pem')" "$DIR"
PUB="$("$DIR/venv/bin/python" -c "import sys; sys.path.insert(0, sys.argv[1]); import nint_epoca as E; from pathlib import Path; print(E.publica_hex(E.cargar_clave(Path(sys.argv[1]) / 'clave.pem')))" "$DIR")"

say "4/4 Firma automática cada 10 minutos"
CMD="$DIR/venv/bin/python $DIR/nint_firmante_red.py --dir $DIR --url $URL --log $DIR/firmante.log"
if [ "$SO" = Darwin ]; then
  PL="$HOME/Library/LaunchAgents/org.nint.firmante-red.plist"; mkdir -p "$HOME/Library/LaunchAgents"
  cat > "$PL" <<P
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>org.nint.firmante-red</string>
  <key>ProgramArguments</key><array><string>$DIR/venv/bin/python</string><string>$DIR/nint_firmante_red.py</string><string>--dir</string><string>$DIR</string><string>--url</string><string>$URL</string><string>--log</string><string>$DIR/firmante.log</string></array>
  <key>StartInterval</key><integer>600</integer>
  <key>RunAtLoad</key><true/>
  <key>ProcessType</key><string>Background</string>
  <key>Nice</key><integer>10</integer>
</dict></plist>
P
  if [ -z "${NINT_SIN_PROGRAMAR:-}" ]; then launchctl bootout "gui/$(id -u)/org.nint.firmante-red" 2>/dev/null || true; launchctl bootstrap "gui/$(id -u)" "$PL"; fi
elif [ -z "${NINT_SIN_PROGRAMAR:-}" ]; then
  ( crontab -l 2>/dev/null | grep -v nint_firmante_red.py; echo "*/10 * * * * nice -n 10 $CMD" ) | crontab -
fi

say "Listo. Firmante instalado."
echo "  CLAVE PÚBLICA DE FIRMA (mándasela a Sebastian): $PUB"
echo "  Hasta que esa clave entre en el comité, el firmante comprueba las épocas pero sus firmas no cuentan."
echo "  Registro: $DIR/firmante.log"
