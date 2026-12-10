package settlement

// Tesorería gobernada por los nodos (decisión de Sebastián, 2026-12-04: opción A).
//
// La cuenta de tesorería es TreasuryAddress(): una dirección derivada sin clave privada, así que
// nadie (ni el fundador ni ningún firmante) puede mover sus fondos. Solo sale dinero de ella con una
// propuesta aprobada por los nodos:
//   - Propuesta: un nodo con peso de voto firma "pagar X unint a cosmos1… por <motivo>". Llega en una
//     época certificada; la cadena comprueba la firma, guarda la propuesta y fija los pesos de voto.
//   - Votos: cada nodo firma sí o no. Cuenta el primer voto válido de cada cuenta; los demás se
//     ignoran. Pesa el peso de voto (depósito propio + préstamos del génesis no devueltos).
//   - Decisión, que la calcula la propia cadena (nadie la certifica): al acabar el plazo de votación
//     (VotingEpochs épocas) se aprueba si votó al menos la mitad del peso, 2/3 de lo votado dice sí
//     y votaron al menos 3 cuentas. Aprobada, espera TimelockEpochs épocas (para que todos puedan
//     verla) y se paga si hay saldo; si no hay saldo, caduca.
// Los mismos umbrales que las escaladas (regla 8).
//
// Monedas de pago: una propuesta con "denom" no paga nada; si se aprueba, la cadena admite (o con
// "-" delante, deja de admitir) esa moneda en las cajas de los trabajos. Así los nodos deciden qué
// canal IBC trae el USDT/USDC de verdad: cualquiera puede abrir un canal, y una moneda "ibc/…" de un
// canal falso no vale nada hasta que los nodos la aprueban.

import (
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"sort"
	"strings"

	"cosmossdk.io/math"
	storetypes "cosmossdk.io/store/types"
	sdk "github.com/cosmos/cosmos-sdk/types"
)

const (
	treasuryProposalDomain = "NINT:TESORERIA-PROPUESTA:1\x00"
	treasuryVoteDomain     = "NINT:TESORERIA-VOTO:1\x00"
	treasuryDenomDomain    = "NINT:TESORERIA-MONEDA:1\x00"
	treasuryCoinDomain     = "NINT:TESORERIA-PAGO:1\x00"
	generatorDomain        = "NINT:GENERADOR-PROPUESTA:1\x00"
	// Una versión aprobada del generador se activa GeneratorActivationEpochs épocas después de la
	// espera, para que todos los nodos la descarguen y comprueben su huella (convivencia, paso 4).
	GeneratorActivationEpochs = 24
	VotingEpochs              = 168 // una semana de épocas de una hora
	TimelockEpochs            = 72  // tres días entre aprobar y pagar
	MaxProposalsPerEpoch      = 20
)

// TreasuryAddress es la cuenta de la tesorería: sin clave privada, solo la mueve una propuesta aprobada.
func TreasuryAddress() sdk.AccAddress {
	h := sha256.Sum256([]byte("NINT-TESORERIA-1"))
	return sdk.AccAddress(h[:20])
}

type TreasuryProposal struct {
	ID     string `json:"id"`
	Node   string `json:"node"`
	To     string `json:"to"`
	Amount int64  `json:"amount_unint"`
	Memo   string `json:"memo"`
	Denom  string `json:"denom,omitempty"` // propuesta de moneda de pago: no paga, admite o retira
	Coin   string `json:"coin,omitempty"`  // pago en otra moneda que NINT (p. ej. la stablecoin de los laboratorios)
	// Propuesta de versión del generador: no paga; registra versión y huella (sha256 del código).
	Generator       string `json:"generator,omitempty"`
	GeneratorHash   string `json:"generator_hash,omitempty"`
	GeneratorOrigin string `json:"generator_origin,omitempty"` // humano | maquina (fase 2)
	// Propuesta de versión de software (software_gov.go): motor de inferencia o app del nodo.
	Software        string `json:"software,omitempty"` // motor | app
	SoftwareVersion string `json:"software_version,omitempty"`
	SoftwareHash    string `json:"software_hash,omitempty"`
	Sig             string `json:"sig"`
}

type TreasuryVote struct {
	ID   string `json:"id"`
	Node string `json:"node"`
	Yes  bool   `json:"yes"`
	Sig  string `json:"sig"`
}

