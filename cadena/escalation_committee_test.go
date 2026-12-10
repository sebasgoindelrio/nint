package settlement

import (
	"crypto/ed25519"
	"encoding/hex"
	"testing"

	storetypes "cosmossdk.io/store/types"
	"github.com/cosmos/cosmos-sdk/testutil"
	sdk "github.com/cosmos/cosmos-sdk/types"
)

// Con más de 63 elegibles vota un comité de 63 asientos sorteado con el faro de una época liquidada.
// Solo votan quienes sacaron asiento, cada uno con sus asientos; el sorteo cambia en cada intento
// y los pesos quedan fijados en la primera decisión.
func TestEscalationCommitteeOf63Seats(t *testing.T) {
	keys := storetypes.NewKVStoreKeys(module)
	ctx := testutil.DefaultContextWithKeys(keys, nil, nil).WithChainID("nint-comite-test")
	store := ctx.KVStore(keys[module])
	accounts := map[string]sdk.AccAddress{}
	privs := map[string]ed25519.PrivateKey{}
	byAccount := map[string]string{}
	for i := 0; i < 100; i++ {
		seed := make([]byte, 32)
		seed[0], seed[1] = byte(i), 7
		priv := ed25519.NewKeyFromSeed(seed)
		node := hex.EncodeToString(priv.Public().(ed25519.PublicKey))
		accounts[node], privs[node] = NodeAccount(node), priv
		byAccount[string(NodeAccount(node))] = node
		setU(store, ownDepositKey(accounts[node]), uint64(100+i*10))
	}
	engine := Engine{Store: keys[module], Accounts: accounts}
	producer := ""
	for n := range accounts {
		producer = n
		break
	}
	vote := func(node, receipt string, accept bool) EscalationVote {
		return EscalationVote{Node: node, Accept: accept, Digest: "d",
			Sig: hex.EncodeToString(ed25519.Sign(privs[node], escalationVoteMessage(ctx.ChainID(), receipt, accept, "d")))}
	}
	d := EscalationDecision{Receipt: "r9", Producer: producer, Attempt: 1, FaroEpoch: 12, Outcome: "pending"}
	if _, _, err := engine.tally(ctx, d); err == nil {
		t.Fatal("committee drawn without a beacon")
	}
	storeFaro(store, 12, []byte("salida-del-vdf-de-la-epoca-12"))
	weights, total := engine.snapshot(ctx, "r9", accounts[producer])
	if len(weights) != 99 {
		t.Fatalf("eligible %d", len(weights))
	}
	seats := drawSeats(store.Get(faroKey(12)), "r9", 1, weights, total)
	sum := 0
	for _, n := range seats {
		sum += n
	}
	if sum != 63 || len(seats) < 3 {
		t.Fatalf("seats %d holders %d", sum, len(seats))
	}
	if other := drawSeats(store.Get(faroKey(12)), "r9", 2, weights, total); len(other) == len(seats) && func() bool {
		for a, n := range seats {
			if other[a] != n {
				return false
			}
		}
		return true
	}() {
		t.Fatal("same committee in two attempts")
	}
	// Todos los asientos aceptan -> válido. Un voto sin asiento tumba la época.
	for a := range seats {
		d.Votes = append(d.Votes, vote(byAccount[a], "r9", true))
	}
	d.Outcome = "valid"
	if got, _, err := engine.tally(ctx, d); err != nil || got != "valid" {
		t.Fatalf("committee tally %q %v", got, err)
	}
	// Votos de quien no tiene asiento, todos en contra: no cuentan y sigue siendo válido.
	for a, n := range byAccount {
		if seats[a] == 0 && n != producer {
			d.Votes = append(d.Votes, vote(n, "r9", false))
		}
	}
	if got, votes, err := engine.tally(ctx, d); err != nil || got != "valid" || len(votes) != len(seats) {
		t.Fatalf("votes without seat counted: %q %d %v", got, len(votes), err)
	}
	// Los pesos quedan fijados: cambiar depósitos después no cambia el sorteo de r9.
	for _, a := range accounts {
		setU(store, ownDepositKey(a), 1)
	}
	if w, _ := engine.snapshot(ctx, "r9", accounts[producer]); len(w) != 99 || w[string(accounts[byAccount[sortedKeys(weights)[0]]])] != weights[sortedKeys(weights)[0]] {
		t.Fatal("snapshot changed")
	}
}
