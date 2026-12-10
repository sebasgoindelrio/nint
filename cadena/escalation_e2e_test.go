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
	cmtproto "github.com/cometbft/cometbft/proto/tendermint/types"
	cmttypes "github.com/cometbft/cometbft/types"
	dbm "github.com/cosmos/cosmos-db"
	"github.com/cosmos/cosmos-sdk/crypto/keys/secp256k1"
	sdk "github.com/cosmos/cosmos-sdk/types"
)

// Escalada de principio a fin con épocas firmadas por el preparador en Python (ensayo_escalada.py):
// la época 1 abre la escalada de una respuesta en disputa; la 2 trae los votos firmados, la cadena
// los recuenta con sus propios pesos, acepta el resultado "válido", paga lo certificado y cobra
// X_v = r_e a quien rechazó un recibo válido.
func TestEscalationEndToEndWithSignedPythonEpochs(t *testing.T) {
	read := func(name string) []byte {
		b, err := os.ReadFile("testdata/escalada-e2e/" + name)
		must(t, err)
		return b
	}
	var want struct {
		ChainID string            `json:"chain_id"`
		Network string            `json:"network"`
		U       int64             `json:"u"`
		Pesos   map[string]uint64 `json:"pesos"`
		Nodos   map[string]string `json:"nodos"`
		Credits map[string]int64  `json:"creditos_2"`
		Lab     string            `json:"lab"`
		Caja    string            `json:"caja_lab_1"`
	}
	must(t, json.Unmarshal(read("esperado.json"), &want))
	committee, members := []ed25519.PublicKey{}, []string{}
	for _, line := range strings.Fields(string(read("comite.txt"))) {
		b, err := hex.DecodeString(line)
		must(t, err)
		committee, members = append(committee, b), append(members, line)
	}
	db := dbm.NewMemDB()
	t.Cleanup(func() { _ = db.Close() })
	relayer := secp256k1.GenPrivKey()
	accounts := []sdk.AccAddress{sdk.AccAddress(relayer.PubKey().Address())}
	app, err := NewDevnetApp(db, want.ChainID, want.Network, committee, 2, Head{Height: 0, Tip: "genesis"},
		map[string]sdk.AccAddress{}, accounts)
	must(t, err)
	appState, err := json.Marshal(map[string]any{"nint_policy": GenesisPolicy{Committee: members, Threshold: 2}})
	must(t, err)
	now := time.Unix(1700000000, 0).UTC()
	params := cmttypes.DefaultConsensusParams().ToProto()
	_, err = app.InitChain(&abci.RequestInitChain{ChainId: want.ChainID, Time: now, ConsensusParams: &params, AppStateBytes: appState})
	must(t, err)
	// Depósitos propios de los votantes (con sus monedas bloqueadas en el módulo).
	ctx := app.NewUncachedContext(false, cmtproto.Header{ChainID: want.ChainID})
	var total int64
	for c, w := range want.Pesos {
		a, err := hex.DecodeString(c)
		must(t, err)
		setU(ctx.KVStore(app.Engine.Store), ownDepositKey(sdk.AccAddress(a)), w)
		total += int64(w)
	}
	must(t, app.Bank.MintCoins(ctx, module, sdk.NewCoins(sdk.NewInt64Coin(Denom, total))))

	var height int64
	var seq uint64
	settle := func(packet []byte) {
		t.Helper()
		tx, err := SignTx(context.Background(), app.TxConfig, relayer, want.ChainID, 0, seq, &MsgSettleEpoch{Submitter: accounts[0].String(), CertifiedExport: packet})
		must(t, err)
		seq++
		height++
		res, err := app.FinalizeBlock(&abci.RequestFinalizeBlock{Height: height, Time: now.Add(time.Duration(height) * time.Second), Txs: [][]byte{tx}})
		must(t, err)
		_, err = app.Commit()
		must(t, err)
		if r := res.TxResults[0]; r.Code != 0 {
			t.Fatalf("block %d rejected: %s", height, r.Log)
		}
	}
	settle(read("epoca1.json"))
	// El laboratorio paga 100 USDC a la caja del trabajo (la misma dirección que calcula Python).
	if TaskEscrow("lab-1", want.Lab).String() != want.Caja {
		t.Fatalf("escrow address differs: go %s python %s", TaskEscrow("lab-1", want.Lab), want.Caja)
	}
	pc := app.NewUncachedContext(false, cmtproto.Header{ChainID: want.ChainID})
	usdc := sdk.NewCoins(sdk.NewInt64Coin("ibc/USDC", 100_000_000))
	must(t, app.Bank.MintCoins(pc, module, usdc))
	must(t, app.Bank.SendCoinsFromModuleToAccount(pc, module, TaskEscrow("lab-1", want.Lab), usdc))
	settle(read("epoca2.json"))
	q, err := app.CreateQueryContext(height, false)
	must(t, err)
	for node, credit := range want.Credits {
		if got := app.Bank.GetBalance(q, NodeAccount(node), Denom).Amount.Int64(); got != credit {
			t.Fatalf("node %s paid %d, want %d", node[:8], got, credit)
		}
	}
	if len(want.Credits) != 4 || want.Credits[want.Nodos["P"]] != want.U || want.Credits[want.Nodos["D"]] != 0 {
		t.Fatalf("certified credits unexpected: %v", want.Credits)
	}
	d := NodeAccount(want.Nodos["D"])
	if got := app.Engine.OwnDeposit(q, d); got != uint64(1e12)-uint64(want.U) {
		t.Fatalf("D own deposit %d, want %d (X_v = r_e)", got, uint64(1e12)-uint64(want.U))
	}
	var credited int64
	for _, c := range want.Credits {
		credited += c
	}
	if s := app.Bank.GetSupply(q, Denom).Amount.Int64(); s != total+credited-want.U {
		t.Fatalf("supply %d, want %d", s, total+credited-want.U)
	}
	// Pago del cliente: 80 USDC al nodo A (único que hizo el trabajo) y 20 a la tesorería sin clave.
	if a := app.Bank.GetBalance(q, NodeAccount(want.Nodos["A"]), "ibc/USDC").Amount.Int64(); a != 80_000_000 ||
		app.Bank.GetBalance(q, TreasuryAddress(), "ibc/USDC").Amount.Int64() != 20_000_000 || app.Engine.TaskStatus(q, "lab-1") != "done" {
		t.Fatalf("client payment: A %d treasury %d status %s", a, app.Bank.GetBalance(q, TreasuryAddress(), "ibc/USDC").Amount.Int64(), app.Engine.TaskStatus(q, "lab-1"))
	}
	// Tesorería: la propuesta de la época 1 y los 4 votos de la época 2 están en la cadena; al acabar
	// la semana se aprueba (3 de 4 por peso) y tras la espera se paga desde la cuenta sin clave.
	if st, ok := app.Engine.Proposal(q, "auditoria-1"); !ok || st != "voting" {
		t.Fatalf("treasury proposal %q %v", st, ok)
	}
	c := app.NewUncachedContext(false, cmtproto.Header{ChainID: want.ChainID})
	treasury := sdk.NewCoins(sdk.NewInt64Coin(Denom, 7_000_000)) // saldo de la tesorería (cuenta sin clave)
	must(t, app.Bank.MintCoins(c, module, treasury))
	must(t, app.Bank.SendCoinsFromModuleToAccount(c, module, TreasuryAddress(), treasury))
	must(t, app.Engine.advanceTreasury(c, 1+VotingEpochs))
	must(t, app.Engine.advanceTreasury(c, 1+VotingEpochs+TimelockEpochs))
	to := sdk.MustAccAddressFromBech32("cosmos1qypqxpq9qcrsszg2pvxq6rs0zqg3yyc5lzv7xu")
	if st, _ := app.Engine.Proposal(c, "auditoria-1"); st != "paid" || app.Bank.GetBalance(c, to, Denom).Amount.Int64() != 5_000_000 {
		t.Fatalf("treasury payout: %s %d", st, app.Bank.GetBalance(c, to, Denom).Amount.Int64())
	}
}
