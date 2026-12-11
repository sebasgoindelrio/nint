package settlement

// Validadores abiertos después del génesis (RED-DEFINITIVA.md, decidido el 11 dic 2026).
//
// Solo con policy.open_validators. Sin voto ni veto: la cadena comprueba reglas objetivas.
//   - Petición: el nodo la firma con su clave y llega en la época ("validator_requests"), con la
//     prueba de que su servidor tiene la clave de consenso (firma de esa clave, `nintred identidad`).
//   - Requisitos: garantía propia completa (≥ L, sin depósito de arranque vivo), ValidatorMinEpochs
//     épocas cobradas y como máximo 1 validador por cuenta de cobro.
//   - Poder igual (ValidatorPower) y tope de ValidatorCap. Cada ValidatorRoundEpochs épocas se
//     sortean con el faro las plazas libres entre los candidatos que cumplen. Por ronda entra como
//     mucho la mitad (menos uno) del poder actual: así nadie puede meter de golpe más de 1/3 de
//     validadores que no firman y parar la red.
//   - Salida: más de la mitad de los bloques sin firmar en ValidatorWindowEpochs épocas; dejar de
//     cumplir la garantía; petición propia; o firmar dos bloques a la misma altura (multa de
//     29 × L sobre la garantía, es decir, toda, y su clave de consenso no vuelve a entrar).
//   - Los validadores del génesis no pasan los requisitos al principio, pero sí las reglas de salida.
// Los cambios se entregan a CometBFT al final del bloque (se aplican dos bloques después).

import (
	"bytes"
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"sort"

	"cosmossdk.io/core/comet"
	storetypes "cosmossdk.io/store/types"
	abci "github.com/cometbft/cometbft/abci/types"
	cmtcrypto "github.com/cometbft/cometbft/proto/tendermint/crypto"
	sdk "github.com/cosmos/cosmos-sdk/types"
)

const (
	ValidatorPower        = 10
	ValidatorCap          = 100
	ValidatorRoundEpochs  = 168
	ValidatorMinEpochs    = 168
	ValidatorWindowEpochs = 24
	DoubleSignFineFactor  = 29
)

// Prefijos: {60}+pub consenso -> validatorRecord (activos); {61}+dirección CometBFT -> pub;
// {62}+pub -> validatorRecord (candidatos); {63}+cuenta -> pub (1 por cuenta); {64}+pub -> faltas
// (sin firma, bloques vistos, época de inicio de la ventana); {65} -> cambios pendientes;
// {66}+pub -> clave expulsada por doble firma; {67}+cuenta -> hora de la última petición.
func valActiveKey(pub []byte) []byte    { return append([]byte{60}, pub...) }
func valAddrKey(addr []byte) []byte     { return append([]byte{61}, addr...) }
func valCandidateKey(pub []byte) []byte { return append([]byte{62}, pub...) }
func valAccountKey(a sdk.AccAddress) []byte {
	return append([]byte{63}, a...)
}
func valMissKey(pub []byte) []byte   { return append([]byte{64}, pub...) }
func valBannedKey(pub []byte) []byte { return append([]byte{66}, pub...) }
func valTimeKey(a sdk.AccAddress) []byte {
	return append([]byte{67}, a...)
}

var valPendingKey = []byte{65}

type validatorRecord struct {
	Account string `json:"account,omitempty"` // bech32; vacío en los del génesis
	Node    string `json:"node,omitempty"`
	Genesis bool   `json:"genesis,omitempty"`
}

// ValidatorRequest: PubKey vacía = el nodo deja de ser validador (o candidato).
type ValidatorRequest struct {
	Node   string `json:"node"`
	PubKey string `json:"pub_key"` // ed25519 de consenso, hex
	Pop    string `json:"pop"`     // firma de la clave de consenso sobre ValidatorPopMessage(pub)
	Time   uint64 `json:"time"`
	Sig    string `json:"sig"` // firma de la clave del nodo sobre validatorMessage
}

func validatorMessage(chainID, node, pub string, t uint64) []byte {
	return []byte(fmt.Sprintf("NINT:VALIDADOR:1\x00%s\x00%s\x00%s\x00%d", chainID, node, pub, t))
}

