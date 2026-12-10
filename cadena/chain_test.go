package settlement

import (
	"context"
	"crypto/ed25519"
	"encoding/hex"
	"encoding/json"
	"os"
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

func TestSignedTransactionsSettleAndTransferInCommittedBlocks(t *testing.T) {
	const chainID = "nint-local-1"
	const macNode = "d962ae3fba6364e456e817a6ff0d1ca2b229c4103ec3d4b5f913c16deeefa6a5"
	run := func(t *testing.T, fixture, phoneNode string, members []string, threshold int, head Head, perNode int64) {
		packet, err := os.ReadFile("testdata/" + fixture)
		must(t, err)
		var committee []ed25519.PublicKey
		for _, member := range members {
			pub, err := hex.DecodeString(member)
			must(t, err)
			committee = append(committee, pub)
		}

		macKey, phoneKey := secp256k1.GenPrivKey(), secp256k1.GenPrivKey()
		mac := sdk.AccAddress(macKey.PubKey().Address())
		phone := sdk.AccAddress(phoneKey.PubKey().Address())
		db, err := dbm.NewGoLevelDB("nint", t.TempDir(), nil)
		must(t, err)
		t.Cleanup(func() { _ = db.Close() })
		app, err := NewDevnetApp(db, chainID, "nint-lan-test", committee, threshold, head,
			map[string]sdk.AccAddress{macNode: mac, phoneNode: phone}, []sdk.AccAddress{mac, phone})
		must(t, err)
		sign := func(sequence uint64, msg sdk.Msg) []byte {
			raw, err := SignTx(context.Background(), app.TxConfig, macKey, chainID, 0, sequence, msg)
			must(t, err)
			return raw
		}
		start := time.Unix(1700000000, 0).UTC()
		params := cmttypes.DefaultConsensusParams().ToProto()
		_, err = app.InitChain(&abci.RequestInitChain{ChainId: chainID, Time: start, ConsensusParams: &params})
		must(t, err)

		block := func(height int64, transaction []byte) *abci.ExecTxResult {
			t.Helper()
			res, err := app.FinalizeBlock(&abci.RequestFinalizeBlock{
				Height: height, Time: start.Add(time.Duration(height) * time.Second), Txs: [][]byte{transaction},
			})
			must(t, err)
			_, err = app.Commit()
			must(t, err)
			if len(res.TxResults) != 1 {
				t.Fatalf("block %d had %d transaction results", height, len(res.TxResults))
			}
			return res.TxResults[0]
		}
		check := func(height int64, a, b, supply int64) {
			t.Helper()
			ctx, err := app.CreateQueryContext(height, false)
			must(t, err)
			assertBalances(t, ctx, app.Bank, mac, phone, a, b, supply)
		}

		settle := &MsgSettleEpoch{Submitter: mac.String(), CertifiedExport: packet}
		var offset int64
		if threshold == 2 {
			var insufficient CertifiedExport
			must(t, json.Unmarshal(packet, &insufficient))
			insufficient.Signatures = insufficient.Signatures[:1]
			raw, err := json.Marshal(insufficient)
			must(t, err)
			rejected := block(1, sign(0, &MsgSettleEpoch{Submitter: mac.String(), CertifiedExport: raw}))
			if rejected.Code == abci.CodeTypeOK || !strings.Contains(rejected.Log, "signature count") {
				t.Fatalf("expected quorum rejection: %s", rejected.Log)
			}
			check(1, 0, 0, 0)
			offset = 1
		}
		first := block(1+offset, sign(uint64(offset), settle))
		if first.Code != abci.CodeTypeOK {
			t.Fatalf("settlement transaction failed: %s", first.Log)
		}
		check(1+offset, perNode, perNode, 2*perNode)

		duplicate := block(2+offset, sign(uint64(1+offset), settle))
		if duplicate.Code == abci.CodeTypeOK || !strings.Contains(duplicate.Log, "does not extend") {
			t.Fatalf("duplicate did not hit the issuance guard: %s", duplicate.Log)
		}
		check(2+offset, perNode, perNode, 2*perNode)

		send := &banktypes.MsgSend{FromAddress: mac.String(), ToAddress: phone.String(),
			Amount: sdk.NewCoins(sdk.NewInt64Coin(Denom, 1))}
		transfer := block(3+offset, sign(uint64(2+offset), send))
		if transfer.Code != abci.CodeTypeOK {
			t.Fatalf("transfer transaction failed: %s", transfer.Log)
		}
		check(3+offset, perNode-1, perNode+1, 2*perNode)
	}
	t.Run("epoch8", func(t *testing.T) {
		run(t, "epoch8.json", "cdd1f2bb80fd3df0e2046c120ca3cd8b9d67e9e50bcfa312ff3fa39eee0aa27d", []string{"9318bcaf60d20ae22177853bce389fc8bb5ce173ce522316e3694bbfe41d2c05"}, 1, Head{7, "ab4953eb406fe8bbdb27fcc31da251b9dbdd9ec83a1093fd06044df3fcf8648d"}, 2)
	})
	// Public keys from an ephemeral test committee. The fixture contains only signatures and public data.
	t.Run("epoch21_quorum", func(t *testing.T) {
		run(t, "epoch21-test-quorum.json", "c85d3cf0688a3ad5f55c9853738313b48ee57b8365d3e1d3f4f54b6937201634", []string{"52274542b04256f9306781e23af0b99f6e2a4f0621394015b655faa530ec21e8", "1440495c81b356d58e258e747d6cbdaac36577a625a2dae07eb8de1826bb037e", "62d7d592b4085a2961b26a4c4ebb1f6a655617123c0674af49b6932c67bb74ef"}, 2, Head{20, "1103c4094a53989aa6c2b8ecbdc383bea93cd83211b4a091ef19711e60a35ba0"}, 1)
	})
}
