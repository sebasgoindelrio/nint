package settlement

import (
	"encoding/binary"
	"encoding/hex"
	"errors"
	"fmt"
	"sort"

	sdk "github.com/cosmos/cosmos-sdk/types"
)

// Delegación del voto de tesorería y versiones (voto de un clic). Un nodo firma "que vote por mí X";
// si no vota, su peso cuenta como el voto directo de X. Reglas:
//   - el voto directo siempre manda sobre la delegación;
//   - un solo salto (si X tampoco vota, no se sigue a quien X delegó);
//   - lo que X lleva por delegación no pasa del 21 % del peso total de la votación;
//   - cada delegación lleva una hora (segundos unix) mayor que la anterior del mismo nodo; delegate ""
//     la quita.
// Se guarda por cuenta de cobro (la unidad de voto): {41}+cuenta -> hora (8 bytes) + clave del delegado.

type NodeDelegation struct {
	Node     string `json:"node"`
	Delegate string `json:"delegate"`
	Time     uint64 `json:"time"`
	Sig      string `json:"sig"`
}

const MaxDelegatedPercent = 21

func delegationKey(a sdk.AccAddress) []byte { return append([]byte{41}, a...) }

func delegationMessage(chainID, node, delegate string, t uint64) []byte {
	return []byte(fmt.Sprintf("NINT:DELEGACION:1\x00%s\x00%s\x00%s\x00%d", chainID, node, delegate, t))
}

func (e Engine) applyDelegation(ctx sdk.Context, d NodeDelegation) error {
	if d.Time == 0 || d.Node == d.Delegate || !verifyNodeSig(d.Node, delegationMessage(ctx.ChainID(), d.Node, d.Delegate, d.Time), d.Sig) {
		return errors.New("bad delegation")
	}
	if d.Delegate != "" {
		if k, err := hex.DecodeString(d.Delegate); err != nil || len(k) != 32 {
			return errors.New("bad delegate")
		}
	}
	acct := e.rewardAccount(ctx, d.Node)
	if len(acct) == 0 {
		return errors.New("unknown node")
	}
	store := ctx.KVStore(e.Store)
	if old := store.Get(delegationKey(acct)); len(old) >= 8 && binary.BigEndian.Uint64(old[:8]) >= d.Time {
		return errors.New("older delegation")
	}
	store.Set(delegationKey(acct), append(binary.BigEndian.AppendUint64(nil, d.Time), []byte(d.Delegate)...))
	return nil
}

// Delegate devuelve la clave del nodo en quien delega la cuenta ("" si en nadie).
func (e Engine) Delegate(ctx sdk.Context, a sdk.AccAddress) string {
	v := ctx.KVStore(e.Store).Get(delegationKey(a))
	if len(v) <= 8 {
		return ""
	}
	return string(v[8:])
}

// tallyWithDelegation suma sí y no de una propuesta: votos directos y, de quien no votó, el voto
// directo de su delegado (con el tope del 21 % de lo delegado por delegado).
func (e Engine) tallyWithDelegation(ctx sdk.Context, p proposalState) (total, yes, no uint64) {
	for _, w := range p.Weights {
		total += w
	}
	for a, y := range p.Votes {
		if y {
			yes += p.Weights[a]
		} else {
			no += p.Weights[a]
		}
	}
	carried := map[string]uint64{}
	var order []string
	for a := range p.Weights {
		order = append(order, a)
	}
	sort.Strings(order)
	for _, a := range order {
		if _, voted := p.Votes[a]; voted {
			continue
		}
		raw, err := hex.DecodeString(a)
		if err != nil {
			continue
		}
		del := e.Delegate(ctx, sdk.AccAddress(raw))
		if del == "" {
			continue
		}
		b := hex.EncodeToString(e.rewardAccount(ctx, del))
		y, voted := p.Votes[b]
		if !voted || b == a {
			continue
		}
		w := min(p.Weights[a], total*MaxDelegatedPercent/100-min(carried[b], total*MaxDelegatedPercent/100))
		if w == 0 {
			continue
		}
		carried[b] += w
		if y {
			yes += w
		} else {
			no += w
		}
	}
	return total, yes, no
}