// ValidatorPopMessage es lo que firma el servidor validador con su clave de consenso.
func ValidatorPopMessage(pubHex string) []byte { return []byte("NINT:VALIDADOR-POP:1\x00" + pubHex) }

func consensusAddress(pub []byte) []byte { h := sha256.Sum256(pub); return h[:20] }

func getRecord(store storetypes.KVStore, k []byte) (validatorRecord, bool) {
	raw := store.Get(k)
	if raw == nil {
		return validatorRecord{}, false
	}
	var r validatorRecord
	if json.Unmarshal(raw, &r) != nil {
		return validatorRecord{}, false
	}
	return r, true
}

func setRecord(store storetypes.KVStore, k []byte, r validatorRecord) {
	raw, _ := json.Marshal(r)
	store.Set(k, raw)
}

func (e Engine) openValidators(ctx sdk.Context) bool { return e.policy(ctx).OpenValidators }

// queueUpdate apunta un cambio de poder para el final del bloque (el último para una clave gana).
func queueUpdate(store storetypes.KVStore, pub []byte, power int64) {
	pending := map[string]int64{}
	if raw := store.Get(valPendingKey); raw != nil {
		_ = json.Unmarshal(raw, &pending)
	}
	k := hex.EncodeToString(pub)
	if old, ok := pending[k]; ok && old > 0 && power == 0 {
		// Entró en este mismo bloque: CometBFT aún no la conoce y quitarla daría error y pararía la red.
		delete(pending, k)
	} else {
		pending[k] = power
	}
	raw, _ := json.Marshal(pending)
	store.Set(valPendingKey, raw)
}

func activeValidators(store storetypes.KVStore) [][]byte {
	var out [][]byte
	it := storetypes.KVStorePrefixIterator(store, []byte{60})
	defer it.Close()
	for ; it.Valid(); it.Next() {
		out = append(out, append([]byte{}, it.Key()[1:]...))
	}
	return out
}

func addActive(store storetypes.KVStore, pub []byte, r validatorRecord, epoch uint64) {
	setRecord(store, valActiveKey(pub), r)
	store.Set(valAddrKey(consensusAddress(pub)), pub)
	store.Set(valMissKey(pub), make16(0, 0, epoch))
}

func make16(missed, seen, start uint64) []byte {
	b := binary.BigEndian.AppendUint64(nil, missed)
	b = binary.BigEndian.AppendUint64(b, seen)
	return binary.BigEndian.AppendUint64(b, start)
}

func getMiss(store storetypes.KVStore, pub []byte) (missed, seen, start uint64) {
	v := store.Get(valMissKey(pub))
	if len(v) != 24 {
		return 0, 0, 0
	}
	return binary.BigEndian.Uint64(v), binary.BigEndian.Uint64(v[8:]), binary.BigEndian.Uint64(v[16:])
}

// removeActive saca a un validador si no deja la red sin ninguno. Devuelve si salió.
func removeActive(store storetypes.KVStore, pub []byte) bool {
	r, ok := getRecord(store, valActiveKey(pub))
	if !ok || len(activeValidators(store)) <= 1 {
		return false
	}
	store.Delete(valActiveKey(pub))
	store.Delete(valMissKey(pub))
	if r.Account != "" {
		if acct, err := sdk.AccAddressFromBech32(r.Account); err == nil {
			store.Delete(valAccountKey(acct))
		}
	}
	queueUpdate(store, pub, 0)
	return true
}

// initValidators guarda los validadores del génesis (exentos de requisitos al principio).
func (e Engine) initValidators(ctx sdk.Context, vals []abci.ValidatorUpdate) {
	if !e.openValidators(ctx) {
		return
	}
	store := ctx.KVStore(e.Store)
	for _, v := range vals {
		if pub := v.PubKey.GetEd25519(); len(pub) == ed25519.PublicKeySize && v.Power > 0 {
			addActive(store, pub, validatorRecord{Genesis: true}, 0)
		}
	}
}

