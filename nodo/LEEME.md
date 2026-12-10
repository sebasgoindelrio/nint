# Nodo pasivo NINT (fase 2)

Un nodo trabaja solo en segundo plano. En cada ciclo:
1. Comprueba que cada modelo de `modelos.json` instalado en Ollama es exactamente el fijado (pesos, plantilla y sistema por sha256).
2. Verifica token a token las respuestas firmadas de sus pares con el mismo modelo. Las acepta si cada token no vacío está entre los 10 más probables con distancia ≤ 1,2. Además comprueba la firma y recalcula el veredicto con la regla v2.
3. Genera respuestas propias con el modelo recién cargado (temperatura 0, semilla 0), las juzga con la regla v2 y las firma con su clave Ed25519.

Para añadir un modelo, se fija su huella y su plantilla en `modelos.json`. Cada nodo solo verifica los modelos que tiene exactamente iguales.

| | Mac | Servidor |
|---|---|---|
| Instalación | `instalar-mac.sh <clave servidor>` → `~/Library/NINT-nodo`, launchd `com.nint.nodo` cada 20 min | `instalar-servidor.sh <carpeta> <clave mac>` → `/opt/nint-nodo` + `/var/lib/nint-nodo`, `nint-nodo.timer` cada 15 min, usuario `nintnodo` |
| Clave pública del nodo | `ea75565cd4d43395eb1b1d98460591e2160e197dbb993c7cedfdfa3b047a67b4` | `925e5e2a5047e83dcca8aa4d4ca662b2b990684a256f690d7c59a2ba8a17678f` |
| Intercambio | el Mac trae `propios/` del servidor y sube los suyos (rsync por ssh) | recibe en `ajenos/mac/` |

En el servidor, Ollama queda limitado (Nice 10, 1,5 núcleos, 2,5 GB) para no quitar recursos a nint-audit ni a nint-generator.

Estado: `python3 nint_nodo.py --config <nodo.json> estado`.

Instalado el 2026-12-03. En los primeros ciclos cruzados, cada nodo aceptó las respuestas del otro (Mac con GPU Metal y servidor x86 con CPU).

## Unirse a la red (cualquiera, sin cuenta en el servidor)

Mac o Linux (Terminal):

    curl -fsSL https://SERVIDOR-NINT/instalar.sh | bash

Windows 10/11 (PowerShell):

    [Net.ServicePointManager]::SecurityProtocol='Tls12'; irm https://SERVIDOR-NINT/instalar.ps1 | iex

HTTPS con certificado de Let's Encrypt para la IP (Caddy en el servidor, renovación automática cada pocos días). En Windows el instalador (`instalar-nodo.ps1`) usa winget para Python y Ollama y el Programador de tareas (`NINT nodo`, `ciclo_nodo.py` con pythonw, sin ventanas). **El de Windows no se ha probado aún en una máquina real.**

El instalador (`instalar-nodo.sh`) instala Ollama si falta, baja el modelo fijado, crea la clave del nodo (no sale del equipo), pide el alta en el buzón y deja el nodo trabajando cada 20 minutos con baja prioridad (`ciclo-nodo.sh`). Parar: `desinstalar.sh` en la carpeta del nodo.

- **Buzón público** (`nint_buzon.py`, servicio `nint-buzon` en 127.0.0.1:8741, detrás de Caddy en el 443): recibe altas y registros firmados, y sirve los de los demás. Solo guarda registros con firma válida de nodos aprobados; los nodos y los firmantes vuelven a comprobar todas las firmas.
- **Enlace del nodo** (`nint_enlace.py alta|estado|sincronizar`): baja lo de los demás a `datos/ajenos/<nombre>/`, mantiene `datos/pares.json` y sube lo propio cuando el nodo ya está aprobado.
- **Altas automáticas** (sin KYC, como en BTC): en cada época el coordinador admite las altas firmadas que hay en el buzón (como mucho 50 por época), todas con depósito prestado, es decir, con revisión de todo su trabajo. Cada firmante comprueba que la lista nueva es la anterior más claves con alta firmada por ellas mismas; no se puede inventar, quitar ni cambiar un nodo. La cadena paga a un nodo nuevo en una cuenta derivada de su clave, de la que nadie puede gastar hasta que exista el mensaje para reclamarla (pendiente). `aprobar_nodo.py` queda para casos manuales.
- **Trabajo pendiente**: una respuesta de la muestra que aún no tiene revisión pasa a la época siguiente y sigue en la muestra (`pendientes.json`, cubierto por `pendientes_sha256` en el manifiesto); antes se perdía.
- HTTPS: Caddy 2.11.9 (`/etc/caddy/Caddyfile`, servicio `caddy`, usuario `caddy`), certificado de IP de Let's Encrypt (perfil shortlived, 6 días, se renueva solo). El certificado propio antiguo sigue en `/etc/nint-buzon` y `red-nodos/buzon.pem`, sin uso.

## Faro de las épocas

Desde la época 3 de `nint-nodos-test`, el número que decide qué trabajo se revisa sale de un retardo verificable (VDF Wesolowski, chiavdf, `vdf_T` = 20.000.000 pasos ≈ 4,6 min en el servidor) sobre los registros de la época y un secreto que el coordinador comprometió en la época anterior. Cada firmante comprueba el compromiso, la prueba del retardo y el faro antes de firmar.
