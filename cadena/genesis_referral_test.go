package settlement

import (
	"testing"

	storetypes "cosmossdk.io/store/types"
	"github.com/cosmos/cosmos-sdk/testutil"
	sdk "github.com/cosmos/cosmos-sdk/types"
)

func motorReferidos(t *testing.T) (Engine, sdk.Context) {
	keys := storetypes.NewKVStoreKeys(module)
	return Engine{Store: keys[module]}, testutil.DefaultContextWithKeys(keys, nil, nil)
}

// Un referido del génesis cobra su vigésima parte desde la primera recompensa, sin MsgRegisterReferral.
func TestGenesisReferralSplitsFirstReward(t *testing.T) {
	invited := sdk.AccAddress([]byte("invitado-0000000000a"))
	inviter := sdk.AccAddress([]byte("anfitrion-000000000b"))
	e, ctx := motorReferidos(t)
	p := GenesisPolicy{Committee: []string{"1111111111111111111111111111111111111111111111111111111111111111"}, Threshold: 1,
		GenesisReferrals: map[string]string{invited.String(): inviter.String()}}
	if err := e.initPolicy(ctx, p); err != nil {
		t.Fatal(err)
	}
	payouts := map[string]int64{}
	splitReward(ctx.KVStore(e.Store), invited, 1000, MaxReferralLevels, payouts)
	if payouts[string(invited)] != 950 || payouts[string(inviter)] != 50 {
		t.Fatalf("reparto inesperado: %v", payouts)
	}
	if err := e.RegisterReferral(ctx, invited, sdk.AccAddress([]byte("otro-00000000000000c"))); err == nil {
		t.Fatal("el referido del génesis no debe poder cambiarse")
	}
}

func TestGenesisReferralRejectsCycle(t *testing.T) {
	a := sdk.AccAddress([]byte("cuenta-a-00000000000"))
	b := sdk.AccAddress([]byte("cuenta-b-00000000000"))
	e, ctx := motorReferidos(t)
	p := GenesisPolicy{Committee: []string{"1111111111111111111111111111111111111111111111111111111111111111"}, Threshold: 1,
		GenesisReferrals: map[string]string{a.String(): b.String(), b.String(): a.String()}}
	if err := e.initPolicy(ctx, p); err == nil {
		t.Fatal("un ciclo de referidos debe rechazarse")
	}
}
