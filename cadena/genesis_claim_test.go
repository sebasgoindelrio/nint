package settlement

import (
	"crypto/ed25519"
	"encoding/hex"
	"testing"

	sdk "github.com/cosmos/cosmos-sdk/types"
)

// Un nodo del génesis con cuenta propia en red.json también se lleva su saldo y su depósito al
// reclamar; si la cuenta la comparte con otro nodo, el saldo se queda (no es solo suyo).
func TestGenesisNodeClaimMovesBalance(t *testing.T) {
	ctx, engine, bank := testEngine(t, "nint-claim-genesis")
	pub, _, _ := ed25519.GenerateKey(nil)
	engine.Committee = []ed25519.PublicKey{pub}
	engine.QuorumThreshold = 1
	nodePub, nodePriv, _ := ed25519.GenerateKey(nil)
	node := hex.EncodeToString(nodePub)
	genesisAcct := sdk.AccAddress([]byte("genesis-node-acct-1"))
	engine.Accounts[node] = genesisAcct
	must(t, engine.Init(ctx, Head{Height: 0, Tip: "genesis"}))
	coins := sdk.NewCoins(sdk.NewInt64Coin(Denom, 500))
	must(t, bank.MintCoins(ctx, module, coins))
	must(t, bank.SendCoinsFromModuleToAccount(ctx, module, genesisAcct, coins))
	setU(ctx.KVStore(engine.Store), ownDepositKey(genesisAcct), 70)
	wallet := sdk.AccAddress([]byte("new-keplr-wallet-01"))
	must(t, engine.BindAuditor(ctx, wallet, node, ed25519.Sign(nodePriv, bindingMessage(ctx.ChainID(), node, wallet.String()))))
	if bank.GetBalance(ctx, wallet, Denom).Amount.Int64() != 500 || bank.GetBalance(ctx, genesisAcct, Denom).Amount.Int64() != 0 ||
		engine.OwnDeposit(ctx, wallet) != 70 || !engine.rewardAccount(ctx, node).Equals(wallet) {
		t.Fatalf("genesis claim: wallet %v own %d", bank.GetBalance(ctx, wallet, Denom), engine.OwnDeposit(ctx, wallet))
	}

	// Cuenta compartida por dos nodos: el reclamo de uno no se lleva el saldo común.
	p2, k2, _ := ed25519.GenerateKey(nil)
	p3, _, _ := ed25519.GenerateKey(nil)
	n2, n3 := hex.EncodeToString(p2), hex.EncodeToString(p3)
	shared := sdk.AccAddress([]byte("shared-genesis-acct"))
	engine.Accounts[n2], engine.Accounts[n3] = shared, shared
	must(t, bank.MintCoins(ctx, module, coins))
	must(t, bank.SendCoinsFromModuleToAccount(ctx, module, shared, coins))
	w2 := sdk.AccAddress([]byte("second-wallet-00001"))
	must(t, engine.BindAuditor(ctx, w2, n2, ed25519.Sign(k2, bindingMessage(ctx.ChainID(), n2, w2.String()))))
	if bank.GetBalance(ctx, shared, Denom).Amount.Int64() != 500 || !bank.GetBalance(ctx, w2, Denom).IsZero() {
		t.Fatal("shared genesis account was emptied by one node's claim")
	}

	// La cartera nueva fue invitada (directa o indirectamente) por la cuenta del génesis del mismo nodo:
	// tras el reclamo no puede quedar invitada por sí misma ni colgar la cadena.
	p4, k4, _ := ed25519.GenerateKey(nil)
	n4 := hex.EncodeToString(p4)
	g4, mid, w4 := sdk.AccAddress([]byte("genesis-acct-cycle1")), sdk.AccAddress([]byte("middle-invited-0001")),
		sdk.AccAddress([]byte("cycle-wallet-000001"))
	engine.Accounts[n4] = g4
	must(t, engine.RegisterReferral(ctx, mid, g4))
	must(t, engine.RegisterReferral(ctx, w4, mid))
	must(t, engine.BindAuditor(ctx, w4, n4, ed25519.Sign(k4, bindingMessage(ctx.ChainID(), n4, w4.String()))))
	if isAncestor(ctx.KVStore(engine.Store), w4, followMoved(ctx.KVStore(engine.Store), ctx.KVStore(engine.Store).Get(referralKey(2, w4)))) {
		t.Fatal("claimed wallet is its own inviter")
	}
	if err := engine.RegisterReferral(ctx, sdk.AccAddress([]byte("late-invitee-000001")), mid); err != nil {
		t.Fatalf("referral after claim: %v", err)
	}
}
