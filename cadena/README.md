# Prueba de liquidación NINT en Cosmos SDK

Esta prueba usa Cosmos SDK v0.53.6 y los keepers reales de `x/auth` y
`x/bank` sobre un almacén SDK en memoria. Ejecuta:

```sh
go test -v -run TestCertifiedEpochIssuesTransferableNINTOnce ./...
```

La prueba carga el cierre de la época 8 del piloto, comprueba la firma
Ed25519 del coordinador y vincula el cierre al registro exportado y a la
huella de la época 7. Se asignan las claves de auditoría a dos cuentas SDK
de prueba. Se comprueba que un registro alterado no emite saldo, que el
cierre válido emite cuatro `unint` y que repetirlo no aumenta la oferta.
Después se invoca el handler real de `MsgSend` para mover una unidad entre
cuentas. Los saldos esperados pasan de 2 y 2 a 1 y 3, con oferta total de 4.

El anclaje en la época 7 sirve solo para iniciar esta prueba con saldo cero.
El importador confía en el cierre firmado del coordinador y comprueba el
límite de emisión. La reejecución de las auditorías sigue fuera de Cosmos.
La prueba invoca los keepers en memoria y el handler de transferencia
directamente. La firma de transacciones de Cosmos, la red de consenso,
el génesis de producción y las decisiones sobre migración quedan pendientes.

## Transacciones firmadas y bloques ABCI

Ejecuta `go test -v ./...` para ejecutar también la prueba de BaseApp con
LevelDB en disco, el ante handler estándar de Cosmos SDK y claves
secp256k1 desechables. El mensaje protobuf `nint.v1.MsgSettleEpoch`
liquida el cierre NINT. Los bloques prueban la emisión, el rechazo de un
duplicado firmado con una secuencia nueva y la transferencia firmada
mediante `cosmos.bank.v1beta1.MsgSend`. Las consultas leen el estado
confirmado después de cada bloque.

La prueba entrega y confirma los bloques directamente por ABCI. Esa prueba de BaseApp es distinta del ejecutable con CometBFT que se
describe abajo. El soporte de wallets todavía queda pendiente. El registro firmado del piloto sigue siendo la fuente
de la liquidación y no se migran saldos históricos.


## Devnet de un validador con CometBFT

Desde la carpeta del proyecto, inicia una red local de prueba:

```sh
CGO_ENABLED=0 go build -o nintdevnet ./cmd/nintdevnet
./nintdevnet --home ./local-data --rpc-port 27657 --demo-export testdata/epoch8.json
```

El comando crea dos cuentas SDK desechables, configura un validador local
y abre RPC exclusivamente en 127.0.0.1. En un directorio nuevo,
`--demo-export` envía por RPC la liquidación, un reenvío firmado y una
transferencia. Quita esa opción al reanudar el mismo directorio.
El servicio deja sus claves de prueba bajo `local-data/config` con permisos
de propietario. Conserva ese directorio para reanudar la misma red.

El arranque imprime las dos direcciones. Para consultar saldos y oferta
mediante RPC desde otro proceso:

```sh
python3 query_devnet.py DIRECCION_A DIRECCION_B
```

`rpc-result.json` contiene los hashes y alturas consultados tras reiniciar
el nodo. Es una devnet de un solo validador con cuentas de prueba. No incluye
exposición pública, integración de wallets ni configuración de producción.

## Wallet Keplr en la devnet local

Con CometBFT activo en 127.0.0.1:27657, ejecuta
`go run ./cmd/nintwallet` y abre http://127.0.0.1:1317 en un navegador
que tenga Keplr. La página solicita agregar la red local, consulta el saldo
y solicita la aprobación de un envío mediante `signDirect`. Las consultas
de cuentas y saldos usan el gateway REST de Cosmos SDK. El formulario
muestra únicamente `unint` de prueba, con cero decimales de visualización.

Para dar una unidad a una dirección de prueba, el operador puede usar
`fund_test_wallet.py` con Python y cryptography, una clave desechable
generada por el nodo local y las opciones `--key`, `--from` y `--to`.
La clave permanece en su máquina. No uses esta devnet con fondos reales.

El registro `wallet-rpc-result.json` confirma la preparación, firma externa
y confirmación del envío con una clave desechable. La aprobación desde la
extensión Keplr requiere una prueba manual con una cuenta del usuario.

## Referidos permanentes

`nint.v1.MsgRegisterReferral` requiere autorización de la cuenta invitada
y fija un único invitador antes de que la cuenta reciba recompensas. Se
rechazan autorreferidos, ciclos y cambios de invitador. Durante la
liquidación, el 5 % de cada recompensa directa o comisión recibida sube
al invitador inmediato. Si ese invitador tiene invitador, el mismo cálculo
se aplica a la comisión recibida. El reparto no aumenta la oferta.

Los saldos usan unidades enteras de `unint`. El módulo acumula el resto
de cada cuenta en vigésimos de una unidad hasta poder transferirlo.
`MsgSend` no activa referidos. La regla se prueba con el módulo bancario
de Cosmos SDK. El nodo de demostración existente no se actualiza desde
esta prueba.

La prueba `TestSignedReferralRegistrationAndCascadingSettlement` confirma,
en bloques ABCI, las dos inscripciones firmadas, el rechazo de una
inscripción por otra cuenta, el reparto de 400 unidades y el rechazo de
una liquidación repetida. Una transferencia posterior mueve únicamente
las unidades indicadas en el mensaje de envío.

En la devnet privada, la wallet presenta el estado del invitador y, si
la cuenta aún es elegible, prepara `MsgRegisterReferral` para aprobarlo
en Keplr. La cuenta invitada debe existir previamente en Cosmos.
El modo `--upgrade-epoch8-referrals` de `nintdevnet` reconoce solamente
el cierre histórico conocido de la época 8 y marca las dos cuentas
originales como receptoras previas antes de admitir registros nuevos.

### Ensayo privado de la época 21

Desde este directorio, usa un directorio de cadena nuevo y un archivo
`comite.txt` con las tres claves públicas Ed25519 acordadas, una por línea.
El lanzador fija el umbral en dos y el punto de partida en el cierre de la
época 20. Las recompensas corresponden a las dos cuentas locales del ensayo.

```sh
go run ./cmd/nintdevnet --home ./ensayo-21 --rpc-port 27689 --epoch21-committee comite.txt
```

Conserva el directorio y las mismas tres claves para reiniciar. Una vez
verificadas las firmas de los operadores y preparado el paquete canónico,
envíalo desde una segunda terminal:

```sh
go run ./cmd/nintsettle --rpc http://127.0.0.1:27689 --key ./ensayo-21/config/account-a.key --packet liquidacion.json
```
