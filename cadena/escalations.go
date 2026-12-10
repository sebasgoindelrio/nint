package settlement

// Escaladas en cadena (NINT_Verificacion v0.4.1 regla 8, multas de la 9a).
//
// El muestreo y la re-ejecución ocurren fuera de la cadena; lo que la cadena hace aquí es lo que
// no puede quedar en manos del comité:
//   - Pedido: un nodo con depósito propio firma el pedido sobre un recibo; la cadena cobra la
//     fianza = min(N_elig, 63) x r_e de su saldo libre y la guarda en el módulo.
//   - Decisión: llegan los votos firmados por cada nodo (digest_voto incluido en lo firmado). La
//     cadena ignora los votos con firma falsa, sin derecho a voto o sin asiento, descarta los dos
//     votos de quien votó dos cosas distintas, pesa con
//     el peso de voto (depósito propio + préstamos del génesis no devueltos) de todos los
//     elegibles salvo el productor, y recalcula: quórum >= 1/2 del peso, ganador >= 2/3 del peso
//     que votó, al menos 3 votantes. Si el resultado que trae la época no es el que sale, la época
//     entera se rechaza.
//   - Consecuencias: recibo falso -> fianza devuelta; válido o anulado (3 intentos sin ganador)
//     -> fianza destruida y cada voto que rechazó paga X_v = r_e; recibo perdido -> devuelta.
//     La multa del productor (29 x r_e o r_e, Verificación v0.4.3) y los pagos de los votos correctos siguen llegando
//     en fines/credits, como hasta ahora.
//
// Comité: con más de 63 elegibles votan 63 asientos sorteados en cada intento, con reemplazo y por
// peso, x_j = H("NINT-COMITE-1", faro, recibo, intento, j) mod D_v. El faro es el de una época ya
// liquidada (la cadena lo guarda al liquidar, desde la salida del VDF certificada).
// Instantánea: el peso de cada votante se fija la primera vez que la cadena ve una decisión del
// recibo y no cambia en los intentos siguientes.

import (
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"errors"
	"fmt"
	"math/big"
	"sort"

	storetypes "cosmossdk.io/store/types"
	sdk "github.com/cosmos/cosmos-sdk/types"
)

const (
	escalationRequestDomain = "NINT:ESCALADA-PEDIDO:1\x00"
	escalationVoteDomain    = "NINT:ESCALADA-VOTO:1\x00"
	MaxAllNodesVoters       = 63
	MaxEscalationAttempts   = 3
)

func escrowKey(receipt string) []byte   { return append([]byte{23}, []byte(receipt)...) }
func faroKey(epoch uint64) []byte       { return binary.BigEndian.AppendUint64([]byte{24}, epoch) }
func snapshotKey(receipt string) []byte { return append([]byte{25}, []byte(receipt)...) }

// storeFaro guarda el faro de una época liquidada: SHA-256("NINT-FARO-2\0" || salida del VDF).
func storeFaro(store storetypes.KVStore, epoch uint64, vdfOutput []byte) {
	h := sha256.Sum256(append([]byte("NINT-FARO-2\x00"), vdfOutput...))
	store.Set(faroKey(epoch), h[:])
}

// snapshot devuelve los pesos de voto fijados para un recibo (los fija la primera vez).
func (e Engine) snapshot(ctx sdk.Context, receipt string, producer sdk.AccAddress) (map[string]uint64, uint64) {
	store := ctx.KVStore(e.Store)
	weights := map[string]uint64{}
	var total uint64
	if raw := store.Get(snapshotKey(receipt)); raw != nil {
		for len(raw) >= 9 {
			n := int(raw[0])
			if len(raw) < 1+n+8 {
				break
			}
			w := binary.BigEndian.Uint64(raw[1+n : 9+n])
			weights[string(raw[1:1+n])] = w
			total += w
			raw = raw[9+n:]
		}
		return weights, total
	}
	weights, total = e.voters(ctx, producer)
	var buf []byte
	for _, a := range sortedKeys(weights) {
		buf = append(append(append(buf, byte(len(a))), a...), binary.BigEndian.AppendUint64(nil, weights[a])...)
	}
	store.Set(snapshotKey(receipt), buf)
	return weights, total
}

