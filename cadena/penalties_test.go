package settlement

import (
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

func TestFinesIdleLoansAndWeights(t *testing.T) {
	keys := storetypes.NewKVStoreKeys(authtypes.StoreKey, banktypes.StoreKey, module)
	ctx := testutil.DefaultContextWithKeys(keys, nil, nil).WithChainID("nint-penalty-test")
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

	g, a, v, w := sdk.AccAddress([]byte("genesis-operator")), sdk.AccAddress([]byte("newcomer-a")),
		sdk.AccAddress([]byte("newcomer-virtual")), sdk.AccAddress([]byte("whale-own-deposit"))
	engine := Engine{Bank: bank, Store: keys[module],
		Accounts: map[string]sdk.AccAddress{"g": g, "a": a, "v": v, "w": w}}
	key := "3b6a27bcceb6a42d62a3a8d02a6f0d73653215771de243a63ac048a18b59da29"
	must(t, engine.initPolicy(ctx, GenesisPolicy{Committee: []string{key}, Threshold: 1,
		BridgeFund: 2000, LoanUnint: 1000, PhiBps: 2900, GenesisBorrowers: []string{g.String()}}))
	for _, acct := range []sdk.AccAddress{g, a, v} {
		_, err := engine.RequestLoan(ctx, acct)
		must(t, err)
	}
	// W tiene 7000 de depósito propio (bloqueado en el módulo).
	must(t, bank.MintCoins(ctx, module, sdk.NewCoins(sdk.NewInt64Coin(Denom, 7000))))
	setU(store, ownDepositKey(w), 7000)

	// Voto: solo depósito propio y préstamos del génesis.
	if engine.VoteWeight(ctx, g) != 1000 || engine.VoteWeight(ctx, a) != 0 || engine.VoteWeight(ctx, v) != 0 || engine.VoteWeight(ctx, w) != 7000 {
		t.Fatalf("vote weights g=%d a=%d v=%d w=%d", engine.VoteWeight(ctx, g), engine.VoteWeight(ctx, a), engine.VoteWeight(ctx, v), engine.VoteWeight(ctx, w))
	}
	// Turno: depósito total recortado al 21 % (suma 10000 -> tope 2100).
	tw := engine.TurnWeights(ctx, []sdk.AccAddress{g, a, v, w})
	if tw[string(w)] != 2100 || tw[string(a)] != 1000 || tw[string(v)] != 1000 {
		t.Fatalf("turn weights %v", tw)
	}

	// A cobra 1000 (devuelve 290), luego multa de 100: va al fondo y la deuda no cambia.
	must(t, engine.payRewards(ctx, []string{"a"}, map[string]int64{"a": 1000}))
	must(t, engine.applyFaults(ctx, map[string]int64{"a": 100}, nil))
	if l, _ := engine.LoanOf(ctx, a); l.Debt() != 710 || l.Deposit() != 900 || engine.FundFree(ctx) != 390 {
		t.Fatalf("after fine: loan %+v free %d", l, engine.FundFree(ctx))
	}
	// A queda ocioso: pierde el préstamo sin multa; el fondo toma min(900, 710) y le quedan 190 propios.
	must(t, engine.applyFaults(ctx, nil, []string{"a"}))
	if _, live := engine.LoanOf(ctx, a); live || engine.OwnDeposit(ctx, a) != 190 || engine.FundFree(ctx) != 1100 {
		t.Fatalf("after idle: own %d free %d", engine.OwnDeposit(ctx, a), engine.FundFree(ctx))
	}
	// Multa a un préstamo virtual: baja su depósito, el fondo no cambia.
	must(t, engine.applyFaults(ctx, map[string]int64{"v": 300}, nil))
	if l, _ := engine.LoanOf(ctx, v); l.Deposit() != 700 || engine.FundFree(ctx) != 1100 {
		t.Fatalf("virtual fine: %+v free %d", l, engine.FundFree(ctx))
	}
	// Multa sobre depósito propio: se destruye (baja el suministro), nadie la cobra.
	before := bank.GetSupply(ctx, Denom).Amount.Int64()
	must(t, engine.applyFaults(ctx, map[string]int64{"w": 500}, nil))
	if engine.OwnDeposit(ctx, w) != 6500 || bank.GetSupply(ctx, Denom).Amount.Int64() != before-500 {
		t.Fatalf("own fine: own %d supply %d", engine.OwnDeposit(ctx, w), bank.GetSupply(ctx, Denom).Amount.Int64())
	}
	// Una multa nunca pasa del depósito.
	must(t, engine.applyFaults(ctx, map[string]int64{"v": 5000}, nil))
	if l, _ := engine.LoanOf(ctx, v); l.Deposit() != 0 {
		t.Fatalf("fine exceeded deposit: %+v", l)
	}
	if !engine.checkBridge(store) {
		t.Fatal("bridge invariant failed with correct rules")
	}
	if err := engine.applyFaults(ctx, map[string]int64{"nobody": 1}, nil); err == nil {
		t.Fatal("fine for unknown node accepted")
	}
}
