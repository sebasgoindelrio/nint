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

func referralLevelsEnv(t *testing.T) (sdk.Context, bankkeeper.BaseKeeper, *storetypes.KVStoreKey) {
	t.Helper()
	keys := storetypes.NewKVStoreKeys(authtypes.StoreKey, banktypes.StoreKey, module)
	ctx := testutil.DefaultContextWithKeys(keys, nil, nil).WithChainID("nint-levels-test")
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
	return ctx, bank, keys[module]
}

// Dos niveles como máximo: quien trabaja paga 5 % a quien le invitó, y este 5 % de eso (0,25 %)
// a quien le invitó a él. El tercer nivel ya no recibe nada, y no se acuña nada de más.
func TestReferralsStopAtTwoLevels(t *testing.T) {
	ctx, bank, key := referralLevelsEnv(t)
	store := ctx.KVStore(key)
	a, b, c, d := sdk.AccAddress([]byte("level-three")), sdk.AccAddress([]byte("level-two")),
		sdk.AccAddress([]byte("level-one")), sdk.AccAddress([]byte("worker-node"))
	store.Set(referralKey(2, b), a)
	store.Set(referralKey(2, c), b)
	store.Set(referralKey(2, d), c)
	engine := Engine{Bank: bank, Store: key, Accounts: map[string]sdk.AccAddress{"node-d": d}}
	must(t, engine.payRewards(ctx, []string{"node-d"}, map[string]int64{"node-d": 8000}))
	got := [4]int64{}
	for i, acct := range []sdk.AccAddress{d, c, b, a} {
		got[i] = bank.GetBalance(ctx, acct, Denom).Amount.Int64()
	}
	if want := [4]int64{7600, 380, 20, 0}; got != want {
		t.Fatalf("worker, level 1, level 2, level 3 = %v, want %v", got, want)
	}
	if supply := bank.GetSupply(ctx, Denom).Amount.Int64(); supply != 8000 {
		t.Fatalf("supply %d, want 8000", supply)
	}
}

// La política puede bajar el número de niveles, nunca subirlo por encima de 2.
func TestReferralLevelsPolicyCanOnlyLower(t *testing.T) {
	five, one := 5, 1
	if referralLevels(GenesisPolicy{}) != 2 || referralLevels(GenesisPolicy{MaxReferralDepth: &five}) != 2 ||
		referralLevels(GenesisPolicy{MaxReferralDepth: &one}) != 1 {
		t.Fatal("referral levels not capped at 2")
	}
}

// Lo que llega por referidos también devuelve el préstamo puente (29 %), como cualquier otro pago:
// invitarse a uno mismo con otro nodo no sirve para cobrar sin devolver.
func TestReferralIncomeRepaysBridgeLoan(t *testing.T) {
	ctx, bank, key := referralLevelsEnv(t)
	store := ctx.KVStore(key)
	b, c := sdk.AccAddress([]byte("inviter-with-loan")), sdk.AccAddress([]byte("invited-worker"))
	store.Set(referralKey(2, c), b)
	engine := Engine{Bank: bank, Store: key, Accounts: map[string]sdk.AccAddress{"node-c": c}}
	committee := "3b6a27bcceb6a42d62a3a8d02a6f0d73653215771de243a63ac048a18b59da29"
	must(t, engine.initPolicy(ctx, GenesisPolicy{Committee: []string{committee}, Threshold: 1,
		BridgeFund: 3000, LoanUnint: 1000, PhiBps: 2900}))
	if _, err := engine.RequestLoan(ctx, b); err != nil {
		t.Fatal(err)
	}
	must(t, engine.payRewards(ctx, []string{"node-c"}, map[string]int64{"node-c": 1000}))
	// C (sin préstamo) se queda 950. B recibe 50: 14 devuelven su préstamo (vuelven al fondo y pasan a
	// depósito propio bloqueado) y 36 quedan libres.
	if got := bank.GetBalance(ctx, c, Denom).Amount.Int64(); got != 950 {
		t.Fatalf("worker kept %d, want 950", got)
	}
	if got, own := bank.GetBalance(ctx, b, Denom).Amount.Int64(), engine.OwnDeposit(ctx, b); got != 36 || own != 14 {
		t.Fatalf("inviter free %d own deposit %d, want 36 and 14", got, own)
	}
	if free := engine.FundFree(ctx); free != 2000+14 {
		t.Fatalf("fund free %d, want 2014", free)
	}
}
