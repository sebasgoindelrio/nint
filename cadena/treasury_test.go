package settlement

import (
	"testing"

	storetypes "cosmossdk.io/store/types"
	"github.com/cosmos/cosmos-sdk/testutil"
	sdk "github.com/cosmos/cosmos-sdk/types"
)

// Emisión v0.7.4: tesorería primero (salda la deuda del fondo puente sin acuñar),
// después referidos del 5 % por toda la cadena; el total nunca supera el pago.
func TestTreasuryThenReferralsRepayBridgeDebtWithoutExtraIssuance(t *testing.T) {
	keys := storetypes.NewKVStoreKeys(module)
	ctx := testutil.DefaultContextWithKeys(keys, nil, nil)
	store := ctx.KVStore(keys[module])
	treasury := sdk.AccAddress([]byte("protocol-treasury"))
	a, b, c := sdk.AccAddress([]byte("original-inviter")), sdk.AccAddress([]byte("direct-inviter")), sdk.AccAddress([]byte("newest-auditor"))
	store.Set(referralKey(2, b), a)
	store.Set(referralKey(2, c), b)
	engine := Engine{Store: keys[module]}
	p := GenesisPolicy{Committee: []string{"00"}, Threshold: 1, TreasuryBps: 700, TreasuryAccount: treasury.String(), BridgeDebt: 50}
	store.Set(bridgeDebtKey, []byte{0, 0, 0, 0, 0, 0, 0, 50})

	payouts := map[string]int64{}
	splitReward(store, c, treasuryCut(store, p, 1000, payouts), MaxReferralLevels, payouts)
	// 1000 -> tesorería 70 (50 saldan deuda, sin acuñar; 20 a tesorería) -> 930 neto
	// 930 -> 46 a B (resto 10/20 acumulado) -> B pasa 2 a A (resto 6/20)
	want := map[string]int64{string(treasury): 20, string(c): 884, string(b): 44, string(a): 2}
	for k, v := range want {
		if payouts[k] != v {
			t.Fatalf("payout %q = %d, want %d (all %v)", k, payouts[k], v, payouts)
		}
	}
	total := int64(0)
	for _, v := range payouts {
		total += v
	}
	if total != 950 || engine.BridgeDebt(ctx) != 0 {
		t.Fatalf("minted %d (want 950 = 1000 - 50 debt repaid), debt left %d", total, engine.BridgeDebt(ctx))
	}

	// Sin deuda: toda la parte de tesorería se acuña a la cuenta de tesorería.
	payouts = map[string]int64{}
	splitReward(store, c, treasuryCut(store, p, 1000, payouts), MaxReferralLevels, payouts)
	if payouts[string(treasury)] != 70 {
		t.Fatalf("treasury after debt = %d, want 70", payouts[string(treasury)])
	}

	// Sin política de tesorería, nada cambia (compatibilidad con la red actual).
	if got := treasuryCut(store, GenesisPolicy{}, 1000, map[string]int64{}); got != 1000 {
		t.Fatalf("no-treasury policy changed the payment: %d", got)
	}
}

func TestTreasuryPolicyValidation(t *testing.T) {
	keys := storetypes.NewKVStoreKeys(module)
	ctx := testutil.DefaultContextWithKeys(keys, nil, nil)
	engine := Engine{Store: keys[module]}
	key := "3b6a27bcceb6a42d62a3a8d02a6f0d73653215771de243a63ac048a18b59da29"
	for _, bad := range []GenesisPolicy{
		{Committee: []string{key}, Threshold: 1, TreasuryBps: 700},
		{Committee: []string{key}, Threshold: 1, TreasuryBps: 10001, TreasuryAccount: sdk.AccAddress([]byte("t")).String()},
		{Committee: []string{key}, Threshold: 1, BridgeDebt: -1},
	} {
		if err := engine.initPolicy(ctx, bad); err == nil {
			t.Fatalf("invalid treasury policy accepted: %+v", bad)
		}
	}
	good := GenesisPolicy{Committee: []string{key}, Threshold: 1, TreasuryBps: 700,
		TreasuryAccount: sdk.AccAddress([]byte("protocol-treasury")).String(), BridgeDebt: 70000}
	must(t, engine.initPolicy(ctx, good))
	if engine.BridgeDebt(ctx) != 70000 {
		t.Fatalf("bridge debt not recorded: %d", engine.BridgeDebt(ctx))
	}
}
