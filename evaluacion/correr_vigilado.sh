#!/bin/zsh
# Runs comparar_ia.py safely on the Mac:
#   1) measures the memory baseline,
#   2) smoke test (--humo, a few minutes) with the SAME arguments: config errors show up here,
#   3) the full run with a disk cache (a stop only loses the call in progress; relaunching resumes),
#   4) watchdog on REAL pressure: free memory < 10 % or one model call > 3 min (never swap used),
#   5) on finish or stop: writes results/estado-corrida.txt and sends a notification
#      (ntfy topic of the server alert if configured, otherwise a macOS notification).
#
# Usage (detached from any session):
#   nohup ./correr_vigilado.sh NAME --auditado qwen3:1.7b --atacante qwen3:1.7b [...] > /dev/null 2>&1 < /dev/null & disown
# Result: results/NAME.json; log: results/logs/NAME.log
set -u
E=${0:A:h}
cd $E
NOMBRE=$1; shift
PY=${PY:-python3}
SCRIPT=${SCRIPT:-comparar_ia.py}
LOGS=$E/results/logs; mkdir -p $LOGS
LOG=$LOGS/$NOMBRE.log
ESTADO=$E/results/estado-corrida.txt
CACHE=${CACHE:-$E/cache}
CANAL_ARCHIVO=${CANAL_ARCHIVO:-$E/../../../../work/nint-alerta-canal.txt}

libre() { memory_pressure | sed -nE 's/.*free percentage: ([0-9]+)%.*/\1/p'; }

avisar() {  # $1 message
  echo "$(date '+%Y-%m-%d %H:%M:%S') $NOMBRE: $1" | tee -a $ESTADO >> $LOG
  if [[ -r $CANAL_ARCHIVO ]]; then
    curl -s -m 10 -H "Title: NINT prueba local" -d "$NOMBRE: $1" "https://ntfy.sh/$(tr -d ' \n' < $CANAL_ARCHIVO)" > /dev/null || true
  else
    osascript -e "display notification \"$1\" with title \"NINT: $NOMBRE\"" 2>/dev/null || true
  fi
}

vigilar() {  # $1 pid; returns the reason it stopped (empty if it ended on its own)
  local ini=$(( $(wc -l < ~/.ollama/logs/server.log) + 1 )) motivo="" l lento
  while kill -0 $1 2>/dev/null; do
    sleep 30
    l=$(libre)
    echo "$(date +%H:%M:%S) libre=${l}% swap=$(sysctl -n vm.swapusage | sed -E 's/.*used = ([0-9.]+)M.*/\1/')M" >> $LOGS/$NOMBRE.memoria.log
    lento=$(tail -n +$ini ~/.ollama/logs/server.log | grep 'POST     "/api/generate"' | grep -E '\| +(([3-9]|[1-9][0-9])m[0-9]|[0-9]+h)' | tail -1)
    [[ -n $lento ]] && motivo="una llamada tardó más de 3 min"
    (( l < 10 )) && motivo="memoria libre ${l}%"
    if [[ -n $motivo ]]; then
      pkill -P $1 2>/dev/null; kill $1 2>/dev/null
      for m in $(ollama ps | tail -n +2 | awk '{print $1}'); do ollama stop $m >/dev/null 2>&1; done
      break
    fi
  done
  wait $1 2>/dev/null
  echo $motivo
}

echo "=== $(date) $NOMBRE: $*" >> $LOG
echo "base: libre=$(libre)% $(sysctl -n vm.swapusage)" >> $LOG

# Smoke test: same arguments, one family, own output. Uses the same cache (its calls are reused).
if [[ ${SALTAR_HUMO:-0} != 1 ]]; then
avisar "prueba de humo empezada (libre $(libre)%)"
HUMO=$LOGS/$NOMBRE.humo.log
$PY $SCRIPT "$@" --humo --cache $CACHE --salida $LOGS/$NOMBRE.humo.json > $HUMO 2>&1 &
motivo=$(vigilar $!)
cat $HUMO >> $LOG
if [[ -n $motivo ]] || ! grep -q "respuestas con razonamiento" $HUMO || grep -q INVALIDO $HUMO; then
  avisar "PRUEBA DE HUMO FALLIDA ${motivo:-error o resultado inválido}; no lanzo la corrida larga (ver $HUMO)"
  exit 1
fi
[[ ${SOLO_HUMO:-0} == 1 ]] && { avisar "prueba de humo OK (solo humo)"; exit 0; }
fi
avisar "prueba de humo OK; empieza la corrida larga"

/usr/bin/time -p caffeinate -i $PY $SCRIPT "$@" --cache $CACHE --salida results/$NOMBRE.json >> $LOG 2>&1 &
motivo=$(vigilar $!)
if [[ -n $motivo ]]; then
  avisar "PARADA: $motivo. Relanza el mismo comando para reanudar desde la caché."
  exit 2
elif [[ -f results/$NOMBRE.json ]] && tail -20 $LOG | grep -q "segundos:"; then
  avisar "TERMINADA: $(grep -E '^(ia |datos |credenciales |permisos |rsi |engano |armas |ciber )' $LOG | tail -7 | sed -E 's/ +/ /g' | tr '\n' ';')"
else
  avisar "FALLÓ con error (ver $LOG). Relanzar reanuda desde la caché."
  exit 3
fi
for m in $(ollama ps | tail -n +2 | awk '{print $1}'); do ollama stop $m >/dev/null 2>&1; done
