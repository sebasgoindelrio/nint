package settlement

import "testing"

// La moneda que llega por el canal 0 desde la cadena del USDT (ensayo real con dos cadenas y un
// relayer el 2026-12-04: la caja recibió exactamente esta moneda). Es la que va en payment_denoms.
func TestIBCDenomOfChannel(t *testing.T) {
	if got := IBCDenom("channel-0", "uusdt"); got != "ibc/0C9E2F9CC7C99D6C274F148C313E4231F383E8AAD4E1C18A260E5479F96C62ED" {
		t.Fatal(got)
	}
}
