package settlement

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"os"
	"testing"
)

// El sorteo del comité en Go da los mismos asientos que nint_escalada.py (vector generado en Python).
func TestCommitteeSeatsMatchPython(t *testing.T) {
	raw, err := os.ReadFile("testdata/escalada-asientos-python.json")
	must(t, err)
	var want map[string]int
	must(t, json.Unmarshal(raw, &want))
	weights := map[string]uint64{}
	var total uint64
	for i := 0; i < 70; i++ {
		h := sha256.Sum256([]byte(fmt.Sprintf("cuenta%d", i)))
		weights[string(h[:20])] = uint64(100 + i*7)
		total += uint64(100 + i*7)
	}
	faro := sha256.Sum256([]byte("faro"))
	got := drawSeats(faro[:], "abc", 2, weights, total)
	if len(got) != len(want) {
		t.Fatalf("holders %d vs %d", len(got), len(want))
	}
	for a, n := range got {
		if want[hex.EncodeToString([]byte(a))] != n {
			t.Fatalf("seat mismatch for %x: go %d python %d", a, n, want[hex.EncodeToString([]byte(a))])
		}
	}
}
