package main

import (
	"context"
	"crypto/ed25519"
	"encoding/hex"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"os"
	"os/signal"
	"path/filepath"
	"slices"
	"strings"
	"syscall"
	"time"

	cfg "github.com/cometbft/cometbft/config"
	cmtlog "github.com/cometbft/cometbft/libs/log"
	"github.com/cometbft/cometbft/node"
	"github.com/cometbft/cometbft/p2p"
	"github.com/cometbft/cometbft/privval"
	"github.com/cometbft/cometbft/proxy"
	rpc "github.com/cometbft/cometbft/rpc/client/http"
	cmttypes "github.com/cometbft/cometbft/types"
	dbm "github.com/cosmos/cosmos-db"
	"github.com/cosmos/cosmos-sdk/crypto/keys/secp256k1"
	"github.com/cosmos/cosmos-sdk/server"
	sdk "github.com/cosmos/cosmos-sdk/types"
	banktypes "github.com/cosmos/cosmos-sdk/x/bank/types"
	nint "nint.local/cosmos-proof"
)

const chainID = "nint-local-1"
const macNode = "d962ae3fba6364e456e817a6ff0d1ca2b229c4103ec3d4b5f913c16deeefa6a5"
const phoneAuditNode = "cdd1f2bb80fd3df0e2046c120ca3cd8b9d67e9e50bcfa312ff3fa39eee0aa27d"

