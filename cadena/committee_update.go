package settlement

import (
	"encoding/hex"
	"encoding/json"
	"errors"
	"slices"

	sdk "github.com/cosmos/cosmos-sdk/types"
)

// CommitteeUpdate cambia el comité que certifica las épocas. Va en el resumen de una época, así que
// solo entra si lo firma el umbral del comité actual; vale desde la época siguiente. Una época con un
// cambio no válido se rechaza entera (los firmantes lo comprueban antes de firmar).
type CommitteeUpdate struct {
	Committee []string `json:"committee"`
	Threshold int      `json:"threshold"`
}

func (u CommitteeUpdate) valid() error {
	if len(u.Committee) < 1 || len(u.Committee) > 21 || u.Threshold < 2 || u.Threshold > len(u.Committee) {
		return errors.New("invalid committee size or threshold")
	}
	seen := map[string]bool{}
	for _, k := range u.Committee {
		b, err := hex.DecodeString(k)
		if err != nil || len(b) != 32 || hex.EncodeToString(b) != k || seen[k] {
			return errors.New("invalid or duplicate committee key")
		}
		seen[k] = true
	}
	return nil
}

func (e Engine) updateCommittee(ctx sdk.Context, u CommitteeUpdate) error {
	if err := u.valid(); err != nil {
		return err
	}
	p := e.policy(ctx)
	p.Committee, p.Threshold = slices.Clone(u.Committee), u.Threshold
	b, err := json.Marshal(p)
	if err != nil {
		return err
	}
	ctx.KVStore(e.Store).Set([]byte{7}, b)
	return nil
}
