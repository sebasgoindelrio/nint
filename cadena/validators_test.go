package settlement

import (
	"crypto/ed25519"
	"encoding/binary"
	"encoding/hex"
	"testing"
	"time"

	"cosmossdk.io/core/comet"
	abci "github.com/cometbft/cometbft/abci/types"
	cmtcrypto "github.com/cometbft/cometbft/proto/tendermint/crypto"
	sdk "github.com/cosmos/cosmos-sdk/types"
)

type fakeVal struct{ addr []byte }

func (v fakeVal) Address() []byte { return v.addr }
func (v fakeVal) Power() int64    { return ValidatorPower }

type fakeVote struct {
	v    fakeVal
	flag comet.BlockIDFlag
}

func (f fakeVote) Validator() comet.Validator        { return f.v }
func (f fakeVote) GetBlockIDFlag() comet.BlockIDFlag { return f.flag }

type fakeVotes []fakeVote

func (f fakeVotes) Len() int                 { return len(f) }
func (f fakeVotes) Get(i int) comet.VoteInfo { return f[i] }

type fakeCommit struct{ votes fakeVotes }

func (f fakeCommit) Round() int32           { return 0 }
func (f fakeCommit) Votes() comet.VoteInfos { return f.votes }

type fakeEvidence struct{ v fakeVal }

func (f fakeEvidence) Type() comet.MisbehaviorType { return comet.DuplicateVote }
func (f fakeEvidence) Validator() comet.Validator  { return f.v }
func (f fakeEvidence) Height() int64               { return 1 }
func (f fakeEvidence) Time() time.Time             { return time.Time{} }
func (f fakeEvidence) TotalVotingPower() int64     { return 40 }

type fakeEvidences []fakeEvidence

func (f fakeEvidences) Len() int                 { return len(f) }
func (f fakeEvidences) Get(i int) comet.Evidence { return f[i] }

type fakeInfo struct {
	commit fakeCommit
	ev     fakeEvidences
}

func (f fakeInfo) GetEvidence() comet.EvidenceList { return f.ev }
func (f fakeInfo) GetValidatorsHash() []byte       { return nil }
func (f fakeInfo) GetProposerAddress() []byte      { return nil }
func (f fakeInfo) GetLastCommit() comet.CommitInfo { return f.commit }

func update(pub []byte, power int64) abci.ValidatorUpdate {
	return abci.ValidatorUpdate{PubKey: cmtcrypto.PublicKey{Sum: &cmtcrypto.PublicKey_Ed25519{Ed25519: pub}}, Power: power}
}

