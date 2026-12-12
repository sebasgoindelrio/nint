package settlement

import (
	"net/http/httptest"
	"testing"
)

func TestWalletAPIRateLimit(t *testing.T) {
	l := newRateLimit()
	for i := 0; i < rateWrites; i++ {
		if !l.allow("1.2.3.4", true) {
			t.Fatal("write refused too early")
		}
	}
	if l.allow("1.2.3.4", true) || !l.allow("5.6.7.8", true) || !l.allow("1.2.3.4", false) {
		t.Fatal("limit per IP and per kind")
	}
	r := httptest.NewRequest("GET", "/", nil)
	r.Header.Set("X-Forwarded-For", "9.9.9.9, 8.8.8.8")
	if clientIP(r) != "8.8.8.8" {
		t.Fatalf("ip %s", clientIP(r))
	}
}

func TestRPCAllowList(t *testing.T) {
	for body, want := range map[string]bool{
		`{"jsonrpc":"2.0","id":1,"method":"status"}`:                                        true,
		`{"jsonrpc":"2.0","id":1,"method":"broadcast_tx_sync","params":{"tx":"AA=="}}`:      false,
		`{"jsonrpc":"2.0","id":1,"method":"\u0062roadcast_tx_sync","params":{"tx":"AA=="}}`: false,
		`[{"method":"status"},{"method":"check_tx"}]`:                                       false,
		`[{"method":"status"},{"method":"tx_search"}]`:                                      true,
		`not json`:               false,
		`{"method":"subscribe"}`: false,
	} {
		if got := rpcCallsAllowed([]byte(body), nil); got != want {
			t.Fatalf("%s: %v", body, got)
		}
	}
	if !rpcCallsAllowed([]byte(`{"method":"subscribe"}`), wsAllowed) || rpcCallsAllowed([]byte(`{"method":"broadcast_tx_async"}`), wsAllowed) {
		t.Fatal("websocket allow list")
	}
}

func TestWebsocketConnLimit(t *testing.T) {
	c := &wsConns{peers: map[string]int{}}
	for i := 0; i < wsPerIP; i++ {
		if !c.acquire("1.1.1.1") {
			t.Fatal("refused too early")
		}
	}
	if c.acquire("1.1.1.1") || !c.acquire("2.2.2.2") {
		t.Fatal("per-IP limit")
	}
	c.release("1.1.1.1")
	if !c.acquire("1.1.1.1") {
		t.Fatal("release")
	}
}
