package settlement

import (
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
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

func TestPermanentReferralSharesCascadeWithoutIncreasingSupply(t *testing.T) {
	keys := storetypes.NewKVStoreKeys(authtypes.StoreKey, banktypes.StoreKey, module)
	ctx := testutil.DefaultContextWithKeys(keys, nil, nil).WithChainID("nint-binding-test")
	registry := codectypes.NewInterfaceRegistry()
	authtypes.RegisterInterfaces(registry)
	cdc := codec.NewProtoCodec(registry)
	authority := authtypes.NewModuleAddress("gov").String()
	auth := authkeeper.NewAccountKeeper(cdc, runtime.NewKVStoreService(keys[authtypes.StoreKey]),
		authtypes.ProtoBaseAccount, map[string][]string{module: {authtypes.Minter}},
		address.NewBech32Codec("cosmos"), "cosmos", authority)
	bank := bankkeeper.NewBaseKeeper(cdc, runtime.NewKVStoreService(keys[banktypes.StoreKey]),
		auth, nil, authority, log.NewNopLogger())
	must(t, bank.SetParams(ctx, banktypes.DefaultParams()))
	pub, coordinator, err := ed25519.GenerateKey(nil)
	must(t, err)
	a, b, c := sdk.AccAddress([]byte("original-inviter")), sdk.AccAddress([]byte("direct-inviter")),
		sdk.AccAddress([]byte("newest-auditor"))
	auditPublic, auditPrivate, err := ed25519.GenerateKey(nil)
	must(t, err)
	auditKey := hex.EncodeToString(auditPublic)
	engine := Engine{Bank: bank, Store: keys[module], Committee: []ed25519.PublicKey{pub},
		QuorumThreshold: 1, Network: "referral-test",
		Accounts: map[string]sdk.AccAddress{auditKey: sdk.AccAddress([]byte("auditor-genesis-acct"))}}
	must(t, engine.Init(ctx, Head{Height: 0, Tip: "genesis"}))
	must(t, engine.RegisterReferral(ctx, b, a))
	must(t, engine.RegisterReferral(ctx, c, b))
	proof := ed25519.Sign(auditPrivate, bindingMessage(ctx.ChainID(), auditKey, c.String()))
	if err := engine.BindAuditor(ctx, b, auditKey, proof); err == nil {
		t.Fatal("proof was accepted for a different payout account")
	}
	must(t, engine.BindAuditor(ctx, c, auditKey, proof))
	if err := engine.BindAuditor(ctx, c, auditKey, proof); err == nil {
		t.Fatal("duplicate auditor binding accepted")
	}
	if err := engine.RegisterReferral(ctx, a, c); err == nil {
		t.Fatal("cycle accepted")
	}
	if err := engine.RegisterReferral(ctx, c, a); err == nil {
		t.Fatal("existing inviter could be replaced")
	}
	check := func(wantA, wantB, wantC, wantSupply int64) {
		t.Helper()
		got := [4]int64{bank.GetBalance(ctx, a, Denom).Amount.Int64(),
			bank.GetBalance(ctx, b, Denom).Amount.Int64(), bank.GetBalance(ctx, c, Denom).Amount.Int64(),
			bank.GetSupply(ctx, Denom).Amount.Int64()}
		if expected := [4]int64{wantA, wantB, wantC, wantSupply}; got != expected {
			t.Fatalf("balances and supply %v, want %v", got, expected)
		}
	}
	check(0, 0, 0, 0)

	manifests := []any{}
	summaries := []any{}
	previous := "genesis"
	for i, reward := range []int64{399, 1, 400} {
		height := i + 1
		tip := []string{"first", "second", "third"}[i]
		manifests = append(manifests, map[string]any{"manifest": map[string]any{
			"epoch": height, "network": engine.Network, "previous": previous,
			"asset_id": "nint-test-credit-v1", "credit_cap": reward,
		}})
		summaries = append(summaries, map[string]any{
			"epoch": height, "history_sha256": tip, "credits": map[string]int64{auditKey: reward},
		})
		chain, err := json.Marshal(map[string]any{"epochs": manifests,
			"result": map[string]any{"chain_tip": tip, "epochs": summaries}})
		must(t, err)
		hash := sha256.Sum256(chain)
		checkpoint, err := json.Marshal(map[string]any{"height": height, "tip": tip,
			"network": engine.Network, "export_sha256": hex.EncodeToString(hash[:])})
		must(t, err)
		packet := CertifiedExport{Chain: chain, Checkpoint: checkpoint,
			Signature: hex.EncodeToString(ed25519.Sign(coordinator, append([]byte(domain), checkpoint...)))}
		must(t, engine.Apply(ctx, packet))
		if err := engine.Apply(ctx, packet); err == nil {
			t.Fatal("replayed settlement paid again")
		}
		switch height {
		case 1:
			check(0, 19, 380, 399)
		case 2:
			check(1, 19, 380, 400)
		case 3:
			check(2, 38, 760, 800)
		}
		previous = tip
	}
	t.Log("C earned 800 gross; C kept 760, B kept 38, A received 2; no extra issuance")
}
