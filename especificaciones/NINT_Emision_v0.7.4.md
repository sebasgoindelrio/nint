# NINT: emisión v0.7.4
Autor: Sebastián Goin. Reglas de emisión de la red. Sustituye a NINT_Emision_v0.7.3.md, que se conserva junto con las versiones anteriores. Qué cuenta como hora final, cómo se verifica, cómo se sanciona y cómo funciona el préstamo del depósito está en NINT_Verificacion_v0.4.md. El registro de cambios está en NINT_Revision_Prelanzamiento_v0.1.md.

Las cifras de los ejemplos son ilustrativas, no medidas. Cambios posteriores a esta versión: referidos limitados a 2 niveles (7 dic 2026, regla 15).

## En palabras simples
Quién paga. NO ACTIVO en el lanzamiento: la idea de que empresas paguen por auditar sus modelos queda en estudio, pendiente de revisión legal, y no forma parte de la red. En el lanzamiento solo hay una lista pública de auditorías de modelos abiertos, sin comisión.
Quién cobra. Quien hace horas de auditoría verificadas, o vuelve a calcular las de otros para comprobarlas, cobra NINT nuevos: su parte de una cantidad fija que se reparte en cada hora del calendario entre quienes trabajaron (la base), más una tarifa fija por hora trabajada (la bonificación). El 7 % de cada pago es para la tesorería del protocolo. Del resto, el 5 % sube a quien invitó al trabajador, y de ahí hacia arriba por toda la cadena de invitaciones; no se acuña nada extra.
Cola. La emisión de cada tramo es un 10 % menor que la del anterior. Cuando el tope de un tramo queda por debajo del 1.1 % del tope del tramo 1, la mayor parte del pago de los trabajadores viene de lo que pagan las empresas. La emisión nueva no se detiene.
Pago directo y depósito. El pago es directo: cada trabajo cobra en cuanto su recibo queda final (entre 2 y 5 horas después; hasta unas 8 si alguien lo discute) y se puede retirar enseguida. Para trabajar, cada auditor deja NINT en garantía. Quien no tiene NINT recibe ese depósito en préstamo de un fondo del protocolo, en orden de llegada, y lo devuelve con el 29 % de sus primeros pagos. Si un trabajo sale mal en la revisión, no cobra ese trabajo y paga una multa del depósito; con la tasa de errores de máquina más alta compatible con nuestras pruebas en GPU, eso cuesta en promedio el 0.18 % de lo que gana (el 0.33 % mientras todos sus trabajos se revisan). Quien hace trampa pierde en promedio, haga lo que haga.
Fondo y tesorería. El fondo sale de una asignación del génesis que es deuda del protocolo, no de ninguna persona. Se devuelve sin acuñar la parte de tesorería hasta saldarla, en 2 años como mucho.

## Reglas
1. Época. 1 época = 1 hora de tiempo BFT del protocolo. 6 meses = 4,380
   épocas; 18 meses = 13,140 épocas; 1 año = 8,760 épocas.

2. Tope por tramo. tope_(k+1) = floor(0.90 x tope_k), en micro NINT,
   redondeado hacia abajo (D-01). El tope es un máximo, no una promesa: lo
   que no se reparte no se acuña.

3. Duración del tramo. Las épocas del tramo se cuentan desde 1 (D-33). El
   tramo k cierra cuando las h_ref finales del tramo llegan a N_k, pero
   nunca antes de la época 4,380 del tramo; y cierra siempre en la época
   13,140 aunque no llegue a N_k. Cierra al final de la época y el
   siguiente abre en la próxima.

4. Base (80 %). En cada época del tramo se reparte
   base_epoca_k = 0.80 x tope_k / 13,140
   entre las h_ref que quedan finales en esa época (de recibos y de votos
   correctos de asientos y escaladas, D-02), en proporción a ellas. El
   denominador cuenta también las h_ref que en esa época se deciden
   inválidas o se pierden; su parte no se acuña (D-05). Una época sin h_ref
   finales no acuña su base. Al cerrar el tramo, la base de las épocas que
   no llegaron a correr no se acuña, salvo lo que usa la regla 6.

5. Bonificación (20 %). Cada h_ref final cobra
   tarifa_k = 0.20 x tope_k / N_k
   hasta que el tramo suma N_k h_ref finales. La tarifa es fija dentro del
   tramo y se recalcula por fórmula al abrir el siguiente, sin voto.

6. Horas después de N. Si N_k se alcanza antes de la época 4,380, las
   h_ref finales que llegan hasta esa época siguen cobrando la base de su
   época y la misma tarifa_k, pagada de una bolsa de excedentes igual a la
   base de las épocas 4,381 a 13,140, que ya no van a correr:
   bolsa_exc = 0.80 x tope_k x 8,760 / 13,140 = 0.5333 x tope_k
   Lo que no se usa no se acuña.

