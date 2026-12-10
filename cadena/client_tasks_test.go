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

// Un laboratorio paga a la caja de su trabajo (sin clave): al quedar hecho, 80 % a los nodos por peso
// y 20 % a la tesorería, en cada moneda; si vence sin hacerse, se le devuelve todo; lo que llegue
// tarde a una caja cerrada también se devuelve. Nadie más puede mover la caja.
func TestClientTaskEscrowPaysNodesAndTreasury(t *testing.T) {
	keys := storetypes.NewKVStoreKeys(authtypes.StoreKey, banktypes.StoreKey, module)
	ctx := testutil.DefaultContextWithKeys(keys, nil, nil).WithChainID("nint-clientes-test")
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
	engine := Engine{Bank: bank, Store: keys[module]}
	lab := sdk.AccAddress([]byte("laboratorio-cliente"))
	usdc := "ibc/USDC"
	pay := func(id string, coins sdk.Coins) {
		must(t, bank.MintCoins(ctx, module, coins))
		must(t, bank.SendCoinsFromModuleToAccount(ctx, module, TaskEscrow(id, lab.String()), coins))
	}
	nA := "1111111111111111111111111111111111111111111111111111111111111111"
	nB := "2222222222222222222222222222222222222222222222222222222222222222"
	bal := func(a sdk.AccAddress, d string) int64 { return bank.GetBalance(ctx, a, d).Amount.Int64() }

	must(t, engine.applyClientTasks(ctx, 1, []ClientTask{{ID: "t1", Refund: lab.String(), Status: "open"},
		{ID: "t2", Refund: lab.String(), Status: "open"}, {ID: "sinabrir", Refund: lab.String(), Status: "done", Workers: map[string]int64{nA: 1}}}))
	pay("t1", sdk.NewCoins(sdk.NewInt64Coin(usdc, 1_000_001), sdk.NewInt64Coin(Denom, 500)))
	pay("t2", sdk.NewCoins(sdk.NewInt64Coin(usdc, 300)))
	pay("sinabrir", sdk.NewCoins(sdk.NewInt64Coin(usdc, 50)))
	// t1 hecho por A (peso 3) y B (peso 1): 80 % de 1.000.001 = 800.000 -> A 600.000, B 200.000; tesorería 200.001.
	must(t, engine.applyClientTasks(ctx, 5, []ClientTask{{ID: "t1", Refund: lab.String(), Status: "done", Workers: map[string]int64{nA: 3, nB: 1}},
		{ID: "sinabrir", Refund: lab.String(), Status: "done", Workers: map[string]int64{nA: 1}}}))
	if bal(NodeAccount(nA), usdc) != 600_000 || bal(NodeAccount(nB), usdc) != 200_000 || bal(TreasuryAddress(), usdc) != 200_001 ||
		bal(NodeAccount(nA), Denom) != 300 || bal(NodeAccount(nB), Denom) != 100 || bal(TreasuryAddress(), Denom) != 100 {
		t.Fatalf("split: A %d B %d T %d", bal(NodeAccount(nA), usdc), bal(NodeAccount(nB), usdc), bal(TreasuryAddress(), usdc))
	}
	if engine.TaskStatus(ctx, "t1") != "done" || bal(TaskEscrow("sinabrir", lab.String()), usdc) != 50 {
		t.Fatal("task states")
	}
	// Algo llega tarde a t1 (ya cerrada): se devuelve. t2 vence sin hacerse: se devuelve todo.
	pay("t1", sdk.NewCoins(sdk.NewInt64Coin(usdc, 7)))
	must(t, engine.applyClientTasks(ctx, 1+TaskDeadlineEpochs-1, nil))
	if bal(lab, usdc) != 7 || engine.TaskStatus(ctx, "t2") != "open" {
		t.Fatalf("late deposit: lab %d", bal(lab, usdc))
	}
	must(t, engine.applyClientTasks(ctx, 1+TaskDeadlineEpochs, []ClientTask{{ID: "t2", Refund: lab.String(), Status: "done", Workers: map[string]int64{nA: 1}}}))
	if engine.TaskStatus(ctx, "t2") != "refunded" || bal(lab, usdc) != 307 || bal(NodeAccount(nA), usdc) != 600_000 {
		t.Fatalf("refund: %s lab %d", engine.TaskStatus(ctx, "t2"), bal(lab, usdc))
	}
	// Pasado el plazo desde el cierre, un trabajo deja de barrerse (el barrido no crece con la historia).
	swept := func() int {
		n := 0
		it := storetypes.KVStorePrefixIterator(ctx.KVStore(keys[module]), []byte{34})
		for ; it.Valid(); it.Next() {
			n++
		}
		it.Close()
		return n
	}
	if swept() != 2 {
		t.Fatalf("sweep index %d, want 2", swept())
	}
	must(t, engine.applyClientTasks(ctx, 5+TaskDeadlineEpochs, nil)) // t1 cerrado en 5: fuera
	if swept() != 1 || engine.TaskStatus(ctx, "t1") != "done" {
		t.Fatalf("after window: %d", swept())
	}
	must(t, engine.applyClientTasks(ctx, 1+2*TaskDeadlineEpochs, nil)) // t2 cerrado en 1+720: fuera
	if swept() != 0 {
		t.Fatalf("after second window: %d", swept())
	}
}

// Con la política de monedas, solo se reparten las stablecoins admitidas; el resto vuelve al laboratorio.
func TestClientTaskOnlyAcceptedDenoms(t *testing.T) {
	keys := storetypes.NewKVStoreKeys(authtypes.StoreKey, banktypes.StoreKey, module)
	ctx := testutil.DefaultContextWithKeys(keys, nil, nil).WithChainID("nint-clientes-test")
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
	engine := Engine{Bank: bank, Store: keys[module]}
	key := "3333333333333333333333333333333333333333333333333333333333333333"
	must(t, engine.initPolicy(ctx, GenesisPolicy{Committee: []string{key}, Threshold: 1,
		PaymentDenoms: []string{"ibc/USDT", "ibc/USDC"}}))
	lab := sdk.AccAddress([]byte("laboratorio-cliente"))
	nA := "1111111111111111111111111111111111111111111111111111111111111111"
	coins := sdk.NewCoins(sdk.NewInt64Coin("ibc/USDT", 1000), sdk.NewInt64Coin(Denom, 500), sdk.NewInt64Coin("ibc/OTRA", 9))
	must(t, engine.applyClientTasks(ctx, 1, []ClientTask{{ID: "t", Refund: lab.String(), Status: "open"}}))
	must(t, bank.MintCoins(ctx, module, coins))
	must(t, bank.SendCoinsFromModuleToAccount(ctx, module, TaskEscrow("t", lab.String()), coins))
	must(t, engine.applyClientTasks(ctx, 2, []ClientTask{{ID: "t", Refund: lab.String(), Status: "done", Workers: map[string]int64{nA: 1}}}))
	bal := func(a sdk.AccAddress, d string) int64 { return bank.GetBalance(ctx, a, d).Amount.Int64() }
	if bal(NodeAccount(nA), "ibc/USDT") != 800 || bal(TreasuryAddress(), "ibc/USDT") != 200 ||
		bal(lab, Denom) != 500 || bal(lab, "ibc/OTRA") != 9 || bal(NodeAccount(nA), Denom) != 0 {
		t.Fatalf("denoms: A %d T %d lab NINT %d", bal(NodeAccount(nA), "ibc/USDT"), bal(TreasuryAddress(), "ibc/USDT"), bal(lab, Denom))
	}
}