// applyValidatorRequest registra una candidatura (o una salida voluntaria). Los requisitos de
// garantía y épocas se miran en el sorteo, así una candidatura temprana espera a cumplirlos.
func (e Engine) applyValidatorRequest(ctx sdk.Context, r ValidatorRequest) error {
	if r.Time == 0 || !verifyNodeSig(r.Node, validatorMessage(ctx.ChainID(), r.Node, r.PubKey, r.Time), r.Sig) {
		return errors.New("bad validator request")
	}
	acct := e.rewardAccount(ctx, r.Node)
	if len(acct) == 0 {
		return errors.New("unknown node")
	}
	store := ctx.KVStore(e.Store)
	if old := store.Get(valTimeKey(acct)); len(old) == 8 && binary.BigEndian.Uint64(old) >= r.Time {
		return errors.New("older validator request")
	}
	if prev := store.Get(valAccountKey(acct)); prev != nil {
		if r.PubKey == "" {
			store.Delete(valCandidateKey(prev))
			if store.Has(valActiveKey(prev)) {
				removeActive(store, prev)
			}
			store.Delete(valAccountKey(acct))
			store.Set(valTimeKey(acct), binary.BigEndian.AppendUint64(nil, r.Time))
			return nil
		}
		return errors.New("account already has a validator")
	}
	if r.PubKey == "" {
		return errors.New("nothing to leave")
	}
	pub, err := hex.DecodeString(r.PubKey)
	pop, err2 := hex.DecodeString(r.Pop)
	if err != nil || err2 != nil || len(pub) != ed25519.PublicKeySize || hex.EncodeToString(pub) != r.PubKey ||
		!ed25519.Verify(pub, ValidatorPopMessage(r.PubKey), pop) {
		return errors.New("bad consensus key")
	}
	if store.Has(valBannedKey(pub)) || store.Has(valActiveKey(pub)) || store.Has(valCandidateKey(pub)) {
		return errors.New("consensus key not available")
	}
	setRecord(store, valCandidateKey(pub), validatorRecord{Account: acct.String(), Node: r.Node})
	store.Set(valAccountKey(acct), pub)
	store.Set(valTimeKey(acct), binary.BigEndian.AppendUint64(nil, r.Time))
	return nil
}

func (e Engine) qualifies(ctx sdk.Context, account string) bool {
	acct, err := sdk.AccAddressFromBech32(account)
	if err != nil {
		return false
	}
	store := ctx.KVStore(e.Store)
	if _, live := getLoan(store, acct); live {
		return false
	}
	need := e.policy(ctx).LoanUnint
	return need > 0 && getU(store, ownDepositKey(acct)) >= uint64(need) && completed(store, acct) >= ValidatorMinEpochs
}

// settleValidators va al liquidar cada época: ventana de faltas, garantía de los activos y,
// cada ValidatorRoundEpochs épocas, el sorteo de plazas.
func (e Engine) settleValidators(ctx sdk.Context, epoch uint64, seed []byte, requests []ValidatorRequest) {
	if !e.openValidators(ctx) {
		return
	}
	for _, r := range requests {
		one, keep := ctx.CacheContext()
		if e.applyValidatorRequest(one, r) == nil {
			keep()
			ctx.EventManager().EmitEvent(sdk.NewEvent("nint_validator_request",
				sdk.NewAttribute("node", r.Node), sdk.NewAttribute("pub_key", r.PubKey)))
		}
	}
	store := ctx.KVStore(e.Store)
	for _, pub := range activeValidators(store) {
		rec, _ := getRecord(store, valActiveKey(pub))
		missed, seen, start := getMiss(store, pub)
		out := false
		if epoch >= start+ValidatorWindowEpochs {
			out = seen > 0 && missed*2 > seen
			store.Set(valMissKey(pub), make16(0, 0, epoch))
		}
		if !rec.Genesis && !e.qualifies(ctx, rec.Account) {
			out = true
		}
		if out && removeActive(store, pub) {
			ctx.EventManager().EmitEvent(sdk.NewEvent("nint_validator_out", sdk.NewAttribute("pub_key", hex.EncodeToString(pub))))
		}
	}
	if epoch%ValidatorRoundEpochs != 0 {
		return
	}
	type cand struct {
		pub  []byte
		rec  validatorRecord
		rank [32]byte
	}
	var cands []cand
	it := storetypes.KVStorePrefixIterator(store, []byte{62})
	for ; it.Valid(); it.Next() {
		var rec validatorRecord
		if json.Unmarshal(it.Value(), &rec) != nil {
			continue
		}
		pub := append([]byte{}, it.Key()[1:]...)
		cands = append(cands, cand{pub, rec, sha256.Sum256(append(append([]byte("NINT-VALIDADOR-SORTEO-1\x00"), seed...), pub...))})
	}
	it.Close()
	sort.Slice(cands, func(i, j int) bool { return bytes.Compare(cands[i].rank[:], cands[j].rank[:]) < 0 })
	current := len(activeValidators(store))
	free := min(ValidatorCap-current, max(1, (current-1)/2))
	for _, c := range cands {
		if free <= 0 {
			break
		}
		if !e.qualifies(ctx, c.rec.Account) {
			continue
		}
		store.Delete(valCandidateKey(c.pub))
		addActive(store, c.pub, c.rec, epoch)
		queueUpdate(store, c.pub, ValidatorPower)
		free--
		ctx.EventManager().EmitEvent(sdk.NewEvent("nint_validator_in",
			sdk.NewAttribute("node", c.rec.Node), sdk.NewAttribute("pub_key", hex.EncodeToString(c.pub))))
	}
}

