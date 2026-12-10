package settlement

import (
	"testing"

	storetypes "cosmossdk.io/store/types"
	"github.com/cosmos/cosmos-sdk/testutil"
	sdk "github.com/cosmos/cosmos-sdk/types"
)

// La política de la red definitiva (RED-DEFINITIVA.md) pasa la validación del génesis.
func TestDefinitivePolicyTemplateIsAccepted(t *testing.T) {
	keys := storetypes.NewKVStoreKeys(module)
	ctx := testutil.DefaultContextWithKeys(keys, nil, nil)
	engine := Engine{Store: keys[module]}
	key := "3b6a27bcceb6a42d62a3a8d02a6f0d73653215771de243a63ac048a18b59da29"
	must(t, engine.initPolicy(ctx, GenesisPolicy{Committee: []string{key}, Threshold: 1,
		TreasuryBps: 700, TreasuryAccount: sdk.AccAddress([]byte("protocol-treasury")).String(),
		BridgeDebt: 70_000_000_000, BridgeFund: 70_000_000_000, LoanUnint: 1_500_000_000, PhiBps: 2900,
		GenesisBorrowers: []string{sdk.AccAddress([]byte("invited-operator")).String()}}))
	if engine.BridgeDebt(ctx) != 70_000_000_000 || engine.FundFree(ctx) != 70_000_000_000 {
		t.Fatalf("debt %d free %d", engine.BridgeDebt(ctx), engine.FundFree(ctx))
	}
}
