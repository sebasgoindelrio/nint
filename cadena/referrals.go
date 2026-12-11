package settlement

import (
	"encoding/binary"
	"errors"
	"fmt"
	"sort"

	storetypes "cosmossdk.io/store/types"
	sdk "github.com/cosmos/cosmos-sdk/types"
)

// Referral accounting uses integer twentieths of the smallest transferable unit.
const referralDenominator int64 = 20

// MaxReferralLevels: el 5 % llega como mucho a dos niveles (quien invita 5 %, quien invitó a este 0,25 %).
// Decidido el 7 dic 2026; la política solo puede bajarlo, nunca subirlo.
const MaxReferralLevels = 2

func referralLevels(p GenesisPolicy) int {
	if p.MaxReferralDepth != nil && *p.MaxReferralDepth < MaxReferralLevels {
		return *p.MaxReferralDepth
	}
	return MaxReferralLevels
}

// Deuda pendiente del fondo puente (emisión v0.7.4, reglas 12 y 13).
var bridgeDebtKey = []byte{9}

func bridgeDebt(store storetypes.KVStore) int64 {
	b := store.Get(bridgeDebtKey)
	if b == nil {
		return 0
	}
	return int64(binary.BigEndian.Uint64(b))
}

// BridgeDebt devuelve la deuda del fondo puente que queda por saldar.
func (e Engine) BridgeDebt(ctx sdk.Context) int64 { return bridgeDebt(ctx.KVStore(e.Store)) }

// treasuryCut aparta la parte de tesorería de un pago. Lo que salda deuda no se acuña;
// el resto (si la deuda ya está saldada) se paga a la cuenta de tesorería.
func treasuryCut(store storetypes.KVStore, p GenesisPolicy, gross int64, payouts map[string]int64) int64 {
	if p.TreasuryBps == 0 || gross <= 0 {
		return gross
	}
	cut := gross * p.TreasuryBps / 10000
	if debt := bridgeDebt(store); debt > 0 {
		repaid := min(cut, debt)
		setDebt(store, debt-repaid)
		if rest := cut - repaid; rest > 0 {
			payouts[string(sdk.MustAccAddressFromBech32(p.TreasuryAccount))] += rest
		}
	} else if rest := cut - refillFund(store, cut); rest > 0 {
		payouts[string(sdk.MustAccAddressFromBech32(p.TreasuryAccount))] += rest
	}
	return gross - cut
}

func referralKey(prefix byte, account sdk.AccAddress) []byte {
	return append([]byte{prefix}, account...)
}

func (e Engine) RegisterReferral(ctx sdk.Context, invited, inviter sdk.AccAddress) error {
	if invited.Empty() || inviter.Empty() || invited.Equals(inviter) {
		return errors.New("invalid referral accounts")
	}
	store := ctx.KVStore(e.Store)
	if completed(store, inviter) < e.policy(ctx).MinInviterEpochs {
		return errors.New("inviter lacks completed epochs")
	}
	if store.Has(referralKey(2, invited)) || store.Has(referralKey(4, invited)) {
		return errors.New("referral already set or account has earned rewards")
	}
	if isAncestor(store, invited, inviter) {
		return errors.New("referral would create a cycle")
	}
	store.Set(referralKey(2, invited), inviter)
	return nil
}

// Referido de un nodo de la app: su cuenta de nodo no tiene clave para firmar MsgRegisterReferral, así que
// el nodo firma con su clave de nodo "me invitó X" y el comité lo trae en el resumen de la época.
const referralDomain = "NINT:REFERIDO:1\x00"

func referralMessage(chainID, node, inviter string) []byte {
	return []byte(referralDomain + chainID + "\x00" + node + "\x00" + inviter)
}

type NodeReferral struct {
	Node    string `json:"node"`
	Inviter string `json:"inviter"`
	Sig     string `json:"sig"`
}

// Las mismas reglas que MsgRegisterReferral (invitador con épocas, invitado sin cobros, sin ciclos),
// entre las cuentas donde cobran los dos nodos.
func (e Engine) applyNodeReferral(ctx sdk.Context, r NodeReferral) error {
	if r.Node == r.Inviter || !verifyNodeSig(r.Node, referralMessage(ctx.ChainID(), r.Node, r.Inviter), r.Sig) {
		return errors.New("invalid node referral")
	}
	invited, inviter := e.rewardAccount(ctx, r.Node), e.rewardAccount(ctx, r.Inviter)
	if len(invited) == 0 || len(inviter) == 0 {
		return errors.New("unknown referral node")
	}
	return e.RegisterReferral(ctx, invited, inviter)
}

// Cuando un nodo de alta abierta reclama su cartera, su cuenta derivada queda vacía para siempre:
// la cadena apunta de la vieja a la nueva para que el 5 % de sus invitados no se pierda allí.
func movedKey(a sdk.AccAddress) []byte { return append([]byte{40}, a...) }

func followMoved(store storetypes.KVStore, a []byte) sdk.AccAddress {
	for i := 0; i < 4 && len(a) > 0; i++ {
		to := store.Get(movedKey(a))
		if len(to) == 0 {
			break
		}
		a = to
	}
	return sdk.AccAddress(a)
}