// beginBlockValidators cuenta firmas del bloque anterior y castiga la doble firma.
func (e Engine) beginBlockValidators(ctx sdk.Context) {
	info := ctx.CometInfo()
	if info == nil || !e.openValidators(ctx) {
		return
	}
	store := ctx.KVStore(e.Store)
	if c := info.GetLastCommit(); c != nil && c.Votes() != nil {
		votes := c.Votes()
		for i := 0; i < votes.Len(); i++ {
			v := votes.Get(i)
			pub := store.Get(valAddrKey(v.Validator().Address()))
			if pub == nil || !store.Has(valActiveKey(pub)) {
				continue
			}
			missed, seen, start := getMiss(store, pub)
			if v.GetBlockIDFlag() != comet.BlockIDFlagCommit {
				missed++
			}
			store.Set(valMissKey(pub), make16(missed, seen+1, start))
		}
	}
	if ev := info.GetEvidence(); ev != nil {
		for i := 0; i < ev.Len(); i++ {
			m := ev.Get(i)
			if m.Type() != comet.DuplicateVote {
				continue
			}
			pub := store.Get(valAddrKey(m.Validator().Address()))
			if pub == nil || store.Has(valBannedKey(pub)) {
				continue
			}
			store.Set(valBannedKey(pub), []byte{1})
			if rec, ok := getRecord(store, valActiveKey(pub)); ok && rec.Account != "" {
				if acct, err := sdk.AccAddressFromBech32(rec.Account); err == nil {
					applyFine(store, acct, uint64(DoubleSignFineFactor*max(e.policy(ctx).LoanUnint, 0)))
				}
			}
			removeActive(store, pub)
			ctx.EventManager().EmitEvent(sdk.NewEvent("nint_validator_double_sign", sdk.NewAttribute("pub_key", hex.EncodeToString(pub))))
		}
	}
}

// endBlockValidators entrega a CometBFT los cambios apuntados en el bloque.
func (e Engine) endBlockValidators(ctx sdk.Context) []abci.ValidatorUpdate {
	store := ctx.KVStore(e.Store)
	raw := store.Get(valPendingKey)
	if raw == nil {
		return nil
	}
	store.Delete(valPendingKey)
	pending := map[string]int64{}
	if json.Unmarshal(raw, &pending) != nil {
		return nil
	}
	keys := make([]string, 0, len(pending))
	for k := range pending {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	out := make([]abci.ValidatorUpdate, 0, len(keys))
	for _, k := range keys {
		pub, _ := hex.DecodeString(k)
		out = append(out, abci.ValidatorUpdate{PubKey: cmtcrypto.PublicKey{Sum: &cmtcrypto.PublicKey_Ed25519{Ed25519: pub}}, Power: pending[k]})
	}
	return out
}

// ValidatorSet (consulta): validadores activos con su cuenta.
func (e Engine) ValidatorSet(ctx sdk.Context) map[string]validatorRecord {
	store := ctx.KVStore(e.Store)
	out := map[string]validatorRecord{}
	for _, pub := range activeValidators(store) {
		r, _ := getRecord(store, valActiveKey(pub))
		out[hex.EncodeToString(pub)] = r
	}
	return out
}
