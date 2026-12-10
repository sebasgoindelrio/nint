package settlement

import (
	"context"
	"crypto/ed25519"
	"encoding/hex"
	"encoding/json"
	"os"
	"sort"
	"strings"
	"testing"
	"time"

	abci "github.com/cometbft/cometbft/abci/types"
	cmttypes "github.com/cometbft/cometbft/types"
	dbm "github.com/cosmos/cosmos-db"
	"github.com/cosmos/cosmos-sdk/crypto/keys/secp256k1"
	sdk "github.com/cosmos/cosmos-sdk/types"
)

// Paquetes hechos por nint_epoca.py (Python) con 2 de 3 firmas de un comité de prueba: la cadena
// acepta la época 1 y después la 2, rechaza el reenvío y rechaza la 2 antes que la 1.
func TestPythonEpochPacketsWithTwoOfThreeSettleInOrder(t *testing.T) {
	read := func(name string) []byte {
		b, err := os.ReadFile("testdata/epocas-nodos/" + name)
		must(t, err)
		return b
	}
	committee := []ed25519.PublicKey{}
	members := []string{}
	for _, line := range strings.Fields(string(read("comite.txt"))) {
		b, err := hex.DecodeString(line)
		must(t, err)
		committee = append(committee, b)
		members = append(members, line)
	}
	var nodosMap map[string]any
	must(t, json.Unmarshal(read("nodos.json"), &nodosMap))
	nodes := []string{}
	for n := range nodosMap {
		nodes = append(nodes, n)
	}
	sort.Strings(nodes)

	const chainID, network = "nint-nodos-ensayo-1", "nint-nodos-ensayo"
	db := dbm.NewMemDB()
	t.Cleanup(func() { _ = db.Close() })
	relayer := secp256k1.GenPrivKey()
	accounts := []sdk.AccAddress{sdk.AccAddress(relayer.PubKey().Address())}
	byNode := map[string]sdk.AccAddress{}
	for _, n := range nodes {
		a := sdk.AccAddress(secp256k1.GenPrivKey().PubKey().Address())
		byNode[n] = a
		accounts = append(accounts, a)
	}
	app, err := NewDevnetApp(db, chainID, network, committee, 2, Head{Height: 0, Tip: "genesis"}, byNode, accounts)
	must(t, err)
	appState, err := json.Marshal(map[string]any{"nint_policy": GenesisPolicy{Committee: members, Threshold: 2}})
	must(t, err)
	now := time.Unix(1700000000, 0).UTC()
	params := cmttypes.DefaultConsensusParams().ToProto()
	_, err = app.InitChain(&abci.RequestInitChain{ChainId: chainID, Time: now, ConsensusParams: &params, AppStateBytes: appState})
	must(t, err)
	var height int64
	var seq uint64
	settle := func(packet []byte, failWith string) {
		t.Helper()
		tx, err := SignTx(context.Background(), app.TxConfig, relayer, chainID, 0, seq, &MsgSettleEpoch{Submitter: accounts[0].String(), CertifiedExport: packet})
		must(t, err)
		seq++
		height++
		res, err := app.FinalizeBlock(&abci.RequestFinalizeBlock{Height: height, Time: now.Add(time.Duration(height) * time.Second), Txs: [][]byte{tx}})
		must(t, err)
		_, err = app.Commit()
		must(t, err)
		r := res.TxResults[0]
		if failWith == "" && r.Code != 0 {
			t.Fatalf("block %d rejected: %s", height, r.Log)
		}
		if failWith != "" && (r.Code == 0 || !strings.Contains(r.Log, failWith)) {
			t.Fatalf("block %d accepted or misclassified: %s", height, r.Log)
		}
	}
	supply := func() int64 {
		ctx, err := app.CreateQueryContext(height, false)
		must(t, err)
		return app.Bank.GetSupply(ctx, Denom).Amount.Int64()
	}
	cap := func(packet []byte) int64 {
		var p struct {
			Chain struct {
				Epochs []struct {
					Manifest struct {
						CreditCap int64 `json:"credit_cap"`
					} `json:"manifest"`
				} `json:"epochs"`
			} `json:"chain"`
		}
		must(t, json.Unmarshal(packet, &p))
		return p.Chain.Epochs[len(p.Chain.Epochs)-1].Manifest.CreditCap
	}
	e1, e2 := read("epoca1.json"), read("epoca2.json")
	settle(e2, "does not extend") // la 2 no puede ir antes que la 1
	settle(e1, "")
	if supply() != cap(e1) {
		t.Fatalf("after epoch 1 supply %d, want %d", supply(), cap(e1))
	}
	settle(e1, "does not extend") // reenvío
	settle(e2, "")
	if supply() != cap(e1)+cap(e2) {
		t.Fatalf("after epoch 2 supply %d, want %d", supply(), cap(e1)+cap(e2))
	}
	t.Logf("épocas 1 y 2 de nodos pasivos liquidadas con 2 de 3 firmas: %d + %d unint", cap(e1), cap(e2))
}
