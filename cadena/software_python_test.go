package settlement

import (
	"encoding/json"
	"os"
	"testing"
)

// La propuesta de motor que firma un nodo en Python (nint_motor.propuesta, vector de test_motor.py)
// tiene que pasar la comprobación de la cadena tal cual.
func TestSoftwareProposalFromPython(t *testing.T) {
	raw, err := os.ReadFile("testdata/software_proposal.json")
	if err != nil {
		t.Skip("sin vector de Python")
	}
	var p TreasuryProposal
	must(t, json.Unmarshal(raw, &p))
	if !validSoftwareProposal(p) || !verifyNodeSig(p.Node, treasuryProposalMessage("nint-motor-test", p), p.Sig) {
		t.Fatal("python software proposal rejected by the chain")
	}
	p.SoftwareVersion += "x"
	if verifyNodeSig(p.Node, treasuryProposalMessage("nint-motor-test", p), p.Sig) {
		t.Fatal("altered proposal accepted")
	}
}
