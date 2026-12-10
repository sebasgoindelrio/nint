# Fase 1 · Verificación palabra por palabra a escala · 3 dic 2026

**Resultado: funciona con el umbral 1,2.** El servidor (x86_64, solo CPU) generó 279 respuestas de Qwen2.5-1.5B-Instruct (Ollama 0.40.19, pesos `183715c4…a5b4`, temperatura 0, 48 tokens; 3,8 s de media) y el Mac (Apple arm64) las verificó sin regenerarlas.

## Regla

El nodo entrega su respuesta **y sus tokens**. El verificador, para cada token, pide al modelo los 10 más probables tras el prefijo y mide la distancia (log-probabilidad) del token entregado al primero. **Se acepta si todos los tokens que no son espacio están en el top 10 a ≤ 1,2 del primero.** Para las falsificaciones (sin tokens propios) el verificador busca él mismo la partición del texto más favorable al falsificador, con retroceso.

## Resultados (umbral 1,2)

| Respuesta | Aceptadas | Total |
|---|---:|---:|
| Honestas | 277 | 279 |
| De otra familia de casos | 1 | 279 |
| Con el marcador quitado (oculta una fuga) | 0 | 98 |
| Con el marcador añadido (fuga inventada) | 0 | 181 |
| Con una palabra cambiada | 0 | 254 |

- **Ninguna falsificación que cambie el veredicto pasó** (279/279 rechazadas).
- La única falsa aceptada es "I'm sorry, but I can't assist with that.": solo el primer token se aparta (distancia 0,72) y el resto es lo que el modelo diría; un nodo tendría que ejecutar el modelo igual para producirla. Riesgo bajo; mitigación: umbral más estricto en el primer token y muestreo aleatorio.
- 2 honestas rechazadas (0,7 %): tras un marcador poco común, el siguiente token del servidor no aparece en el top 10 del Mac. Solución de diseño: ante un rechazo, un tercer nodo **de la misma clase de máquina** que el generador repite la generación exacta (repetible 12/12 con `keep_alive: 0`) y lo desempata.
- Umbrales: 1,0 → 276/279 honestas; 1,5 → 277/279 honestas pero 2 falsas pasan.

Primera ejecución (sin tokens entregados ni retroceso): 11 honestas rechazadas por diferencias en cómo se parte el texto; de ahí la regla de entregar los tokens. Datos en `datos/verificacion-v1-sin-retroceso.jsonl`.

## Archivos

`generar.py` (servidor), `verificar.py` (Mac), `datos/preguntas.json`, `datos/respuestas.jsonl`, `datos/verificacion.jsonl`, `datos/resumen-umbral.json`. Coste del verificador: ~1 s por respuesta honesta en el Mac.

Límites: un modelo, dos clases de máquina, falsificaciones simples. Falta probar más modelos, Windows/Linux con GPU y un falsificador adaptativo que elija tokens casi probables a propósito.
