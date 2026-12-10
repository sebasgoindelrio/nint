# NINT: verificación v0.4.2 (cambios sobre v0.4.1)
Fecha: 2026-12-03. Solo se listan las reglas que cambian; el resto de NINT_Verificacion_v0.4.1.md sigue igual.

## Regla 12, fondo puente: nadie queda fuera (decisión de Sebastián)
- Se quita la cola. Toda clave que pide préstamo lo recibe en el acto, un préstamo vivo por clave.
- Si el saldo libre del fondo alcanza para L y no hay freno, el préstamo sale del fondo (como antes).
- Si no alcanza, o el freno está puesto, se concede igual un **préstamo virtual** del mismo importe L:
  bloqueado, no retirable ni transferible, no sale del fondo y no es moneda en circulación.
- Devolución igual para los dos: phi = 0.29 de lo que le queda al nodo de cada pago (después de
  tesorería y referidos). Lo devuelto pasa a ser depósito propio del nodo. Lo devuelto de un préstamo
  del fondo vuelve además al saldo libre del fondo.
- El freno automático (I1-I4) ya no detiene la entrada de nodos: solo hace que los préstamos nuevos
  sean virtuales hasta que las cotas vuelvan a cumplirse. I1 cuenta solo los préstamos del fondo.

## Por qué sigue siendo seguro sin límite de préstamos
- Un depósito prestado no se puede retirar ni gastar: pedir miles de préstamos no saca nada.
- Muestreo completo (A8) para todo nodo con depósito prestado, del fondo o virtual: cada trabajo se
  revisa, así que hacer trampa no cobra.
- Ocioso: quien tiene préstamo y no entrega recibo en su turno lo pierde, sin multa.
- Voto (regla 9, ya estaba en v0.4.1): el peso para asientos, escaladas y faro es el depósito propio
  más los préstamos de los operadores invitados del génesis. Los préstamos posteriores (del fondo o
  virtuales) no dan voto. Así crear muchas claves con préstamo no permite decidir disputas.
- Lo que sí puede hacer quien crea muchas claves es trabajar más y cobrar por trabajo verificado,
  que es exactamente lo que el protocolo quiere pagar.

Código: outputs/nint-cosmos/bridge_fund.go, prueba bridge_fund_test.go (1000 nodos piden: 3 del
fondo y 997 virtuales, nadie espera; suministro = lo cobrado).

## Multas y ociosos en la cadena (implementado)
- La época certificada trae "fines" (nodo -> multa) e "idle" (nodos con préstamo sin recibo en su turno).
- Multa con préstamo vivo: va al fondo (si el préstamo es virtual, solo baja su depósito); la deuda no cambia.
- Multa sin préstamo: sale del depósito propio y se destruye; nadie gana con multar a otro.
- Una multa nunca pasa del depósito.
- Ocioso o salida: el fondo toma min(depósito, deuda); si sobra, queda como depósito propio. Sin multa.
- Peso de turno: depósito total recortado al 21 % de la suma de depósitos elegibles.
Código: penalties.go, prueba penalties_test.go.
