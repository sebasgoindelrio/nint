package settlement

import (
	"encoding/hex"
	"encoding/json"
	"os"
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

// Las escaladas que decide el preparador de épocas en Python (test_escalada.py --vector) son
// exactamente las que la cadena recalcula: misma fianza, mismos votos válidos y mismo resultado.
func TestPythonEscalationsAreAcceptedByChain(t *testing.T) {
	raw, err := os.ReadFile("testdata/escalada-epoca-python.json")
	must(t, err)
	var v struct {
		ChainID string `json:"chain_id"`
		Pesos   struct {
			Cuentas map[string]uint64 `json:"cuentas"`
		} `json:"pesos"`
		Nodos     []string             `json:"nodos"`
		Requests  []EscalationRequest  `json:"requests"`
		Decisions []EscalationDecision `json:"decisions"`
	}
	must(t, json.Unmarshal(raw, &v))
	keys := storetypes.NewKVStoreKeys(authtypes.StoreKey, banktypes.StoreKey, module)
	ctx := testutil.DefaultContextWithKeys(keys, nil, nil).WithChainID(v.ChainID)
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
	for c, w := range v.Pesos.Cuentas {
		a, err := hex.DecodeString(c)
		must(t, err)
		setU(store, ownDepositKey(sdk.AccAddress(a)), w)
	}
	engine := Engine{Bank: bank, Store: keys[module]}
	must(t, bank.MintCoins(ctx, module, sdk.NewCoins(sdk.NewInt64Coin(Denom, 1000))))
	requester := NodeAccount(v.Nodos[0])
	must(t, bank.SendCoinsFromModuleToAccount(ctx, module, requester, sdk.NewCoins(sdk.NewInt64Coin(Denom, 100))))

	must(t, engine.applyEscalations(ctx, v.Requests, nil)) // época 10: pedido de r2, fianza 5 x 7
	if got := bank.GetBalance(ctx, requester, Denom).Amount.Int64(); got != 65 || !store.Has(escrowKey("r2")) {
		t.Fatalf("bond not taken: balance %d", got)
	}
	must(t, engine.applyEscalations(ctx, nil, v.Decisions)) // época 11: r1 válido, r2 falso
	if got := bank.GetBalance(ctx, requester, Denom).Amount.Int64(); got != 100 {
		t.Fatalf("bond of a false receipt not returned: %d", got)
	}
	// En r1 (válido, escalada automática sin fianza) el nodo 3 rechazó: paga X_v = r_e = 10.
	if engine.OwnDeposit(ctx, NodeAccount(v.Nodos[3])) != 90 {
		t.Fatalf("unexpected vote fine: %d", engine.OwnDeposit(ctx, NodeAccount(v.Nodos[3])))
	}
}
