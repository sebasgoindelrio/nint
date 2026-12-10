package settlement

import (
	"crypto/ed25519"
	"encoding/hex"
	"testing"

	sdk "github.com/cosmos/cosmos-sdk/types"
)

func nodoNuevo(t *testing.T) (string, ed25519.PrivateKey) {
	pub, priv, err := ed25519.GenerateKey(nil)
	must(t, err)
	return hex.EncodeToString(pub), priv
}

// Un nodo de la app firma "me invitó X" con su clave de nodo: la cadena lo registra entre las cuentas
// donde cobran los dos y su primer cobro ya sube el 5 %. Firma ajena, ciclo o invitado que ya cobró: no.
func TestNodeReferralSignedByNodeKey(t *testing.T) {
	e, ctx := motorReferidos(t)
	ctx = ctx.WithChainID("nint-ref-test")
	invitador := sdk.AccAddress([]byte("cuenta-de-invitador-000"))
	e.Accounts = map[string]sdk.AccAddress{}
	inviterKey, _ := nodoNuevo(t)
	e.Accounts[inviterKey] = invitador
	must(t, e.initPolicy(ctx, GenesisPolicy{Committee: []string{"1111111111111111111111111111111111111111111111111111111111111111"}, Threshold: 1}))
	store := ctx.KVStore(e.Store)

	brother, brotherPriv := nodoNuevo(t)
	sig := func(priv ed25519.PrivateKey, node, inviter string) string {
		return hex.EncodeToString(ed25519.Sign(priv, referralMessage(ctx.ChainID(), node, inviter)))
	}
	_, stranger := nodoNuevo(t)
	if e.applyNodeReferral(ctx, NodeReferral{brother, inviterKey, sig(stranger, brother, inviterKey)}) == nil {
		t.Fatal("referido aceptado sin la clave del invitado")
	}
	if e.applyNodeReferral(ctx, NodeReferral{brother, brother, sig(brotherPriv, brother, brother)}) == nil {
		t.Fatal("un nodo no puede invitarse a sí mismo")
	}
	must(t, e.applyNodeReferral(ctx, NodeReferral{brother, inviterKey, sig(brotherPriv, brother, inviterKey)}))
	payouts := map[string]int64{}
	splitReward(store, NodeAccount(brother), 1000, MaxReferralLevels, payouts)
	if payouts[string(NodeAccount(brother))] != 950 || payouts[string(invitador)] != 50 {
		t.Fatalf("reparto inesperado: %v", payouts)
	}
	if e.applyNodeReferral(ctx, NodeReferral{brother, inviterKey, sig(brotherPriv, brother, inviterKey)}) == nil {
		t.Fatal("el referido no puede registrarse dos veces")
	}

	late, latePriv := nodoNuevo(t)
	splitReward(store, NodeAccount(late), 1000, MaxReferralLevels, map[string]int64{})
	if e.applyNodeReferral(ctx, NodeReferral{late, inviterKey, sig(latePriv, late, inviterKey)}) == nil {
		t.Fatal("un nodo que ya cobró no puede ponerse invitador")
	}
}

// Reclamar la cartera no rompe los referidos: el invitado conserva a su invitador y, si el que reclama
// es el invitador, el 5 % de sus invitados llega a la cartera nueva y no a la cuenta derivada vacía.
func TestClaimKeepsReferrals(t *testing.T) {
	e, ctx := motorReferidos(t)
	ctx = ctx.WithChainID("nint-ref-test")
	e.Accounts = map[string]sdk.AccAddress{}
	must(t, e.initPolicy(ctx, GenesisPolicy{Committee: []string{"1111111111111111111111111111111111111111111111111111111111111111"}, Threshold: 1}))
	store := ctx.KVStore(e.Store)
	host, hostPriv := nodoNuevo(t)
	guest, guestPriv := nodoNuevo(t)
	sign := func(priv ed25519.PrivateKey, node, inviter string) string {
		return hex.EncodeToString(ed25519.Sign(priv, referralMessage(ctx.ChainID(), node, inviter)))
	}
	must(t, e.applyNodeReferral(ctx, NodeReferral{guest, host, sign(guestPriv, guest, host)}))

	hostWallet := sdk.AccAddress([]byte("cartera-anfitrion-01"))
	moveReferral(store, NodeAccount(host), hostWallet)
	store.Set(append([]byte{6}, mustHex(t, host)...), hostWallet)
	_ = hostPriv
	payouts := map[string]int64{}
	splitReward(store, e.rewardAccount(ctx, guest), 1000, MaxReferralLevels, payouts)
	if payouts[string(hostWallet)] != 50 || payouts[string(NodeAccount(host))] != 0 {
		t.Fatalf("el 5 %% no llegó a la cartera del invitador: %v", payouts)
	}

	guestWallet := sdk.AccAddress([]byte("cartera-invitado-001"))
	moveReferral(store, NodeAccount(guest), guestWallet)
	store.Set(append([]byte{6}, mustHex(t, guest)...), guestWallet)
	payouts = map[string]int64{}
	splitReward(store, e.rewardAccount(ctx, guest), 1000, MaxReferralLevels, payouts)
	if payouts[string(guestWallet)] != 950 || payouts[string(hostWallet)] != 50 {
		t.Fatalf("el invitado perdió a su invitador al reclamar: %v", payouts)
	}
	if e.RegisterReferral(ctx, guestWallet, sdk.AccAddress([]byte("otro-00000000000000c"))) == nil {
		t.Fatal("la cartera nueva no puede cambiar de invitador (ya cobró)")
	}
}

func mustHex(t *testing.T, s string) []byte {
	b, err := hex.DecodeString(s)
	must(t, err)
	return b
}

// Vector de nint_epoca.py (claves de semilla 0x01 y 0x02): Python y Go firman y comprueban lo mismo.
func TestNodeReferralPythonVector(t *testing.T) {
	r := NodeReferral{
		Node:    "8a88e3dd7409f195fd52db2d3cba5d72ca6709bf1d94121bf3748801b40f6f5c",
		Inviter: "8139770ea87d175f56a35466c34c7ecccb8d8a91b4ee37a25df60f5b8fc9b394",
		Sig:     "1415bc8638d73e00280fa8c5bc507c3c7ba7235ac2ec1d6e163efbf5edab15b9f76df8b2db160ba885577641e96d5176b121904bccc2e8de92aa5630188a740e",
	}
	if !verifyNodeSig(r.Node, referralMessage("nint-ref-test", r.Node, r.Inviter), r.Sig) {
		t.Fatal("la firma de Python no vale en Go")
	}
}
