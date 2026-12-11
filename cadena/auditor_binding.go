package settlement

import (
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/hex"
	"errors"

	sdk "github.com/cosmos/cosmos-sdk/types"
)

const bindingDomain = "NINT:AUDITOR-ACCOUNT:1\x00"

func bindingMessage(chainID, auditKey, account string) []byte {
	return []byte(bindingDomain + chainID + "\x00" + auditKey + "\x00" + account)
}

// Reclamo v2: el nodo firma un permiso para una "llave de reclamo" derivada de su clave, y esa llave
// firma la cuenta. Así el código de reclamo de la app no lleva dirección ni llaves de dinero.
func permissionMessage(chainID, auditKey, claimKey string) []byte {
	return []byte("NINT:RECLAMO-PERMISO:1\x00" + chainID + "\x00" + auditKey + "\x00" + claimKey)
}

func claimAccountMessage(chainID, auditKey, account string) []byte {
	return []byte("NINT:RECLAMO-CUENTA:1\x00" + chainID + "\x00" + auditKey + "\x00" + account)
}

// BindAuditorWithPermit comprueba el reclamo v2 y vincula la cuenta como BindAuditor.
func (e Engine) BindAuditorWithPermit(ctx sdk.Context, account sdk.AccAddress, auditKey, claimKey string, permit, proof []byte) error {
	if account.Empty() {
		return errors.New("invalid recipient")
	}
	public, err1 := hex.DecodeString(auditKey)
	ck, err2 := hex.DecodeString(claimKey)
	if err1 != nil || err2 != nil || len(public) != ed25519.PublicKeySize || len(ck) != ed25519.PublicKeySize ||
		claimKey == auditKey ||
		!ed25519.Verify(ed25519.PublicKey(public), permissionMessage(ctx.ChainID(), auditKey, claimKey), permit) ||
		!ed25519.Verify(ed25519.PublicKey(ck), claimAccountMessage(ctx.ChainID(), auditKey, account.String()), proof) {
		return errors.New("invalid claim permit")
	}
	return e.bindVerified(ctx, account, auditKey, public)
}

func (e Engine) BindAuditor(ctx sdk.Context, account sdk.AccAddress, auditKey string, proof []byte) error {
	if account.Empty() {
		return errors.New("invalid recipient")
	}
	public, err := hex.DecodeString(auditKey)
	if err != nil || len(public) != ed25519.PublicKeySize ||
		!ed25519.Verify(ed25519.PublicKey(public), bindingMessage(ctx.ChainID(), auditKey, account.String()), proof) {
		return errors.New("invalid auditor proof")
	}
	return e.bindVerified(ctx, account, auditKey, public)
}

func (e Engine) bindVerified(ctx sdk.Context, account sdk.AccAddress, auditKey string, public []byte) error {
	store := ctx.KVStore(e.Store)
	key := append([]byte{6}, public...)
	if store.Has(key) {
		return errors.New("auditor payout account is already bound")
	}
	p := e.policy(ctx)
	if len(p.Operators) > 0 {
		op := p.Operators[auditKey]
		if op == "" {
			return errors.New("unregistered operator")
		}
		if p.Bond > 0 {
			if err := e.Bank.SendCoinsFromAccountToModule(ctx, account, module, sdk.NewCoins(sdk.NewInt64Coin(Denom, p.Bond))); err != nil {
				return err
			}
		}
		store.Set(append([]byte{8}, public...), []byte(op))
	}
	// Un nodo de alta abierta (sin cuenta en el génesis) reclama aquí lo que cobró en su cuenta
	// derivada: pasan a la cuenta nueva el saldo, el depósito propio y el préstamo puente con su
	// deuda, para que reclamar no sirva para dejar atrás deudas ni multas.
	// Lo mismo para un nodo del génesis con cuenta propia en red.json, salvo que esa cuenta la
	// compartan varios nodos (entonces el saldo no es solo suyo y se queda donde está).
	from := e.Accounts[auditKey]
	if len(from) == 0 {
		from = NodeAccount(auditKey)
	}
	if !e.sharedGenesisAccount(auditKey, from) {
		if err := e.moveNodeAccount(ctx, from, account); err != nil {
			return err
		}
	}
	store.Set(key, account)
	return nil
}

// sharedGenesisAccount dice si otro nodo del génesis cobra en la misma cuenta.
func (e Engine) sharedGenesisAccount(node string, acct sdk.AccAddress) bool {
	for other, a := range e.Accounts {
		if other != node && a.Equals(acct) {
			return true
		}
	}
	return false
}

func (e Engine) moveNodeAccount(ctx sdk.Context, from, to sdk.AccAddress) error {
	if from.Equals(to) {
		return errors.New("invalid recipient")
	}
	store := ctx.KVStore(e.Store)
	moveReferral(store, from, to)
	if loan, live := getLoan(store, from); live {
		if _, busy := getLoan(store, to); busy {
			return errors.New("recipient already has a bridge loan")
		}
		setLoan(store, to, loan)
		store.Delete(loanKey(from))
	}
	if own := getU(store, ownDepositKey(from)); own > 0 {
		setU(store, ownDepositKey(to), getU(store, ownDepositKey(to))+own)
		store.Delete(ownDepositKey(from))
	}
	if coins := e.Bank.GetAllBalances(ctx, from); !coins.IsZero() {
		return e.Bank.SendCoins(ctx, from, to, coins)
	}
	return nil
}

func (e Engine) rewardAccount(ctx sdk.Context, node string) sdk.AccAddress {
	public, err := hex.DecodeString(node)
	if err == nil && len(public) == ed25519.PublicKeySize {
		if account := ctx.KVStore(e.Store).Get(append([]byte{6}, public...)); len(account) > 0 {
			return sdk.AccAddress(account)
		}
	}
	if account := e.Accounts[node]; len(account) > 0 {
		return account
	}
	if err == nil && len(public) == ed25519.PublicKeySize {
		return NodeAccount(node)
	}
	return nil
}

// NodeAccount es la cuenta de un nodo que entró por alta abierta y aún no vinculó otra: una
// dirección derivada de su clave, sin clave privada, así que nadie puede gastar desde ella hasta
// que el nodo la reclame con su firma. Así la red no depende de una lista fija de cuentas.
func NodeAccount(node string) sdk.AccAddress {
	h := sha256.Sum256([]byte("NINT-NODO-CUENTA-1\x00" + node))
	return sdk.AccAddress(h[:20])
}
