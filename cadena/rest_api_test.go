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
