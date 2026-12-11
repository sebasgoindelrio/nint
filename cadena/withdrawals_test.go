package settlement

import (
	"crypto/ed25519"
	"encoding/hex"
	"testing"

	sdk "github.com/cosmos/cosmos-sdk/types"
)

func TestDepositWithdrawalWaitAndFines(t *testing.T) {
	chain := "nint-retiro-test"
	ctx, engine, bank := testEngine(t, chain)
	key := "3b6a27bcceb6a42d62a3a8d02a6f0d73653215771de243a63ac048a18b59da29"
	must(t, engine.initPolicy(ctx, GenesisPolicy{Committee: []string{key}, Threshold: 1,
		BridgeFund: 2000, LoanUnint: 1000, PhiBps: 2900, DepositWaitEpochs: 10}))
	pub, priv, _ := ed25519.GenerateKey(nil)
	node := hex.EncodeToString(pub)
	acct := NodeAccount(node)
	store := ctx.KVStore(engine.Store)
	must(t, bank.MintCoins(ctx, module, sdk.NewCoins(sdk.NewInt64Coin(Denom, 1000))))
	setU(store, ownDepositKey(acct), 1000)
	req := func(amount, tm uint64) DepositWithdrawal {
		return DepositWithdrawal{Node: node, Amount: amount, Time: tm,
			Sig: hex.EncodeToString(ed25519.Sign(priv, withdrawalMessage(chain, node, amount, tm)))}
	}
	bal := func() int64 { return bank.GetBalance(ctx, acct, Denom).Amount.Int64() }

	// Firma mala, importe mayor que el depósito: no valen.
	bad := req(400, 1)
	bad.Amount = 500
	if engine.applyWithdrawal(ctx, 5, bad) == nil || engine.applyWithdrawal(ctx, 5, req(2000, 1)) == nil {
		t.Fatal("bad withdrawal accepted")
	}
	// Pide 400 en la época 5: deja de votar en el acto y espera hasta la 15.
	must(t, engine.applyWithdrawal(ctx, 5, req(400, 1)))
	if engine.OwnDeposit(ctx, acct) != 600 || engine.VoteWeight(ctx, acct) != 600 {
		t.Fatalf("own %d", engine.OwnDeposit(ctx, acct))
	}
	if n, r := engine.Unbonding(ctx, acct); n != 400 || r != 15 {
		t.Fatalf("unbonding %d release %d", n, r)
	}
	// Repetir la misma petición no vale.
	if engine.applyWithdrawal(ctx, 6, req(400, 1)) == nil {
		t.Fatal("replay accepted")
	}
	// Una multa de 700 vacía el depósito propio (600) y alcanza 100 de lo que espera; todo se destruye.
	supply := bank.GetSupply(ctx, Denom).Amount.Int64()
	must(t, engine.applyFaults(ctx, map[string]int64{node: 700}, nil))
	if n, _ := engine.Unbonding(ctx, acct); n != 300 || engine.OwnDeposit(ctx, acct) != 0 ||
		bank.GetSupply(ctx, Denom).Amount.Int64() != supply-700 {
		t.Fatalf("fine on unbonding: pending %d own %d", n, engine.OwnDeposit(ctx, acct))
	}
	// Antes de la época 15 no se entrega nada; en la 15 llegan los 300 a la cuenta.
	must(t, engine.releaseWithdrawals(ctx, 14))
	if bal() != 0 {
		t.Fatalf("released early: %d", bal())
	}
	must(t, engine.releaseWithdrawals(ctx, 15))
	if n, _ := engine.Unbonding(ctx, acct); bal() != 300 || n != 0 {
		t.Fatalf("release: balance %d pending %d", bal(), n)
	}
}

func TestWithdrawalBlockedWithStartingDeposit(t *testing.T) {
	chain := "nint-retiro-test2"
	ctx, engine, _ := testEngine(t, chain)
	key := "3b6a27bcceb6a42d62a3a8d02a6f0d73653215771de243a63ac048a18b59da29"
	must(t, engine.initPolicy(ctx, GenesisPolicy{Committee: []string{key}, Threshold: 1,
		BridgeFund: 2000, LoanUnint: 1000, PhiBps: 2900}))
	pub, priv, _ := ed25519.GenerateKey(nil)
	node := hex.EncodeToString(pub)
	acct := NodeAccount(node)
	_, err := engine.RequestLoan(ctx, acct)
	must(t, err)
	must(t, engine.payRewards(ctx, []string{node}, map[string]int64{node: 1000})) // 290 ya es propio
	w := DepositWithdrawal{Node: node, Amount: 0, Time: 1,
		Sig: hex.EncodeToString(ed25519.Sign(priv, withdrawalMessage(chain, node, 0, 1)))}
	if engine.applyWithdrawal(ctx, 1, w) == nil {
		t.Fatal("withdrawal allowed while the starting deposit is live")
	}
	// Por defecto la espera es de 168 épocas (7 días).
	if engine.depositWait(ctx) != 168 {
		t.Fatalf("default wait %d", engine.depositWait(ctx))
	}
}
