NINT · Admisión de evidencia firmada

Ejecutar desde esta carpeta con Python 3.10 o posterior:

    python3 -m venv .venv
    .venv/bin/python -m pip install -r requirements.txt
    .venv/bin/python demo.py
    .venv/bin/python demo_http.py

La demo genera dos claves Ed25519 temporales, firma dos respuestas sintéticas
en procesos separados y reproduce las entregas en dos verificadores separados.
El manifiesto y la huella resultante varían porque las claves se generan de
nuevo en cada ejecución.

Contrato de integración

- El coordinador distribuye un manifiesto confiable con red, época, estado
  anterior, semilla, identidad del modelo, política, tamaño del lote y claves
  públicas Ed25519 en hexadecimal, ordenadas y sin duplicados.
- Cada firma cubre el hash del manifiesto, índice, ventana, clave pública y
  SHA-256 de los bytes UTF-8 de la respuesta. La demo muestra cómo firmar.
- El coordinador debe conservar el manifiesto, el orden de las entregas y la
  señal de cierre. Al reproducir, cada verificador vuelve a comprobar cada
  entrega y recalcula su veredicto con la regla del prototipo.
- Una repetición idéntica es idempotente. Una entrega válida diferente para
  el mismo índice queda rechazada; prevalece la primera válida según el
  orden del coordinador. El cierre compromete las entregas válidas y los
  índices pendientes. El código acepta una sola ventana.
- La firma acredita qué clave entregó la evidencia. El origen de la respuesta
  en un servidor de inferencia requiere una garantía adicional.

nint_signed_epoch.py contiene la transición en memoria para una época.
nint_queries.py y nint_verifier.py conservan la generación y el filtro literal
del código adjunto. El identificador de política se deriva de ambos módulos.

La demo de firmas entrega evidencia por stdin a los subprocesos.

Demo HTTP y créditos

demo_http.py ejecuta dos clientes locales, cierra la época, abre de nuevo
la misma base SQLite y compara la huella y los saldos. El coordinador deriva
un crédito de prueba por entrega válida cuando la época se cierra, incluido
el veredicto VIOLATION. El crédito no es transferible y carece de valor.

Para ejecutar el coordinador con un manifiesto existente:

    NINT_CLOSE_TOKEN=<secreto-local> .venv/bin/python coordinator.py journal.sqlite manifest.json

GET /manifest devuelve el manifiesto. POST /deliveries recibe una entrega
firmada. POST /close requiere el token del coordinador como Bearer.
GET /state devuelve el cierre y los créditos derivados del registro.

El servicio escucha en 127.0.0.1 y contiene una época por base SQLite.
La demo prueba un reinicio ordenado. El despliegue entre máquinas,
autenticación de transporte, plazos, reasignación y emisión quedan pendientes.

Cliente para una segunda máquina

En cada máquina, genera una clave local con client.py keygen nodo.key.
Intercambia únicamente las claves públicas impresas. En el coordinador,
usa client.py manifest --network nint-privada --credit-cap 2 CLAVE_MAC CLAVE_PEER y
guarda su salida como manifest.json. Usa una base nueva por manifiesto.

El coordinador sigue escuchando en loopback. Si el segundo equipo tiene SSH
habilitado, abre un túnel desde el coordinador con una cuenta autorizada:

    ssh -N -o ExitOnForwardFailure=yes -R 127.0.0.1:18080:127.0.0.1:8080 usuario@segundo-equipo

En el segundo equipo, consulta las tareas y envía una respuesta firmada:

    python client.py tasks http://127.0.0.1:18080 nodo.key
    python client.py submit http://127.0.0.1:18080 nodo.key INDICE respuesta.txt

En el coordinador, autentica el cierre con POST /close y comprueba los
créditos con GET /state. El cliente recibe respuestas preparadas por el
operador. La prueba de inferencia Pythia-70M se ejecuta por separado.

Varias épocas

demo_chain.py ejecuta tres épocas por HTTP. El segundo nodo se ausenta
en la segunda y vuelve en la tercera. Cada época usa su propia base SQLite.
chain.py verifica un JSON con epochs (manifiestos y entregas ordenadas)
y result (resumen, punta y saldos esperados). Recalcula todas las firmas,
veredictos, créditos y enlaces desde génesis.

Límite de emisión por época

