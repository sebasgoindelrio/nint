#!/bin/bash
# Instalador de un nodo NINT (Mac o Linux). Un solo comando:
#   curl -fsSL https://raw.githubusercontent.com/nint-node/nint/main/nodo/instalar-nodo.sh | bash
# (desde GitHub, no desde el servidor: así ni el instalador ni su verificador dependen del servidor)
# (HTTPS con certificado de Let's Encrypt para la IP del buzón)
# Qué hace: instala Ollama si falta, descarga el modelo fijado por la red, crea una clave propia del
# nodo (se queda en este equipo), pide el alta en la red y deja el nodo trabajando cada 20 minutos
# en segundo plano y con baja prioridad. No pide contraseñas ni datos personales.
# Desinstalar: bash ~/…/NINT-nodo/desinstalar.sh
set -eu
URL="${NINT_URL:-https://SERVIDOR-NINT}"
bajar() { curl -fsSL --proto =https "$@"; }
MODELO="qwen2.5:1.5b-instruct"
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
  Darwin) DIR="$HOME/Library/NINT-nodo" ;;
  Linux)  DIR="${XDG_DATA_HOME:-$HOME/.local/share}/nint-nodo" ;;
  *) falla "sistema no soportado ($SO); por ahora solo Mac y Linux" ;;
esac

say "1/6 Python"
PYBASE=""
for c in python3.14 python3.13 python3.12 python3.11 python3.10 python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys,venv; sys.exit(0 if sys.version_info >= (3,10) else 1)' 2>/dev/null; then PYBASE="$(command -v "$c")"; break; fi
done
[ -n "$PYBASE" ] || falla "hace falta Python 3.10 o más nuevo (Mac: instala las herramientas con 'xcode-select --install'; Linux: 'sudo apt install python3 python3-venv')"
echo "  $PYBASE"

say "2/6 Ollama (el programa que ejecuta el modelo)"
if ! command -v ollama >/dev/null 2>&1 && [ ! -x /Applications/Ollama.app/Contents/Resources/ollama ]; then
  if [ "$SO" = Darwin ]; then
    T="$(mktemp -d)"; curl -fsSL -o "$T/Ollama.zip" https://ollama.com/download/Ollama-darwin.zip
    ditto -x -k "$T/Ollama.zip" /Applications/ && rm -rf "$T"
  else
    curl -fsSL https://ollama.com/install.sh | sh
  fi
fi
OLLAMA="$(command -v ollama || echo /Applications/Ollama.app/Contents/Resources/ollama)"
if ! curl -fsS http://127.0.0.1:11434/api/version >/dev/null 2>&1; then
  if [ "$SO" = Darwin ]; then open -g -a Ollama || true; else (nohup "$OLLAMA" serve >/dev/null 2>&1 &) ; fi
  for _ in $(seq 1 30); do curl -fsS http://127.0.0.1:11434/api/version >/dev/null 2>&1 && break; sleep 2; done
fi
curl -fsS http://127.0.0.1:11434/api/version >/dev/null 2>&1 || falla "Ollama no arranca; ábrelo una vez a mano y vuelve a lanzar el instalador"
echo "  $("$OLLAMA" --version 2>/dev/null | tail -1)"

say "3/6 Modelo $MODELO (unos 1 GB, solo la primera vez)"
"$OLLAMA" pull "$MODELO"

