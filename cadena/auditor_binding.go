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

func (e Engine) BindAuditor(ctx sdk.Context, account sdk.AccAddress, auditKey string, proof []byte) error {
	if account.Empty() {
		return errors.New("invalid recipient")
	}
	public, err := hex.DecodeString(auditKey)
	if err != nil || len(public) != ed25519.PublicKeySize ||
		!ed25519.Verify(ed25519.PublicKey(public), bindingMessage(ctx.ChainID(), auditKey, account.String()), proof) {
		return errors.New("invalid auditor proof")
	}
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
	if len(e.Accounts[auditKey]) == 0 {
		if err := e.moveNodeAccount(ctx, NodeAccount(auditKey), account); err != nil {
			return err
		}
	}
	store.Set(key, account)
	return nil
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
