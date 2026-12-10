package settlement

import (
	"context"
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"strings"
	"testing"
	"time"

	abci "github.com/cometbft/cometbft/abci/types"
	cmttypes "github.com/cometbft/cometbft/types"
	dbm "github.com/cosmos/cosmos-db"
	"github.com/cosmos/cosmos-sdk/crypto/keys/secp256k1"
	sdk "github.com/cosmos/cosmos-sdk/types"
	banktypes "github.com/cosmos/cosmos-sdk/x/bank/types"
)

func TestSignedReferralRegistrationAndCascadingSettlement(t *testing.T) {
	const chainID = "nint-referral-dev-1"
	const network = "referral-test"
	pub, coordinator, err := ed25519.GenerateKey(nil)
	must(t, err)
	db := dbm.NewMemDB()
	t.Cleanup(func() { _ = db.Close() })
	keys := []*secp256k1.PrivKey{secp256k1.GenPrivKey(), secp256k1.GenPrivKey(), secp256k1.GenPrivKey()}
	accounts := make([]sdk.AccAddress, len(keys))
	for i, key := range keys {
		accounts[i] = sdk.AccAddress(key.PubKey().Address())
	}
	app, err := NewDevnetApp(db, chainID, network, []ed25519.PublicKey{pub}, 1, Head{Height: 0, Tip: "genesis"},
		map[string]sdk.AccAddress{"c": accounts[2]}, accounts)
	must(t, err)
	now := time.Unix(1700000000, 0).UTC()
	params := cmttypes.DefaultConsensusParams().ToProto()
	_, err = app.InitChain(&abci.RequestInitChain{ChainId: chainID, Time: now, ConsensusParams: &params})
	must(t, err)

	var height int64
	deliver := func(raw []byte) *abci.ExecTxResult {
		t.Helper()
		height++
		result, err := app.FinalizeBlock(&abci.RequestFinalizeBlock{Height: height,
			Time: now.Add(time.Duration(height) * time.Second), Txs: [][]byte{raw}})
		must(t, err)
		_, err = app.Commit()
		must(t, err)
		if len(result.TxResults) != 1 {
			t.Fatalf("unexpected results for block %d", height)
		}
		return result.TxResults[0]
	}
	submit := func(signer int, sequence uint64, msg sdk.Msg, failWith string) {
		t.Helper()
		raw, err := SignTx(context.Background(), app.TxConfig, keys[signer], chainID,
			uint64(signer), sequence, msg)
		must(t, err)
		result := deliver(raw)
		if failWith == "" {
			if result.Code != 0 {
				t.Fatalf("block %d rejected a valid transaction: %s", height, result.Log)
			}
		} else if result.Code == 0 || !strings.Contains(result.Log, failWith) {
			t.Fatalf("block %d unexpectedly accepted or misclassified transaction: %s", height, result.Log)
		}
	}
	registerB := &MsgRegisterReferral{Invited: accounts[1].String(), Inviter: accounts[0].String()}
	// A tries to register the referral using A's key while naming B as the invited signer.
	raw, err := SignTx(context.Background(), app.TxConfig, keys[0], chainID, 0, 0, registerB)
	must(t, err)
	if result := deliver(raw); result.Code == 0 {
		t.Fatal("another account registered a referral on behalf of B")
	}
	submit(1, 0, registerB, "")
	submit(2, 0, &MsgRegisterReferral{Invited: accounts[2].String(), Inviter: accounts[1].String()}, "")

	assertState := func(want [4]int64) {
		t.Helper()
		ctx, err := app.CreateQueryContext(height, false)
		must(t, err)
		got := [4]int64{app.Bank.GetBalance(ctx, accounts[0], Denom).Amount.Int64(),
			app.Bank.GetBalance(ctx, accounts[1], Denom).Amount.Int64(),
			app.Bank.GetBalance(ctx, accounts[2], Denom).Amount.Int64(),
			app.Bank.GetSupply(ctx, Denom).Amount.Int64()}
		if got != want {
			t.Fatalf("block %d: balances and supply %v, want %v", height, got, want)
		}
	}
	assertState([4]int64{})
	chain, err := json.Marshal(map[string]any{
		"epochs": []any{map[string]any{"manifest": map[string]any{"epoch": 1, "network": network,
			"previous": "genesis", "asset_id": "nint-test-credit-v1", "credit_cap": 400}}},
		"result": map[string]any{"chain_tip": "referral-epoch-1", "epochs": []any{
			map[string]any{"epoch": 1, "history_sha256": "referral-epoch-1", "credits": map[string]int64{"c": 400}},
		}},
	})
	must(t, err)
	hash := sha256.Sum256(chain)
	checkpoint, err := json.Marshal(map[string]any{"height": 1, "tip": "referral-epoch-1",
		"network": network, "export_sha256": hex.EncodeToString(hash[:])})
	must(t, err)
	packet, err := json.Marshal(CertifiedExport{Checkpoint: checkpoint, Chain: chain,
		Signature: hex.EncodeToString(ed25519.Sign(coordinator, append([]byte(domain), checkpoint...)))})
	must(t, err)
	settle := &MsgSettleEpoch{Submitter: accounts[0].String(), CertifiedExport: packet}
	submit(0, 0, settle, "")
	assertState([4]int64{1, 19, 380, 400})
	submit(0, 1, settle, "does not extend")
	assertState([4]int64{1, 19, 380, 400})

	submit(2, 1, &banktypes.MsgSend{FromAddress: accounts[2].String(), ToAddress: accounts[0].String(),
		Amount: sdk.NewCoins(sdk.NewInt64Coin(Denom, 20))}, "")
	assertState([4]int64{21, 19, 360, 400})
	t.Log("signed referrals and settlement committed; transfer did not pay a referral commission")
}