say "4/6 Programa del nodo"
mkdir -p "$DIR/datos"; chmod 700 "$DIR"
bajar -o "$DIR/SHA256SUMS.nuevo" "$URL/archivos/SHA256SUMS" || falla "no se pudo descargar SHA256SUMS de $URL"
bajar -o "$DIR/SHA256SUMS.firma.nuevo" "$URL/archivos/SHA256SUMS.firma" || falla "no se pudo descargar SHA256SUMS.firma de $URL"
bajar -o "$DIR/nint_codigo_firmado.py.nuevo" "$URL/archivos/nint_codigo_firmado.py" || falla "no se pudo descargar el verificador de $URL"
comprobar_firma "$DIR"
# Lo fijo y, además, todo módulo del nodo (nint_*.py) que publique la red: p. ej. nint_presta.py (prestar memoria).
FICHEROS="$(printf '%s\n' nint_nodo.py nint_enlace.py nint_escalada.py nint_tesoreria.py nint_generador.py nint_generador_ia.py nint_motor.py nint_policy_v2.py casos.json modelos.json ciclo-nodo.sh $(awk '$2 ~ /^nint_[a-z0-9_]+\.py$/ {print $2}' "$DIR/SHA256SUMS.nuevo") | sort -u | tr '\n' ' ')"
for f in $FICHEROS; do
  bajar -o "$DIR/$f.nuevo" "$URL/archivos/$f" || falla "no se pudo descargar $f de $URL"
done
( cd "$DIR" && for f in $FICHEROS; do
    esperado="$(awk -v f="$f" '$2==f {print $1}' SHA256SUMS.nuevo)"
    real="$( (shasum -a 256 "$f.nuevo" 2>/dev/null || sha256sum "$f.nuevo") | awk '{print $1}')"
    [ -n "$esperado" ] && [ "$esperado" = "$real" ] || { echo "huella distinta: $f" >&2; exit 1; }
  done ) || falla "un fichero descargado no coincide con su huella"
for f in $FICHEROS SHA256SUMS SHA256SUMS.firma; do mv "$DIR/$f.nuevo" "$DIR/$f"; done
[ -f "$DIR/nint_codigo_firmado.py.nuevo" ] && mv "$DIR/nint_codigo_firmado.py.nuevo" "$DIR/nint_codigo_firmado.py"
chmod 700 "$DIR/ciclo-nodo.sh"
echo "$URL" > "$DIR/url"
[ -x "$DIR/venv/bin/python" ] || "$PYBASE" -m venv "$DIR/venv"
"$DIR/venv/bin/python" -m pip install -q --disable-pip-version-check --only-binary=:all: "cryptography>=42,<52" certifi

say "5/6 Clave del nodo y alta en la red"
[ -f "$DIR/nodo.json" ] || cat > "$DIR/nodo.json" <<J
{"nodo": "nuevo", "dir": "datos", "casos": "casos.json", "modelos": "modelos.json",
 "por_ciclo": 2, "verificar_por_ciclo": 4, "umbral": 1.2, "pares_archivo": "pares.json"}
J
PUB="$("$DIR/venv/bin/python" "$DIR/nint_nodo.py" --config "$DIR/nodo.json" clave)"
"$DIR/venv/bin/python" - "$DIR/nodo.json" "$PUB" <<'P'
import json, sys
p, pub = sys.argv[1], sys.argv[2]
c = json.load(open(p)); c["nodo"] = pub[:16]; open(p, "w").write(json.dumps(c, indent=1))
P
"$DIR/venv/bin/python" "$DIR/nint_enlace.py" --config "$DIR/nodo.json" --url "$URL" alta || echo "  (el alta se reintentará; el nodo ya puede trabajar)"
# Referido: quien te invitó recibe el 5 % de lo que cobre tu nodo. Solo se puede decir ahora y no se cambia.
if [ -z "${NINT_SIN_PREGUNTAS:-}" ] && [ -r /dev/tty ]; then
  for _ in 1 2 3; do
    printf "  ¿Te invitó alguien a NINT? Escribe su código de invitación (8 letras) o pulsa Enter si nadie: "
    read -r COD < /dev/tty || break
    COD="$(printf '%s' "$COD" | tr -cd 'A-Za-z0-9_-')"
    [ -z "$COD" ] && break
    "$DIR/venv/bin/python" "$DIR/nint_enlace.py" --config "$DIR/nodo.json" --url "$URL" invitado --por "$COD" && break
    echo "  Ese código no vale. Revísalo y vuelve a escribirlo (o Enter para seguir sin código)."
  done
