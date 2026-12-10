package settlement

import (
	"crypto/ed25519"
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

func TestCertifiedEpochIssuesTransferableNINTOnce(t *testing.T) {
	const macNode = "d962ae3fba6364e456e817a6ff0d1ca2b229c4103ec3d4b5f913c16deeefa6a5"
	const iphoneNode = "cdd1f2bb80fd3df0e2046c120ca3cd8b9d67e9e50bcfa312ff3fa39eee0aa27d"
	pub, err := hex.DecodeString("9318bcaf60d20ae22177853bce389fc8bb5ce173ce522316e3694bbfe41d2c05")
	must(t, err)
	raw, err := os.ReadFile("testdata/epoch8.json")
	must(t, err)
	var packet CertifiedExport
	must(t, json.Unmarshal(raw, &packet))

	keys := storetypes.NewKVStoreKeys(authtypes.StoreKey, banktypes.StoreKey, module)
	ctx := testutil.DefaultContextWithKeys(keys, nil, nil)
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

	mac := sdk.AccAddress([]byte("nint-mac-test-addr01"))
	iphone := sdk.AccAddress([]byte("nint-ios-test-addr01"))
	engine := Engine{Bank: bank, Store: keys[module], Committee: []ed25519.PublicKey{pub},
		QuorumThreshold: 1, Network: "nint-lan-test", Accounts: map[string]sdk.AccAddress{macNode: mac, iphoneNode: iphone}}
	must(t, engine.Init(ctx, Head{Height: 7, Tip: "ab4953eb406fe8bbdb27fcc31da251b9dbdd9ec83a1093fd06044df3fcf8648d"}))

	tampered := packet
	tampered.Chain = append(append([]byte(nil), packet.Chain...), ' ')
	if err := engine.Apply(ctx, tampered); err == nil {
		t.Fatal("modified certified export accepted")
	}
	assertBalances(t, ctx, bank, mac, iphone, 0, 0, 0)

	must(t, engine.Apply(ctx, packet))
	assertBalances(t, ctx, bank, mac, iphone, 2, 2, 4)

	if err := engine.Apply(ctx, packet); err == nil {
		t.Fatal("same epoch issued coins twice")
	}
	assertBalances(t, ctx, bank, mac, iphone, 2, 2, 4)

	sender := bankkeeper.NewMsgServerImpl(bank)
	_, err = sender.Send(sdk.WrapSDKContext(ctx), &banktypes.MsgSend{
		FromAddress: mac.String(), ToAddress: iphone.String(),
		Amount: sdk.NewCoins(sdk.NewInt64Coin(Denom, 1)),
	})
	must(t, err)
	assertBalances(t, ctx, bank, mac, iphone, 1, 3, 4)
	t.Log("certified epoch minted 4 unint; replay rejected; MsgSend moved 1 unint; supply stayed 4")
}

func must(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}

func assertBalances(t *testing.T, ctx sdk.Context, bank bankkeeper.BaseKeeper,
	mac, iphone sdk.AccAddress, wantMac, wantPhone, wantSupply int64,
) {
	t.Helper()
	gotMac := bank.GetBalance(ctx, mac, Denom).Amount.Int64()
	gotPhone := bank.GetBalance(ctx, iphone, Denom).Amount.Int64()
	gotSupply := bank.GetSupply(ctx, Denom).Amount.Int64()
	if gotMac != wantMac || gotPhone != wantPhone || gotSupply != wantSupply {
		t.Fatalf("balances/supply = (%d,%d,%d), want (%d,%d,%d)", gotMac, gotPhone, gotSupply, wantMac, wantPhone, wantSupply)
	}
}
