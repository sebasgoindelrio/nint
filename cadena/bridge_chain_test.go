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
)

// Préstamo puente de punta a punta: transacciones firmadas en bloques confirmados.
func TestSignedLoanRequestsAndRepaymentInCommittedBlocks(t *testing.T) {
	const chainID = "nint-bridge-dev-1"
	const network = "bridge-test"
	pub, coordinator, err := ed25519.GenerateKey(nil)
	must(t, err)
	db := dbm.NewMemDB()
	t.Cleanup(func() { _ = db.Close() })
	keys := []*secp256k1.PrivKey{secp256k1.GenPrivKey(), secp256k1.GenPrivKey()}
	accounts := []sdk.AccAddress{sdk.AccAddress(keys[0].PubKey().Address()), sdk.AccAddress(keys[1].PubKey().Address())}
	app, err := NewDevnetApp(db, chainID, network, []ed25519.PublicKey{pub}, 1, Head{Height: 0, Tip: "genesis"},
		map[string]sdk.AccAddress{"a": accounts[0]}, accounts)
	must(t, err)
	appState, err := json.Marshal(map[string]any{"nint_policy": GenesisPolicy{
		Committee: []string{hex.EncodeToString(pub)}, Threshold: 1,
		BridgeFund: 1000, LoanUnint: 1000, PhiBps: 2900}})
	must(t, err)
	now := time.Unix(1700000000, 0).UTC()
	params := cmttypes.DefaultConsensusParams().ToProto()
	_, err = app.InitChain(&abci.RequestInitChain{ChainId: chainID, Time: now, ConsensusParams: &params, AppStateBytes: appState})
	must(t, err)

	var height int64
	submit := func(signer int, sequence uint64, msg sdk.Msg, failWith string) {
		t.Helper()
		raw, err := SignTx(context.Background(), app.TxConfig, keys[signer], chainID, uint64(signer), sequence, msg)
		must(t, err)
		height++
		result, err := app.FinalizeBlock(&abci.RequestFinalizeBlock{Height: height,
			Time: now.Add(time.Duration(height) * time.Second), Txs: [][]byte{raw}})
		must(t, err)
		_, err = app.Commit()
		must(t, err)
		r := result.TxResults[0]
		if failWith == "" && r.Code != 0 {
			t.Fatalf("block %d rejected a valid transaction: %s", height, r.Log)
		}
		if failWith != "" && (r.Code == 0 || !strings.Contains(r.Log, failWith)) {
			t.Fatalf("block %d accepted or misclassified: %s", height, r.Log)
		}
	}
	loanOf := func(a sdk.AccAddress) (Loan, bool) {
		ctx, err := app.CreateQueryContext(height, false)
		must(t, err)
		return app.Engine.LoanOf(ctx, a)
	}

	// B no puede pedir a nombre de A (la firma tiene que ser de la cuenta).
	raw, err := SignTx(context.Background(), app.TxConfig, keys[1], chainID, 1, 0, &MsgRequestLoan{Account: accounts[0].String()})
	must(t, err)
	height++
	result, err := app.FinalizeBlock(&abci.RequestFinalizeBlock{Height: height, Time: now.Add(time.Second), Txs: [][]byte{raw}})
	must(t, err)
	_, err = app.Commit()
	must(t, err)
	if result.TxResults[0].Code == 0 {
		t.Fatal("a loan was requested on behalf of another account")
	}

	submit(0, 0, &MsgRequestLoan{Account: accounts[0].String()}, "")
	submit(1, 0, &MsgRequestLoan{Account: accounts[1].String()}, "")
	submit(0, 1, &MsgRequestLoan{Account: accounts[0].String()}, "one loan per key")
	if l, ok := loanOf(accounts[0]); !ok || l.Virtual || l.Granted != 1000 {
		t.Fatalf("A should hold a fund loan: %+v", l)
	}
	if l, ok := loanOf(accounts[1]); !ok || !l.Virtual {
		t.Fatalf("B should hold a virtual loan (fund empty): %+v", l)
	}

	// A cobra 1000 en una época certificada: retira 710 y devuelve 290.
	chain, err := json.Marshal(map[string]any{
		"epochs": []any{map[string]any{"manifest": map[string]any{"epoch": 1, "network": network,
			"previous": "genesis", "asset_id": "nint-test-credit-v1", "credit_cap": 1000}}},
		"result": map[string]any{"chain_tip": "bridge-epoch-1", "epochs": []any{
			map[string]any{"epoch": 1, "history_sha256": "bridge-epoch-1", "credits": map[string]int64{"a": 1000}},
		}},
	})
	must(t, err)
	hash := sha256.Sum256(chain)
	checkpoint, err := json.Marshal(map[string]any{"height": 1, "tip": "bridge-epoch-1",
		"network": network, "export_sha256": hex.EncodeToString(hash[:])})
	must(t, err)
	packet, err := json.Marshal(CertifiedExport{Checkpoint: checkpoint, Chain: chain,
		Signature: hex.EncodeToString(ed25519.Sign(coordinator, append([]byte(domain), checkpoint...)))})
	must(t, err)
	submit(1, 1, &MsgSettleEpoch{Submitter: accounts[1].String(), CertifiedExport: packet}, "")
	ctx, err := app.CreateQueryContext(height, false)
	must(t, err)
	if got := app.Bank.GetBalance(ctx, accounts[0], Denom).Amount.Int64(); got != 710 {
		t.Fatalf("A withdrawable %d, want 710", got)
	}
	if l, _ := loanOf(accounts[0]); l.Repaid != 290 {
		t.Fatalf("A repaid %d, want 290", l.Repaid)
	}
	if s := app.Bank.GetSupply(ctx, Denom).Amount.Int64(); s != 1000 {
		t.Fatalf("supply %d, want 1000", s)
	}
	t.Log("signed loan requests committed; fund loan to A, virtual loan to B; A repaid 290 of a 1000 payment")
}
