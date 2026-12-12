#!/bin/bash
# Firmante del comité en su propia tarea (org.nint.firmante, cada 4 minutos), aparte del ciclo del nodo:
# así la firma sale en pocos minutos aunque el nodo esté a mitad de una auditoría. No espera al nodo ni lo
# frena. Un cerrojo del sistema (flock) impide dos a la vez y se suelta solo si el proceso muere; ciclo.sh
# también lo llama al final, por si la tarea no está puesta.
# Solo trabaja si la llave de este nodo está en el comité (red.json del buzón). Usa la llave y el código del
# nodo, ya comprobado con firma por ciclo.sh; aquí no se baja código.
set -u
R="$(cd "$(dirname "$0")" && pwd)"
DATA="${NINT_DATOS:-$HOME/Library/Application Support/NINT}"; C="$DATA/codigo"; F="$DATA/firmante"; RN="$R/nodo"
[ -f "$DATA/nodo.json" ] && [ -f "$DATA/url" ] && [ -f "$RN/nint_firmante_red.py" ] || exit 0
URL="$(cat "$DATA/url")"
case "$(uname -m)" in arm64) PY="$R/python-arm64/bin/python3" ;; *) PY="$R/python-x86_64/bin/python3" ;; esac
log() { echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) firmante: $*"; }

# Lo mismo que respeta el ciclo: pausa, batería y nodo pasado a otro equipo (Copia y traspaso).
if [ -f "$DATA/pausa" ] || [ -f "$DATA/datos/trasladado.json" ]; then exit 0; fi
BAT="$(pmset -g batt 2>/dev/null)"
if printf '%s' "$BAT" | grep -q "'Battery Power'"; then
  [ -f "$DATA/solo-enchufado" ] && exit 0
  PCT="$(printf '%s' "$BAT" | grep -Eo '[0-9]+%' | head -1 | tr -d '%')"
  [ -n "$PCT" ] && [ "$PCT" -lt 40 ] && exit 0
fi
# Quien no está en el comité solo lo vuelve a mirar cada 20 minutos (como hasta la 0.7).
FUERA="$DATA/firmante-fuera"
[ -z "$(find "$FUERA" -mmin -19 2>/dev/null)" ] || exit 0

# Cerrojo: este guion se vuelve a ejecutar con el cerrojo cogido; si lo tiene otro, no hace nada.
if [ "${NINT_FIRMANTE_CERROJO:-}" != "$$" ]; then
  exec "$PY" -c '
import fcntl, os, sys
f = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o600)
try:
    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
except OSError:
    sys.exit(0)
os.set_inheritable(f, True)
os.environ["NINT_FIRMANTE_CERROJO"] = str(os.getpid())
os.execv("/bin/bash", ["/bin/bash", sys.argv[2]])' "$DATA/firmante.cerrojo" "$R/firmante.sh"
fi

cd "$DATA"                                          # nodo.json usa rutas relativas a esta carpeta
MIA="$("$PY" "$C/nint_nodo.py" --config "$DATA/nodo.json" clave 2>/dev/null)"
[ ${#MIA} = 64 ] || exit 0
RED="$(curl -fsS --proto =https --max-time 60 "$URL/archivos/red.json" 2>/dev/null)" || exit 0
case "$(printf '%s' "$RED" | "$PY" -c 'import json,sys; print("si" if sys.argv[1] in json.load(sys.stdin).get("committee", []) else "no")' "$MIA" 2>/dev/null)" in
  si) rm -f "$FUERA" ;;
  no) touch "$FUERA"; exit 0 ;;
  *) exit 0 ;;
esac

mkdir -p "$F/codigo"; chmod 700 "$F"
# Si el nodo se recuperó de una copia (otra llave), el firmante pasa a la llave nueva; la vieja se aparta.
if [ -f "$F/clave.pem" ] && [ "$("$PY" -c 'import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); from nint_nodo import cargar_clave, publica; print(publica(cargar_clave(Path(sys.argv[2]))))' "$C" "$F/clave.pem" 2>/dev/null)" != "$MIA" ]; then
  mv "$F/clave.pem" "$F/clave-anterior-$(date +%s).pem"
fi
[ -f "$F/clave.pem" ] || { (umask 077; cp "$DATA/datos/clave.pem" "$F/clave.pem"); chmod 600 "$F/clave.pem"; log "esta llave está en el comité; empieza a firmar"; }

# Código: el del nodo. ciclo.sh puede estar cambiándolo ahora mismo: se copia aparte, se compara con su
# lista de huellas y, si algo no cuadra, se sigue con el que ya había (y se reintenta en 4 minutos).
T="$F/codigo.nuevo"; rm -rf "$T"; mkdir -p "$T"; bien=1
for f in nint_epoca.py nint_sorteo.py nint_emision.py nint_escalada.py nint_tesoreria.py nint_clientes.py nint_generador.py \
         nint_generador_ia.py nint_nodo.py nint_policy_v2.py nint_prestamo.py nint_peticiones.py nint_firmante.py \
         nint_firmante_red.py modelos.json; do
  if cp "$C/$f" "$T/" 2>/dev/null; then
    e="$(awk -v f="$f" '$2==f {print $1}' "$C/SHA256SUMS" 2>/dev/null)"
    [ -z "$e" ] || [ "$e" = "$(shasum -a 256 "$T/$f" | awk '{print $1}')" ] || { bien=0; log "$f no cuadra con su huella (¿código cambiando?): se deja el que había"; break; }
  else cp "$RN/$f" "$T/" 2>/dev/null; fi
done
cp "$R/nint_codigo_firmado.py" "$T/"                # la comprobación de firma siempre la de la app
[ $bien = 1 ] && for f in "$T"/*; do mv -f "$f" "$F/codigo/"; done
rm -rf "$T"
[ -f "$F/codigo/nint_firmante_red.py" ] || exit 0
"$PY" "$F/codigo/nint_firmante_red.py" --dir "$F" --url "$URL" --log "$F/firmante.log" --sin-actualizar-codigo || log "ciclo con error (ver firmante/firmante.log)"
