# Recuperación del piloto NINT

Herramientas en esta carpeta (Python 3.10+, solo `cryptography` y los módulos de `outputs/nint-testnet`):

| Archivo | Qué hace |
|---|---|
| `nint_respaldo.py` | `instantanea`, `verificar`, `restaurar` del estado (`bundle.json`, `active.json`, `epoch-*.sqlite`, `reviewers.txt`, `inbox/`). |
| `nint_salud.py` | Comprobación de avance real: servicios, edad del último trabajo, edad del cierre, época vencida sin cerrar, espacio libre. Sale 0/1/2. |
| `simulacro.py` | Ensayo completo con identidades efímeras. No toca el servidor. |

## Qué está demostrado (simulacro local, 3 dic 2026)

Resultado en `evidencia/simulacro-recuperacion-2026-12-03.json`. Partiendo del registro real `evidencia/nint-phone-bundle.json` (altura 10), re-certificado con una clave de coordinador efímera:

1. El servicio A (`continuous.py` sin modificar) programó la época 11 y firmó la entrega local.
2. Instantánea en caliente con A en marcha: 6 archivos, sin claves privadas, en milisegundos.
3. La verificación rechazó una copia con un archivo alterado, un coordinador distinto y un destino no vacío.
4. Se detuvo A y se restauró en B. B respondía en 0,22 s desde el inicio de la restauración, con el mismo manifiesto y una sola entrega. El reenvío de esa entrega devolvió `duplicate`.
5. Un revisor de ensayo firmó por HTTP: B certificó la altura 11 y programó la época 12 sobre el nuevo tip. El reenvío tras el cierre se rechazó (`wrong manifest`).
6. `nint_salud.py` sobre B: `ok`.

Esto es un **resultado reproducido localmente** (contenedor Linux, Python 3.13). No es todavía una recuperación del estado de Hetzner: eso es el paso siguiente, abajo.

Para repetirlo: `python3 simulacro.py --salida resultado.json` desde esta carpeta.

## Procedimiento sobre el piloto real (pendiente de autorización)

Desde `op/` en el Mac autorizado. La instantánea es de solo lectura sobre `/var/lib/nint`, pero escribe una carpeta nueva en el servidor.

```sh
# 0. Copiar nint_respaldo.py y nint_salud.py a /tmp/ del servidor con el mismo
#    acceso de work/nint-ssh (no he revisado su configuración; adapta la orden)

# 1. Corte consistente sin detener servicios, sin claves privadas
work/nint-ssh/remote 'sudo -u nint /opt/nint/.venv/bin/python /tmp/nint_respaldo.py --testnet /opt/nint \
    instantanea /var/lib/nint /var/lib/nint-respaldo/$(date -u +%Y%m%dT%H%M%SZ)'

# 2. Traer la copia al Mac y verificarla contra la clave pública del coordinador
#    (9318bcaf60d20ae22177853bce389fc8bb5ce173ce522316e3694bbfe41d2c05)
python3 outputs/NINT-continuacion/operacion/recuperacion/nint_respaldo.py verificar COPIA \
    --coordinador 9318bcaf60d20ae22177853bce389fc8bb5ce173ce522316e3694bbfe41d2c05 --altura-minima 21

# 3. Restaurar en un directorio nuevo y comprobar el siguiente caso
python3 outputs/NINT-continuacion/operacion/recuperacion/nint_respaldo.py restaurar COPIA /tmp/nint-restaurado \
    --coordinador 9318bcaf60d20ae22177853bce389fc8bb5ce173ce522316e3694bbfe41d2c05

# 4. Salud del servidor (solo lectura)
work/nint-ssh/remote 'python3 /tmp/nint_salud.py /var/lib/nint --servicio nint-audit --servicio nint-generator'
```

`verificar` informa la época abierta (manifiesto, entregas y vencimiento) o, si no hay, qué trabajo y revisor tocaría después.

## Reglas para no duplicar identidades, entregas ni pagos

- **Un solo escritor.** El cerrojo de `continuous.py` (`bundle.json.lock`) solo protege dentro de una máquina. Antes de arrancar una copia restaurada con las claves reales, el servicio original debe estar detenido y deshabilitado (`systemctl disable --now nint-audit nint-generator`).
- **Las claves no viajan en la copia.** `instantanea` las excluye salvo `--con-claves`, que solo debe usarse para trasladar al único escritor. Una restauración de ensayo usa claves efímeras y re-certifica (como hace `simulacro.py`); nunca la clave real del coordinador fuera del servidor.
- **La copia restaurada conserva las entregas firmadas.** Las firmas Ed25519 son deterministas: el servicio restaurado vuelve a firmar la entrega local y obtiene `duplicate`, no una segunda entrega.
- **Liquidación.** Una época ya liquidada en Cosmos no se vuelve a pagar porque la cadena exige continuidad de checkpoint (probado en `chain_test.go`). La restauración no debe retroceder por debajo del último checkpoint liquidado: compara la altura de la copia con la última liquidación antes de reanudar.

