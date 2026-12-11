package settlement

// ESTADO: NO ACTIVO en el lanzamiento. Los pagos de laboratorios quedan en estudio, pendientes de
// revisión legal, y no forman parte de la red. El código se conserva para cuando se decida.
//
// Pago de clientes en la cadena (decisión de Sebastián, 2026-12-04): 80 % a los nodos que hicieron
// el trabajo y 20 % a la tesorería votada, sin que el fundador ni la empresa toquen el dinero.
// Todo en la cadena, sin comisión de la empresa y solo en las stablecoins de la política
// (PaymentDenoms, decisión del 2026-12-04: nada de NINT por volatilidad, nada por banco).
//
// Cada trabajo tiene su caja: TaskEscrow(id, devolución), una dirección derivada sin clave privada.
// El laboratorio paga con una transferencia normal (MsgSend de cualquier cartera) de USDC, NINT u
// otra moneda a esa dirección. Nadie puede sacar de ahí; solo la cadena:
//   - "open": el comité certifica que el trabajo existe; la cadena anota la cartera de devolución
//     y la fecha límite (TaskDeadlineEpochs épocas).
//   - "done": el comité certifica qué nodos hicieron el trabajo verificado y con qué peso; la cadena
//     reparte todo el saldo de la caja: 80 % entre esos nodos en proporción a su peso y 20 % (más
//     los restos de redondeo) a la tesorería.
//   - Si llega la fecha límite sin "done", la cadena devuelve todo a la cartera de devolución.
//     Lo que alguien envíe a una caja ya cerrada también se devuelve.

import (
	"crypto/sha256"
	"encoding/json"
	"sort"

	"cosmossdk.io/math"
	storetypes "cosmossdk.io/store/types"
	sdk "github.com/cosmos/cosmos-sdk/types"
)

const (
	TaskDeadlineEpochs = 720 // 30 días de épocas de una hora
	TaskNodesBps       = 8000
	MaxTasksPerEpoch   = 200
)

// TaskEscrow es la caja de un trabajo: sin clave privada, la mueve solo la cadena.
func TaskEscrow(id, refund string) sdk.AccAddress {
	h := sha256.Sum256([]byte("NINT-TAREA-1\x00" + id + "\x00" + refund))
	return sdk.AccAddress(h[:20])
}

type ClientTask struct {
	ID      string           `json:"id"`
	Refund  string           `json:"refund"`
	Status  string           `json:"status"`            // open | done
	Workers map[string]int64 `json:"workers,omitempty"` // nodo -> peso (U verificados), con "done"
}

type taskState struct {
	Refund   string `json:"refund"`
	Deadline uint64 `json:"deadline"`
	Status   string `json:"status"` // open | done | refunded
	Closed   uint64 `json:"closed,omitempty"`
}

func taskKey(id string) []byte { return append([]byte{29}, []byte(id)...) }

// sweepKey marca los trabajos que hay que barrer cada época: los abiertos y los cerrados hace menos de
// TaskDeadlineEpochs (para devolver depósitos tardíos). Así el barrido no crece con toda la historia.
func sweepKey(id string) []byte { return append([]byte{34}, []byte(id)...) }

func getTask(store storetypes.KVStore, id string) (taskState, bool) {
	var t taskState
	raw := store.Get(taskKey(id))
	if raw == nil || json.Unmarshal(raw, &t) != nil {
		return t, false
	}
	return t, true
}

func setTask(store storetypes.KVStore, id string, t taskState) {
	raw, _ := json.Marshal(t)
	store.Set(taskKey(id), raw)
}

// applyClientTasks abre y cierra trabajos, reparte las cajas y devuelve lo vencido.
// Lo que no cuadra (trabajo sin abrir, sin trabajadores, cartera mala) se ignora.
func (e Engine) applyClientTasks(ctx sdk.Context, epoch uint64, tasks []ClientTask) error {
	store := ctx.KVStore(e.Store)
	for i, t := range tasks {
		if i >= MaxTasksPerEpoch || t.ID == "" || len(t.ID) > 64 {
			continue
		}
		refund, err := sdk.AccAddressFromBech32(t.Refund)
		if err != nil {
			continue
		}
		st, exists := getTask(store, t.ID)
		switch t.Status {
		case "open":
			if !exists {
				setTask(store, t.ID, taskState{Refund: t.Refund, Deadline: epoch + TaskDeadlineEpochs, Status: "open"})
				store.Set(sweepKey(t.ID), []byte{1})
				ctx.EventManager().EmitEvent(sdk.NewEvent("nint_task_opened", sdk.NewAttribute("id", t.ID),
					sdk.NewAttribute("escrow", TaskEscrow(t.ID, t.Refund).String())))
			}
		case "done":
			if !exists || st.Status != "open" || epoch >= st.Deadline || st.Refund != t.Refund || len(t.Workers) == 0 {
				continue
			}
			if err := e.payTask(ctx, t.ID, refund, t.Workers); err != nil {
				return err
			}
			st.Status, st.Closed = "done", epoch
			setTask(store, t.ID, st)
			store.Set(sweepKey(t.ID), []byte{1})
		}
	}
	return e.sweepTasks(ctx, epoch)
}