// Estado guardado de una propuesta.
type proposalState struct {
	To       string            `json:"to"`
	Amount   int64             `json:"amount"`
	Memo     string            `json:"memo"`
	Denom    string            `json:"denom,omitempty"`
	Coin     string            `json:"coin,omitempty"`
	Gen      string            `json:"generator,omitempty"`
	GenHash  string            `json:"generator_hash,omitempty"`
	GenOrig  string            `json:"generator_origin,omitempty"`
	Soft     string            `json:"software,omitempty"`
	SoftVer  string            `json:"software_version,omitempty"`
	SoftHash string            `json:"software_hash,omitempty"`
	Opened   uint64            `json:"opened"`
	Weights  map[string]uint64 `json:"weights"` // cuenta hex -> peso, fijado al proponer
	Votes    map[string]bool   `json:"votes"`   // cuenta hex -> sí/no
	Status   string            `json:"status"`  // voting | approved | paid | rejected | expired
	Approved uint64            `json:"approved,omitempty"`
}

func proposalKey(id string) []byte { return append([]byte{28}, []byte(id)...) }

func treasuryProposalMessage(chainID string, p TreasuryProposal) []byte {
	if p.Software != "" {
		return softwareProposalMessage(chainID, p)
	}
	if p.Generator != "" {
		return []byte(generatorDomain + chainID + "\x00" + p.ID + "\x00" + p.Generator + "\x00" + p.GeneratorHash +
			"\x00" + p.GeneratorOrigin + "\x00" + p.Memo)
	}
	if p.Denom != "" {
		return []byte(treasuryDenomDomain + chainID + "\x00" + p.ID + "\x00" + p.Denom + "\x00" + p.Memo)
	}
	if p.Coin != "" {
		return []byte(fmt.Sprintf("%s%s\x00%s\x00%s\x00%d\x00%s\x00%s", treasuryCoinDomain, chainID, p.ID, p.To, p.Amount, p.Coin, p.Memo))
	}
	return []byte(fmt.Sprintf("%s%s\x00%s\x00%s\x00%d\x00%s", treasuryProposalDomain, chainID, p.ID, p.To, p.Amount, p.Memo))
}

func treasuryVoteMessage(chainID, id string, yes bool) []byte {
	v := "no"
	if yes {
		v = "si"
	}
	return []byte(treasuryVoteDomain + chainID + "\x00" + id + "\x00" + v)
}

func getProposal(store storetypes.KVStore, id string) (proposalState, bool) {
	var p proposalState
	raw := store.Get(proposalKey(id))
	if raw == nil || json.Unmarshal(raw, &p) != nil {
		return p, false
	}
	return p, true
}

func setProposal(store storetypes.KVStore, id string, p proposalState) {
	raw, _ := json.Marshal(p) // mapas: json ordena las claves, determinista
	store.Set(proposalKey(id), raw)
}

// applyTreasury guarda propuestas y votos de una época certificada y avanza las propuestas abiertas.
// Lo inválido se ignora; nunca tumba la época.
func (e Engine) applyTreasury(ctx sdk.Context, epoch uint64, proposals []TreasuryProposal, votes []TreasuryVote) error {
	store := ctx.KVStore(e.Store)
	for i, p := range proposals {
		if i >= MaxProposalsPerEpoch {
			break
		}
		if p.ID == "" || len(p.ID) > 64 || len(p.Memo) > 280 || store.Has(proposalKey(p.ID)) {
			continue
		}
		if p.Software != "" {
			if !validSoftwareProposal(p) {
				continue
			}
		} else if p.Generator != "" {
			if h, err := hex.DecodeString(p.GeneratorHash); err != nil || len(h) != 32 || len(p.Generator) > 64 || p.Denom != "" ||
				(p.GeneratorOrigin != "humano" && p.GeneratorOrigin != "maquina") {
				continue
			}
		} else if p.Denom != "" {
			if sdk.ValidateDenom(strings.TrimPrefix(p.Denom, "-")) != nil {
				continue
			}
		} else if _, err := sdk.AccAddressFromBech32(p.To); err != nil || p.Amount < 1 ||
			(p.Coin != "" && sdk.ValidateDenom(p.Coin) != nil) {
			continue
		}
		if !verifyNodeSig(p.Node, treasuryProposalMessage(ctx.ChainID(), p), p.Sig) {
			continue
		}
		weights, _ := e.voters(ctx, nil)
		if weights[string(e.rewardAccount(ctx, p.Node))] == 0 {
			continue // solo propone quien tiene peso de voto
		}
		w := map[string]uint64{}
		for a, x := range weights {
			w[hex.EncodeToString([]byte(a))] = x
		}
		if p.Denom != "" || p.Generator != "" || p.Software != "" {
			p.To, p.Amount, p.Coin = "", 0, ""
		}
		setProposal(store, p.ID, proposalState{To: p.To, Amount: p.Amount, Memo: p.Memo, Denom: p.Denom, Coin: p.Coin,
			Gen: p.Generator, GenHash: p.GeneratorHash, GenOrig: p.GeneratorOrigin,
			Soft: p.Software, SoftVer: p.SoftwareVersion, SoftHash: p.SoftwareHash, Opened: epoch,
			Weights: w, Votes: map[string]bool{}, Status: "voting"})
		ctx.EventManager().EmitEvent(sdk.NewEvent("nint_treasury_proposal", sdk.NewAttribute("id", p.ID)))
	}
	for _, v := range votes {
		p, ok := getProposal(store, v.ID)
		if !ok || p.Status != "voting" || epoch >= p.Opened+VotingEpochs {
			continue
		}
		a := hex.EncodeToString(e.rewardAccount(ctx, v.Node))
		if _, voted := p.Votes[a]; voted || p.Weights[a] == 0 ||
			!verifyNodeSig(v.Node, treasuryVoteMessage(ctx.ChainID(), v.ID, v.Yes), v.Sig) {
			continue
		}
		p.Votes[a] = v.Yes
		setProposal(store, v.ID, p)
	}
	return e.advanceTreasury(ctx, epoch)
}

