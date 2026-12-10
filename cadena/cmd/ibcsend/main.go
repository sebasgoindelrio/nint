// ibcsend (solo ensayo): firma y envía una transferencia ICS-20 desde una clave secp256k1 en bruto.
//
//	ibcsend clave.key | ibcsend --rpc http://127.0.0.1:27752 --chain nint-b-1 --key lab.key --to cosmos1… --amount 100uusdt --channel channel-0
package main

import (
	"context"
	"flag"
	"fmt"
	"os"
	"time"

	rpc "github.com/cometbft/cometbft/rpc/client/http"
	"github.com/cosmos/cosmos-sdk/crypto/keys/secp256k1"
	sdk "github.com/cosmos/cosmos-sdk/types"
	authtypes "github.com/cosmos/cosmos-sdk/x/auth/types"
	transfertypes "github.com/cosmos/ibc-go/v10/modules/apps/transfer/types"
	clienttypes "github.com/cosmos/ibc-go/v10/modules/core/02-client/types"
	nint "nint.local/cosmos-proof"
)

func main() {
	rpcAddr := flag.String("rpc", "", "")
	chain := flag.String("chain", "", "")
	keyPath := flag.String("key", "", "")
	to := flag.String("to", "", "")
	amount := flag.String("amount", "", "")
	channel := flag.String("channel", "channel-0", "")
	flag.Parse()
	raw, err := os.ReadFile(*keyPath)
	if os.IsNotExist(err) {
		k := secp256k1.GenPrivKey()
		must(os.WriteFile(*keyPath, k.Key, 0o600))
		fmt.Println(sdk.AccAddress(k.PubKey().Address()).String())
		return
	}
	must(err)
	key := &secp256k1.PrivKey{Key: raw}
	from := sdk.AccAddress(key.PubKey().Address())
	if *to == "" {
		fmt.Println(from.String())
		return
	}
	coin, err := sdk.ParseCoinNormalized(*amount)
	must(err)
	c, err := rpc.New(*rpcAddr, "/websocket")
	must(err)
	ctx := context.Background()
	q := &authtypes.QueryAccountInfoRequest{Address: from.String()}
	bz, _ := q.Marshal()
	res, err := c.ABCIQuery(ctx, "/cosmos.auth.v1beta1.Query/AccountInfo", bz)
	must(err)
	var info authtypes.QueryAccountInfoResponse
	must(info.Unmarshal(res.Response.Value))
	msg := transfertypes.NewMsgTransfer("transfer", *channel, coin, from.String(), *to, clienttypes.ZeroHeight(),
		uint64(time.Now().Add(10*time.Minute).UnixNano()), "pago NINT lab-1")
	tx, err := nint.SignTx(ctx, nint.TxConfigForClients(), key, *chain, info.Info.AccountNumber, info.Info.Sequence, msg)
	must(err)
	out, err := c.BroadcastTxCommit(ctx, tx)
	must(err)
	fmt.Println("check", out.CheckTx.Code, out.CheckTx.Log, "deliver", out.TxResult.Code, out.TxResult.Log, "hash", out.Hash, "height", out.Height)
}

func must(err error) {
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
