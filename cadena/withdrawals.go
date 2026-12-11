package settlement

// Retirada del depósito propio con espera (whitepaper 1.1, sección 7 «Withdrawing a deposit»).
//
// Un nodo sin depósito de arranque vivo puede pedir sacar su depósito propio (todo o una parte).
// La petición la firma la clave del nodo y llega en la época certificada ("deposit_withdrawals"),
// igual que las delegaciones: no hace falta un mensaje nuevo en la cadena.
//
// Lo pedido deja de contar en el acto (sin voto, sin peso de turno) y queda en espera
// DepositWaitEpochs épocas. Durante la espera las multas lo siguen alcanzando: quien hizo trampa
// no puede escapar retirando. Al vencer, las monedas pasan del módulo a la cuenta de cobro.

import (
	"encoding/binary"
	"errors"
	"fmt"

	storetypes "cosmossdk.io/store/types"
	sdk "github.com/cosmos/cosmos-sdk/types"
)

// DefaultDepositWaitEpochs: 168 épocas de una hora = 7 días (provisional, votable).
const DefaultDepositWaitEpochs = 168

type DepositWithdrawal struct {
	Node   string `json:"node"`
	Amount uint64 `json:"amount"` // unint; 0 = todo el depósito propio
	Time   uint64 `json:"time"`
	Sig    string `json:"sig"`
}

// {42}+cuenta -> hora de la última petición aceptada (contra repeticiones).
func withdrawTimeKey(a sdk.AccAddress) []byte { return append([]byte{42}, a...) }

// {43}+cuenta -> importe en espera (8 bytes) + época en que se libera (8 bytes).
func unbondingKey(a sdk.AccAddress) []byte { return append([]byte{43}, a...) }

func withdrawalMessage(chainID, node string, amount, t uint64) []byte {
	return []byte(fmt.Sprintf("NINT:RETIRO:1\x00%s\x00%s\x00%d\x00%d", chainID, node, amount, t))
}

func getUnbonding(store storetypes.KVStore, a sdk.AccAddress) (amount, release uint64) {
	v := store.Get(unbondingKey(a))
	if len(v) != 16 {
		return 0, 0
	}
	return binary.BigEndian.Uint64(v[:8]), binary.BigEndian.Uint64(v[8:])
}

func setUnbonding(store storetypes.KVStore, a sdk.AccAddress, amount, release uint64) {
	if amount == 0 {
		store.Delete(unbondingKey(a))
		return
	}
	store.Set(unbondingKey(a), binary.BigEndian.AppendUint64(binary.BigEndian.AppendUint64(nil, amount), release))
}

func (e Engine) depositWait(ctx sdk.Context) uint64 {
	if w := e.policy(ctx).DepositWaitEpochs; w > 0 {
		return uint64(w)
	}
	return DefaultDepositWaitEpochs
}

// applyWithdrawal pasa (parte de) el depósito propio a la espera. Una petición nueva suma a lo que
// ya esperaba y vuelve a empezar la espera entera.
func (e Engine) applyWithdrawal(ctx sdk.Context, height uint64, w DepositWithdrawal) error {
	if w.Time == 0 || !verifyNodeSig(w.Node, withdrawalMessage(ctx.ChainID(), w.Node, w.Amount, w.Time), w.Sig) {
		return errors.New("bad withdrawal")
	}
	acct := e.rewardAccount(ctx, w.Node)
	if len(acct) == 0 {
		return errors.New("unknown node")
	}
	store := ctx.KVStore(e.Store)
	if old := store.Get(withdrawTimeKey(acct)); len(old) == 8 && binary.BigEndian.Uint64(old) >= w.Time {
		return errors.New("older withdrawal")
	}
	if _, live := getLoan(store, acct); live {
		return errors.New("starting deposit still live")
	}
	own := getU(store, ownDepositKey(acct))
	amount := w.Amount
	if amount == 0 {
		amount = own
	}
	if amount == 0 || amount > own {
		return errors.New("amount exceeds own deposit")
	}
	setU(store, ownDepositKey(acct), own-amount)
	pending, _ := getUnbonding(store, acct)
	setUnbonding(store, acct, pending+amount, height+e.depositWait(ctx))
	store.Set(withdrawTimeKey(acct), binary.BigEndian.AppendUint64(nil, w.Time))
	return nil
}

// fineUnbonding cobra de lo que está en espera la parte de una multa que el depósito propio no cubrió.
func fineUnbonding(store storetypes.KVStore, a sdk.AccAddress, amount uint64) uint64 {
	pending, release := getUnbonding(store, a)
	charged := min(amount, pending)
	setUnbonding(store, a, pending-charged, release)
	return charged
}

// releaseWithdrawals entrega lo que ya cumplió la espera. Va después de las multas de la época.
func (e Engine) releaseWithdrawals(ctx sdk.Context, height uint64) error {
	store := ctx.KVStore(e.Store)
	type due struct {
		acct   sdk.AccAddress
		amount uint64
	}
	var ready []due
	it := storetypes.KVStorePrefixIterator(store, []byte{43})
	for ; it.Valid(); it.Next() {
		v := it.Value()
		if len(v) == 16 && binary.BigEndian.Uint64(v[8:]) <= height {
			ready = append(ready, due{sdk.AccAddress(append([]byte{}, it.Key()[1:]...)), binary.BigEndian.Uint64(v[:8])})
		}
	}
	it.Close()
	for _, d := range ready {
		store.Delete(unbondingKey(d.acct))
		coins := sdk.NewCoins(sdk.NewInt64Coin(Denom, int64(d.amount)))
		if err := e.Bank.SendCoinsFromModuleToAccount(ctx, module, d.acct, coins); err != nil {
			return fmt.Errorf("release deposit: %w", err)
		}
		ctx.EventManager().EmitEvent(sdk.NewEvent("nint_deposit_released",
			sdk.NewAttribute("account", d.acct.String()), sdk.NewAttribute("amount", fmt.Sprint(d.amount))))
	}
	return nil
}

// Unbonding devuelve lo que una cuenta tiene en espera y la época en que se libera.
func (e Engine) Unbonding(ctx sdk.Context, a sdk.AccAddress) (uint64, uint64) {
	return getUnbonding(ctx.KVStore(e.Store), a)
}
