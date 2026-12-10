// nintsettle relays a certified NINT epoch using a local devnet account.
package main

import (
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"log"
	"os"
	"time"

	txsigning "cosmossdk.io/x/tx/signing"
	rpc "github.com/cometbft/cometbft/rpc/client/http"
	"github.com/cosmos/cosmos-sdk/client"
	"github.com/cosmos/cosmos-sdk/codec"
	"github.com/cosmos/cosmos-sdk/codec/address"
	codectypes "github.com/cosmos/cosmos-sdk/codec/types"
	"github.com/cosmos/cosmos-sdk/crypto/keys/secp256k1"
	"github.com/cosmos/cosmos-sdk/std"
	sdk "github.com/cosmos/cosmos-sdk/types"
	authtx "github.com/cosmos/cosmos-sdk/x/auth/tx"
	authtypes "github.com/cosmos/cosmos-sdk/x/auth/types"
	"github.com/cosmos/gogoproto/proto"
	nint "nint.local/cosmos-proof"
)

const chainID = "nint-local-1"

func main() {
	keyFile := flag.String("key", "", "local devnet account key")
	packetFile := flag.String("packet", "", "canonical certified export")
	rpcURL := flag.String("rpc", "http://127.0.0.1:27657", "devnet RPC URL")
	flag.Parse()
	if *keyFile == "" || *packetFile == "" {
		log.Fatal("--key and --packet are required")
	}
	if err := relay(*keyFile, *packetFile, *rpcURL); err != nil {
		log.Fatal(err)
	}
}

func relay(keyFile, packetFile, rpcURL string) error {
	keyBytes, err := os.ReadFile(keyFile)
	if err != nil {
		return err
	}
	if len(keyBytes) != 32 {
		return errors.New("invalid Cosmos account key")
	}
	packet, err := os.ReadFile(packetFile)
	if err != nil {
		return err
	}
	if len(packet) == 0 || len(packet) > 1<<20 {
		return errors.New("invalid settlement packet size")
	}
	key := &secp256k1.PrivKey{Key: keyBytes}
	sender := sdk.AccAddress(key.PubKey().Address()).String()
	node, err := rpc.New(rpcURL, "/websocket")
	if err != nil {
		return err
	}
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	status, err := node.Status(ctx)
	if err != nil {
		return err
	}
	if status.NodeInfo.Network != chainID {
		return errors.New("unexpected devnet chain ID")
	}
	reg, err := codectypes.NewInterfaceRegistryWithOptions(codectypes.InterfaceRegistryOptions{
		ProtoFiles: proto.HybridResolver,
		SigningOptions: txsigning.Options{AddressCodec: address.NewBech32Codec("cosmos"),
			ValidatorAddressCodec: address.NewBech32Codec("cosmosvaloper")},
	})
	if err != nil {
		return err
	}
	std.RegisterInterfaces(reg)
	authtypes.RegisterInterfaces(reg)
	reg.RegisterImplementations((*sdk.Msg)(nil), &nint.MsgSettleEpoch{})
	cdc := codec.NewProtoCodec(reg)
	config := authtx.NewTxConfig(cdc, authtx.DefaultSignModes)
	sdkClient := client.Context{}.WithClient(node).WithCodec(cdc).WithInterfaceRegistry(reg)
	reply, err := authtypes.NewQueryClient(sdkClient).Account(ctx, &authtypes.QueryAccountRequest{Address: sender})
	if err != nil {
		return err
	}
	var account sdk.AccountI
	if err := cdc.UnpackAny(reply.Account, &account); err != nil {
		return err
	}
	msg := &nint.MsgSettleEpoch{Submitter: sender, CertifiedExport: packet}
	raw, err := nint.SignTx(ctx, config, key, chainID, account.GetAccountNumber(), account.GetSequence(), msg)
	if err != nil {
		return err
	}
	result, err := node.BroadcastTxCommit(ctx, raw)
	if err != nil {
		return err
	}
	if result.CheckTx.Code != 0 || result.TxResult.Code != 0 || result.Height <= 0 {
		return fmt.Errorf("settlement rejected (check=%s, delivery=%s)", result.CheckTx.Log, result.TxResult.Log)
	}
	return json.NewEncoder(os.Stdout).Encode(map[string]any{"hash": result.Hash.String(), "height": result.Height})
}
