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

// Un nodo de alta abierta cobra en su cuenta derivada y la reclama firmando con su clave:
// saldo, depósito propio y préstamo puente pasan a la cuenta elegida, y los pagos siguientes van allí.
func TestOpenNodeClaimsDerivedAccount(t *testing.T) {
	keys := storetypes.NewKVStoreKeys(authtypes.StoreKey, banktypes.StoreKey, module)
	ctx := testutil.DefaultContextWithKeys(keys, nil, nil).WithChainID("nint-claim-test")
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
	pub, _, err := ed25519.GenerateKey(nil)
	must(t, err)
	engine := Engine{Bank: bank, Store: keys[module], Committee: []ed25519.PublicKey{pub},
		QuorumThreshold: 1, Network: "claim-test", Accounts: map[string]sdk.AccAddress{}}
	must(t, engine.Init(ctx, Head{Height: 0, Tip: "genesis"}))

	nodePub, nodePriv, err := ed25519.GenerateKey(nil)
	must(t, err)
	node := hex.EncodeToString(nodePub)
	derived := NodeAccount(node)
	if got := engine.rewardAccount(ctx, node); !got.Equals(derived) {
		t.Fatal("open node is not paid to its derived account")
	}
	coins := sdk.NewCoins(sdk.NewInt64Coin(Denom, 750))
	must(t, bank.MintCoins(ctx, module, coins))
	must(t, bank.SendCoinsFromModuleToAccount(ctx, module, derived, coins))
	store := ctx.KVStore(engine.Store)
	setU(store, ownDepositKey(derived), 40)
	setLoan(store, derived, Loan{Granted: 1000, Repaid: 100, Fines: 30})

	wallet := sdk.AccAddress([]byte("node-own-wallet-01"))
	other := sdk.AccAddress([]byte("someone-else-wallet"))
	proof := ed25519.Sign(nodePriv, bindingMessage(ctx.ChainID(), node, wallet.String()))
	if err := engine.BindAuditor(ctx, other, node, proof); err == nil {
		t.Fatal("claim accepted for an account the node did not sign")
	}
	_, strangerPriv, _ := ed25519.GenerateKey(nil)
	if err := engine.BindAuditor(ctx, wallet, node,
		ed25519.Sign(strangerPriv, bindingMessage(ctx.ChainID(), node, wallet.String()))); err == nil {
		t.Fatal("claim accepted without the node's key")
	}
	if err := engine.BindAuditor(ctx, wallet, "abcd", proof); err == nil {
		t.Fatal("claim accepted for a malformed key")
	}
	must(t, engine.BindAuditor(ctx, wallet, node, proof))
	if err := engine.BindAuditor(ctx, other, node,
		ed25519.Sign(nodePriv, bindingMessage(ctx.ChainID(), node, other.String()))); err == nil {
		t.Fatal("node could move its payout twice")
	}

	if b := bank.GetBalance(ctx, wallet, Denom).Amount.Int64(); b != 750 {
		t.Fatalf("wallet balance %d, want 750", b)
	}
	if b := bank.GetBalance(ctx, derived, Denom).Amount.Int64(); b != 0 {
		t.Fatalf("derived account still holds %d", b)
	}
	if getU(store, ownDepositKey(wallet)) != 40 || getU(store, ownDepositKey(derived)) != 0 {
		t.Fatal("own deposit was not moved")
	}
	if l, live := getLoan(store, wallet); !live || l.Debt() != 900 || l.Fines != 30 {
		t.Fatalf("bridge loan not moved with its debt: %+v %v", l, live)
	}
	if _, live := getLoan(store, derived); live {
		t.Fatal("derived account kept the loan")
	}
	if got := engine.rewardAccount(ctx, node); !got.Equals(wallet) {
		t.Fatal("later rewards do not go to the claimed account")
	}
}
