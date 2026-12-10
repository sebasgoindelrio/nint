package settlement

import (
	"crypto/ed25519"
	"encoding/hex"
	"encoding/json"
	"strings"
	"testing"

	"cosmossdk.io/log"
	storetypes "cosmossdk.io/store/types"
	"github.com/cosmos/cosmos-sdk/codec"
	"github.com/cosmos/cosmos-sdk/codec/address"
	codectypes "github.com/cosmos/cosmos-sdk/codec/types"
	"github.com/cosmos/cosmos-sdk/runtime"
	"github.com/cosmos/cosmos-sdk/testutil"
	sdk "github.com/cosmos/cosmos-sdk/types"
	authkeeper "github.com/cosmos/cosmos-sdk/x/auth/keeper"
	authtypes "github.com/cosmos/cosmos-sdk/x/auth/types"
	bankkeeper "github.com/cosmos/cosmos-sdk/x/bank/keeper"
	banktypes "github.com/cosmos/cosmos-sdk/x/bank/types"
)

// Tesorería votada: solo sale dinero con una propuesta que los nodos aprueban (quórum 1/2, 2/3 sí,
// al menos 3 votantes), tras una semana de votación y tres días de espera. Nadie más puede moverla.
func TestTreasuryOnlyMovesByNodeVote(t *testing.T) {
	keys := storetypes.NewKVStoreKeys(authtypes.StoreKey, banktypes.StoreKey, module)
	ctx := testutil.DefaultContextWithKeys(keys, nil, nil).WithChainID("nint-tesoreria-test")
	registry := codectypes.NewInterfaceRegistry()
	authtypes.RegisterInterfaces(registry)
	cdc := codec.NewProtoCodec(registry)
	authority := authtypes.NewModuleAddress("gov").String()
	auth := authkeeper.NewAccountKeeper(cdc, runtime.NewKVStoreService(keys[authtypes.StoreKey]),
		authtypes.ProtoBaseAccount, map[string][]string{module: {authtypes.Minter, authtypes.Burner}},
		address.NewBech32Codec("cosmos"), "cosmos", authority)
	bank := bankkeeper.NewBaseKeeper(cdc, runtime.NewKVStoreService(keys[banktypes.StoreKey]),
		auth, nil, authority, log.NewNopLogger())
	must(t, bank.SetParams(ctx, banktypes.DefaultParams()))
	store := ctx.KVStore(keys[module])
	var nodes []string
	var privs []ed25519.PrivateKey
	for i := 0; i < 6; i++ {
		seed := make([]byte, 32)
		seed[0], seed[1] = byte(i+1), 9
		priv := ed25519.NewKeyFromSeed(seed)
		nodes = append(nodes, hex.EncodeToString(priv.Public().(ed25519.PublicKey)))
		privs = append(privs, priv)
		if i < 5 { // el nodo 5 no tiene peso de voto
			setU(store, ownDepositKey(NodeAccount(nodes[i])), 100)
		}
	}
	engine := Engine{Bank: bank, Store: keys[module]}
	coins := sdk.NewCoins(sdk.NewInt64Coin(Denom, 1000))
	must(t, bank.MintCoins(ctx, module, coins))
	must(t, bank.SendCoinsFromModuleToAccount(ctx, module, TreasuryAddress(), coins))
	to := sdk.AccAddress([]byte("auditoria-seguridad"))
	chain := ctx.ChainID()
	propose := func(i int, id string, amount int64) TreasuryProposal {
		p := TreasuryProposal{ID: id, Node: nodes[i], To: to.String(), Amount: amount, Memo: "auditoría de seguridad"}
		p.Sig = hex.EncodeToString(ed25519.Sign(privs[i], treasuryProposalMessage(chain, p)))
		return p
	}
	vote := func(i int, id string, yes bool) TreasuryVote {
		return TreasuryVote{ID: id, Node: nodes[i], Yes: yes, Sig: hex.EncodeToString(ed25519.Sign(privs[i], treasuryVoteMessage(chain, id, yes)))}
	}
	status := func(id string) string { s, _ := engine.Proposal(ctx, id); return s }

	forged := propose(1, "falsa", 10)
	forged.Amount = 999
	must(t, engine.applyTreasury(ctx, 10, []TreasuryProposal{propose(0, "p1", 600), propose(5, "sinpeso", 10), forged,
		propose(1, "p2", 300), propose(2, "cara", 5000)}, nil))
	if status("p1") != "voting" || status("p2") != "voting" || status("cara") != "voting" {
		t.Fatal("valid proposals not stored")
	}
	if _, ok := engine.Proposal(ctx, "sinpeso"); ok {
		t.Fatal("proposal without vote weight stored")
	}
	if _, ok := engine.Proposal(ctx, "falsa"); ok {
		t.Fatal("forged proposal stored")
	}
	// p1: 0,1,2 sí y 3 no (el 3 intenta cambiar a sí: no cuenta), y el 5 sin peso no cuenta.
	// p2: solo 2 votantes -> rechazada. cara: aprobada, pero no hay saldo -> caduca.
	must(t, engine.applyTreasury(ctx, 20, nil, []TreasuryVote{vote(0, "p1", true), vote(1, "p1", true), vote(2, "p1", true),
		vote(3, "p1", false), vote(3, "p1", true), vote(5, "p1", true), vote(0, "p2", true), vote(1, "p2", true),
		vote(0, "cara", true), vote(1, "cara", true), vote(2, "cara", true)}))
	must(t, engine.applyTreasury(ctx, 10+VotingEpochs-1, nil, []TreasuryVote{}))
	if status("p1") != "voting" {
		t.Fatal("decided before the voting period ended")
	}
	must(t, engine.applyTreasury(ctx, 10+VotingEpochs, nil, []TreasuryVote{vote(2, "p2", true)}))
	if status("p1") != "approved" || status("p2") != "rejected" || status("cara") != "approved" {
		t.Fatalf("decisions: p1 %s p2 %s cara %s", status("p1"), status("p2"), status("cara"))
	}
	must(t, engine.applyTreasury(ctx, 10+VotingEpochs+TimelockEpochs-1, nil, nil))
	if bank.GetBalance(ctx, to, Denom).Amount.Int64() != 0 {
		t.Fatal("paid before the timelock")
	}
	must(t, engine.applyTreasury(ctx, 10+VotingEpochs+TimelockEpochs, nil, nil))
	if status("p1") != "paid" || status("cara") != "expired" || bank.GetBalance(ctx, to, Denom).Amount.Int64() != 600 ||
		bank.GetBalance(ctx, TreasuryAddress(), Denom).Amount.Int64() != 400 {
		t.Fatalf("execution: p1 %s cara %s paid %d", status("p1"), status("cara"), bank.GetBalance(ctx, to, Denom).Amount.Int64())
	}
	if TreasuryAddress().String() != "cosmos1r7thtz9lxke9v90kcxark2acptc50deav4cprh" {
		t.Fatalf("treasury address changed: %s", TreasuryAddress())
	}
	// La política gobernada exige la cuenta sin clave.
	if checkGovernedTreasury(GenesisPolicy{TreasuryGoverned: true, TreasuryAccount: to.String()}) == nil ||
		checkGovernedTreasury(GenesisPolicy{TreasuryGoverned: true, TreasuryAccount: TreasuryAddress().String()}) != nil {
		t.Fatal("governed treasury check")
	}

	// Monedas de pago: con tesorería gobernada y sin lista no se admite ninguna; los nodos aprueban el
	// USDT de un canal y desde entonces cuenta; con "-" se retira.
	key := "3333333333333333333333333333333333333333333333333333333333333333"
	must(t, engine.initPolicy(ctx, GenesisPolicy{Committee: []string{key}, Threshold: 1, TreasuryGoverned: true,
		TreasuryAccount: TreasuryAddress().String()}))
	if l, all := engine.paymentDenoms(ctx); all || len(l) != 0 {
		t.Fatal("governed network must start accepting no coin")
	}
	usdt := IBCDenom("channel-0", "uusdt")
	denomProp := func(i int, id, d string) TreasuryProposal {
		p := TreasuryProposal{ID: id, Node: nodes[i], Denom: d, Memo: "USDT de Kava por channel-0"}
		p.Sig = hex.EncodeToString(ed25519.Sign(privs[i], treasuryProposalMessage(chain, p)))
		return p
	}
	e0 := uint64(1000)
	yes := func(id string) []TreasuryVote {
		return []TreasuryVote{vote(0, id, true), vote(1, id, true), vote(2, id, true)}
	}
	must(t, engine.applyTreasury(ctx, e0, []TreasuryProposal{denomProp(0, "usdt", usdt), denomProp(1, "mala", "no valida!")}, nil))
	if _, ok := engine.Proposal(ctx, "mala"); ok {
		t.Fatal("invalid denom proposal stored")
	}
	must(t, engine.applyTreasury(ctx, e0+1, nil, yes("usdt")))
	must(t, engine.applyTreasury(ctx, e0+VotingEpochs, nil, nil))
	must(t, engine.applyTreasury(ctx, e0+VotingEpochs+TimelockEpochs, nil, nil))
	if l, all := engine.paymentDenoms(ctx); all || len(l) != 1 || l[0] != usdt || status("usdt") != "paid" ||
		bank.GetBalance(ctx, TreasuryAddress(), Denom).Amount.Int64() != 400 {
		t.Fatalf("denom approval: %v %s", l, status("usdt"))
	}
	// Lo cobrado en USDT (20 % de los laboratorios) también se gasta por voto: pago con "coin".
	stable := sdk.NewCoins(sdk.NewInt64Coin(usdt, 5000))
	must(t, bank.MintCoins(ctx, module, stable))
	must(t, bank.SendCoinsFromModuleToAccount(ctx, module, TreasuryAddress(), stable))
	coinProp := func(i int, id string, amount int64, coin string) TreasuryProposal {
		p := TreasuryProposal{ID: id, Node: nodes[i], To: to.String(), Amount: amount, Coin: coin, Memo: "auditoría pagada en USDT"}
		p.Sig = hex.EncodeToString(ed25519.Sign(privs[i], treasuryProposalMessage(chain, p)))
		return p
	}
	cheat := coinProp(0, "cambiada", 100, usdt)
	cheat.Coin = Denom // firmada para USDT, presentada como NINT: no vale
	eCoin := uint64(3000)
	must(t, engine.applyTreasury(ctx, eCoin, []TreasuryProposal{coinProp(0, "pago-usdt", 1200, usdt), cheat,
		coinProp(1, "moneda-mala", 5, "no valida!")}, nil))
	if _, ok := engine.Proposal(ctx, "cambiada"); ok {
		t.Fatal("coin swapped after signing was stored")
	}
	if _, ok := engine.Proposal(ctx, "moneda-mala"); ok {
		t.Fatal("invalid coin stored")
	}
	must(t, engine.applyTreasury(ctx, eCoin+1, nil, yes("pago-usdt")))
	must(t, engine.applyTreasury(ctx, eCoin+VotingEpochs, nil, nil))
	must(t, engine.applyTreasury(ctx, eCoin+VotingEpochs+TimelockEpochs, nil, nil))
	if status("pago-usdt") != "paid" || bank.GetBalance(ctx, to, usdt).Amount.Int64() != 1200 ||
		bank.GetBalance(ctx, TreasuryAddress(), usdt).Amount.Int64() != 3800 ||
		bank.GetBalance(ctx, TreasuryAddress(), Denom).Amount.Int64() != 400 {
		t.Fatalf("coin payout: %s %d", status("pago-usdt"), bank.GetBalance(ctx, to, usdt).Amount.Int64())
	}
	e1 := e0 + VotingEpochs + TimelockEpochs + 1
	must(t, engine.applyTreasury(ctx, e1, []TreasuryProposal{denomProp(0, "quitar-usdt", "-"+usdt)}, nil))
	must(t, engine.applyTreasury(ctx, e1+1, nil, yes("quitar-usdt")))
	must(t, engine.applyTreasury(ctx, e1+VotingEpochs, nil, nil))
	must(t, engine.applyTreasury(ctx, e1+VotingEpochs+TimelockEpochs, nil, nil))
	if l, _ := engine.paymentDenoms(ctx); len(l) != 0 {
		t.Fatalf("denom removal: %v", l)
	}

	// Generador: la política del génesis fija la versión 1; los nodos aprueban la 2, que se activa
	// GeneratorActivationEpochs épocas después de la espera. Una época con otra versión no vale.
	h1, h2 := "11"+strings.Repeat("ab", 31), "22"+strings.Repeat("cd", 31)
	pol := engine.policy(ctx)
	pol.GeneratorVersion, pol.GeneratorHash = "fuga-1", h1
	rawPol, _ := json.Marshal(pol)
	store.Set([]byte{7}, rawPol) // como si viniera así en el génesis
	if engine.checkGenerator(ctx, 5, "fuga-1", h1) != nil || engine.checkGenerator(ctx, 5, "fuga-1", h2) == nil {
		t.Fatal("genesis generator check")
	}
	genProp := TreasuryProposal{ID: "gen-2", Node: nodes[0], Generator: "fuga-2", GeneratorHash: h2, GeneratorOrigin: "maquina",
		Memo: "candidata de la fase 2"}
	genProp.Sig = hex.EncodeToString(ed25519.Sign(privs[0], treasuryProposalMessage(chain, genProp)))
	e2 := e1 + VotingEpochs + TimelockEpochs + 1
	must(t, engine.applyTreasury(ctx, e2, []TreasuryProposal{genProp}, nil))
	must(t, engine.applyTreasury(ctx, e2+1, nil, yes("gen-2")))
	must(t, engine.applyTreasury(ctx, e2+VotingEpochs, nil, nil))
	paidAt := e2 + VotingEpochs + TimelockEpochs
	must(t, engine.applyTreasury(ctx, paidAt, nil, nil))
	from := paidAt + GeneratorActivationEpochs
	if v, _ := engine.activeGenerator(ctx, from-1); v != "fuga-1" {
		t.Fatal("new generator active too early")
	}
	if v, h := engine.activeGenerator(ctx, from); v != "fuga-2" || h != h2 || engine.checkGenerator(ctx, from, "fuga-2", h2) != nil {
		t.Fatalf("generator activation: %s", v)
	}
	// La activa es de máquina: volver a la última humana vale sin votar; cualquier otra, no.
	if engine.checkGenerator(ctx, from, "fuga-1", h1) != nil || engine.checkGenerator(ctx, from, "otra", h2) == nil {
		t.Fatal("rollback to the last human generator")
	}

	// Motor de inferencia: sin motor en el génesis no se comprueba; los nodos aprueban llama.cpp, que
	// se activa EngineActivationEpochs épocas tras la espera. Antes vale cualquiera; después solo ese,
	// salvo el anterior durante la gracia (aquí no hay anterior registrado).
	m1 := "33" + strings.Repeat("ef", 31)
	if engine.checkEngine(ctx, 5, "", "") != nil || engine.checkEngine(ctx, 5, "ollama-0.40.21", m1) != nil {
		t.Fatal("no engine registered: anything goes")
	}
	softProp := func(id, kind, version, hash string) TreasuryProposal {
		p := TreasuryProposal{ID: id, Node: nodes[1], Software: kind, SoftwareVersion: version, SoftwareHash: hash,
			Memo: "propuesta automática"}
		p.Sig = hex.EncodeToString(ed25519.Sign(privs[1], treasuryProposalMessage(chain, p)))
		return p
	}
	badKind := softProp("mal", "virus", "x", m1)
	bad2 := softProp("mal2", "motor", "x", "zz")
	forgedP := softProp("falsa", "motor", "llamacpp-b1", m1)
	forgedP.SoftwareVersion = "llamacpp-b2" // firma de otra versión
	e3 := from + 1
	must(t, engine.applyTreasury(ctx, e3, []TreasuryProposal{badKind, bad2, forgedP,
		softProp("motor-llamacpp", "motor", "llamacpp-b12977", m1), softProp("app-1", "app", "nint-mac-1.0", h1)}, nil))
	for _, id := range []string{"mal", "mal2", "falsa"} {
		if _, ok := engine.Proposal(ctx, id); ok {
			t.Fatalf("invalid software proposal stored: %s", id)
		}
	}
	must(t, engine.applyTreasury(ctx, e3+1, nil, append(yes("motor-llamacpp"), yes("app-1")...)))
	must(t, engine.applyTreasury(ctx, e3+VotingEpochs, nil, nil))
	paid3 := e3 + VotingEpochs + TimelockEpochs
	must(t, engine.applyTreasury(ctx, paid3, nil, nil))
	if st, _ := engine.Proposal(ctx, "motor-llamacpp"); st != "paid" {
		t.Fatalf("engine proposal: %s", st)
	}
	act := paid3 + EngineActivationEpochs
	if engine.checkEngine(ctx, act-1, "ollama-0.40.21", m1) != nil {
		t.Fatal("engine enforced too early")
	}
	if engine.checkEngine(ctx, act, "llamacpp-b12977", m1) != nil || engine.checkEngine(ctx, act, "ollama-0.40.21", m1) == nil ||
		engine.checkEngine(ctx, act, "", "") == nil {
		t.Fatal("engine activation")
	}
	sw := SoftwareFromRaw(engine.softwareRaw(ctx), act)
	if apps := sw["app"].([]softwareEntry); len(apps) != 1 || apps[0].Version != "nint-mac-1.0" || apps[0].From != paid3 {
		t.Fatalf("app registry: %+v", sw["app"])
	}
	// Un segundo motor: durante la gracia vale también el anterior.
	m2 := "44" + strings.Repeat("01", 31)
	e4 := act + 1
	must(t, engine.applyTreasury(ctx, e4, []TreasuryProposal{softProp("motor-2", "motor", "llamacpp-b13000", m2)}, nil))
	must(t, engine.applyTreasury(ctx, e4+1, nil, yes("motor-2")))
	must(t, engine.applyTreasury(ctx, e4+VotingEpochs, nil, nil))
	paid4 := e4 + VotingEpochs + TimelockEpochs
	must(t, engine.applyTreasury(ctx, paid4, nil, nil))
	act2 := paid4 + EngineActivationEpochs
	if engine.checkEngine(ctx, act2, "llamacpp-b12977", m1) != nil || engine.checkEngine(ctx, act2, "llamacpp-b13000", m2) != nil ||
		engine.checkEngine(ctx, act2+EngineGraceEpochs, "llamacpp-b12977", m1) == nil {
		t.Fatal("engine grace")
	}
}
