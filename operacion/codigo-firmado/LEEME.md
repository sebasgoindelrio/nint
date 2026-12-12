# Código firmado de NINT (12 dic 2026)

Problema (revisión externa): las apps se ponían al día con `SHA256SUMS` del mismo servidor que servía el código.
Un servidor tomado podía meter código en todos los nodos. Además, la app de la Microsoft Store bajaba código
fuera de la tienda (norma 10.2.2) mientras su texto decía lo contrario.

## Qué cambia

| Dónde | Antes | Ahora |
|---|---|---|
| Windows Store 0.1.8 | bajaba `nint_*.py` del servidor | NO baja código. Copia de trabajo = paquete en cada ciclo. Firmante con `--sin-actualizar-codigo`. `modelos.json` (dato) solo con firma. |
| Mac 0.6 | `ciclo.sh` aceptaba huellas del servidor | exige `SHA256SUMS.firma` válida (verificador y llave pública dentro de la app firmada por Apple). Firmante usa el código ya comprobado. |
| Linux (`ciclo-nodo.sh`) | huellas del servidor | exige firma (verificador ya instalado; llega una última vez por la vía vieja). |
| Firmantes (`nint_firmante_red.py`) | huellas del servidor para código, `red.json`, `modelos.json` | exige firma para todo. Instala `nint_codigo_firmado.py` una vez si falta. |
| Prestar memoria | encendido por defecto, sin aviso | encendido por defecto (decisión de Sebastian 12 dic) con aviso una vez en la ventana y botón «Apagar» (Windows y Mac). Linux sin cambio. |

Llave privada: fuera del servidor y fuera de este repositorio (equipo del mantenedor). Pública:
`d0f72fcacfe3c2ead5dd6936174b206074ae6e2cf7e5c38c9d4f995a3c5c1b91`. Firma = Ed25519 sobre
`NINT-CODIGO-1\n<serie>\n<sha256 de SHA256SUMS>\n`; serie = hora unix y no puede bajar (anti vuelta atrás).

## Orden

1. Servidor (hecho el 12 dic 2026): ampliar `DISTRIBUIDOS` en `nint_buzon.py`, subir `nint_codigo_firmado.py`,
   `nint_firmante_red.py` y `ciclo-nodo.sh`, firmar `SHA256SUMS` y publicar `SHA256SUMS.firma`.
2. `app-store/EMPAQUETAR-NINT-0.1.8.command` → subir msix (ficha `FICHA-STORE-v4.md`).
3. `app-mac/CONSTRUIR-NINT-MAC-0.6.command` → publicar los .dmg y `mac.json` en nint.ch.

## Regla desde el paso 1

Todo despliegue que cambie `SHA256SUMS` termina firmándolo en el equipo de la llave:
`python3 nodo/nint_codigo_firmado.py firmar SHA256SUMS` y subiendo `SHA256SUMS` y `SHA256SUMS.firma` juntos.
Sin eso, Mac/Linux/firmantes nuevos no aceptan el cambio (no se rompen: siguen con lo que tenían; pero
un `red.json` o `modelos.json` nuevo sin firmar no llega a los firmantes).

## Transición
Los nodos viejos aceptan las huellas del servidor una última vez y así reciben el código que exige firma.
Windows 0.1.5–0.1.7 siguen bajando código hasta que la Store los pase a 0.1.8 (sola). Consecuencia: cada cambio
del código del nodo necesita una versión de la Store para Windows.