7. Bolsa que se agota. Si en una época la bolsa de bonificación o la de
   excedentes no alcanza para todas las h_ref finales de esa época, lo que
   queda se reparte entre ellas en proporción a sus h_ref. En la época que
   cruza N_k, las h_ref hasta N_k cobran de la bolsa de bonificación y el
   resto, a la misma tarifa_k, de la de excedentes si la época es la 4,380
   o anterior; todas cobran la misma tarifa efectiva. Si es posterior, el
   resto queda sin bonificación y el tramo cierra. Desde la época
   siguiente a agotarse la bolsa de excedentes, esas horas cobran solo
   base. Los restos de redondeo no se pagan después. (D-32)

8. N. N_1 = 100,000 h_ref. N_(k+1) = H x 8,760 / D, donde H son las h_ref
   finales del tramo k (incluidas las excedentes y las de votos) y D su
   duración en épocas, recortado a la banda de 50,000 a 400,000 h_ref.

9. Redondeo. Los pagos se hacen en micro NINT (10^-6 NINT), redondeados
   hacia abajo. Los restos no se acuñan.

10. Cola. Desde que tope_k < 0.011 x tope_1 (el 1.1 % del tope del tramo
    1), la comisión que paga la empresa por cada tarea es la mayor parte
    del pago. La emisión residual no se detiene y sigue estas mismas
    reglas. Las comisiones se pagan siempre, antes y durante la cola
    (NINT_Verificacion_v0.4.md, regla 2). (D-31)

11. Arranque. La numeración de épocas empieza a las 00:00 UTC de un 29 de
    noviembre; el año se publica en las reglas antes del lanzamiento. La
    primera época del tramo 1 es la siguiente a la primera instantánea con
    al menos 21 nodos activos con depósito y ninguna clave con más del
    21 % del peso de turno; antes no se listan tareas. La condición se
    comprueba una sola vez (D-28). El tope del tramo 1 queda por definir
    con el piloto (1,000,000 NINT en el ejemplo).

12. Fundador y génesis. El fundador no recibe tokens. El génesis lleva una
    sola asignación: F = 0.07 x tope_1 NINT a la cuenta del fondo puente,
    firmada por la clave del fundador, bloqueada, registrada como deuda
    del protocolo y usable solo para prestar depósitos
    (NINT_Verificacion_v0.4.md, regla 12). No es de nadie y no se puede
    transferir, retirar ni gastar en otra cosa.

13. Tesorería (nueva). De cada pago de base y de bonificación, quien
    trabajó recibe (1 - tau) y la tesorería tau, con tau = 0.07. La suma
    de las dos partes es el pago de las reglas 4 a 7, así que el tope no
    cambia. Mientras quede deuda del protocolo, la parte de tesorería no
    se acuña y lo no acuñado salda la deuda, época a época, en cualquier
    tramo; así el total acuñado más la asignación del génesis nunca pasa
    de la suma de los topes. Plazo: 17,520 épocas desde la primera época
    del tramo 1. Con la emisión mínima posible en ese plazo (solo base,
    1.040 x tope_1), lo no acuñado suma 0.0728 x tope_1, más que F. Si al
    vencer queda deuda, se salda destruyendo esa cantidad del saldo libre
    del fondo (NINT_Verificacion_v0.4.md, regla 12). No hay condonación.
    Saldada la deuda, la parte de tesorería se acuña a la cuenta de
    tesorería; si hay cola de préstamos, pasa al fondo lo que haga falta.
    Otros usos de la tesorería: por definir.

14. Pago directo. El pago de una h_ref se acredita en la época en que su
    recibo o voto queda final y se puede retirar enseguida; no hay
    retención. Si el nodo tiene un préstamo del fondo, el 29 % de cada
    pago (phi = 0.29) va a devolverlo hasta saldarlo. Las multas salen del
    depósito (NINT_Verificacion_v0.4.md, regla 9).