func sortedKeys(m map[string]uint64) []string {
	keys := make([]string, 0, len(m))
	for k := range m {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	return keys
}

// drawSeats sortea los 63 asientos de un intento: cuenta -> asientos.
func drawSeats(faro []byte, receipt string, attempt int, weights map[string]uint64, total uint64) map[string]int {
	accts := sortedKeys(weights)
	seats := map[string]int{}
	D := new(big.Int).SetUint64(total)
	for j := 0; j < MaxAllNodesVoters; j++ {
		msg := append([]byte("NINT-COMITE-1\x00"), faro...)
		msg = append(append(msg, 0), receipt...)
		msg = binary.BigEndian.AppendUint64(append(msg, 0), uint64(attempt))
		msg = binary.BigEndian.AppendUint64(msg, uint64(j))
		h := sha256.Sum256(msg)
		x := new(big.Int).Mod(new(big.Int).SetBytes(h[:]), D).Uint64()
		for _, a := range accts {
			if x < weights[a] {
				seats[a]++
				break
			}
			x -= weights[a]
		}
	}
	return seats
}

type EscalationRequest struct {
	Receipt string `json:"receipt"`
	Node    string `json:"node"`
	RE      int64  `json:"r_e"`
	Sig     string `json:"sig"`
}

type EscalationVote struct {
	Node   string `json:"node"`
	Accept bool   `json:"accept"`
	Digest string `json:"digest"`
	Sig    string `json:"sig"`
}

type EscalationDecision struct {
	Receipt   string           `json:"receipt"`
	Producer  string           `json:"producer"`
	Attempt   int              `json:"attempt"`
	FaroEpoch uint64           `json:"faro_epoch"` // solo con comité de 63 asientos
	RE        int64            `json:"r_e"`        // r_e del recibo (el del pedido manda si hubo fianza)
	Votes     []EscalationVote `json:"votes"`
	Outcome   string           `json:"outcome"` // valid | false | annulled | lost
}

func escalationRequestMessage(chainID, receipt string, rE int64) []byte {
	return []byte(fmt.Sprintf("%s%s\x00%s\x00%d", escalationRequestDomain, chainID, receipt, rE))
}

func escalationVoteMessage(chainID, receipt string, accept bool, digest string) []byte {
	v := "rechaza"
	if accept {
		v = "acepta"
	}
	return []byte(escalationVoteDomain + chainID + "\x00" + receipt + "\x00" + v + "\x00" + digest)
}

func verifyNodeSig(node string, msg []byte, sigHex string) bool {
	pub, err1 := hex.DecodeString(node)
	sig, err2 := hex.DecodeString(sigHex)
	return err1 == nil && err2 == nil && len(pub) == ed25519.PublicKeySize && ed25519.Verify(pub, msg, sig)
}

// voters devuelve el peso de voto de cada cuenta elegible (sin el productor) y el total.
func (e Engine) voters(ctx sdk.Context, producer sdk.AccAddress) (map[string]uint64, uint64) {
	store := ctx.KVStore(e.Store)
	seen := map[string]bool{}
	for _, prefix := range []byte{15, 11} {
		it := storetypes.KVStorePrefixIterator(store, []byte{prefix})
		for ; it.Valid(); it.Next() {
			seen[string(it.Key()[1:])] = true
		}
		it.Close()
	}
	weights := map[string]uint64{}
	var total uint64
	for a := range seen {
		if a == string(producer) {
			continue
		}
		if w := e.VoteWeight(ctx, sdk.AccAddress(a)); w > 0 {
			weights[a] = w
			total += w
		}
	}
	return weights, total
}

// requestEscalation cobra la fianza de un pedido firmado. Devuelve error si no procede.
func (e Engine) requestEscalation(ctx sdk.Context, r EscalationRequest) error {
	store := ctx.KVStore(e.Store)
	if r.Receipt == "" || r.RE < 1 || store.Has(escrowKey(r.Receipt)) {
		return errors.New("invalid or repeated escalation request")
	}
	if !verifyNodeSig(r.Node, escalationRequestMessage(ctx.ChainID(), r.Receipt, r.RE), r.Sig) {
		return errors.New("bad escalation request signature")
	}
	acct := e.rewardAccount(ctx, r.Node)
	if len(acct) == 0 || e.OwnDeposit(ctx, acct) == 0 {
		return errors.New("escalation requester needs own deposit")
	}
	weights, _ := e.voters(ctx, nil)
	n := int64(min(len(weights), MaxAllNodesVoters))
	bond := n * r.RE
	if bond > 0 {
		if err := e.Bank.SendCoinsFromAccountToModule(ctx, acct, module, sdk.NewCoins(sdk.NewInt64Coin(Denom, bond))); err != nil {
			return err
		}
	}
	v := binary.BigEndian.AppendUint64(nil, uint64(bond))
	v = binary.BigEndian.AppendUint64(v, uint64(r.RE))
	store.Set(escrowKey(r.Receipt), append(v, acct...))
	return nil
}

// tally recalcula el resultado de un intento. Devuelve valid, false, annulled o pending.
func (e Engine) tally(ctx sdk.Context, d EscalationDecision) (string, map[string]bool, error) {
	producer := e.rewardAccount(ctx, d.Producer)
	weights, total := e.snapshot(ctx, d.Receipt, producer)
	// Con más de 63 elegibles, cada cuenta cuenta tantas veces como asientos sacó en el sorteo.
	count := weights
	if len(weights) > MaxAllNodesVoters {
		faro := ctx.KVStore(e.Store).Get(faroKey(d.FaroEpoch))
		if faro == nil {
			return "", nil, errors.New("escalation committee needs the beacon of a settled epoch")
		}
		count, total = map[string]uint64{}, MaxAllNodesVoters
		for a, n := range drawSeats(faro, d.Receipt, d.Attempt, weights, total0(weights)) {
			count[a] = uint64(n)
		}
	}
	votes := map[string]bool{}
	bad := map[string]bool{}
	for _, v := range d.Votes {
		// Un voto con firma falsa, del productor, de quien no puede votar o sin asiento no cuenta.
		a := string(e.rewardAccount(ctx, v.Node))
		if count[a] == 0 || !verifyNodeSig(v.Node, escalationVoteMessage(ctx.ChainID(), d.Receipt, v.Accept, v.Digest), v.Sig) {
			continue
		}
		if prev, dup := votes[a]; dup && prev != v.Accept {
			bad[a] = true // dos votos distintos: no cuenta ninguno (D-34)
		}
		votes[a] = v.Accept
	}
	var yes, no uint64
	n := 0
	for a, accept := range votes {
		if bad[a] {
			delete(votes, a)
			continue
		}
		n++
		if accept {
			yes += count[a]
		} else {
			no += count[a]
		}
	}
	voted := yes + no
	switch {
	case n >= 3 && 2*voted >= total && 3*yes >= 2*voted:
		return "valid", votes, nil
	case n >= 3 && 2*voted >= total && 3*no >= 2*voted:
		return "false", votes, nil
	case d.Attempt >= MaxEscalationAttempts:
		return "annulled", votes, nil
	}
	return "pending", votes, nil
}

func total0(w map[string]uint64) uint64 {
	var t uint64
	for _, v := range w {
		t += v
	}
	return t
}

// decideEscalation comprueba el resultado y aplica fianza y multas de voto. Devuelve lo destruido.
func (e Engine) decideEscalation(ctx sdk.Context, d EscalationDecision) (uint64, error) {
	store := ctx.KVStore(e.Store)
	raw := store.Get(escrowKey(d.Receipt))
	var bond, rE uint64
	var requester sdk.AccAddress
	if len(raw) > 16 {
		bond, rE, requester = binary.BigEndian.Uint64(raw[:8]), binary.BigEndian.Uint64(raw[8:16]), sdk.AccAddress(raw[16:])
	}
	if raw == nil && d.RE > 0 {
		rE = uint64(d.RE)
	}
	if d.Attempt < 1 || d.Attempt > MaxEscalationAttempts {
		return 0, errors.New("invalid escalation attempt")
	}
	var votes map[string]bool
	if d.Outcome != "lost" {
		got, v, err := e.tally(ctx, d)
		if err != nil {
			return 0, err
		}
		if got != d.Outcome {
			return 0, fmt.Errorf("escalation %s: certified outcome %q, chain computes %q", d.Receipt, d.Outcome, got)
		}
		votes = v
	}
	var burned uint64
	store.Delete(snapshotKey(d.Receipt))
	if raw != nil {
		store.Delete(escrowKey(d.Receipt))
		if d.Outcome == "false" || d.Outcome == "lost" {
			if bond > 0 {
				if err := e.Bank.SendCoinsFromModuleToAccount(ctx, module, requester, sdk.NewCoins(sdk.NewInt64Coin(Denom, int64(bond)))); err != nil {
					return 0, err
				}
			}
		} else {
			burned += bond
		}
	}
	if d.Outcome == "valid" && rE > 0 {
		accts := make([]string, 0, len(votes))
		for a, accept := range votes {
			if !accept {
				accts = append(accts, a)
			}
		}
		sort.Strings(accts)
		for _, a := range accts { // X_v = r_e a quien rechazó un recibo válido
			_, b := applyFine(store, sdk.AccAddress(a), rE)
			burned += b
		}
	}
	return burned, nil
}

// applyEscalations aplica los pedidos y las decisiones de una época certificada.
func (e Engine) applyEscalations(ctx sdk.Context, requests []EscalationRequest, decisions []EscalationDecision) error {
	for _, r := range requests {
		one, keep := ctx.CacheContext()
		if err := e.requestEscalation(one, r); err == nil {
			keep()
			ctx.EventManager().EmitEvent(sdk.NewEvent("nint_escalation_opened", sdk.NewAttribute("receipt", r.Receipt)))
		}
	}
	var burn uint64
	for _, d := range decisions {
		if d.Outcome == "pending" {
			got, _, err := e.tally(ctx, d)
			if err != nil {
				return err
			}
			if got != "pending" {
				return fmt.Errorf("escalation %s: certified pending, chain computes %q", d.Receipt, got)
			}
			continue
		}
		b, err := e.decideEscalation(ctx, d)
		if err != nil {
			return err
		}
		burn += b
		ctx.EventManager().EmitEvent(sdk.NewEvent("nint_escalation_decided",
			sdk.NewAttribute("receipt", d.Receipt), sdk.NewAttribute("outcome", d.Outcome)))
	}
	if burn > 0 {
		if err := e.Bank.BurnCoins(ctx, module, sdk.NewCoins(sdk.NewInt64Coin(Denom, int64(burn)))); err != nil {
			return err
		}
	}
	return nil
}

// VoteWeightsFromRaw calcula el peso de voto de cada cuenta a partir de las entradas crudas del
// almacén (claves con prefijo 15 = depósito propio y 11 = préstamo), igual que VoteWeight. Lo usa
// `nintred pesos` para que el preparador de épocas recalcule las escaladas con los pesos de la cadena.
func VoteWeightsFromRaw(pairs map[string][]byte) map[string]uint64 {
	w := map[string]uint64{}
	for k, v := range pairs {
		if len(k) < 2 {
			continue
		}
		a := k[1:]
		switch k[0] {
		case 15:
			if len(v) == 8 {
				w[a] += binary.BigEndian.Uint64(v)
			}
		case 11:
			if l, ok := decodeLoan(v); ok {
				w[a] += l.Own()
				if l.Genesis {
					w[a] += min(l.Debt(), l.Deposit())
				}
			}
		}
	}
	for a, x := range w {
		if x == 0 {
			delete(w, a)
		}
	}
	return w
}
