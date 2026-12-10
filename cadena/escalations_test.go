package settlement

import (
	"crypto/ed25519"
	"encoding/hex"
	"testing"

	"cosmossdk.io/log"
	storetypes "cosmossdk.io/store/types"
	"github.com/cosmos/cosmos-sdk/codec"
	"github.com/cosmos/cosmos-sdk/codec/address"
	codectypes "github.com/cosmos/cosmos-sdk/codec/types"
	"github.com/cosmos/cosmos-sdk/runtime"
	"github.com/cosmos/cosmos-sdk/testutil"
	sdk "github.com/cosmos/cosmos-sdk/types"
	authkeeper "github.com/cosmos/cosmos-sdk/x/auth/keeper"
	authtypes "github.com/cosmos/cosmos-sdk/x/auth/types"
	bankkeeper "github.com/cosmos/cosmos-sdk/x/bank/keeper"
	banktypes "github.com/cosmos/cosmos-sdk/x/bank/types"
)

// Escalada en cadena: fianza cobrada al pedir, votos firmados recontados por la cadena,
// fianza devuelta si el recibo era falso, destruida si era válido o se anula, X_v = r_e a quien
// rechazó un recibo válido, y una época con un resultado que no cuadra se rechaza entera.
func TestEscalationBondVotesAndOutcomes(t *testing.T) {
	keys := storetypes.NewKVStoreKeys(authtypes.StoreKey, banktypes.StoreKey, module)
	ctx := testutil.DefaultContextWithKeys(keys, nil, nil).WithChainID("nint-escalada-test")
	registry := codectypes.NewInterfaceRegistry()
	authtypes.RegisterInterfaces(registry)
	cdc := codec.NewProtoCodec(registry)
	authority := authtypes.NewModuleAddress("gov").String()
	auth := authkeeper.NewAccountKeeper(cdc, runtime.NewKVStoreService(keys[authtypes.StoreKey]),
		authtypes.ProtoBaseAccount, map[string][]string{module: {authtypes.Minter, authtypes.Burner}},
		address.NewBech32Codec("cosmos"), "cosmos", authority)
	bank := bankkeeper.NewBaseKeeper(cdc, runtime.NewKVStoreService(keys[banktypes.StoreKey]),
		auth, nil, authority, log.NewNopLogger())
	must(t, bank.SetParams(ctx, banktypes.DefaultParams()))
	store := ctx.KVStore(keys[module])

	var nodes []string
	var privs []ed25519.PrivateKey
	accounts := map[string]sdk.AccAddress{}
	for i := 0; i < 5; i++ {
		seed := make([]byte, 32)
		seed[0] = byte(i + 1)
		priv := ed25519.NewKeyFromSeed(seed)
		node := hex.EncodeToString(priv.Public().(ed25519.PublicKey))
		nodes, privs = append(nodes, node), append(privs, priv)
		accounts[node] = NodeAccount(node)
		setU(store, ownDepositKey(accounts[node]), 100) // depósito propio: peso 100 cada uno
	}
	engine := Engine{Bank: bank, Store: keys[module], Accounts: accounts}
	must(t, bank.MintCoins(ctx, module, sdk.NewCoins(sdk.NewInt64Coin(Denom, 1000)))) // depósitos
	must(t, bank.SendCoinsFromModuleToAccount(ctx, module, accounts[nodes[0]], sdk.NewCoins(sdk.NewInt64Coin(Denom, 200))))
	chain := ctx.ChainID()
	sign := func(i int, msg []byte) string { return hex.EncodeToString(ed25519.Sign(privs[i], msg)) }
	vote := func(i int, receipt string, accept bool) EscalationVote {
		d := "digest-" + nodes[i][:8]
		return EscalationVote{Node: nodes[i], Accept: accept, Digest: d, Sig: sign(i, escalationVoteMessage(chain, receipt, accept, d))}
	}
	request := func(receipt string) EscalationRequest {
		return EscalationRequest{Receipt: receipt, Node: nodes[0], RE: 10, Sig: sign(0, escalationRequestMessage(chain, receipt, 10))}
	}
	balance := func(i int) int64 { return bank.GetBalance(ctx, accounts[nodes[i]], Denom).Amount.Int64() }
	supply := func() int64 { return bank.GetSupply(ctx, Denom).Amount.Int64() }

	// Pedido: 5 elegibles -> fianza 5 x 10 = 50. Uno con firma falsa no cobra nada.
	bad := request("r0")
	bad.Sig = sign(1, escalationRequestMessage(chain, "r0", 10))
	must(t, engine.applyEscalations(ctx, []EscalationRequest{request("r1"), bad, request("r2"), request("r3")}, nil))
	if balance(0) != 50 || store.Has(escrowKey("r0")) {
		t.Fatalf("bonds: balance %d", balance(0))
	}

	// r1 válido (productor nodo 4; votan 0,1,2 aceptan y 3 rechaza): fianza destruida y el 3 paga r_e.
	s0 := supply()
	must(t, engine.applyEscalations(ctx, nil, []EscalationDecision{{Receipt: "r1", Producer: nodes[4], Attempt: 1,
		Votes: []EscalationVote{vote(0, "r1", true), vote(1, "r1", true), vote(2, "r1", true), vote(3, "r1", false)}, Outcome: "valid"}}))
	if supply() != s0-60 || engine.OwnDeposit(ctx, accounts[nodes[3]]) != 90 {
		t.Fatalf("valid: burned %d deposit %d", s0-supply(), engine.OwnDeposit(ctx, accounts[nodes[3]]))
	}

	// r2 falso: fianza devuelta.
	must(t, engine.applyEscalations(ctx, nil, []EscalationDecision{{Receipt: "r2", Producer: nodes[4], Attempt: 2,
		Votes: []EscalationVote{vote(1, "r2", false), vote(2, "r2", false), vote(3, "r2", false)}, Outcome: "false"}}))
	if balance(0) != 100 {
		t.Fatalf("false: balance %d", balance(0))
	}

	// r3: el comité certifica "valid" con 2 votantes -> la cadena rechaza; con un doble voto del 1,
	// que no cuenta, sigue pendiente; al tercer intento sin ganador se anula y la fianza se destruye.
	two := []EscalationVote{vote(1, "r3", true), vote(2, "r3", true)}
	if err := engine.applyEscalations(ctx, nil, []EscalationDecision{{Receipt: "r3", Producer: nodes[4], Attempt: 1, Votes: two, Outcome: "valid"}}); err == nil {
		t.Fatal("chain accepted an escalation outcome it does not compute")
	}
	double := append(two, vote(1, "r3", false), vote(3, "r3", true))
	must(t, engine.applyEscalations(ctx, nil, []EscalationDecision{{Receipt: "r3", Producer: nodes[4], Attempt: 2, Votes: double, Outcome: "pending"}}))
	s0 = supply()
	must(t, engine.applyEscalations(ctx, nil, []EscalationDecision{{Receipt: "r3", Producer: nodes[4], Attempt: 3, Votes: double, Outcome: "annulled"}}))
	if supply() != s0-50 || store.Has(escrowKey("r3")) || balance(0) != 100 {
		t.Fatalf("annulled: burned %d balance %d", s0-supply(), balance(0))
	}

	// Un voto del productor o con firma falsa no cuenta: con solo esos, sigue pendiente, y si el
	// comité los contara y certificara "valid", la cadena rechaza la época.
	forged := vote(1, "r4", true)
	forged.Accept = false
	junk := []EscalationVote{forged, vote(4, "r4", true), vote(2, "r4", true), vote(3, "r4", true)}
	must(t, engine.applyEscalations(ctx, nil, []EscalationDecision{{Receipt: "r4", Producer: nodes[4], Attempt: 1, Votes: junk, Outcome: "pending"}}))
	if err := engine.applyEscalations(ctx, nil, []EscalationDecision{{Receipt: "r4", Producer: nodes[4], Attempt: 1, Votes: junk, Outcome: "valid"}}); err == nil {
		t.Fatal("invalid votes were counted")
	}
}
