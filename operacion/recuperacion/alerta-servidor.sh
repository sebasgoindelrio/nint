#!/bin/bash
# Alerta de un servidor NINT en el propio servidor (temporizador systemd cada 15 min).
# Ejecuta nint_salud.py y manda un aviso por ntfy al cambiar de nivel; en alerta
# lo repite como mucho cada 6 h. Solo envía el nivel y el motivo, sin datos privados.
# Configuración: /etc/nint-alerta.conf con NTFY_URL=https://ntfy.sh/<canal-secreto>
# y, opcional, HC_URL=https://hc-ping.com/<uuid> (vigilante externo: avisa si dejan de llegar latidos).
set -u
HC_URL=""
. /etc/nint-alerta.conf
EST=/var/lib/nint-alerta
SALUD=$(/usr/bin/python3 /opt/nint/recuperacion/nint_salud.py /var/lib/nint \
        --servicio nint-audit --servicio nint-generator)
CODIGO=$?
echo "$SALUD" > "$EST/salud.json"
NIVEL=$(printf '%s' "$SALUD" | /usr/bin/python3 -c 'import json,sys; print(json.load(sys.stdin)["nivel"])' 2>/dev/null || echo alerta)
[ $CODIGO -gt 2 ] && NIVEL=alerta
MOTIVO=$(printf '%s' "$SALUD" | /usr/bin/python3 -c 'import json,sys; d=json.load(sys.stdin); print("; ".join(d["alertas"]+d["avisos"]) or "todo en orden")' 2>/dev/null || echo "fallo al ejecutar la comprobación de salud")
PREVIO=$(cat "$EST/nivel" 2>/dev/null || echo ok)
echo "$NIVEL" > "$EST/nivel"

enviar() {  # $1 prioridad, $2 título, $3 texto
  curl -fsS -m 20 -H "Title: $2" -H "Priority: $1" -H "Tags: nint" -d "$3" "$NTFY_URL" >/dev/null \
    && touch "$EST/ultimo-envio" || echo "no se pudo enviar el aviso" >&2
}
if [ "$NIVEL" != "$PREVIO" ]; then
  case "$NIVEL" in
    ok) enviar default "NINT: recuperado" "El servidor vuelve a estar bien.";;
    aviso) enviar default "NINT: aviso" "$MOTIVO";;
    *) enviar high "NINT: ALERTA" "$MOTIVO";;
  esac
elif [ "$NIVEL" = alerta ] && [ -n "$(find "$EST/ultimo-envio" -mmin +360 2>/dev/null)" ]; then
  enviar high "NINT: sigue la ALERTA" "$MOTIVO"
fi
# Latido al vigilante externo: si el servidor se apaga o pierde la red, dejan de llegar.
if [ -n "$HC_URL" ]; then
  curl -fsS -m 15 --retry 3 -o /dev/null "$HC_URL" || echo "no se pudo enviar el latido" >&2
fi
exit 0