15. Referidos (nueva). Cada cuenta puede registrar una sola vez quién la
    invitó; la invitación no se cambia después. Del pago al trabajador de
    la regla 13, (1 - tau) x pago, sale primero la comisión de referido:
    c_1 = floor(rho x pago_neto), con rho = 0.05, que pasa a quien lo
    invitó. Ese invitador conserva c_1 - c_2 y pasa c_2 = floor(rho x c_1)
    a quien lo invitó a él, y ahí se detiene: dos niveles como máximo
    (cambio del 7 dic 2026; MaxReferralLevels = 2 en referrals.go). Si
    la cadena termina antes, el último se queda lo que llega. Los restos de redondeo de cada cuenta se
    acumulan en vigésimos y se pagan cuando suman 1 micro NINT (como en el
    código actual, referrals.go). El total pagado es exactamente
    pago_neto: los referidos no acuñan nada extra ni cambian el tope, y
    invitarse a uno mismo no aumenta lo cobrado. Sobre lo que le queda al
    trabajador después de su comisión se aplica la devolución del
    préstamo (phi, regla 14). La comisión que recibe un invitador no paga
    préstamo ni comisión de nuevo salvo la parte que sube por la cadena.
    Una cuenta sancionada por fraude en una época no recibe comisiones de
    referido de esa época; esa parte sigue subiendo por la cadena.

Orden de cada pago: pago (reglas 4 a 7) -> tesorería tau (regla 13) ->
comisión de referido rho (regla 15) -> devolución de préstamo phi (regla
14) -> resto retirable.

Cualquier nodo recalcula tope, N, tarifa, base, tesorería, deuda y pagos
con estas reglas y los recibos públicos. Una hora que no es final, o que
pierde un nodo con falta, no cobra y no se acuña.

## Ejemplo (ilustrativo)
Tramo 1: tope 1,000,000 NINT, N_1 = 100,000 h_ref.
base_epoca_1 = 800,000 / 13,140 = 60.88 NINT; tarifa_1 = 200,000 / 100,000
= 2 NINT por h_ref.
Una época con 10 h_ref finales: cada h_ref vale 6.088 de base + 2 de
bonificación = 8.088 NINT; quien trabajó recibe 0.93 x 8.088 = 7.52184
NINT y la tesorería 0.56616. Mientras haya deuda, la época acuña 75.2184
NINT y salda 5.6616 NINT de deuda. El fondo del ejemplo es de 70,000 NINT.
N_1 se alcanza en el mes 4 y hasta el mes 6 llegan 50,000 h_ref más: cobran
su base y 2 NINT cada una de la bolsa de excedentes (533,333 NINT), que usa
100,000 NINT; el resto no se acuña. El tramo cierra en la época 4,380.
Tramo 2: tope 900,000 NINT. H = 150,000 h_ref en D = 4,380 épocas da
N_2 = 300,000 h_ref y tarifa_2 = 180,000 / 300,000 = 0.6 NINT por h_ref.
Referidos: Ana invitó a Beto y Beto invitó a Carla. Carla cobra 100 NINT:
7 a tesorería, de los 93 restantes 4.65 suben a Beto; Beto se queda 4.4175
y pasa 0.2325 a Ana. Si Carla tiene préstamo, devuelve 0.29 x 88.35 =
25.62 y retira 62.73. Total: 100 NINT, nada extra.

## Cambios respecto a v0.7.3
- Regla 15 nueva: referidos del 5 % que suben por toda la cadena de
  invitaciones, pagados del pago neto del trabajador (sin acuñación
  extra). Decisión de Sebastián: 5 % en todos los niveles, sin tope de
  profundidad. Se elimina la idea de limitar a 3 niveles (no era suya).
  Sustituido el 7 dic 2026: dos niveles como máximo (ver regla 15).
- Orden explícito de cada pago: tesorería, referido, préstamo.
- Ejemplo ampliado con referidos.

## Cambios respecto a v0.7.2
- Regla 13 nueva: tesorería del 7 % de cada pago, que no se acuña
  mientras quede deuda del fondo puente.
- Regla 12: el génesis lleva la asignación del fondo puente como deuda
  del protocolo; el fundador sigue sin tokens.
- Regla 14: la parte de cada pago que devuelve un préstamo.
- Huecos del nodo de prueba incorporados: D-01 (regla 2), D-33 (regla 3),
  D-02 y D-05 (regla 4), D-32 (regla 7), D-31 (regla 10), D-28 (regla 11).
- Finalidad en palabras simples: de 2 a 5 horas, hasta unas 8 con
  escalada, por el plazo del faro con retardo (antes decía de 2 a 3 y
  hasta 6).
- Época medida en tiempo BFT.
- Las referencias pasan a NINT_Verificacion_v0.4.md.
Sin cambios: recorte del 10 %, ventana de 6 a 18 meses, 80/20, banda de
N, N_1, unidad mínima, umbral de la cola 0.011 x tope_1, lanzamiento un
29 de noviembre, pago directo.

## Por definir con el piloto
Tope del tramo 1, el año del lanzamiento, el reparto 80/20 si se acuerda
otro y los usos de la tesorería además de recargar el fondo. Con
crecimiento muy rápido, cuando N choca con el techo de 400,000 h_ref, la
bolsa de excedentes puede no alcanzar; esas horas siguen cobrando la
base.
