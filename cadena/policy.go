package settlement

import (
	"crypto/ed25519"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	sdk "github.com/cosmos/cosmos-sdk/types"
)

// GenesisPolicy is opt-in. Absence preserves the original one-signer chain.
type GenesisPolicy struct {
	Committee        []string          `json:"committee"`
	Threshold        int               `json:"threshold"`
	MinInviterEpochs uint64            `json:"min_inviter_epochs"`
	MaxReferralDepth *int              `json:"max_referral_depth"`
	Operators        map[string]string `json:"operators"`
	Bond             int64             `json:"bond_unint"`
	// Emisión v0.7.4, regla 13: parte de tesorería de cada pago, en puntos básicos (700 = 7 %).
	// Mientras quede deuda del fondo puente (BridgeDebt, en unint), esa parte no se acuña y salda la deuda.
	TreasuryBps     int64  `json:"treasury_bps"`
	TreasuryAccount string `json:"treasury_account"`
	// Tesorería gobernada (treasury_gov.go): la cuenta es TreasuryAddress() y solo la mueven los nodos votando.
	TreasuryGoverned bool  `json:"treasury_governed"`
	BridgeDebt       int64 `json:"bridge_debt_unint"`
	// Fondo puente: saldo inicial F (unint), importe fijo del préstamo L y devolución phi en puntos básicos (2900 = 29 %).
	BridgeFund int64 `json:"bridge_fund_unint"`
	LoanUnint  int64 `json:"loan_unint"`
	PhiBps     int64 `json:"phi_bps"`
	// Cuentas de los operadores invitados del génesis: sus préstamos dan peso de voto (regla 9).
	GenesisBorrowers []string `json:"genesis_borrowers"`
	// Referidos del génesis: cuenta invitada -> cuenta que invita. Sirve para los nodos cuya cuenta no
	// tiene clave para firmar MsgRegisterReferral (cuentas de nodo de la app).
	GenesisReferrals map[string]string `json:"genesis_referrals,omitempty"`
	// Monedas con que pagan los laboratorios (client_tasks.go): solo stablecoins, p. ej. el USDT de Kava
	// y el USDC de Noble por IBC ("ibc/…"). Lo que llegue en otra moneda se devuelve. Los nodos pueden
	// añadir o retirar monedas votando (treasury_gov.go). Vacía y sin tesorería gobernada: cualquiera.
	PaymentDenoms []string `json:"payment_denoms"`
	// Generador de pruebas del génesis (Protocolo Ligero 2.2): versión y huella sha256 de su código.
	// Las versiones siguientes las aprueban los nodos votando (treasury_gov.go). Vacío: sin comprobar.
	GeneratorVersion string `json:"generator_version"`
	GeneratorHash    string `json:"generator_hash"`
	// Motor de inferencia del génesis (software_gov.go): versión y huella sha256 de su manifiesto
	// (binarios por plataforma con su sha256). Los siguientes los aprueban los nodos. Vacío: sin comprobar.
	EngineVersion string `json:"engine_version,omitempty"`
	EngineHash    string `json:"engine_hash,omitempty"`
	// Retirada del depósito propio (withdrawals.go): épocas de espera. 0 = 168 (7 días).
	DepositWaitEpochs int64 `json:"deposit_wait_epochs,omitempty"`
	// Validadores abiertos después del génesis (validators.go). Falso en el piloto.
	OpenValidators bool `json:"open_validators,omitempty"`
}
type CertifierSig struct {
	Signer    string `json:"signer"`
	Signature string `json:"signature"`
}