El manifiesto nuevo fija credit_cap (de 0 al tamaño del lote).
En el cierre, se emite un crédito por entrega válida, hasta ese límite.
Si sobran entregas, se priorizan los índices menores. El veredicto de
seguridad se conserva y la prioridad no depende del orden de llegada.
La huella de cierre compromete el límite y los índices acreditados.
Los manifiestos anteriores se reproducen con su regla original.

Ejecuta .venv/bin/python demo_emission.py para comprobar límites 0, 1 y 2,
ediciones del límite, reinicio, duplicados y cierre repetido.

Activo de testnet nint-test-credit-v1

Los manifiestos creados por client.py identifican el activo y fijan el
límite de emisión. El saldo pertenece a la clave pública del nodo que
entregó la auditoría. El activo es local a la red indicada en el manifiesto,
sin transferencias ni valor monetario. Una entrega genera como máximo
una unidad, asignada en el cierre y sujeta al límite por época.

chain.py calcula el saldo por clave y el total emitido desde el registro.
Las épocas anteriores a este activo conservan sus créditos históricos;
esos créditos no se convierten automáticamente en unidades del activo.

Cierre firmado por el coordinador

Usa una clave Ed25519 dedicada de 32 bytes. client.py keygen puede crearla
e imprimir su clave pública. Distribuye esa clave pública por un canal
independiente y conserva la privada en el coordinador.

    .venv/bin/python checkpoint.py sign cadena.json coordinador.key > cierre.json
    .venv/bin/python checkpoint.py verify cadena.json cierre.json --coordinator-key CLAVE_PUBLICA --network NOMBRE --minimum-height 3

El verificador reconstruye las épocas y valida la firma, la red, la altura,
la huella final y el SHA-256 del registro exportado, incluidos los saldos.
Guarda localmente la última altura confiable y úsala como mínimo en la próxima
verificación. Un cierre firmado identifica al coordinador que lo certificó.
Prevenir cierres incompatibles firmados por ese mismo coordinador requiere
una garantía adicional de consenso o de transparencia.

Cierre y publicación automáticos

Para una época que extiende el último registro certificado, inicia
finalize_epoch.py con la base SQLite de esa época, su manifiesto,
el bundle publicado, la clave del coordinador y un plazo ISO 8601
con zona horaria. Con --wait comprueba periódicamente el estado.
Cierra al recibir todas las entregas válidas o al vencer el plazo.
Reproduce el registro, firma el nuevo cierre y publica el bundle
mediante reemplazo atómico. Volver a ejecutar el cierre es idempotente.
El plazo se proporciona al proceso de cierre; conserva el mismo valor
si reinicias el proceso. La creación de manifiestos sigue siendo explícita.

Iniciar una época desde un lote aprobado

run_audit_epoch.py combina la preparación, el servicio HTTP y el cierre.
Indica --bundle, --key, --pilot, uno o más --case, dos --node,
--credit-cap, --deadline con zona horaria y --run-dir. Requiere
NINT_CLOSE_TOKEN. Guarda el plan y la base SQLite en --run-dir.
Para reanudar, usa el mismo directorio y argumentos. El servicio sigue
sirviendo el verificador tras el cierre, salvo con --exit-after-close.
Ejecuta run_audit_epoch.py --help para ver la sintaxis.

Operación de la testnet privada

--local-node-key permite al lanzador firmar las auditorías asignadas al
nodo local con su clave. Las entregas de los demás nodos requieren sus
propias firmas. Las épocas nuevas vinculan el plazo al manifiesto y
rechazan entregas nuevas después del vencimiento. Conserva el Mac
encendido y conectado a la red mientras dure el servicio.

Liquidación en la devnet Cosmos

En el Mac, run_audit_epoch.py puede enviar el cierre a Cosmos dando
--cosmos-relayer con el binario nintsettle y --cosmos-account-key
con una cuenta local de prueba. Recalcula y verifica el cierre, comprueba
que extiende la punta de liquidación de nint-local-1 y confirma el nuevo
estado por RPC. Escribe cosmos-receipt.json en el directorio de la época.
Si Cosmos ya asentó ese cierre, no vuelve a enviar la transacción.

Si Cosmos no está disponible, el coordinador conserva y sigue sirviendo
el cierre certificado. Al recuperar el servicio, vuelve a ejecutar el
mismo comando o llama a relay_cosmos.py --help para reenviar el cierre.