// advanceTreasury decide las votaciones que acabaron y paga las aprobadas tras la espera.
func (e Engine) advanceTreasury(ctx sdk.Context, epoch uint64) error {
	store := ctx.KVStore(e.Store)
	it := storetypes.KVStorePrefixIterator(store, []byte{28})
	var ids []string
	for ; it.Valid(); it.Next() {
		ids = append(ids, string(it.Key()[1:]))
	}
	it.Close()
	sort.Strings(ids)
	for _, id := range ids {
		p, _ := getProposal(store, id)
		switch {
		case p.Status == "voting" && epoch >= p.Opened+VotingEpochs:
			var total, yes, no uint64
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
			voted := yes + no
			if len(p.Votes) >= 3 && 2*voted >= total && 3*yes >= 2*voted {
				p.Status, p.Approved = "approved", epoch
			} else {
				p.Status = "rejected"
			}
			setProposal(store, id, p)
			ctx.EventManager().EmitEvent(sdk.NewEvent("nint_treasury_decided",
				sdk.NewAttribute("id", id), sdk.NewAttribute("status", p.Status)))
		case p.Status == "approved" && epoch >= p.Approved+TimelockEpochs && p.Soft != "":
			from := registerSoftware(ctx, store, epoch, p)
			p.Status = "paid"
			setProposal(store, id, p)
			ctx.EventManager().EmitEvent(sdk.NewEvent("nint_software_registered", sdk.NewAttribute("id", id),
				sdk.NewAttribute("software", p.Soft), sdk.NewAttribute("version", p.SoftVer),
				sdk.NewAttribute("from_epoch", fmt.Sprint(from))))
		case p.Status == "approved" && epoch >= p.Approved+TimelockEpochs && p.Gen != "":
			from := epoch + GeneratorActivationEpochs
			raw, _ := json.Marshal(generatorEntry{Version: p.Gen, Hash: p.GenHash, Origin: p.GenOrig, From: from})
			store.Set(generatorKey(from), raw)
			p.Status = "paid"
			setProposal(store, id, p)
			ctx.EventManager().EmitEvent(sdk.NewEvent("nint_generator_registered", sdk.NewAttribute("id", id),
				sdk.NewAttribute("version", p.Gen), sdk.NewAttribute("from_epoch", fmt.Sprint(from))))
		case p.Status == "approved" && epoch >= p.Approved+TimelockEpochs && p.Denom != "":
			if d, remove := strings.CutPrefix(p.Denom, "-"); remove {
				store.Delete(denomKey(d))
			} else {
				store.Set(denomKey(d), []byte{1})
			}
			p.Status = "paid"
			setProposal(store, id, p)
			ctx.EventManager().EmitEvent(sdk.NewEvent("nint_payment_denom",
				sdk.NewAttribute("id", id), sdk.NewAttribute("denom", p.Denom)))
		case p.Status == "approved" && epoch >= p.Approved+TimelockEpochs:
			to, err := sdk.AccAddressFromBech32(p.To)
			if err != nil {
				return err
			}
			coin := Denom
			if p.Coin != "" {
				coin = p.Coin // lo cobrado en stablecoins de los laboratorios también se gasta por voto
			}
			coins := sdk.NewCoins(sdk.NewInt64Coin(coin, p.Amount))
			if e.Bank.GetBalance(ctx, TreasuryAddress(), coin).Amount.LT(math.NewInt(p.Amount)) {
				p.Status = "expired"
			} else if err := e.Bank.SendCoins(ctx, TreasuryAddress(), to, coins); err != nil {
				return err
			} else {
				p.Status = "paid"
			}
			setProposal(store, id, p)
			ctx.EventManager().EmitEvent(sdk.NewEvent("nint_treasury_executed",
				sdk.NewAttribute("id", id), sdk.NewAttribute("status", p.Status)))
		}
	}
	return nil
}

