package settlement

import (
	"crypto/ed25519"
	"crypto/sha256"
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

func testEngine(t *testing.T, chain string) (sdk.Context, Engine, bankkeeper.BaseKeeper) {
	keys := storetypes.NewKVStoreKeys(authtypes.StoreKey, banktypes.StoreKey, module)
	ctx := testutil.DefaultContextWithKeys(keys, nil, nil).WithChainID(chain)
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
	return ctx, Engine{Bank: bank, Store: keys[module], Accounts: map[string]sdk.AccAddress{}}, bank
}

// Reclamo v2: el código de la app lleva una llave de reclamo con permiso del nodo; la web firma la
// cuenta con esa llave. Sin permiso, con permiso de otra llave o con la cuenta cambiada, no vale.
func TestClaimWithPermit(t *testing.T) {
	ctx, engine, bank := testEngine(t, "nint-claim2-test")
	chain := ctx.ChainID()
	nodePub, nodePriv, _ := ed25519.GenerateKey(nil)
	node := hex.EncodeToString(nodePub)
	seed := sha256.Sum256(append([]byte("NINT:RECLAMO-SEMILLA:1\x00"+chain+"\x00"), nodePriv.Seed()...))
	claimPriv := ed25519.NewKeyFromSeed(seed[:])
	claimKey := hex.EncodeToString(claimPriv.Public().(ed25519.PublicKey))
	permit := ed25519.Sign(nodePriv, permissionMessage(chain, node, claimKey))
	derived := NodeAccount(node)
	coins := sdk.NewCoins(sdk.NewInt64Coin(Denom, 500))
	must(t, bank.MintCoins(ctx, module, coins))
	must(t, bank.SendCoinsFromModuleToAccount(ctx, module, derived, coins))

	wallet := sdk.AccAddress([]byte("keplr-wallet-000001"))
	thief := sdk.AccAddress([]byte("someone-else-wallet"))
	proof := ed25519.Sign(claimPriv, claimAccountMessage(chain, node, wallet.String()))
	if engine.BindAuditorWithPermit(ctx, thief, node, claimKey, permit, proof) == nil {
		t.Fatal("proof for one account moved the payout to another")
	}
	_, otherPriv, _ := ed25519.GenerateKey(nil)
	otherKey := hex.EncodeToString(otherPriv.Public().(ed25519.PublicKey))
	if engine.BindAuditorWithPermit(ctx, wallet, node, otherKey, permit,
		ed25519.Sign(otherPriv, claimAccountMessage(chain, node, wallet.String()))) == nil {
		t.Fatal("claim key without the node's permit accepted")
	}
	if engine.BindAuditorWithPermit(ctx, wallet, node, node, ed25519.Sign(nodePriv, permissionMessage(chain, node, node)),
		ed25519.Sign(nodePriv, claimAccountMessage(chain, node, wallet.String()))) == nil {
		t.Fatal("node key used as its own claim key")
	}
	must(t, engine.BindAuditorWithPermit(ctx, wallet, node, claimKey, permit, proof))
	if b := bank.GetBalance(ctx, wallet, Denom).Amount.Int64(); b != 500 || !engine.rewardAccount(ctx, node).Equals(wallet) {
		t.Fatalf("claim did not move the balance: %d", b)
	}
	if engine.BindAuditorWithPermit(ctx, thief, node, claimKey, permit,
		ed25519.Sign(claimPriv, claimAccountMessage(chain, node, thief.String()))) == nil {
		t.Fatal("payout moved twice")
	}
}

// Delegación: quien no vota cuenta con el voto de su delegado; el voto directo manda; un salto; tope
// del 21 % de lo delegado; hora creciente; "" la quita.
func TestDelegatedVotes(t *testing.T) {
	ctx, engine, _ := testEngine(t, "nint-delegacion-test")
	chain := ctx.ChainID()
	store := ctx.KVStore(engine.Store)
	var nodes []string
	var privs []ed25519.PrivateKey
	for i := 0; i < 10; i++ {
		seed := make([]byte, 32)
		seed[0], seed[1] = byte(i+1), 7
		priv := ed25519.NewKeyFromSeed(seed)
		nodes = append(nodes, hex.EncodeToString(priv.Public().(ed25519.PublicKey)))
		privs = append(privs, priv)
		setU(store, ownDepositKey(NodeAccount(nodes[i])), 100)
	}
	deleg := func(i int, to string, tm uint64) NodeDelegation {
		return NodeDelegation{Node: nodes[i], Delegate: to, Time: tm,
			Sig: hex.EncodeToString(ed25519.Sign(privs[i], delegationMessage(chain, nodes[i], to, tm)))}
	}
	vote := func(i int, id string, yes bool) TreasuryVote {
		return TreasuryVote{ID: id, Node: nodes[i], Yes: yes, Sig: hex.EncodeToString(ed25519.Sign(privs[i], treasuryVoteMessage(chain, id, yes)))}
	}
	gen := func(id string) TreasuryProposal {
		p := TreasuryProposal{ID: id, Node: nodes[0], Generator: "ia-atacante-2", GeneratorHash: hex.EncodeToString(make([]byte, 32)),
			GeneratorOrigin: "maquina", Memo: "atacante nuevo"}
		p.Sig = hex.EncodeToString(ed25519.Sign(privs[0], treasuryProposalMessage(chain, p)))
		return p
	}
	status := func(id string) string { s, _ := engine.Proposal(ctx, id); return s }

	// Delegaciones válidas e inválidas.
	for i := 3; i <= 6; i++ {
		must(t, engine.applyDelegation(ctx, deleg(i, nodes[0], 10)))
	}
	must(t, engine.applyDelegation(ctx, deleg(7, nodes[2], 10)))
	must(t, engine.applyDelegation(ctx, deleg(8, nodes[9], 10)))
	if engine.applyDelegation(ctx, deleg(8, nodes[1], 10)) == nil {
		t.Fatal("delegation with the same time accepted")
	}
	bad := deleg(1, nodes[0], 11)
	bad.Delegate = nodes[2]
	if engine.applyDelegation(ctx, bad) == nil || engine.applyDelegation(ctx, deleg(1, nodes[1], 12)) == nil {
		t.Fatal("forged or self delegation accepted")
	}
	must(t, engine.applyDelegation(ctx, deleg(9, nodes[0], 10)))
	must(t, engine.applyDelegation(ctx, deleg(9, "", 20))) // el 9 la quita
	if engine.Delegate(ctx, NodeAccount(nodes[9])) != "" || engine.Delegate(ctx, NodeAccount(nodes[3])) != nodes[0] {
		t.Fatal("delegation state")
	}

	// 0 y 1 sí, 2 no, 7 sí directo (manda sobre su delegación en 2). 3-6 delegan en 0 (400, tope 210).
	// 8 delega en 9, que no vota: no cuenta. Sí = 300 + 210, no = 100: votó 610 de 1000, aprobada.
	must(t, engine.applyTreasury(ctx, 10, []TreasuryProposal{gen("g1")}, nil))
	must(t, engine.applyTreasury(ctx, 11, nil, []TreasuryVote{vote(0, "g1", true), vote(1, "g1", true), vote(2, "g1", false), vote(7, "g1", true)}))
	p, _ := getProposal(store, "g1")
	if total, yes, no := engine.tallyWithDelegation(ctx, p); total != 1000 || yes != 510 || no != 100 {
		t.Fatalf("tally %d %d %d", total, yes, no)
	}
	must(t, engine.applyTreasury(ctx, 10+VotingEpochs, nil, nil))
	if status("g1") != "approved" {
		t.Fatalf("with delegation g1 is %s", status("g1"))
	}
	// Sin delegaciones, los mismos votos directos (400 de 1000) no llegan al quórum.
	must(t, engine.applyTreasury(ctx, 2000, []TreasuryProposal{gen("g2")}, nil))
	must(t, engine.applyTreasury(ctx, 2001, nil, []TreasuryVote{vote(0, "g2", true), vote(1, "g2", true), vote(2, "g2", false), vote(7, "g2", true)}))
	for i := 3; i <= 8; i++ {
		must(t, engine.applyDelegation(ctx, deleg(i, "", 30)))
	}
	must(t, engine.applyTreasury(ctx, 2000+VotingEpochs, nil, nil))
	if status("g2") != "rejected" {
		t.Fatalf("without delegation g2 is %s", status("g2"))
	}
}
