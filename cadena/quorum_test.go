package settlement

import (
	"crypto/ed25519"
	"encoding/hex"
	"testing"
)

func TestCheckpointThreshold(t *testing.T) {
	checkpoint := []byte(`{"height":11}`)
	var sigs []CertifierSig
	p := GenesisPolicy{Threshold: 2}
	for i := 0; i < 4; i++ {
		key, private, err := ed25519.GenerateKey(nil)
		if err != nil {
			t.Fatal(err)
		}
		signer := hex.EncodeToString(key)
		if i < 3 {
			p.Committee = append(p.Committee, signer)
		}
		sigs = append(sigs, CertifierSig{signer, hex.EncodeToString(ed25519.Sign(private, append([]byte(domain), checkpoint...)))})
	}
	for _, tc := range []struct {
		name string
		s    []CertifierSig
		ok   bool
	}{
		{"two authorized", sigs[:2], true}, {"three authorized", sigs[:3], true}, {"missing", nil, false}, {"one", sigs[:1], false}, {"duplicate", []CertifierSig{sigs[0], sigs[0]}, false}, {"outside", []CertifierSig{sigs[0], sigs[3]}, false}, {"wrong signature", []CertifierSig{sigs[0], {sigs[1].Signer, sigs[2].Signature}}, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			err := p.verify(CertifiedExport{Checkpoint: checkpoint, Signatures: tc.s})
			if (err == nil) != tc.ok {
				t.Fatalf("unexpected result: %v", err)
			}
		})
	}
	if p.verify(CertifiedExport{Checkpoint: checkpoint, Signature: sigs[0].Signature}) == nil {
		t.Fatal("legacy downgrade")
	}
	if p.verify(CertifiedExport{Checkpoint: []byte("other"), Signatures: sigs[:2]}) == nil {
		t.Fatal("modified checkpoint")
	}
}
