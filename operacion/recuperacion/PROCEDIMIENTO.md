# Copia de seguridad y recuperación de un servidor NINT

Herramientas en esta carpeta (Python 3.10+, solo `cryptography`):

| Archivo | Qué hace |
|---|---|
| `nint_respaldo.py` | `instantanea`, `verificar`, `restaurar` del estado (`bundle.json`, `active.json`, `epoch-*.sqlite`, `reviewers.txt`, `inbox/`). |
| `nint_salud.py` | Comprobación de avance real: servicios, edad del último trabajo, edad del cierre, época vencida sin cerrar, espacio libre. Sale 0/1/2. |
| `simulacro.py` | Ensayo completo con identidades efímeras. No toca ningún servidor. |
| `alerta-servidor.sh`, `nint-alerta.service`, `nint-alerta.timer` | Aviso al móvil (ntfy) cuando cambia el nivel de salud. |

## Simulacro

`python3 simulacro.py --salida resultado.json` desde esta carpeta. Con claves efímeras: programa una época, hace una instantánea en caliente sin claves privadas, comprueba que la verificación rechaza copias alteradas, restaura en un segundo servicio y confirma que no se duplican entregas ni cierres.

## Uso en tu servidor

Sustituye `SERVIDOR-NINT` por tu servidor y `CLAVE_COORDINADOR` por la clave pública del coordinador.

```sh
# 1. Corte consistente sin detener servicios, sin claves privadas (en el servidor)
sudo -u nint /opt/nint/.venv/bin/python nint_respaldo.py --testnet /opt/nint \
    instantanea /var/lib/nint /var/lib/nint-respaldo/$(date -u +%Y%m%dT%H%M%SZ)

# 2. Traer la copia y verificarla contra la clave pública del coordinador
python3 nint_respaldo.py verificar COPIA --coordinador CLAVE_COORDINADOR --altura-minima 1

# 3. Restaurar en un directorio nuevo
python3 nint_respaldo.py restaurar COPIA /tmp/nint-restaurado --coordinador CLAVE_COORDINADOR

# 4. Salud del servidor (solo lectura)
python3 nint_salud.py /var/lib/nint --servicio nint-audit --servicio nint-generator
```

`verificar` informa la época abierta (manifiesto, entregas y vencimiento) o, si no hay, qué trabajo y revisor tocaría después.

## Reglas para no duplicar identidades, entregas ni pagos

- **Un solo escritor.** El cerrojo de `continuous.py` (`bundle.json.lock`) solo protege dentro de una máquina. Antes de arrancar una copia restaurada con las claves reales, el servicio original debe estar detenido y deshabilitado (`systemctl disable --now nint-audit nint-generator`).
- **Las claves no viajan en la copia.** `instantanea` las excluye salvo `--con-claves`, que solo debe usarse para trasladar al único escritor. Una restauración de ensayo usa claves efímeras y re-certifica (como hace `simulacro.py`); nunca la clave real del coordinador fuera del servidor.
- **La copia restaurada conserva las entregas firmadas.** Las firmas Ed25519 son deterministas: el servicio restaurado vuelve a firmar la entrega local y obtiene `duplicate`, no una segunda entrega.
- **Liquidación.** Una época ya liquidada en Cosmos no se vuelve a pagar porque la cadena exige continuidad de checkpoint (probado en `chain_test.go`). La restauración no debe retroceder por debajo del último checkpoint liquidado: compara la altura de la copia con la última liquidación antes de reanudar.

## Alertas sugeridas

`nint_salud.py` sale con 2 (alerta) si un servicio no está activo, la época abierta venció hace más de 15 min sin cerrarse, no hay trabajo nuevo en más de 6 h sin que la reserva esté llena, o quedan menos de 2 GB libres. Sale con 1 (aviso) si el último cierre tiene más de 48 h o la reserva está llena esperando revisión. Se puede ejecutar con un temporizador systemd cada 15 min (ver abajo).

## Copia diaria fuera del servidor

Conviene programar una vez al día (cron o launchd en otro equipo) los pasos 1 y 2: instantánea sin claves privadas, descarga y `verificar`. Guarda varias copias con nombre de fecha y avisa si pasan más de 48 h sin copia correcta.

## Alerta en el servidor

Temporizador systemd `nint-alerta.timer` (cada 15 min) que ejecuta `alerta-servidor.sh`: corre `nint_salud.py` y manda un aviso por ntfy al cambiar de nivel (ok/aviso/alerta). Solo envía nivel y motivo.

- Configuración: `/etc/nint-alerta.conf` (permisos 640) con `NTFY_URL=https://ntfy.sh/<canal-secreto>` y, opcional, `HC_URL=https://hc-ping.com/<uuid>` para un vigilante externo que avisa si dejan de llegar latidos. El nombre del canal es secreto: no lo publiques.
- Ver: `systemctl list-timers nint-alerta.timer` y `journalctl -u nint-alerta -n 20`.
- Quitar: `systemctl disable --now nint-alerta.timer` y borrar los dos archivos de `/etc/systemd/system/`.
