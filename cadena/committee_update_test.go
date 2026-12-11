package settlement

import (
	"crypto/ed25519"
	"encoding/hex"
	"testing"
)

func TestCommitteeUpdate(t *testing.T) {
	ctx, engine, _ := testEngine(t, "nint-comite-test")
	var keys []string
	var privs []ed25519.PrivateKey
	for i := 0; i < 4; i++ {
		seed := make([]byte, 32)
		seed[0] = byte(i + 1)
		priv := ed25519.NewKeyFromSeed(seed)
		privs = append(privs, priv)
		keys = append(keys, hex.EncodeToString(priv.Public().(ed25519.PublicKey)))
	}
	must(t, engine.initPolicy(ctx, GenesisPolicy{Committee: keys[:3], Threshold: 2, PhiBps: 2900}))
	cp := []byte(`{"height":1}`)
	sig := func(i int) CertifierSig {
		return CertifierSig{keys[i], hex.EncodeToString(ed25519.Sign(privs[i], append([]byte(domain), cp...)))}
	}
	if engine.policy(ctx).verify(CertifiedExport{Checkpoint: cp, Signatures: []CertifierSig{sig(0), sig(3)}}) == nil {
		t.Fatal("non-member signature accepted before the update")
	}
	for _, bad := range []CommitteeUpdate{{keys[:3], 1}, {keys[:2], 3}, {[]string{keys[0], keys[0]}, 2}, {[]string{"ab"}, 2}} {
		if engine.updateCommittee(ctx, bad) == nil {
			t.Fatalf("invalid update accepted: %v", bad)
		}
	}
	must(t, engine.updateCommittee(ctx, CommitteeUpdate{keys, 2}))
	p := engine.policy(ctx)
	if len(p.Committee) != 4 || p.Threshold != 2 || p.PhiBps != 2900 {
		t.Fatalf("policy after update: %+v", p)
	}
	must(t, p.verify(CertifiedExport{Checkpoint: cp, Signatures: []CertifierSig{sig(0), sig(3)}}))
}
