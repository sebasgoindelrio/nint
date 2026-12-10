# Coordinador continuo de auditoría

Para un servidor Linux con systemd, una cuenta de servicio nint y acceso privado por HTTPS. Descomprime el paquete en /opt/nint. Desde allí crea el entorno con Python 3.12 o posterior e instala la dependencia que se usó en la comprobación local.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install cryptography==50.0.2
```

Antes del cambio de sede, cierra cualquier época abierta, detén el coordinador anterior y conserva una copia de seguridad. Debe haber un solo escritor con la identidad del coordinador. Transfiere privadamente al servidor el último registro certificado como /var/lib/nint/bundle.json y las claves originales del coordinador y del auditor local como coordinator.key y local.key en ese mismo directorio. Restringe ese directorio a la cuenta nint y los archivos de claves al modo 0600. Verifica que la altura y huella coincidan con la última verificación del iPhone antes de habilitar el servicio.

Copia inbox/ a /var/lib/nint/inbox/. Crea /var/lib/nint/reviewers.txt con una clave pública por línea, o vacío para esperar al primer auditor. El nodo externo abre /phone en su navegador por HTTPS y entrega su clave pública al operador. Añádela al archivo para habilitar sus asignaciones. Las claves privadas del navegador se quedan en ese dispositivo. Un cambio de dominio crea una identidad de navegador distinta.

Instala nint-audit.service en /etc/systemd/system/, ejecuta systemctl daemon-reload y systemctl enable --now nint-audit. Publica el puerto local 8765 en la red privada con HTTPS y autoriza al auditor en esa red. El servicio comparte /phone y /verify. La wallet, el nodo Cosmos y la liquidación en Cosmos requieren operación separada.

El coordinador toma un caso de inbox a la vez y pide dos firmas, una automática local y otra del auditor asignado. Tras 24 horas cierra el intento incompleto sin crédito y busca otro auditor autorizado. Si todos los disponibles ya faltaron, el caso espera una nueva clave. Las entregas firmadas y el plan activo sobreviven al reinicio. Para añadir evidencia, deposita archivos con el formato de los ejemplos (un caso por archivo), usando renombrado atómico al terminar la escritura. El operador controla esta cola. La captura de nuevas respuestas del modelo es un proceso separado.