func validPublic(s string) bool {
	b, err := hex.DecodeString(s)
	return err == nil && len(b) == 32 && hex.EncodeToString(b) == s
}
func (e Engine) initPolicy(ctx sdk.Context, p GenesisPolicy) error {
	if p.Threshold < 1 || p.Threshold > len(p.Committee) || p.Bond < 0 || (p.MaxReferralDepth != nil && *p.MaxReferralDepth < 0) {
		return errors.New("invalid genesis policy")
	}
	seen := map[string]bool{}
	for _, s := range p.Committee {
		if !validPublic(s) || seen[s] {
			return errors.New("invalid or duplicate certifier")
		}
		seen[s] = true
	}
	for k, v := range p.Operators {
		if !validPublic(k) || v == "" || len(e.Accounts[k]) == 0 {
			return errors.New("invalid operator registry")
		}
	}
	if p.BridgeFund < 0 || p.LoanUnint < 0 || p.PhiBps < 0 || p.PhiBps > 10000 || ((p.BridgeFund > 0 || p.LoanUnint > 0) && (p.LoanUnint == 0 || p.PhiBps == 0)) {
		return errors.New("invalid bridge fund policy")
	}
	if err := checkGovernedTreasury(p); err != nil {
		return err
	}
	if p.TreasuryBps < 0 || p.TreasuryBps > 10000 || p.BridgeDebt < 0 {
		return errors.New("invalid treasury policy")
	}
	if p.TreasuryBps > 0 {
		if _, err := sdk.AccAddressFromBech32(p.TreasuryAccount); err != nil {
			return errors.New("treasury requires a valid treasury account")
		}
	}
	if p.Bond > 0 && len(p.Operators) == 0 {
		return errors.New("bond requires operator registry")
	}
	refs := map[string]string{}
	for inv, by := range p.GenesisReferrals {
		a, err1 := sdk.AccAddressFromBech32(inv)
		b, err2 := sdk.AccAddressFromBech32(by)
		if err1 != nil || err2 != nil || a.Equals(b) {
			return errors.New("invalid genesis referral")
		}
		refs[a.String()] = b.String()
	}
	for inv := range refs { // sin ciclos
		seenRef := map[string]bool{inv: true}
		for cur := refs[inv]; cur != ""; cur = refs[cur] {
			if seenRef[cur] {
				return errors.New("genesis referral cycle")
			}
			seenRef[cur] = true
		}
	}
	store := ctx.KVStore(e.Store)
	if store.Has([]byte{7}) {
		return errors.New("policy already initialized")
	}
	b, err := json.Marshal(p)
	if err != nil {
		return err
	}
	store.Set([]byte{7}, b)
	for inv, by := range p.GenesisReferrals {
		store.Set(referralKey(2, sdk.MustAccAddressFromBech32(inv)), sdk.MustAccAddressFromBech32(by))
	}
	initBridgeFund(store, p)
	if p.BridgeDebt > 0 {
		store.Set(bridgeDebtKey, binary.BigEndian.AppendUint64(nil, uint64(p.BridgeDebt)))
	}
	return nil
}
func (e Engine) policy(ctx sdk.Context) GenesisPolicy {
	raw := ctx.KVStore(e.Store).Get([]byte{7})
	if raw == nil {
		cs := make([]string, len(e.Committee))
		for i, k := range e.Committee {
			cs[i] = hex.EncodeToString(k)
		}
		return GenesisPolicy{Committee: cs, Threshold: e.QuorumThreshold}
	}
	var p GenesisPolicy
	if err := json.Unmarshal(raw, &p); err != nil {
		panic(err)
	}
	return p
}
func (p GenesisPolicy) verify(packet CertifiedExport) error {
	sigs := packet.Signatures
	if packet.Signature != "" {
		if len(sigs) != 0 || p.Threshold != 1 || len(p.Committee) != 1 {
			return errors.New("invalid legacy certificate")
		}
		sigs = []CertifierSig{{p.Committee[0], packet.Signature}}
	}
	if len(sigs) < p.Threshold || len(sigs) > len(p.Committee) {
		return errors.New("invalid signature count")
	}
	available := map[string]bool{}
	for _, key := range p.Committee {
		available[key] = true
	}
	msg := append([]byte(domain), packet.Checkpoint...)
	for _, s := range sigs {
		key, _ := hex.DecodeString(s.Signer)
		sig, err := hex.DecodeString(s.Signature)
		if !available[s.Signer] || len(key) != 32 || err != nil || !ed25519.Verify(key, msg, sig) {
			return errors.New("invalid certifier signature")
		}
		delete(available, s.Signer)
	}
	return nil
}
