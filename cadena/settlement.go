package settlement

import (
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"sort"

	storetypes "cosmossdk.io/store/types"
	sdk "github.com/cosmos/cosmos-sdk/types"
	bankkeeper "github.com/cosmos/cosmos-sdk/x/bank/keeper"
)

const Denom = "unint"
const module = "nint"
const domain = "NINT:CHECKPOINT:1\x00"

var headKey = []byte{1}

type CertifiedExport struct {
	Signatures []CertifierSig  `json:"signatures,omitempty"`
	Checkpoint json.RawMessage `json:"checkpoint"`
	Signature  string          `json:"signature"`
	Chain      json.RawMessage `json:"chain"`
}

type Head struct {
	Height int    `json:"height"`
	Tip    string `json:"tip"`
}

type Engine struct {
	Bank            bankkeeper.BaseKeeper
	Store           *storetypes.KVStoreKey
	Committee       []ed25519.PublicKey
	QuorumThreshold int
	Network         string
	Accounts        map[string]sdk.AccAddress
}

func (e Engine) Init(ctx sdk.Context, head Head) error {
	store := ctx.KVStore(e.Store)
	if store.Has(headKey) {
		return errors.New("settlement already initialized")
	}
	raw, err := json.Marshal(head)
	if err != nil {
		return err
	}
	store.Set(headKey, raw)
	return nil
}

