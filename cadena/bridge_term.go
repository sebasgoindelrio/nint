package settlement

// Plazo de la deuda del fondo y recarga desde tesorería (emisión v0.7.4 regla 13,
// NINT_Verificacion v0.4.1 regla 12).
//
// Plazo: 17,520 épocas (horas) desde la primera época liquidada. Si al vencer queda deuda del
// protocolo, se destruye esa cantidad del saldo libre del fondo; lo que no alcance queda
// pendiente y se destruye de lo que el fondo recupere después (devoluciones, multas, préstamos
// perdidos), antes de volver a prestar. No hay condonación.
//
// Recarga: saldada la deuda, si hay préstamos virtuales vivos (los que el fondo no pudo dar:
// con "nadie espera" son la cola), la parte de tesorería pasa al fondo lo que haga falta para
// respaldarlos, y se respaldan en orden de clave. Lo que sobra va a la cuenta de tesorería.
//
// El fondo es contable (como en RequestLoan): libre, base, recargas y destruido son contadores;
// I1 sigue siendo libre + deudas de préstamos del fondo >= base = F + recargas - destruido.

import (
	"encoding/binary"

	storetypes "cosmossdk.io/store/types"
	sdk "github.com/cosmos/cosmos-sdk/types"
)

const DebtTermEpochs = 17_520

var (
	debtStartKey  = []byte{19} // primera hora liquidada + 1 (0 = aún no)
	destroyedKey  = []byte{20} // destruido al vencer el plazo
	destroyDueKey = []byte{21} // por destruir de lo que el fondo recupere
	refilledKey   = []byte{22} // recargas desde tesorería
)

func setDebt(store storetypes.KVStore, v int64) {
	store.Set(bridgeDebtKey, binary.BigEndian.AppendUint64(nil, uint64(v)))
}

// bridgeTerm anota la primera hora y, al vencer el plazo, destruye la deuda que quede.
func bridgeTerm(store storetypes.KVStore, hour int64) {
	if hour < 0 {
		return
	}
	start := getU(store, debtStartKey)
	if start == 0 {
		setU(store, debtStartKey, uint64(hour)+1)
		return
	}
	debt := bridgeDebt(store)
	if debt <= 0 || uint64(hour) < start-1+DebtTermEpochs {
		return
	}
	free := getU(store, fundFreeKey)
	d := min(uint64(debt), free)
	setU(store, fundFreeKey, free-d)
	setU(store, fundBaseKey, sat(getU(store, fundBaseKey), d))
	setU(store, destroyedKey, getU(store, destroyedKey)+d)
	setU(store, destroyDueKey, getU(store, destroyDueKey)+uint64(debt)-d)
	setDebt(store, 0)
}

// fundReceive suma al saldo libre lo que el fondo recupera, destruyendo antes lo pendiente.
func fundReceive(store storetypes.KVStore, amount uint64) {
	if due := getU(store, destroyDueKey); due > 0 && amount > 0 {
		d := min(due, amount)
		setU(store, destroyDueKey, due-d)
		setU(store, destroyedKey, getU(store, destroyedKey)+d)
		setU(store, fundBaseKey, sat(getU(store, fundBaseKey), d))
		amount -= d
	}
	setU(store, fundFreeKey, getU(store, fundFreeKey)+amount)
}

// refillFund pasa al fondo, de `cut`, lo necesario para respaldar préstamos virtuales vivos,
// y los respalda en orden de clave mientras alcance. Devuelve lo usado.
func refillFund(store storetypes.KVStore, cut int64) int64 {
	if cut <= 0 || getU(store, destroyDueKey) > 0 {
		return 0
	}
	var need uint64
	var virtual []sdk.AccAddress
	it := storetypes.KVStorePrefixIterator(store, []byte{11})
	for ; it.Valid(); it.Next() {
		if l, ok := decodeLoan(it.Value()); ok && l.Virtual {
			need += l.Debt()
			virtual = append(virtual, sdk.AccAddress(append([]byte(nil), it.Key()[1:]...)))
		}
	}
	it.Close()
	free := getU(store, fundFreeKey)
	if need <= free {
		return 0
	}
	used := min(uint64(cut), need-free)
	free += used
	setU(store, fundBaseKey, getU(store, fundBaseKey)+used)
	setU(store, refilledKey, getU(store, refilledKey)+used)
	for _, a := range virtual {
		l, _ := getLoan(store, a)
		if l.Debt() > free {
			break
		}
		free -= l.Debt()
		l.Virtual = false
		setLoan(store, a, l)
	}
	setU(store, fundFreeKey, free)
	return int64(used)
}

// Consultas.
func (e Engine) FundDestroyed(ctx sdk.Context) uint64 {
	return getU(ctx.KVStore(e.Store), destroyedKey)
}
func (e Engine) FundDestroyDue(ctx sdk.Context) uint64 {
	return getU(ctx.KVStore(e.Store), destroyDueKey)
}
func (e Engine) FundRefilled(ctx sdk.Context) uint64 { return getU(ctx.KVStore(e.Store), refilledKey) }
