package settlement

// Fondo puente (NINT_Verificacion v0.4.1 regla 12, emisión v0.7.4 reglas 12-15).
// Presta el depósito de entrada a cualquier clave, sin identidad, un préstamo por clave.
// Nadie espera (decisión de Sebastián, 2026-12-03): si el fondo alcanza, el préstamo sale del
// fondo; si no alcanza (o el freno está puesto), se concede igual como préstamo de entrada
// "virtual": mismo importe, bloqueado, no retirable ni transferible, no sale del fondo y no es
// moneda en circulación. Se devuelve igual, con phi de cada pago, y lo devuelto pasa a ser depósito
// propio. Los nodos con depósito prestado (de los dos tipos) están en muestreo completo y su
// depósito prestado no da voto en escaladas ni comités. Se devuelve con phi (29 %) de cada pago del nodo; lo devuelto
// vuelve al saldo libre del fondo y pasa a ser depósito propio del nodo.
//
// Plazo de la deuda y recarga desde tesorería: bridge_term.go. Pendiente: el mensaje de
// transacción que llama a RequestLoan (por ahora se llama desde la máquina de estado y las pruebas).

import (
	"encoding/binary"
	"errors"

	storetypes "cosmossdk.io/store/types"
	sdk "github.com/cosmos/cosmos-sdk/types"
)

var (
	fundFreeKey = []byte{10} // saldo libre del fondo (unint)
	fundBaseKey = []byte{18} // F + recargas - destruido
	brakeKey    = []byte{14} // freno automático: los préstamos nuevos no salen del fondo
)

func loanKey(a sdk.AccAddress) []byte       { return append([]byte{11}, a...) }
func ownDepositKey(a sdk.AccAddress) []byte { return append([]byte{15}, a...) }

func getU(store storetypes.KVStore, k []byte) uint64 {
	if b := store.Get(k); len(b) == 8 {
		return binary.BigEndian.Uint64(b)
	}
	return 0
}
func setU(store storetypes.KVStore, k []byte, v uint64) {
	store.Set(k, binary.BigEndian.AppendUint64(nil, v))
}

// Loan es un préstamo vivo: Granted es L en su época de concesión, Repaid lo devuelto (D),
// Fines las multas cobradas mientras dura (M), Virtual si no salió del fondo y Genesis si es
// de un operador invitado del génesis (solo esos préstamos dan peso de voto).
type Loan struct {
	Granted, Repaid, Fines uint64
	Virtual, Genesis       bool
}

func decodeLoan(b []byte) (Loan, bool) {
	if len(b) != 25 {
		return Loan{}, false
	}
	return Loan{Granted: binary.BigEndian.Uint64(b[:8]), Repaid: binary.BigEndian.Uint64(b[8:16]),
		Fines: binary.BigEndian.Uint64(b[16:24]), Virtual: b[24]&1 == 1, Genesis: b[24]&2 == 2}, true
}

func getLoan(store storetypes.KVStore, a sdk.AccAddress) (Loan, bool) {
	return decodeLoan(store.Get(loanKey(a)))
}

func setLoan(store storetypes.KVStore, a sdk.AccAddress, l Loan) {
	flags := byte(0)
	if l.Virtual {
		flags |= 1
	}
	if l.Genesis {
		flags |= 2
	}
	b := binary.BigEndian.AppendUint64(nil, l.Granted)
	b = binary.BigEndian.AppendUint64(b, l.Repaid)
	b = binary.BigEndian.AppendUint64(b, l.Fines)
	store.Set(loanKey(a), append(b, flags))
}

// Deposit es el depósito total (propio + prestado): L - M con préstamo vivo, si no el propio.
func (l Loan) Deposit() uint64 { return sat(l.Granted, l.Fines) }

// Debt es lo que falta devolver: L - D.
func (l Loan) Debt() uint64 { return sat(l.Granted, l.Repaid) }

// Own es la parte propia del depósito mientras el préstamo vive: max(0, D - M).
func (l Loan) Own() uint64 { return sat(l.Repaid, l.Fines) }

func sat(a, b uint64) uint64 {
	if a < b {
		return 0
	}
	return a - b
}

func initBridgeFund(store storetypes.KVStore, p GenesisPolicy) {
	if p.BridgeFund > 0 {
		setU(store, fundFreeKey, uint64(p.BridgeFund))
		setU(store, fundBaseKey, uint64(p.BridgeFund))
	}
}

