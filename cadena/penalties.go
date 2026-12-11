package settlement

// Multas, ociosos y pesos (NINT_Verificacion v0.4.1 reglas 6, 9 y 12; v0.4.2).
//
// Las faltas las decide el muestreo fuera de la cadena y llegan en la época certificada
// ("fines": nodo -> multa en unint, "idle": nodos con préstamo que no entregaron recibo en su turno).
// La cadena solo aplica las consecuencias, con las mismas reglas para todos.

import (
	"errors"
	"sort"

	storetypes "cosmossdk.io/store/types"
	sdk "github.com/cosmos/cosmos-sdk/types"
)

// applyFine cobra una multa del depósito, como mucho todo el depósito. Con préstamo vivo la
// multa va al fondo y la deuda no cambia (el nodo la sigue debiendo). Sin préstamo, sale del
// depósito propio y se destruye: nadie gana con que otro sea multado. Devuelve lo cobrado y lo destruido.
func applyFine(store storetypes.KVStore, account sdk.AccAddress, amount uint64) (charged, burned uint64) {
	if loan, live := getLoan(store, account); live {
		charged = min(amount, loan.Deposit())
		loan.Fines += charged
		if !loan.Virtual {
			fundReceive(store, charged)
		}
		setLoan(store, account, loan)
		// Lo que el depósito no cubrió sale de lo que esté en espera de retirada (withdrawals.go).
		late := fineUnbonding(store, account, amount-charged)
		return charged + late, late
	}
	own := getU(store, ownDepositKey(account))
	charged = min(amount, own)
	setU(store, ownDepositKey(account), own-charged)
	charged += fineUnbonding(store, account, amount-charged)
	return charged, charged
}

// loseLoan aplica la regla del ocioso (sin multa) y la de salida o exclusión: el fondo toma
// min(depósito, deuda); si el depósito era mayor, el resto queda como depósito propio.
func loseLoan(store storetypes.KVStore, account sdk.AccAddress) bool {
	loan, live := getLoan(store, account)
	if !live {
		return false
	}
	taken := min(loan.Deposit(), loan.Debt())
	if !loan.Virtual {
		fundReceive(store, taken)
	}
	store.Delete(loanKey(account))
	setU(store, ownDepositKey(account), getU(store, ownDepositKey(account))+loan.Deposit()-taken)
	return true
}

// TotalDeposit es el depósito total (propio + prestado) de una cuenta.
func (e Engine) TotalDeposit(ctx sdk.Context, a sdk.AccAddress) uint64 {
	store := ctx.KVStore(e.Store)
	d := getU(store, ownDepositKey(a))
	if l, live := getLoan(store, a); live {
		d += l.Deposit()
	}
	return d
}

// VoteWeight es el peso para asientos, escaladas y faro: depósito propio más los préstamos del
// génesis aún no devueltos. Los préstamos posteriores (sin identidad) no dan voto.
func (e Engine) VoteWeight(ctx sdk.Context, a sdk.AccAddress) uint64 {
	store := ctx.KVStore(e.Store)
	w := e.OwnDeposit(ctx, a)
	if l, live := getLoan(store, a); live && l.Genesis {
		w += min(l.Debt(), l.Deposit())
	}
	return w
}

// TurnWeights es el peso de turno de cada cuenta elegible: su depósito total recortado al
// 21 % de la suma de los depósitos elegibles (regla 6).
func (e Engine) TurnWeights(ctx sdk.Context, accounts []sdk.AccAddress) map[string]uint64 {
	deps := make(map[string]uint64, len(accounts))
	var sum uint64
	for _, a := range accounts {
		if _, dup := deps[string(a)]; dup {
			continue
		}
		deps[string(a)] = e.TotalDeposit(ctx, a)
		sum += deps[string(a)]
	}
	limit := sum * 21 / 100
	for k, d := range deps {
		deps[k] = min(d, limit)
	}
	return deps
}

// applyFaults aplica las multas y los ociosos de una época certificada.
func (e Engine) applyFaults(cache sdk.Context, fines map[string]int64, idle []string) error {
	store := cache.KVStore(e.Store)
	nodes := make([]string, 0, len(fines))
	for n, f := range fines {
		if f < 1 || len(e.rewardAccount(cache, n)) == 0 {
			return errors.New("invalid fine")
		}
		nodes = append(nodes, n)
	}
	sort.Strings(nodes)
	var burn uint64
	for _, n := range nodes {
		_, b := applyFine(store, e.rewardAccount(cache, n), uint64(fines[n]))
		burn += b
	}
	for _, n := range idle {
		if len(e.rewardAccount(cache, n)) == 0 {
			return errors.New("invalid idle node")
		}
		loseLoan(store, e.rewardAccount(cache, n))
	}
	if burn > 0 {
		if err := e.Bank.BurnCoins(cache, module, sdk.NewCoins(sdk.NewInt64Coin(Denom, int64(burn)))); err != nil {
			return err
		}
	}
	e.checkBridge(store)
	return nil
}
