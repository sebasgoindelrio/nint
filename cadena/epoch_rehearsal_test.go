package settlement

import (
	"context"
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"os"
	"sort"
	"testing"
	"time"

	abci "github.com/cometbft/cometbft/abci/types"
	cmttypes "github.com/cometbft/cometbft/types"
	dbm "github.com/cosmos/cosmos-db"
	"github.com/cosmos/cosmos-sdk/crypto/keys/secp256k1"
	sdk "github.com/cosmos/cosmos-sdk/types"
)

// Ensayo de una época completa: respuestas y verificaciones reales de los nodos pasivos (Mac y
// servidor) más dos nodos de prueba (tramposo y ocioso), liquidadas por nint_sorteo.py
// (testdata/epoca-sorteo.json). La cadena aplica pagos, devolución del préstamo, la multa y los ociosos
// en bloques firmados.
func TestEpochFromPassiveNodesSettlesPaymentsFinesAndIdleLoans(t *testing.T) {
	raw, err := os.ReadFile("testdata/epoca-sorteo.json")
	must(t, err)
	var fixture struct {
		Labels  map[string]string `json:"etiquetas"`
		Resumen struct {
			Credits map[string]int64 `json:"credits"`
			Fines   map[string]int64 `json:"fines"`
			Idle    []string         `json:"idle"`
		} `json:"resumen"`
	}
	must(t, json.Unmarshal(raw, &fixture))
	nodes := make([]string, 0, len(fixture.Labels))
	for n := range fixture.Labels {
		nodes = append(nodes, n)
	}
	sort.Strings(nodes)

	const chainID, network, L = "nint-epoch-rehearsal-1", "epoch-rehearsal", 1_000_000
	pub, coordinator, err := ed25519.GenerateKey(nil)
	must(t, err)
	db := dbm.NewMemDB()
	t.Cleanup(func() { _ = db.Close() })
	keys := make([]*secp256k1.PrivKey, len(nodes))
	accounts := make([]sdk.AccAddress, len(nodes))
	byNode, byLabel := map[string]sdk.AccAddress{}, map[string]int{}
	for i, n := range nodes {
		keys[i] = secp256k1.GenPrivKey()
		accounts[i] = sdk.AccAddress(keys[i].PubKey().Address())
		byNode[n] = accounts[i]
		byLabel[fixture.Labels[n]] = i
	}
	app, err := NewDevnetApp(db, chainID, network, []ed25519.PublicKey{pub}, 1, Head{Height: 0, Tip: "genesis"}, byNode, accounts)
	must(t, err)
	appState, err := json.Marshal(map[string]any{"nint_policy": GenesisPolicy{Committee: []string{hex.EncodeToString(pub)}, Threshold: 1,
		BridgeFund: 3 * L, LoanUnint: L, PhiBps: 2900}})
	must(t, err)
	now := time.Unix(1700000000, 0).UTC()
	params := cmttypes.DefaultConsensusParams().ToProto()
	_, err = app.InitChain(&abci.RequestInitChain{ChainId: chainID, Time: now, ConsensusParams: &params, AppStateBytes: appState})
	must(t, err)
	var height int64
	seq := map[int]uint64{}
	submit := func(i int, msg sdk.Msg) {
		t.Helper()
		tx, err := SignTx(context.Background(), app.TxConfig, keys[i], chainID, uint64(i), seq[i], msg)
		must(t, err)
		seq[i]++
		height++
		res, err := app.FinalizeBlock(&abci.RequestFinalizeBlock{Height: height, Time: now.Add(time.Duration(height) * time.Second), Txs: [][]byte{tx}})
		must(t, err)
		_, err = app.Commit()
		must(t, err)
		if res.TxResults[0].Code != 0 {
			t.Fatalf("block %d rejected: %s", height, res.TxResults[0].Log)
		}
	}
	// Todos menos el verificador de prueba trabajan con préstamo (4 nodos, fondo para 3: uno es virtual).
	for _, label := range []string{"mac", "servidor", "prueba-tramposo", "prueba-ocioso"} {
		i := byLabel[label]
		submit(i, &MsgRequestLoan{Account: accounts[i].String()})
	}

	var total int64
	for _, c := range fixture.Resumen.Credits {
		total += c
	}
	chain, err := json.Marshal(map[string]any{
		"epochs": []any{map[string]any{"manifest": map[string]any{"epoch": 1, "network": network,
			"previous": "genesis", "asset_id": "nint-test-credit-v1", "credit_cap": total}}},
		"result": map[string]any{"chain_tip": "epoch-1", "epochs": []any{map[string]any{"epoch": 1, "history_sha256": "epoch-1",
			"credits": fixture.Resumen.Credits, "fines": fixture.Resumen.Fines, "idle": fixture.Resumen.Idle}}},
	})
	must(t, err)
	hash := sha256.Sum256(chain)
	checkpoint, err := json.Marshal(map[string]any{"height": 1, "tip": "epoch-1", "network": network, "export_sha256": hex.EncodeToString(hash[:])})
	must(t, err)
	packet, err := json.Marshal(CertifiedExport{Checkpoint: checkpoint, Chain: chain,
		Signature: hex.EncodeToString(ed25519.Sign(coordinator, append([]byte(domain), checkpoint...)))})
	must(t, err)
	submit(byLabel["prueba-verificador"], &MsgSettleEpoch{Submitter: accounts[byLabel["prueba-verificador"]].String(), CertifiedExport: packet})

	ctx, err := app.CreateQueryContext(height, false)
	must(t, err)
	e := app.Engine
	for _, label := range []string{"mac", "servidor"} {
		i := byLabel[label]
		credit := fixture.Resumen.Credits[nodes[i]]
		repay := min(credit*2900/10000, L)
		if got := app.Bank.GetBalance(ctx, accounts[i], Denom).Amount.Int64(); got != credit-repay {
			t.Fatalf("%s withdrawable %d, want %d", label, got, credit-repay)
		}
		if l, live := e.LoanOf(ctx, accounts[i]); live && int64(l.Repaid) != repay {
			t.Fatalf("%s repaid %d, want %d", label, l.Repaid, repay)
		}
		t.Logf("%s: cobró %d, retira %d, devolvió %d del préstamo", label, credit, credit-repay, repay)
	}
	for _, label := range []string{"prueba-tramposo", "prueba-ocioso"} {
		i := byLabel[label]
		if _, live := e.LoanOf(ctx, accounts[i]); live {
			t.Fatalf("%s still holds its loan", label)
		}
		if app.Bank.GetBalance(ctx, accounts[i], Denom).Amount.Int64() != 0 {
			t.Fatalf("%s was paid", label)
		}
	}
	if s := app.Bank.GetSupply(ctx, Denom).Amount.Int64(); s != total {
		t.Fatalf("supply %d, want %d (no extra issuance)", s, total)
	}
	if !e.checkBridge(ctx.KVStore(e.Store)) {
		t.Fatal("bridge invariant failed")
	}
	t.Logf("época liquidada: %d unint pagados, multa al tramposo %d, ociosos %d, fondo libre %d",
		total, fixture.Resumen.Fines[nodes[byLabel["prueba-tramposo"]]], len(fixture.Resumen.Idle), e.FundFree(ctx))
}