fi

say "6/6 Trabajo en segundo plano cada 20 minutos"
if [ -n "${NINT_SIN_PROGRAMAR:-}" ]; then
  echo "  (prueba: sin programar)"; : > "$DIR/desinstalar.sh"
elif [ "$SO" = Darwin ]; then
  PL="$HOME/Library/LaunchAgents/org.nint.nodo-red.plist"; mkdir -p "$HOME/Library/LaunchAgents"
  cat > "$PL" <<P
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>org.nint.nodo-red</string>
  <key>ProgramArguments</key><array><string>/bin/bash</string><string>$DIR/ciclo-nodo.sh</string></array>
  <key>StartInterval</key><integer>1200</integer>
  <key>RunAtLoad</key><true/>
  <key>ProcessType</key><string>Background</string>
  <key>LowPriorityIO</key><true/>
  <key>Nice</key><integer>10</integer>
  <key>StandardOutPath</key><string>$DIR/datos/ciclo.log</string>
  <key>StandardErrorPath</key><string>$DIR/datos/ciclo.log</string>
</dict></plist>
P
  launchctl bootout "gui/$(id -u)/org.nint.nodo-red" 2>/dev/null || true
  launchctl bootstrap "gui/$(id -u)" "$PL"
  printf '#!/bin/bash\nlaunchctl bootout gui/$(id -u)/org.nint.nodo-red 2>/dev/null; rm -f "%s"\necho "Nodo parado. La clave sigue en %s/datos/clave.pem (bórrala tú si quieres)."\n' "$PL" "$DIR" > "$DIR/desinstalar.sh"
elif command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1; then
  U="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"; mkdir -p "$U"
  printf '[Unit]\nDescription=Nodo NINT\n[Service]\nType=oneshot\nNice=10\nIOSchedulingClass=idle\nExecStart=/bin/bash %s/ciclo-nodo.sh\n' "$DIR" > "$U/nint-nodo-red.service"
  printf '[Unit]\nDescription=Nodo NINT cada 20 minutos\n[Timer]\nOnBootSec=2min\nOnUnitActiveSec=20min\nPersistent=true\n[Install]\nWantedBy=timers.target\n' > "$U/nint-nodo-red.timer"
  systemctl --user daemon-reload && systemctl --user enable --now nint-nodo-red.timer
  printf '#!/bin/bash\nsystemctl --user disable --now nint-nodo-red.timer; rm -f "%s"/nint-nodo-red.*\necho "Nodo parado. La clave sigue en %s/datos/clave.pem (bórrala tú si quieres)."\n' "$U" "$DIR" > "$DIR/desinstalar.sh"
else
  ( crontab -l 2>/dev/null | grep -v nint-nodo/ciclo-nodo.sh; echo "*/20 * * * * nice -n 10 /bin/bash $DIR/ciclo-nodo.sh" ) | crontab -
  printf '#!/bin/bash\ncrontab -l | grep -v nint-nodo/ciclo-nodo.sh | crontab -\necho "Nodo parado. La clave sigue en %s/datos/clave.pem (bórrala tú si quieres)."\n' "$DIR" > "$DIR/desinstalar.sh"
fi
chmod 700 "$DIR/desinstalar.sh"

say "Listo. Tu nodo NINT está instalado."
echo "  Clave pública del nodo: $PUB"
echo "  Estado del alta:        $("$DIR/venv/bin/python" "$DIR/nint_enlace.py" --config "$DIR/nodo.json" --url "$URL" estado 2>/dev/null || echo '?')"
echo "  El alta entra sola en la próxima época (unos 20-40 minutos); desde entonces el trabajo del nodo cuenta."
echo "  Registro: $DIR/datos/ciclo.log    Parar: bash $DIR/desinstalar.sh"