// payTask reparte cada moneda de la caja: 80 % a los nodos por peso, el resto a la tesorería.
func (e Engine) payTask(ctx sdk.Context, id string, refund sdk.AccAddress, workers map[string]int64) error {
	escrow := TaskEscrow(id, refund.String())
	balance := e.Bank.GetAllBalances(ctx, escrow)
	if balance.IsZero() {
		return nil
	}
	nodes := make([]string, 0, len(workers))
	var total int64
	for n, w := range workers {
		if w > 0 && len(e.rewardAccount(ctx, n)) > 0 {
			nodes = append(nodes, n)
			total += w
		}
	}
	sort.Strings(nodes)
	treasury := e.treasuryAccount(ctx)
	accepted, all := e.paymentDenoms(ctx)
	for _, coin := range balance {
		if !all && !denomAccepted(accepted, coin.Denom) { // moneda no admitida (p. ej. NINT, volátil): se devuelve
			if err := e.Bank.SendCoins(ctx, escrow, refund, sdk.NewCoins(coin)); err != nil {
				return err
			}
			continue
		}
		pool := coin.Amount.MulRaw(TaskNodesBps).QuoRaw(10000)
		paid := math.ZeroInt()
		for _, n := range nodes {
			share := pool.MulRaw(workers[n]).QuoRaw(total)
			if share.IsPositive() {
				if err := e.Bank.SendCoins(ctx, escrow, e.rewardAccount(ctx, n), sdk.NewCoins(sdk.NewCoin(coin.Denom, share))); err != nil {
					return err
				}
				paid = paid.Add(share)
			}
		}
		if rest := coin.Amount.Sub(paid); rest.IsPositive() {
			if err := e.Bank.SendCoins(ctx, escrow, treasury, sdk.NewCoins(sdk.NewCoin(coin.Denom, rest))); err != nil {
				return err
			}
		}
	}
	ctx.EventManager().EmitEvent(sdk.NewEvent("nint_task_paid", sdk.NewAttribute("id", id),
		sdk.NewAttribute("amount", balance.String())))
	return nil
}

func denomAccepted(list []string, denom string) bool {
	for _, d := range list {
		if d == denom {
			return true
		}
	}
	return false
}

// sweepTasks devuelve las cajas vencidas y lo que llegue a cajas ya cerradas.
func (e Engine) sweepTasks(ctx sdk.Context, epoch uint64) error {
	store := ctx.KVStore(e.Store)
	it := storetypes.KVStorePrefixIterator(store, []byte{34})
	var ids []string
	for ; it.Valid(); it.Next() {
		ids = append(ids, string(it.Key()[1:]))
	}
	it.Close()
	for _, id := range ids {
		st, ok := getTask(store, id)
		if !ok {
			store.Delete(sweepKey(id))
			continue
		}
		if st.Status == "open" && epoch < st.Deadline {
			continue
		}
		if st.Status != "open" && epoch >= st.Closed+TaskDeadlineEpochs {
			store.Delete(sweepKey(id)) // cerrado hace más del plazo: deja de barrerse
			continue
		}
		refund, err := sdk.AccAddressFromBech32(st.Refund)
		if err != nil {
			continue
		}
		escrow := TaskEscrow(id, st.Refund)
		if bal := e.Bank.GetAllBalances(ctx, escrow); !bal.IsZero() {
			if err := e.Bank.SendCoins(ctx, escrow, refund, bal); err != nil {
				return err
			}
			ctx.EventManager().EmitEvent(sdk.NewEvent("nint_task_refunded", sdk.NewAttribute("id", id),
				sdk.NewAttribute("amount", bal.String())))
		}
		if st.Status == "open" {
			st.Status, st.Closed = "refunded", epoch
			setTask(store, id, st)
		}
	}
	return nil
}

// treasuryAccount es la tesorería de la política (la cuenta sin clave si está gobernada).
func (e Engine) treasuryAccount(ctx sdk.Context) sdk.AccAddress {
	if a, err := sdk.AccAddressFromBech32(e.policy(ctx).TreasuryAccount); err == nil {
		return a
	}
	return TreasuryAddress()
}

// TaskStatus devuelve el estado de un trabajo (consultas y pruebas).
func (e Engine) TaskStatus(ctx sdk.Context, id string) string {
	t, _ := getTask(ctx.KVStore(e.Store), id)
	return t.Status
}
