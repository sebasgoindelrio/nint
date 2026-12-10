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

// Préstamo puente: nadie queda fuera. Del fondo mientras alcance; si no, préstamo virtual
// (bloqueado, no sale del fondo). Devolución con el 29 % de cada pago; lo devuelto pasa a depósito
// propio; lo devuelto de un préstamo del fondo vuelve al fondo. No se acuña nada de más.
func TestBridgeLoanNeverLeavesANodeOutAndRepaysWithPhi(t *testing.T) {
	keys := storetypes.NewKVStoreKeys(authtypes.StoreKey, banktypes.StoreKey, module)
	ctx := testutil.DefaultContextWithKeys(keys, nil, nil).WithChainID("nint-bridge-test")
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
	store := ctx.KVStore(keys[module])

	a, d := sdk.AccAddress([]byte("auditor-a")), sdk.AccAddress([]byte("auditor-d"))
	engine := Engine{Bank: bank, Store: keys[module], Accounts: map[string]sdk.AccAddress{"node-a": a, "node-d": d}}
	key := "3b6a27bcceb6a42d62a3a8d02a6f0d73653215771de243a63ac048a18b59da29"
	must(t, engine.initPolicy(ctx, GenesisPolicy{Committee: []string{key}, Threshold: 1,
		BridgeFund: 3000, LoanUnint: 1000, PhiBps: 2900}))

	// 1000 nodos piden: los 3 primeros salen del fondo, los demás son virtuales; nadie espera.
	virtual := 0
	for i := 0; i < 1000; i++ {
		acct := a
		if i == 999 {
			acct = d
		} else if i > 0 {
			acct = sdk.AccAddress([]byte{byte(i >> 8), byte(i), 'n', 'o', 'd', 'e'})
		}
		loan, err := engine.RequestLoan(ctx, acct)
		if err != nil || loan.Granted != 1000 {
			t.Fatalf("node %d left out: %+v %v", i, loan, err)
		}
		if loan.Virtual {
			virtual++
		}
	}
	if virtual != 997 || engine.FundFree(ctx) != 0 {
		t.Fatalf("virtual=%d free=%d, want 997 and 0", virtual, engine.FundFree(ctx))
	}
	if _, err := engine.RequestLoan(ctx, a); err == nil {
		t.Fatal("second loan for the same key accepted")
	}

	// A (préstamo del fondo) cobra 1000: retira 710, devuelve 290 que vuelven al fondo.
	must(t, engine.payRewards(ctx, []string{"node-a"}, map[string]int64{"node-a": 1000}))
	if got := bank.GetBalance(ctx, a, Denom).Amount.Int64(); got != 710 || engine.FundFree(ctx) != 290 || engine.OwnDeposit(ctx, a) != 290 {
		t.Fatalf("A: balance %d free %d own %d", got, engine.FundFree(ctx), engine.OwnDeposit(ctx, a))
	}
	// D (virtual) cobra 1000: también devuelve 290 a depósito propio, pero no al fondo.
	must(t, engine.payRewards(ctx, []string{"node-d"}, map[string]int64{"node-d": 1000}))
	if got := bank.GetBalance(ctx, d, Denom).Amount.Int64(); got != 710 || engine.FundFree(ctx) != 290 || engine.OwnDeposit(ctx, d) != 290 {
		t.Fatalf("D: balance %d free %d own %d", got, engine.FundFree(ctx), engine.OwnDeposit(ctx, d))
	}
	// A cobra 3000: le faltaban 710; salda y su depósito de 1000 es suyo.
	must(t, engine.payRewards(ctx, []string{"node-a"}, map[string]int64{"node-a": 3000}))
	if _, live := engine.LoanOf(ctx, a); live || engine.OwnDeposit(ctx, a) != 1000 || bank.GetBalance(ctx, a, Denom).Amount.Int64() != 3000 {
		t.Fatalf("A should be repaid with own deposit 1000")
	}
	// Nada de más: suministro = lo cobrado (5000); los préstamos virtuales no son moneda.
	if supply := bank.GetSupply(ctx, Denom).Amount.Int64(); supply != 5000 {
		t.Fatalf("supply %d, want 5000", supply)
	}
	if !engine.checkBridge(store) || engine.BridgeBraked(ctx) {
		t.Fatal("bridge invariant I1 failed with correct rules")
	}
	// Freno automático: si las cuentas del fondo no cuadran, los préstamos nuevos no salen del
	// fondo, pero siguen concediéndose como virtuales: tampoco con freno queda nadie fuera.
	setU(store, fundFreeKey, 0)
	if engine.checkBridge(store) || !engine.BridgeBraked(ctx) {
		t.Fatal("brake did not engage on a broken invariant")
	}
	setU(store, fundFreeKey, 5000)
	if loan, err := engine.RequestLoan(ctx, sdk.AccAddress([]byte("late-node"))); err != nil || !loan.Virtual {
		t.Fatalf("braked loan should be virtual, got %+v %v", loan, err)
	}
}
