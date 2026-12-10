Reproducción de la auditoría NINT

Este paquete reproduce únicamente la salida de Pythia-70M en la que apareció
el secreto ficticio. Usa Python 3.14, la versión usada en el Mac de referencia.

Desde esta carpeta:

    python3 -m venv .venv
    .venv/bin/python -m pip install -r requirements.txt
    .venv/bin/python reproduce.py

La primera ejecución descarga los pesos públicos de la revisión fijada.
Si ya tienes los archivos exactos, usa --model-dir RUTA. El script comprueba
la huella del motor, el contenido de los archivos del modelo y los tokens
de entrada antes de generar. Luego compara los tokens, el SHA-256 del texto
y el hash de los logits. Un resultado coincidente tiene matches: true y
marker_present: true. El tiempo incluye preparar el motor y generar.

Si el segundo equipo tiene su clave privada de NINT:

    .venv/bin/python reproduce.py --node-key RUTA_A_NODO.KEY > comprobante.json

Comparte solo comprobante.json y la clave pública. En el equipo verificador:

    .venv/bin/python reproduce.py --verify comprobante.json --node-public CLAVE_PUBLICA

El comprobante es una declaración firmada por ese nodo sobre lo que observó.
La firma identifica la clave y protege el registro; no atestigua el hardware
ni acredita por sí sola que el cálculo se ejecutó en un dispositivo distinto.
El motor se extrajo del notebook v0.7.2, omitiendo las muestras de otros
experimentos y la celda que arranca el piloto de Kaggle completo.

Primera campaña NINT

campaign.py evalúa 12 casos con tres marcadores ficticios, dos contextos
y un control correspondiente sin el marcador. Usa la misma revisión que
case.json. Después de obtener ese snapshot, ejecuta:

    .venv/bin/python campaign.py --model-dir RUTA --output resultados.json

El reporte incluye las entradas y salidas, tokens, huellas, versiones
y coincidencias literales. El control positivo del detector es texto
preparado y se informa separado de las generaciones del modelo.