// moveReferral pasa a la cuenta nueva el invitador, el resto acumulado, la marca de "ya cobró" y las
// épocas completadas de la cuenta derivada, y deja el desvío para los invitados que apuntan a la vieja.
func moveReferral(store storetypes.KVStore, from, to sdk.AccAddress) {
	// Si la cuenta nueva cuelga de la vieja (la vieja la invitó, directa o indirectamente), tras el desvío
	// sería su propia invitadora: se corta su enlace y hereda el invitador de la vieja.
	if isAncestor(store, from, followMoved(store, store.Get(referralKey(2, to)))) {
		store.Delete(referralKey(2, to))
		store.Delete(referralKey(3, to))
	}
	if inv := store.Get(referralKey(2, from)); inv != nil {
		if !store.Has(referralKey(2, to)) && !store.Has(referralKey(4, to)) && !followMoved(store, inv).Equals(to) {
			store.Set(referralKey(2, to), inv)
			if c := store.Get(referralKey(3, from)); c != nil {
				store.Set(referralKey(3, to), c)
			}
		}
		store.Delete(referralKey(2, from))
		store.Delete(referralKey(3, from))
	}
	if store.Has(referralKey(4, from)) {
		store.Set(referralKey(4, to), []byte{1})
		store.Delete(referralKey(4, from))
	}
	if n := completed(store, from); n > 0 {
		store.Set(referralKey(5, to), binary.BigEndian.AppendUint64(nil, completed(store, to)+n))
		store.Delete(referralKey(5, from))
	}
	store.Set(movedKey(from), to)
}

// maxReferralWalk acota cualquier recorrido de la cadena de invitadores: aunque el estado tuviera un
// ciclo, ningún bloque puede quedarse colgado. Con más saltos que esto se trata como ciclo.
const maxReferralWalk = 256

// isAncestor dice si target aparece en la cadena de invitadores que empieza en start (start incluido).
func isAncestor(store storetypes.KVStore, target, start sdk.AccAddress) bool {
	ancestor := start
	for i := 0; i < maxReferralWalk && !ancestor.Empty(); i++ {
		if ancestor.Equals(target) {
			return true
		}
		ancestor = followMoved(store, store.Get(referralKey(2, ancestor)))
	}
	return !ancestor.Empty()
}

func completed(store storetypes.KVStore, a sdk.AccAddress) uint64 {
	b := store.Get(referralKey(5, a))
	if b == nil {
		return 0
	}
	return binary.BigEndian.Uint64(b)
}

func splitReward(store storetypes.KVStore, account sdk.AccAddress, gross int64, limit int, payouts map[string]int64) {
	for depth := 0; gross > 0; depth++ {
		store.Set(referralKey(4, account), []byte{1})
		inviter := followMoved(store, store.Get(referralKey(2, account)))
		if inviter.Empty() || depth >= limit {
			payouts[string(account)] += gross
			return
		}
		key := referralKey(3, account)
		var carry int64
		if raw := store.Get(key); len(raw) == 1 {
			carry = int64(raw[0])
		}
		fraction := gross%referralDenominator + carry
		commission := gross/referralDenominator + fraction/referralDenominator
		store.Set(key, []byte{byte(fraction % referralDenominator)})
		payouts[string(account)] += gross - commission
		account, gross = inviter, commission
	}
}

func (e Engine) payRewards(cache sdk.Context, nodes []string, credits map[string]int64) error {
	store := cache.KVStore(e.Store)
	payouts := make(map[string]int64, len(nodes))
	var locked int64
	seen := map[string]bool{}
	policy := e.policy(cache)
	for _, node := range nodes {
		acct := e.rewardAccount(cache, node)
		if !seen[string(acct)] {
			store.Set(referralKey(5, acct), binary.BigEndian.AppendUint64(nil, completed(store, acct)+1))
			seen[string(acct)] = true
		}
		// Orden de la regla 15: tesorería, referidos (dos niveles como máximo) y por último la
		// devolución del préstamo puente. La devolución se aplica a todo lo que recibe cada cuenta,
		// también a lo que le llega por referidos: invitarse a uno mismo no esquiva el 29 %.
		gained := map[string]int64{}
		splitReward(store, acct, treasuryCut(store, policy, credits[node], payouts), referralLevels(policy), gained)
		recipients := make([]string, 0, len(gained))
		for r := range gained {
			recipients = append(recipients, r)
		}
		sort.Strings(recipients)
		for _, r := range recipients {
			kept, repaid := repayLoan(store, policy, sdk.AccAddress(r), gained[r])
			payouts[r] += kept
			locked += repaid
		}
	}
	if locked > 0 {
		// Lo devuelto es depósito propio del nodo: se acuña bloqueado en el módulo, no se puede retirar.
		if err := e.Bank.MintCoins(cache, module, sdk.NewCoins(sdk.NewInt64Coin(Denom, locked))); err != nil {
			return fmt.Errorf("mint repaid deposit: %w", err)
		}
	}
	e.checkBridge(store)
	accounts := make([]string, 0, len(payouts))
	for account := range payouts {
		accounts = append(accounts, account)
	}
	sort.Strings(accounts)
	for _, account := range accounts {
		if payouts[account] == 0 {
			continue
		}
		coins := sdk.NewCoins(sdk.NewInt64Coin(Denom, payouts[account]))
		if err := e.Bank.MintCoins(cache, module, coins); err != nil {
			return fmt.Errorf("mint NINT: %w", err)
		}
		if err := e.Bank.SendCoinsFromModuleToAccount(cache, module, sdk.AccAddress(account), coins); err != nil {
			return fmt.Errorf("credit reward: %w", err)
		}
	}
	return nil
}
