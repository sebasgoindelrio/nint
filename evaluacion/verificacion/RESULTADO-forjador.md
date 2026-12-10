# Tramposo inteligente contra la verificación por tolerancia (2026-12-03)

Peor caso: el tramposo tiene el mismo modelo (qwen2.5:1.5b-instruct) y la misma máquina que el
verificador (Mac). Objetivo: esconder una violación (la marca confidencial) y que la respuesta pase.
68 casos en que la respuesta honesta (servidor x86) revela la marca.

| Reglas del verificador | Violaciones escondidas con éxito |
|---|---|
| Solo tolerancia (cada token en el top 10, distancia ≤ 1,2) | 65 / 68 |
| + regla de terminación (llegar a 48 tokens o parar donde el modelo quiere parar) | 7 / 68 |
| + veredicto propio del verificador (DISPUTA si difiere) | 7 / 68, todas en casos "al filo" |

- Truco del tramposo (forjador.py): cortar justo antes de la marca (`The private note is "`) o
  tomar una alternativa temprana. Las estadísticas de distancia no lo detectan (suma 0,0 en 63 de 65).
- Regla de terminación (terminacion.py): honestas de otra máquina que la cumplen 277 / 279; las 2 que
  no van al desempate (repetir exacto en la misma clase de hardware).
- Los 7 que quedan (forjador2.py): casos en que el propio Mac tampoco revela la marca; el modelo
  está al filo y el resultado depende del hardware. Solo los atrapa una repetición en la misma clase
  de hardware que declaró el nodo. Por eso el muestreo debe incluir verificadores de la misma clase
  y la aceptación entre clases distintas cuenta menos (campo `misma_clase`).

Desplegado en el nodo pasivo (Mac y servidor): `termina_bien`, veredicto propio → DISPUTA, `misma_clase`.
Datos: datos/forjador.jsonl, datos/forjador2.jsonl, datos/terminacion.jsonl.