func (e Engine) Apply(ctx sdk.Context, packet CertifiedExport) error {
	policy := e.policy(ctx)
	if err := policy.verify(packet); err != nil {
		return err
	}
	var checkpoint struct {
		Head
		Network string `json:"network"`
		Export  string `json:"export_sha256"`
	}
	if err := json.Unmarshal(packet.Checkpoint, &checkpoint); err != nil {
		return err
	}
	hash := sha256.Sum256(packet.Chain)
	if checkpoint.Network != e.Network || checkpoint.Export != hex.EncodeToString(hash[:]) {
		return errors.New("wrong network or export hash")
	}

	var export struct {
		Epochs []struct {
			Manifest struct {
				Epoch    int    `json:"epoch"`
				Network  string `json:"network"`
				Previous string `json:"previous"`
				Asset    string `json:"asset_id"`
				Cases    []struct {
					Node string `json:"node"`
				} `json:"model_cases"`
				Pairs     [][]int `json:"audit_pairs"`
				CreditCap *int64  `json:"credit_cap"`
				Sorteo    *struct {
					Vdf *struct {
						Salida string `json:"salida"`
					} `json:"vdf"`
				} `json:"sorteo"`
				Emision *struct {
					Hora *int64 `json:"hora"`
				} `json:"emision"`
				Generador *struct {
					Version string `json:"version"`
					Huella  string `json:"huella"`
				} `json:"generador"`
				Motor *struct {
					Version string `json:"version"`
					Huella  string `json:"huella"`
				} `json:"motor"`
			} `json:"manifest"`
		} `json:"epochs"`
		Result struct {
			ChainTip string `json:"chain_tip"`
			Epochs   []struct {
				Epoch   int              `json:"epoch"`
				History string           `json:"history_sha256"`
				Credits map[string]int64 `json:"credits"`
				Fines   map[string]int64 `json:"fines"`
				Idle    []string         `json:"idle"`
				Claims  []struct {
					Node    string `json:"node"`
					Account string `json:"account"`
					Proof   string `json:"proof"`
					// Reclamo v2 (código de reclamo de la app): llave de reclamo y permiso del nodo.
					ClaimKey string `json:"claim_key,omitempty"`
					Permit   string `json:"permit,omitempty"`
				} `json:"claims"`
				Delegations []NodeDelegation `json:"delegations"`
				// Cambio del comité certificador, aprobado por el comité actual al firmar esta época.
				CommitteeUpdate *CommitteeUpdate `json:"committee_update"`
				EscalationRequests  []EscalationRequest  `json:"escalation_requests"`
				EscalationDecisions []EscalationDecision `json:"escalation_decisions"`
				TreasuryProposals   []TreasuryProposal   `json:"treasury_proposals"`
				TreasuryVotes       []TreasuryVote       `json:"treasury_votes"`
				ClientTasks         []ClientTask         `json:"client_tasks"`
				Referrals           []NodeReferral       `json:"referrals"`
				Withdrawals         []DepositWithdrawal  `json:"deposit_withdrawals"`
				ValidatorRequests   []ValidatorRequest   `json:"validator_requests"`
			} `json:"epochs"`
		} `json:"result"`
	}
	if err := json.Unmarshal(packet.Chain, &export); err != nil {
		return err
	}
	// El export trae toda la historia o, con liquidación corta, solo la última época (la que se aplica;
	// la continuidad la da manifest.previous = tip ya liquidado). Así el paquete no crece con las épocas.
	full := len(export.Epochs) == checkpoint.Height && len(export.Result.Epochs) == checkpoint.Height
	short := len(export.Epochs) == 1 && len(export.Result.Epochs) == 1
	if checkpoint.Height < 1 || !(full || short) || export.Result.ChainTip != checkpoint.Tip {
		return errors.New("checkpoint height or tip does not match export")
	}
	last := len(export.Epochs) - 1
	var previous Head
	raw := ctx.KVStore(e.Store).Get(headKey)
	if raw == nil {
		return errors.New("settlement has no initialized head")
	}
	if err := json.Unmarshal(raw, &previous); err != nil {
		return err
	}
	manifest := export.Epochs[last].Manifest
	summary := export.Result.Epochs[last]
	if checkpoint.Height != previous.Height+1 || manifest.Previous != previous.Tip ||
		manifest.Epoch != checkpoint.Height || summary.Epoch != checkpoint.Height ||
		summary.History != checkpoint.Tip || manifest.Network != e.Network {
		return errors.New("checkpoint does not extend current settlement head")
	}
	if manifest.Asset != "nint-test-credit-v1" || manifest.CreditCap == nil || *manifest.CreditCap < 0 {
		return errors.New("missing or unsupported issuance policy")
	}

	if len(policy.Operators) > 0 {
		if len(manifest.Pairs) == 0 {
			return errors.New("operator policy requires paired assignments")
		}
		covered := map[int]bool{}
		assigned := map[string]bool{}
		for _, pair := range manifest.Pairs {
			if len(pair) != 2 {
				return errors.New("invalid pair")
			}
			operators := map[string]bool{}
			for _, idx := range pair {
				if idx < 1 || idx > len(manifest.Cases) || covered[idx] {
					return errors.New("invalid assignment index")
				}
				node := manifest.Cases[idx-1].Node
				op := policy.Operators[node]
				pub, _ := hex.DecodeString(node)
				if op == "" || operators[op] || !ctx.KVStore(e.Store).Has(append([]byte{8}, pub...)) {
					return errors.New("unqualified or repeated operator")
				}
				covered[idx] = true
				operators[op] = true
				assigned[node] = true
			}
		}
		if len(covered) != len(manifest.Cases) {
			return errors.New("incomplete pair coverage")
		}
		for node := range summary.Credits {
			if !assigned[node] {
				return errors.New("unassigned reward")
			}
		}
	}
	remaining := *manifest.CreditCap
	names := make([]string, 0, len(summary.Credits))
	for node, credit := range summary.Credits {
		if credit < 1 || credit > remaining || len(e.rewardAccount(ctx, node)) == 0 {
			return errors.New("invalid allocation or epoch cap exceeded")
		}
		remaining -= credit
		names = append(names, node)
	}
	sort.Strings(names)
	cache, commit := ctx.CacheContext()
	// La hora de la época (regla 1): la del calendario de emisión si viene, si no la altura - 1.
	hour := int64(checkpoint.Height - 1)
	if manifest.Emision != nil && manifest.Emision.Hora != nil {
		hour = *manifest.Emision.Hora
	}
	bridgeTerm(cache.KVStore(e.Store), hour)
	// Generador de pruebas: solo vale la versión que los nodos aprobaron para esta época.
	if manifest.Generador != nil {
		if err := e.checkGenerator(cache, uint64(checkpoint.Height), manifest.Generador.Version, manifest.Generador.Huella); err != nil {
			return err
		}
	}
	// Motor de inferencia: solo vale el que los nodos aprobaron para esta época (software_gov.go).
	motorV, motorH := "", ""
	if manifest.Motor != nil {
		motorV, motorH = manifest.Motor.Version, manifest.Motor.Huella
	}
	if err := e.checkEngine(cache, uint64(checkpoint.Height), motorV, motorH); err != nil {
		return err
	}
	// Faro de la época (para sortear comités de escalada en épocas siguientes).
	if manifest.Sorteo != nil && manifest.Sorteo.Vdf != nil {
		if out, err := hex.DecodeString(manifest.Sorteo.Vdf.Salida); err == nil && len(out) > 0 {
			storeFaro(cache.KVStore(e.Store), uint64(checkpoint.Height), out)
		}
	}
	// Escaladas: con el peso de voto y las cuentas de antes de los reclamos y los pagos de esta época
	// (lo mismo que lee el preparador con `nintred pesos`).
	if err := e.applyEscalations(cache, summary.EscalationRequests, summary.EscalationDecisions); err != nil {
		return err
	}
	// Reclamos de cuenta certificados por el comité: van antes del pago, para que lo de esta época
	// llegue ya a la cuenta elegida. Uno que la cadena no acepte se salta sin tumbar la época.
	for _, c := range summary.Claims {
		account, err1 := sdk.AccAddressFromBech32(c.Account)
		proof, err2 := hex.DecodeString(c.Proof)
		one, keep := cache.CacheContext()
		bind := func() error { return e.BindAuditor(one, account, c.Node, proof) }
		if c.ClaimKey != "" || c.Permit != "" {
			bind = func() error {
				permit, err := hex.DecodeString(c.Permit)
				if err != nil {
					return err
				}
				return e.BindAuditorWithPermit(one, account, c.Node, c.ClaimKey, permit, proof)
			}
		}
		if err1 == nil && err2 == nil && bind() == nil {
			keep()
			cache.EventManager().EmitEvent(sdk.NewEvent("nint_claimed",
				sdk.NewAttribute("node", c.Node), sdk.NewAttribute("account", c.Account)))
		}
	}
	// Referidos firmados por nodos de la app ("me invitó X"): también antes del pago, para que el primer
	// cobro del invitado ya suba el 5 %. Uno que la cadena no acepte (p. ej. el invitado ya cobró) se salta.
	for _, r := range summary.Referrals {
		one, keep := cache.CacheContext()
		if e.applyNodeReferral(one, r) == nil {
			keep()
			cache.EventManager().EmitEvent(sdk.NewEvent("nint_referred",
				sdk.NewAttribute("node", r.Node), sdk.NewAttribute("inviter", r.Inviter)))
		}
	}
	if err := e.payRewards(cache, names, summary.Credits); err != nil {
		return err
	}
	if err := e.applyFaults(cache, summary.Fines, summary.Idle); err != nil {
		return err
	}
	// Retiradas del depósito propio: las peticiones de esta época entran en espera y se entrega lo
	// que ya cumplió la espera. Después de las multas, para que una multa de esta época aún alcance.
	for _, w := range summary.Withdrawals {
		one, keep := cache.CacheContext()
		if e.applyWithdrawal(one, uint64(checkpoint.Height), w) == nil {
			keep()
			cache.EventManager().EmitEvent(sdk.NewEvent("nint_withdrawal_requested",
				sdk.NewAttribute("node", w.Node), sdk.NewAttribute("amount", fmt.Sprint(w.Amount))))
		}
	}
	if err := e.releaseWithdrawals(cache, uint64(checkpoint.Height)); err != nil {
		return err
	}
	// Validadores abiertos: peticiones, faltas y, cada 168 épocas, sorteo de plazas con el faro.
	seed := cache.KVStore(e.Store).Get(faroKey(uint64(checkpoint.Height)))
	if seed == nil {
		seed = []byte(checkpoint.Tip)
	}
	e.settleValidators(cache, uint64(checkpoint.Height), seed, summary.ValidatorRequests)
	// Pagos de clientes: cajas por trabajo, 80 % a los nodos y 20 % a la tesorería; devoluciones.
	if err := e.applyClientTasks(cache, uint64(checkpoint.Height), summary.ClientTasks); err != nil {
		return err
	}
	// Tesorería votada por los nodos: propuestas, votos y pagos aprobados (decide la cadena).
	// Delegaciones de voto: antes de contar votos, para que la de esta época ya valga.
	for _, d := range summary.Delegations {
		one, keep := cache.CacheContext()
		if e.applyDelegation(one, d) == nil {
			keep()
			cache.EventManager().EmitEvent(sdk.NewEvent("nint_delegated",
				sdk.NewAttribute("node", d.Node), sdk.NewAttribute("delegate", d.Delegate)))
		}
	}
	if err := e.applyTreasury(cache, uint64(checkpoint.Height), summary.TreasuryProposals, summary.TreasuryVotes); err != nil {
		return err
	}
	if summary.CommitteeUpdate != nil {
		if err := e.updateCommittee(cache, *summary.CommitteeUpdate); err != nil {
			return err
		}
		cache.EventManager().EmitEvent(sdk.NewEvent("nint_committee_updated",
			sdk.NewAttribute("threshold", fmt.Sprint(summary.CommitteeUpdate.Threshold))))
	}
	next, err := json.Marshal(checkpoint.Head)
	if err != nil {
		return err
	}
	cache.KVStore(e.Store).Set(headKey, next)
	cache.EventManager().EmitEvent(sdk.NewEvent("nint_settled",
		sdk.NewAttribute("tip", checkpoint.Tip),
		sdk.NewAttribute("issued", fmt.Sprint(*manifest.CreditCap-remaining)),
	))
	commit()
	return nil
}