// RequestLoan concede el depósito de entrada al momento: del fondo si alcanza y no hay freno,
// y si no, como préstamo virtual. Nadie queda fuera. Devuelve el préstamo concedido.
func (e Engine) RequestLoan(ctx sdk.Context, account sdk.AccAddress) (Loan, error) {
	p := e.policy(ctx)
	if p.LoanUnint <= 0 || p.PhiBps <= 0 {
		return Loan{}, errors.New("bridge loans not enabled")
	}
	if account.Empty() {
		return Loan{}, errors.New("invalid account")
	}
	store := ctx.KVStore(e.Store)
	if _, live := getLoan(store, account); live {
		return Loan{}, errors.New("one loan per key: already has a live loan")
	}
	L := uint64(p.LoanUnint)
	loan := Loan{Granted: L, Virtual: true}
	for _, g := range p.GenesisBorrowers {
		if g == account.String() {
			loan.Genesis = true
		}
	}
	if free := getU(store, fundFreeKey); free >= L && !store.Has(brakeKey) {
		setU(store, fundFreeKey, free-L)
		loan.Virtual = false
	}
	setLoan(store, account, loan)
	return loan, nil
}

// repayLoan descuenta phi del pago propio del nodo. Devuelve lo que queda para el nodo y lo
// devuelto (que se acuña al módulo como depósito propio bloqueado del nodo).
func repayLoan(store storetypes.KVStore, p GenesisPolicy, account sdk.AccAddress, kept int64) (int64, int64) {
	loan, live := getLoan(store, account)
	if !live || kept <= 0 || p.PhiBps <= 0 {
		return kept, 0
	}
	repay := kept * p.PhiBps / 10000
	if owed := int64(loan.Granted - loan.Repaid); repay > owed {
		repay = owed
	}
	loan.Repaid += uint64(repay)
	if !loan.Virtual { // lo devuelto de un préstamo del fondo vuelve al fondo
		fundReceive(store, uint64(repay))
	}
	if loan.Repaid >= loan.Granted {
		closeLoan(store, account, loan) // saldado: todo el depósito que queda es suyo
	} else {
		setLoan(store, account, loan)
	}
	return kept - repay, repay
}

// checkBridge comprueba I1 (libre + deudas vivas = F + recargas - destruido; sin multas aún
// es una igualdad) e I4 (un préstamo por clave, por construcción del almacén) y pone o quita
// el freno automático. Devuelve si las cotas se cumplen.
func (e Engine) checkBridge(store storetypes.KVStore) bool {
	base := getU(store, fundBaseKey)
	if base == 0 {
		return true
	}
	sum := getU(store, fundFreeKey)
	it := storetypes.KVStorePrefixIterator(store, []byte{11})
	for ; it.Valid(); it.Next() {
		if l, ok := decodeLoan(it.Value()); ok && !l.Virtual { // solo préstamos que salieron del fondo
			sum += l.Debt()
		}
	}
	it.Close()
	ok := sum >= base
	if ok {
		store.Delete(brakeKey)
	} else {
		store.Set(brakeKey, []byte{1})
	}
	return ok
}

// closeLoan termina un préstamo saldado: el depósito propio pasa a ser L - M.
func closeLoan(store storetypes.KVStore, account sdk.AccAddress, loan Loan) {
	store.Delete(loanKey(account))
	setU(store, ownDepositKey(account), getU(store, ownDepositKey(account))+loan.Deposit())
}

// Consultas.
func (e Engine) LoanOf(ctx sdk.Context, a sdk.AccAddress) (Loan, bool) {
	return getLoan(ctx.KVStore(e.Store), a)
}

// OwnDeposit es el depósito propio: la parte devuelta menos multas si hay préstamo vivo.
func (e Engine) OwnDeposit(ctx sdk.Context, a sdk.AccAddress) uint64 {
	store := ctx.KVStore(e.Store)
	own := getU(store, ownDepositKey(a))
	if l, live := getLoan(store, a); live {
		own += l.Own()
	}
	return own
}
func (e Engine) FundFree(ctx sdk.Context) uint64   { return getU(ctx.KVStore(e.Store), fundFreeKey) }
func (e Engine) BridgeBraked(ctx sdk.Context) bool { return ctx.KVStore(e.Store).Has(brakeKey) }