func main() {
	home := flag.String("home", "", "local devnet directory")
	port := flag.Int("rpc-port", 26657, "loopback RPC port")
	referrals := flag.Bool("upgrade-epoch8-referrals", false, "preserve reward history on the original devnet")
	demo := flag.String("demo-export", "", "epoch 8 fixture to broadcast on a fresh devnet")
	committee := flag.String("epoch21-committee", "", "epoch 21 rehearsal: file containing three public keys")
	flag.Parse()
	if *home == "" || *port < 1 || *port > 65535 {
		fmt.Fprintln(os.Stderr, "--home and a valid RPC port are required")
		os.Exit(2)
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	if err := run(ctx, *home, *port, *demo, *referrals, *committee); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}

func run(ctx context.Context, home string, port int, demo string, referrals bool, committeeFile string) error {
	conf := cfg.DefaultConfig().SetRoot(home)
	head := nint.Head{Height: 7, Tip: "ab4953eb406fe8bbdb27fcc31da251b9dbdd9ec83a1093fd06044df3fcf8648d"}
	phoneNode := phoneAuditNode
	var appState json.RawMessage
	var members []string
	if committeeFile != "" {
		if demo != "" || referrals {
			return errors.New("epoch 21 rehearsal is incompatible with epoch 8 options")
		}
		raw, err := os.ReadFile(committeeFile)
		if err != nil {
			return err
		}
		members = strings.Fields(string(raw))
		slices.Sort(members)
		if len(members) != 3 {
			return errors.New("three distinct public keys required")
		}
		for i, key := range members {
			b, err := hex.DecodeString(key)
			if err != nil || len(b) != 32 || hex.EncodeToString(b) != key || (i > 0 && members[i-1] == key) {
				return errors.New("invalid or duplicate committee key")
			}
		}
		head = nint.Head{Height: 20, Tip: "1103c4094a53989aa6c2b8ecbdc383bea93cd83211b4a091ef19711e60a35ba0"}
		phoneNode = "c85d3cf0688a3ad5f55c9853738313b48ee57b8365d3e1d3f4f54b6937201634"
		appState, err = json.Marshal(map[string]any{"nint_rehearsal": 21, "nint_policy": nint.GenesisPolicy{Committee: members, Threshold: 2}})
		if err != nil {
			return err
		}
	}
	if _, err := os.Stat(conf.GenesisFile()); err == nil {
		doc, err := cmttypes.GenesisDocFromFile(conf.GenesisFile())
		if err != nil {
			return err
		}
		var saved struct {
			Rehearsal int                `json:"nint_rehearsal"`
			Policy    nint.GenesisPolicy `json:"nint_policy"`
		}
		if len(doc.AppState) > 0 {
			if err := json.Unmarshal(doc.AppState, &saved); err != nil {
				return err
			}
		}
		if (saved.Rehearsal == 21) != (committeeFile != "") || (committeeFile != "" && (saved.Policy.Threshold != 2 || !slices.Equal(saved.Policy.Committee, members))) {
			return errors.New("existing genesis and requested rehearsal configuration differ")
		}
	} else if !os.IsNotExist(err) {
		return err
	} else if committeeFile != "" {
		entries, err := os.ReadDir(home)
		if err != nil && !os.IsNotExist(err) {
			return err
		}
		if len(entries) != 0 {
			return errors.New("use an empty directory for a new epoch 21 rehearsal")
		}
	}
	cfg.EnsureRoot(home)
	conf.ProxyApp = ""
	conf.RPC.ListenAddress = fmt.Sprintf("tcp://127.0.0.1:%d", port)
	conf.RPC.TimeoutBroadcastTxCommit = 5 * time.Second
	conf.P2P.ListenAddress = "tcp://127.0.0.1:0"
	conf.P2P.PexReactor = false
	conf.Consensus.CreateEmptyBlocks = true
	conf.Consensus.CreateEmptyBlocksInterval = 5 * time.Second
	conf.Consensus.TimeoutCommit = 350 * time.Millisecond
	conf.TxIndex.Indexer = "kv"

	macKey, err := demoKey(filepath.Join(home, "config", "account-a.key"))
	if err != nil {
		return err
	}
	phoneKey, err := demoKey(filepath.Join(home, "config", "account-b.key"))
	if err != nil {
		return err
	}
	mac := sdk.AccAddress(macKey.PubKey().Address())
	phone := sdk.AccAddress(phoneKey.PubKey().Address())
	pub, err := hex.DecodeString("9318bcaf60d20ae22177853bce389fc8bb5ce173ce522316e3694bbfe41d2c05")
	if err != nil {
		return err
	}
	db, err := dbm.NewGoLevelDB("app", filepath.Join(home, "data"), nil)
	if err != nil {
		return err
	}
	defer db.Close()
	var legacy []nint.Head
	if referrals {
		legacy = []nint.Head{{Height: 8, Tip: "ef5582fcfd630c61158bf1367982aec996d4c5d02c4e5f85e838c1cc386bb566"}}
	}
	quorumThreshold := 1
	committeeKeys := []ed25519.PublicKey{pub}
	if committeeFile != "" {
		quorumThreshold = 2
		committeeKeys = nil
		for _, key := range members {
			b, err := hex.DecodeString(key)
			if err == nil {
				committeeKeys = append(committeeKeys, ed25519.PublicKey(b))
			}
		}
	}
	app, err := nint.NewDevnetApp(db, chainID, "nint-lan-test", committeeKeys, quorumThreshold,
		head,
		map[string]sdk.AccAddress{macNode: mac, phoneNode: phone},
		[]sdk.AccAddress{mac, phone}, legacy...)
	if err != nil {
		return err
	}
	if demo != "" && app.LastBlockHeight() != 0 {
		return errors.New("demo transactions require a fresh devnet")
	}

	pv := privval.LoadOrGenFilePV(conf.PrivValidatorKeyFile(), conf.PrivValidatorStateFile())
	nodeKey, err := p2p.LoadOrGenNodeKey(conf.NodeKeyFile())
	if err != nil {
		return err
	}
	if _, err := os.Stat(conf.GenesisFile()); errors.Is(err, os.ErrNotExist) {
		pub, err := pv.GetPubKey()
		if err != nil {
			return err
		}
		genesis := cmttypes.GenesisDoc{ChainID: chainID, GenesisTime: time.Now().UTC(), AppState: appState,
			ConsensusParams: cmttypes.DefaultConsensusParams(),
			Validators:      []cmttypes.GenesisValidator{{PubKey: pub, Power: 10}}}
		if err := genesis.SaveAs(conf.GenesisFile()); err != nil {
			return err
		}
	} else if err != nil {
		return err
	}

	n, err := node.NewNodeWithContext(ctx, conf, pv, nodeKey, proxy.NewLocalClientCreator(server.NewCometABCIWrapper(app)),
		node.DefaultGenesisDocProviderFunc(conf), cfg.DefaultDBProvider,
		node.DefaultMetricsProvider(conf.Instrumentation), cmtlog.NewNopLogger())
	if err != nil {
		return err
	}
	if err := n.Start(); err != nil {
		return err
	}
	defer func() {
		_ = n.Stop()
		n.Wait()
	}()

	url := fmt.Sprintf("http://127.0.0.1:%d", port)
	if err := printJSON(map[string]any{"chain_id": chainID, "rpc": url,
		"accounts": []string{mac.String(), phone.String()}}); err != nil {
		return err
	}
	if demo != "" {
		if err := runDemo(ctx, app, url, demo, macKey, mac, phone); err != nil {
			return err
		}
	}
	<-ctx.Done()
	return nil
}

func demoKey(path string) (*secp256k1.PrivKey, error) {
	raw, err := os.ReadFile(path)
	if err == nil {
		if len(raw) != 32 {
			return nil, errors.New("incorrect devnet key length")
		}
		return &secp256k1.PrivKey{Key: raw}, nil
	}
	if !errors.Is(err, os.ErrNotExist) {
		return nil, err
	}
	key := secp256k1.GenPrivKey()
	file, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if err != nil {
		return nil, err
	}
	defer file.Close()
	if _, err := file.Write(key.Key); err != nil {
		return nil, err
	}
	return key, file.Sync()
}

func runDemo(ctx context.Context, app *nint.DevnetApp, url, fixture string,
	key *secp256k1.PrivKey, mac, phone sdk.AccAddress,
) error {
	client, err := rpc.New(url, "/websocket")
	if err != nil {
		return err
	}
	ready, cancel := context.WithTimeout(ctx, 20*time.Second)
	defer cancel()
	for {
		status, err := client.Status(ready)
		if err == nil && status.SyncInfo.LatestBlockHeight > 0 {
			break
		}
		select {
		case <-ready.Done():
			return fmt.Errorf("waiting for first block: %w", ready.Err())
		case <-time.After(100 * time.Millisecond):
		}
	}
	packet, err := os.ReadFile(fixture)
	if err != nil {
		return err
	}
	settle := &nint.MsgSettleEpoch{Submitter: mac.String(), CertifiedExport: packet}
	send := &banktypes.MsgSend{FromAddress: mac.String(), ToAddress: phone.String(),
		Amount: sdk.NewCoins(sdk.NewInt64Coin(nint.Denom, 1))}
	for i, msg := range []sdk.Msg{settle, settle, send} {
		raw, err := nint.SignTx(ctx, app.TxConfig, key, chainID, 0, uint64(i), msg)
		if err != nil {
			return err
		}
		request, cancel := context.WithTimeout(ctx, 15*time.Second)
		result, err := client.BroadcastTxCommit(request, raw)
		cancel()
		if err != nil {
			return err
		}
		if result.CheckTx.Code != 0 || result.Height < 1 || (result.TxResult.Code != 0) != (i == 1) {
			return fmt.Errorf("unexpected result at transaction %d: check=%s deliver=%s", i, result.CheckTx.Log, result.TxResult.Log)
		}
		if err := printJSON(map[string]any{"transaction": i + 1, "height": result.Height,
			"hash": result.Hash.String(), "code": result.TxResult.Code, "log": result.TxResult.Log}); err != nil {
			return err
		}
	}
	return printJSON(map[string]any{"demo": "complete"})
}

func printJSON(value any) error {
	return json.NewEncoder(os.Stdout).Encode(value)
}
