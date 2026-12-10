package settlement

import (
	"testing"

	storetypes "cosmossdk.io/store/types"
	"github.com/cosmos/cosmos-sdk/testutil"
	sdk "github.com/cosmos/cosmos-sdk/types"
)

// Al vencer el plazo (17,520 horas desde la primera época) la deuda que queda se destruye del
// saldo libre; lo que no alcanza se destruye de lo que el fondo recupere después, sin condonar.
// Saldada la deuda, la tesorería respalda los préstamos virtuales y el resto va a su cuenta.
func TestBridgeDebtTermDestroysAndTreasuryRefillsFund(t *testing.T) {
	keys := storetypes.NewKVStoreKeys(module)
	ctx := testutil.DefaultContextWithKeys(keys, nil, nil)
	store := ctx.KVStore(keys[module])
	engine := Engine{Store: keys[module]}
	treasury := sdk.AccAddress([]byte("protocol-treasury"))
	p := GenesisPolicy{Committee: []string{"00"}, Threshold: 1, TreasuryBps: 700, TreasuryAccount: treasury.String(),
		BridgeFund: 3000, LoanUnint: 1000, PhiBps: 2900}
	initBridgeFund(store, p)
	setDebt(store, 3000)
	a, b := sdk.AccAddress([]byte("auditor-a")), sdk.AccAddress([]byte("auditor-b"))
	setLoan(store, a, Loan{Granted: 1000})                // del fondo
	setU(store, fundFreeKey, 2000)                        // 3000 - 1000 prestado
	setLoan(store, b, Loan{Granted: 1000, Virtual: true}) // virtual: el fondo no lo cubre

	bridgeTerm(store, 100) // primera hora liquidada
	bridgeTerm(store, 100+DebtTermEpochs-1)
	if bridgeDebt(store) != 3000 {
		t.Fatal("debt destroyed before term")
	}
	setDebt(store, 2500) // la tesorería saldó 500 durante el plazo
	bridgeTerm(store, 100+DebtTermEpochs)
	if bridgeDebt(store) != 0 || engine.FundFree(ctx) != 0 || engine.FundDestroyed(ctx) != 2000 ||
		engine.FundDestroyDue(ctx) != 500 || getU(store, fundBaseKey) != 1000 {
		t.Fatalf("term: debt %d free %d destroyed %d due %d base %d", bridgeDebt(store), engine.FundFree(ctx),
			engine.FundDestroyed(ctx), engine.FundDestroyDue(ctx), getU(store, fundBaseKey))
	}
	if !engine.checkBridge(store) {
		t.Fatal("I1 broken after destruction")
	}
	// a devuelve 600 en total: los primeros 500 se destruyen, 100 vuelven al libre.
	for i := 0; i < 3; i++ {
		repayLoan(store, p, a, 690) // 29 % de 690 = 200
	}
	if engine.FundDestroyDue(ctx) != 0 || engine.FundDestroyed(ctx) != 2500 || engine.FundFree(ctx) != 100 {
		t.Fatalf("recovery: due %d destroyed %d free %d", engine.FundDestroyDue(ctx), engine.FundDestroyed(ctx), engine.FundFree(ctx))
	}
	if !engine.checkBridge(store) {
		t.Fatal("I1 broken after recovery")
	}

	// Deuda saldada: la tesorería (70 por pago de 1000) va al fondo hasta respaldar el virtual de b.
	payouts := map[string]int64{}
	for i := 0; i < 13; i++ {
		treasuryCut(store, p, 1000, payouts)
	}
	if l, _ := getLoan(store, b); l.Virtual || payouts[string(treasury)] != 10 || engine.FundRefilled(ctx) != 900 {
		t.Fatalf("refill: loan %+v treasury %d refilled %d", l, payouts[string(treasury)], engine.FundRefilled(ctx))
	}
	// 13 x 70 = 910: 900 al fondo y 10 a tesorería. Sin virtuales, todo a tesorería.
	treasuryCut(store, p, 1000, payouts)
	if payouts[string(treasury)] != 80 || engine.FundFree(ctx) != 0 {
		t.Fatalf("after refill treasury got %d", payouts[string(treasury)])
	}
	if !engine.checkBridge(store) {
		t.Fatal("I1 broken after refill")
	}
}