## Alertas sugeridas

`nint_salud.py` sale con 2 (alerta) si un servicio no está activo, la época abierta venció hace más de 15 min sin cerrarse, no hay trabajo nuevo en más de 6 h sin que la reserva esté llena, o quedan menos de 2 GB libres. Sale con 1 (aviso) si el último cierre tiene más de 48 h o la reserva está llena esperando revisión. Se puede ejecutar con un temporizador systemd cada 15 min; instalarlo es un cambio en el servidor y queda pendiente de tu visto bueno.

## Copia diaria automática fuera del servidor (instalada el 3 dic 2026)

`instalar-respaldo-mac.sh` instala en el Mac una tarea de launchd (`com.nint.respaldo`) que ejecuta `respaldo-diario.sh` cada hora y al iniciar sesión:

- **Cada hora:** `nint_salud.py` en el servidor (solo lectura). Notificación de macOS si el nivel cambia (ok/aviso/alerta) y, en alerta, repetida como mucho cada 6 h.
- **Una vez al día** (si la última copia correcta tiene más de 20 h): instantánea en caliente sin claves privadas, descarga por ssh, `verificar` contra el coordinador `9318bcaf…2c05` exigiendo que la altura no baje de la última copiada. Notificación si algo falla.
- **Retención:** 30 copias en el Mac, 7 en `/var/lib/nint-respaldo` del servidor (solo carpetas con nombre de fecha).
- Si el Mac está apagado o sin red, no hace nada y lo intenta la hora siguiente; avisa si pasan más de 48 h sin copia correcta.

macOS no deja a las tareas en segundo plano leer `~/Documents`, por eso el instalador copia a `~/Library/NINT-respaldo/` los scripts, los módulos de `nint-testnet`, el acceso SSH (`ssh/`, permisos 600) y un entorno Python con `cryptography==50.0.2`. Las copias y el registro están en `~/Library/NINT-respaldo/datos/` (`registro.log`, `salud.json`, `copias/`). Tras cambiar algún script, vuelve a ejecutar el instalador.

Prueba manual: `~/Library/NINT-respaldo/respaldo-diario.sh --forzar` (con las variables `NINT_*` del plist) o, desde aquí, `./respaldo-diario.sh --forzar` usando `op/work/`.
Desinstalar: `launchctl bootout gui/$(id -u)/com.nint.respaldo && rm ~/Library/LaunchAgents/com.nint.respaldo.plist`.

Limitación: las copias viven en el servidor y en este Mac. Si se pierden ambos a la vez, no hay tercera copia.

## Alerta en el servidor (instalada el 3 dic 2026)

Temporizador systemd `nint-alerta.timer` (cada 15 min, usuario `nint`) que ejecuta `/opt/nint/recuperacion/alerta-servidor.sh`: corre `nint_salud.py` y manda un aviso por ntfy al cambiar de nivel (ok/aviso/alerta); en alerta lo repite como mucho cada 6 h. Solo envía nivel y motivo.

- Canal: `/etc/nint-alerta.conf` (root:nint 640). El nombre del canal es secreto (quien lo conozca puede leerlo); copia local en `op/work/nint-alerta-canal.txt`, fuera de los paquetes.
- Estado: `/var/lib/nint-alerta/` (`nivel`, `salud.json`).
- Fuentes: `alerta-servidor.sh`, `nint-alerta.service`, `nint-alerta.timer` en esta carpeta.
- Ver: `systemctl list-timers nint-alerta.timer` y `journalctl -u nint-alerta -n 20`.
- Quitar: `systemctl disable --now nint-alerta.timer` y borrar los dos archivos de `/etc/systemd/system/`.

Vigilante externo (activo desde el 3 dic 2026): cada ejecución manda un latido a healthchecks.io (`HC_URL` en /etc/nint-alerta.conf; copia local en `op/work/nint-alerta-hc.txt`). Check "NINT servidor", periodo 15 min, gracia 30 min; si dejan de llegar latidos (servidor apagado o sin red), healthchecks avisa por correo y por el mismo canal ntfy.