// Registro de versiones del generador: clave {31}+época de activación (8 bytes) -> versión y huella.
type generatorEntry struct {
	Version string `json:"version"`
	Hash    string `json:"hash"`
	Origin  string `json:"origin"`
	From    uint64 `json:"from"`
}

func generatorKey(from uint64) []byte {
	k := make([]byte, 9)
	k[0] = 31
	binary.BigEndian.PutUint64(k[1:], from)
	return k
}

// activeGenerator es la versión que vale en la época: la última registrada con activación <= época,
// o la del génesis. Una sola versión activa por época (paso 5).
func (e Engine) activeGenerator(ctx sdk.Context, epoch uint64) (version, hash string) {
	g := e.generatorAt(ctx, epoch, false)
	return g.Version, g.Hash
}

// generatorAt: la versión activa en la época (humanOnly: la última de origen humano). La del génesis
// cuenta como humana.
func (e Engine) generatorAt(ctx sdk.Context, epoch uint64, humanOnly bool) generatorEntry {
	p := e.policy(ctx)
	it := storetypes.KVStoreReversePrefixIterator(ctx.KVStore(e.Store), []byte{31})
	defer it.Close()
	for ; it.Valid(); it.Next() {
		var g generatorEntry
		if json.Unmarshal(it.Value(), &g) == nil && g.From <= epoch && (!humanOnly || g.Origin != "maquina") {
			return g
		}
	}
	return generatorEntry{Version: p.GeneratorVersion, Hash: p.GeneratorHash, Origin: "humano"}
}

var errWrongGenerator = errors.New("epoch uses a generator version that is not the active one")

func (e Engine) checkGenerator(ctx sdk.Context, epoch uint64, version, hash string) error {
	g := e.generatorAt(ctx, epoch, false)
	if g.Hash == "" {
		return nil // red de prueba sin generador registrado
	}
	if g.Version == version && g.Hash == hash {
		return nil
	}
	// Retroceso automático (2.4): con una versión de máquina activa, vale siempre volver a la última humana.
	if h := e.generatorAt(ctx, epoch, true); g.Origin == "maquina" && h.Version == version && h.Hash == hash {
		return nil
	}
	return errWrongGenerator
}

func denomKey(d string) []byte { return append([]byte{30}, []byte(d)...) }

// paymentDenoms: monedas admitidas en las cajas = las de la política más las aprobadas por los nodos.
// all=true solo en redes sin tesorería gobernada y sin lista (pruebas): se admite cualquiera.
func (e Engine) paymentDenoms(ctx sdk.Context) (list []string, all bool) {
	p := e.policy(ctx)
	list = append(list, p.PaymentDenoms...)
	it := storetypes.KVStorePrefixIterator(ctx.KVStore(e.Store), []byte{30})
	for ; it.Valid(); it.Next() {
		list = append(list, string(it.Key()[1:]))
	}
	it.Close()
	return list, len(list) == 0 && !p.TreasuryGoverned
}

// Proposal devuelve el estado de una propuesta (para consultas y pruebas).
func (e Engine) Proposal(ctx sdk.Context, id string) (string, bool) {
	p, ok := getProposal(ctx.KVStore(e.Store), id)
	return p.Status, ok
}

var errTreasuryNotGoverned = errors.New("treasury account must be the governed treasury address")

// checkGovernedTreasury exige, si la política lo pide, que la tesorería sea la cuenta sin clave.
func checkGovernedTreasury(p GenesisPolicy) error {
	if p.TreasuryGoverned && p.TreasuryAccount != TreasuryAddress().String() {
		return errTreasuryNotGoverned
	}
	return nil
}

// GeneratorFromRaw da, desde el almacén en bruto (claves {7} y {31}), la versión activa en la época y
// la última humana (nintred generador, para el preparador de épocas).
func GeneratorFromRaw(raw map[string][]byte, epoch uint64) (active, human map[string]string) {
	var p GenesisPolicy
	_ = json.Unmarshal(raw[string([]byte{7})], &p)
	act := generatorEntry{Version: p.GeneratorVersion, Hash: p.GeneratorHash, Origin: "humano"}
	hum := act
	var keys []string
	for k := range raw {
		if len(k) == 9 && k[0] == 31 {
			keys = append(keys, k)
		}
	}
	sort.Strings(keys) // la época de activación va en big endian: orden de bytes = orden de épocas
	for _, k := range keys {
		var g generatorEntry
		if json.Unmarshal(raw[k], &g) != nil || g.From > epoch {
			continue
		}
		act = g
		if g.Origin != "maquina" {
			hum = g
		}
	}
	m := func(g generatorEntry) map[string]string {
		return map[string]string{"version": g.Version, "huella": g.Hash, "origen": g.Origin}
	}
	return m(act), m(hum)
}
