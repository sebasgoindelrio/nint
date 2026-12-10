package settlement

import (
	"context"
	"crypto/ed25519"
	"crypto/sha256"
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

// Liquidación corta: el paquete lleva solo la última época (no crece con la historia). La cadena
// la acepta si encadena con lo ya liquidado, y la rechaza fuera de orden o reenviada.
func TestShortPacketSettlesOnlyLastEpoch(t *testing.T) {
	read := func(name string) []byte {
		b, err := os.ReadFile("testdata/epocas-nodos/" + name)
		must(t, err)
		return b
	}
	// Comité de prueba propio: se vuelven a firmar los checkpoints de los paquetes de Python.
	var privs []ed25519.PrivateKey
	var committee []ed25519.PublicKey
	var members []string
	for i := 0; i < 3; i++ {
		pub, priv, _ := ed25519.GenerateKey(nil)
		privs, committee, members = append(privs, priv), append(committee, pub), append(members, hex.EncodeToString(pub))
	}
	type packet struct {
		Chain      json.RawMessage `json:"chain"`
		Checkpoint json.RawMessage `json:"checkpoint"`
		Signatures []CertifierSig  `json:"signatures"`
	}
	sign := func(chain []byte, cp map[string]any) []byte {
		h := sha256.Sum256(chain)
		cp["export_sha256"] = hex.EncodeToString(h[:])
		cpRaw, _ := json.Marshal(cp) // claves ordenadas, sin espacios: igual que canonical()
		var sigs []CertifierSig
		for _, k := range privs[:2] {
			sigs = append(sigs, CertifierSig{Signer: hex.EncodeToString(k.Public().(ed25519.PublicKey)),
				Signature: hex.EncodeToString(ed25519.Sign(k, append([]byte(domain), cpRaw...)))})
		}
		out, _ := json.Marshal(packet{Chain: chain, Checkpoint: cpRaw, Signatures: sigs})
		return out
	}
	short := func(full []byte) (chain []byte, cp map[string]any, n int64) {
		var p packet
		must(t, json.Unmarshal(full, &p))
		must(t, json.Unmarshal(p.Checkpoint, &cp))
		var ex struct {
			Epochs []json.RawMessage `json:"epochs"`
			Result struct {
				Tip    string            `json:"chain_tip"`
				Epochs []json.RawMessage `json:"epochs"`
			} `json:"result"`
		}
		must(t, json.Unmarshal(p.Chain, &ex))
		last := len(ex.Epochs) - 1
		chain, _ = json.Marshal(map[string]any{"epochs": []json.RawMessage{ex.Epochs[last]},
			"result": map[string]any{"chain_tip": ex.Result.Tip, "epochs": []json.RawMessage{ex.Result.Epochs[last]}}})
		var m struct {
			Manifest struct {
				Cap int64 `json:"credit_cap"`
			} `json:"manifest"`
		}
		must(t, json.Unmarshal(ex.Epochs[last], &m))
		return chain, cp, m.Manifest.Cap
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
	appState, _ := json.Marshal(map[string]any{"nint_policy": GenesisPolicy{Committee: members, Threshold: 2}})
	now := time.Unix(1700000000, 0).UTC()
	params := cmttypes.DefaultConsensusParams().ToProto()
	_, err = app.InitChain(&abci.RequestInitChain{ChainId: chainID, Time: now, ConsensusParams: &params, AppStateBytes: appState})
	must(t, err)
	var height int64
	var seq uint64
	settle := func(p []byte, failWith string) {
		t.Helper()
		tx, err := SignTx(context.Background(), app.TxConfig, relayer, chainID, 0, seq, &MsgSettleEpoch{Submitter: accounts[0].String(), CertifiedExport: p})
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
	c1, cp1, cap1 := short(read("epoca1.json"))
	c2, cp2, cap2 := short(read("epoca2.json"))
	p1, p2 := sign(c1, cp1), sign(c2, cp2)
	settle(p2, "does not extend") // corta y fuera de orden
	settle(p1, "")
	settle(p2, "")
	settle(p2, "does not extend") // reenvío
	if supply() != cap1+cap2 {
		t.Fatalf("supply %d, want %d", supply(), cap1+cap2)
	}
	// Una corta con dos épocas o con resumen y manifiesto desparejados no vale.
	var bad map[string]any
	must(t, json.Unmarshal(c2, &bad))
	bad["epochs"] = append(bad["epochs"].([]any), bad["epochs"].([]any)[0])
	b, _ := json.Marshal(bad)
	settle(sign(b, cp2), "checkpoint height or tip does not match export")
	if len(c2) >= len(read("epoca2.json")) {
		t.Fatalf("short packet not shorter")
	}
}
