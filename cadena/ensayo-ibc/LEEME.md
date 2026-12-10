# Ensayo de IBC: un laboratorio paga USDT a la caja de un trabajo desde otra cadena

Dos cadenas NINT locales: A (la red de NINT) y B (hace de Kava, con `uusdt` en el génesis del laboratorio,
solo con `test_balances`, que una red con tesorería gobernada rechaza).

1. Compilar `nintred` y `ibcsend` (`go build ./cmd/nintred ./cmd/ibcsend`) y el relayer
   `github.com/cosmos/relayer/v2@v2.6.0` (`go install`, binario `relayer`).
2. `preparar.sh`: crea las claves del relayer y los red.json de A y B.
3. Arrancar: `nintred run --home a --config red-a.json --rpc-port 27751` y lo mismo para B en 27752.
4. `relayer paths new nint-a-1 nint-b-1 ab` y `relayer tx link ab --src-port transfer --dst-port transfer --version ics20-1`
   (clientes Tendermint, conexión y canal `channel-0` en las dos cadenas).
5. El laboratorio paga: `ibcsend --rpc http://127.0.0.1:27752 --chain nint-b-1 --key lab.key --to <caja> --amount 100000000uusdt`,
   con `<caja>` = `nint_clientes.caja(id, cartera_de_devolucion)`.
6. `relayer tx flush ab` lleva el paquete (MsgRecvPacket en A, MsgAcknowledgement en B).

Resultado del 2026-12-04: la caja de A recibió `100000000 ibc/0C9E2F9C…62ED` (= `IBCDenom("channel-0","uusdt")`,
fijado en ibc_test.go) y al laboratorio le quedaron 400 USDT en B. La caja la reparte la cadena al cerrar
el trabajo (client_tasks.go): 80 % a los nodos y 20 % a la tesorería; si vence, la devuelve.

Notas: relayer v2.6 no entiende algunas consultas de ibc-go v10 (`q balance`, `tx transfer`), pero
`tx link` y `tx flush` funcionan; para producción conviene Hermes. La red no tiene staking: declara un
periodo de desvinculación fijo de 21 días (relayer_queries.go) para los clientes ligeros de otras cadenas.