func TestOpenValidators(t *testing.T) {
	chain := "nint-validadores-test"
	ctx, engine, _ := testEngine(t, chain)
	key := "3b6a27bcceb6a42d62a3a8d02a6f0d73653215771de243a63ac048a18b59da29"
	must(t, engine.initPolicy(ctx, GenesisPolicy{Committee: []string{key}, Threshold: 1,
		BridgeFund: 2000, LoanUnint: 1000, PhiBps: 2900, OpenValidators: true}))
	store := ctx.KVStore(engine.Store)

	// 4 validadores del génesis.
	var genesis [][]byte
	var gen []abci.ValidatorUpdate
	for i := 0; i < 4; i++ {
		p, _, _ := ed25519.GenerateKey(nil)
		genesis = append(genesis, p)
		gen = append(gen, update(p, ValidatorPower))
	}
	engine.initValidators(ctx, gen)
	if len(engine.ValidatorSet(ctx)) != 4 {
		t.Fatal("genesis validators not recorded")
	}

	// Tres nodos piden ser validadores, cada uno con su servidor (clave de consenso y prueba).
	type cand struct {
		node, pubHex string
		nodePriv     ed25519.PrivateKey
		pub          []byte
		acct         sdk.AccAddress
	}
	var cands []cand
	for i := 0; i < 3; i++ {
		np, nk, _ := ed25519.GenerateKey(nil)
		cp, ck, _ := ed25519.GenerateKey(nil)
		node, ph := hex.EncodeToString(np), hex.EncodeToString(cp)
		c := cand{node, ph, nk, cp, NodeAccount(node)}
		cands = append(cands, c)
		r := ValidatorRequest{Node: node, PubKey: ph, Pop: hex.EncodeToString(ed25519.Sign(ck, ValidatorPopMessage(ph))), Time: 1,
			Sig: hex.EncodeToString(ed25519.Sign(nk, validatorMessage(chain, node, ph, 1)))}
		if i == 0 {
			bad := r
			bad.Pop = hex.EncodeToString(ed25519.Sign(nk, ValidatorPopMessage(ph)))
			if engine.applyValidatorRequest(ctx, bad) == nil {
				t.Fatal("request without consensus key proof accepted")
			}
		}
		engine.settleValidators(ctx, 100, []byte("faro"), []ValidatorRequest{r})
	}
	if !store.Has(valCandidateKey(cands[0].pub)) || !store.Has(valCandidateKey(cands[2].pub)) {
		t.Fatal("candidates not recorded")
	}
	// Mismo nodo, segunda clave: 1 validador por cuenta.
	cp, ck, _ := ed25519.GenerateKey(nil)
	ph := hex.EncodeToString(cp)
	second := ValidatorRequest{Node: cands[0].node, PubKey: ph, Pop: hex.EncodeToString(ed25519.Sign(ck, ValidatorPopMessage(ph))), Time: 2,
		Sig: hex.EncodeToString(ed25519.Sign(cands[0].nodePriv, validatorMessage(chain, cands[0].node, ph, 2)))}
	if engine.applyValidatorRequest(ctx, second) == nil {
		t.Fatal("second validator for one account accepted")
	}

	// Ronda (época 168): el candidato 0 no cumple (sin garantía); 1 y 2 cumplen, pero con 4 activos
	// entra como mucho 1 por ronda.
	for _, c := range cands[1:] {
		setU(store, ownDepositKey(c.acct), 1000)
		store.Set(referralKey(5, c.acct), binary.BigEndian.AppendUint64(nil, ValidatorMinEpochs))
	}
	engine.endBlockValidators(ctx)
	engine.settleValidators(ctx, 168, []byte("faro"), nil)
	ups := engine.endBlockValidators(ctx)
	if len(ups) != 1 || ups[0].Power != ValidatorPower || len(engine.ValidatorSet(ctx)) != 5 {
		t.Fatalf("round admitted %v", ups)
	}
	var in, waiting cand
	for _, c := range cands[1:] {
		if store.Has(valActiveKey(c.pub)) {
			in = c
		} else {
			waiting = c
		}
	}
	if !store.Has(valCandidateKey(waiting.pub)) || !store.Has(valCandidateKey(cands[0].pub)) {
		t.Fatal("waiting candidates lost")
	}

	// Liveness: el génesis 0 no firma nunca; los demás sí. En la ventana de 24 épocas sale.
	votes := fakeVotes{}
	for i, p := range append(genesis, in.pub) {
		flag := comet.BlockIDFlagCommit
		if i == 0 {
			flag = comet.BlockIDFlagAbsent
		}
		votes = append(votes, fakeVote{fakeVal{consensusAddress(p)}, flag})
	}
	bctx := ctx.WithCometInfo(fakeInfo{commit: fakeCommit{votes}})
	for i := 0; i < 10; i++ {
		engine.beginBlockValidators(bctx)
	}
	engine.settleValidators(ctx, 191, []byte("faro"), nil)
	if len(engine.endBlockValidators(ctx)) != 0 {
		t.Fatal("removed before the window closed")
	}
	engine.settleValidators(ctx, 192, []byte("faro"), nil)
	ups = engine.endBlockValidators(ctx)
	if len(ups) != 1 || ups[0].Power != 0 || store.Has(valActiveKey(genesis[0])) || !store.Has(valActiveKey(in.pub)) {
		t.Fatalf("liveness exit %v", ups)
	}

	// Doble firma: multa (toda la garantía), fuera y su clave no vuelve.
	engine.beginBlockValidators(ctx.WithCometInfo(fakeInfo{ev: fakeEvidences{{fakeVal{consensusAddress(in.pub)}}}}))
	ups = engine.endBlockValidators(ctx)
	if len(ups) != 1 || ups[0].Power != 0 || engine.OwnDeposit(ctx, in.acct) != 0 || !store.Has(valBannedKey(in.pub)) {
		t.Fatalf("double sign: %v own %d", ups, engine.OwnDeposit(ctx, in.acct))
	}

	// Salida voluntaria de un candidato y dejar de cumplir la garantía.
	leave := ValidatorRequest{Node: cands[0].node, Time: 3, Sig: hex.EncodeToString(ed25519.Sign(cands[0].nodePriv, validatorMessage(chain, cands[0].node, "", 3)))}
	must(t, engine.applyValidatorRequest(ctx, leave))
	if store.Has(valCandidateKey(cands[0].pub)) {
		t.Fatal("candidate did not leave")
	}
	engine.settleValidators(ctx, 336, []byte("faro2"), nil)
	if ups = engine.endBlockValidators(ctx); len(ups) != 1 || !store.Has(valActiveKey(waiting.pub)) {
		t.Fatalf("second round %v", ups)
	}
	setU(store, ownDepositKey(waiting.acct), 999)
	engine.settleValidators(ctx, 337, []byte("faro2"), nil)
	if ups = engine.endBlockValidators(ctx); len(ups) != 1 || ups[0].Power != 0 {
		t.Fatalf("validator without full deposit stayed %v", ups)
	}

	// Nunca se queda la red sin validadores.
	for _, p := range activeValidators(store) {
		removeActive(store, p)
	}
	if len(activeValidators(store)) != 1 {
		t.Fatal("validator set emptied")
	}
}

// Sin open_validators (piloto) no se apunta nada.
func TestValidatorsOffWithoutPolicy(t *testing.T) {
	ctx, engine, _ := testEngine(t, "nint-validadores-off")
	p, _, _ := ed25519.GenerateKey(nil)
	engine.initValidators(ctx, []abci.ValidatorUpdate{update(p, 10)})
	engine.settleValidators(ctx, 168, []byte("x"), nil)
	if len(engine.ValidatorSet(ctx)) != 0 || engine.endBlockValidators(ctx) != nil {
		t.Fatal("validators active without policy")
	}
}

// Entrar y salir en el mismo bloque no manda a CometBFT una baja de una clave que no conoce.
func TestValidatorInAndOutSameBlock(t *testing.T) {
	ctx, engine, _ := testEngine(t, "nint-validadores-mismo-bloque")
	store := ctx.KVStore(engine.Store)
	p, _, _ := ed25519.GenerateKey(nil)
	queueUpdate(store, p, ValidatorPower)
	queueUpdate(store, p, 0)
	if ups := engine.endBlockValidators(ctx); len(ups) != 0 {
		t.Fatalf("updates %v", ups)
	}
}
