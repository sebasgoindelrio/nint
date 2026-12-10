// banksend (solo red de prueba): envía unidades de prueba desde una clave secp256k1 en bruto.
//
//	banksend [--prestamo] --rpc http://127.0.0.1:27757 --chain nint-nodos-1 --key cuenta.key --to cosmos1… --amount 1unint
package main

import (
	"context"
	"flag"
	"fmt"
	"os"

	rpc "github.com/cometbft/cometbft/rpc/client/http"
	"github.com/cosmos/cosmos-sdk/crypto/keys/secp256k1"
	sdk "github.com/cosmos/cosmos-sdk/types"
	authtypes "github.com/cosmos/cosmos-sdk/x/auth/types"
	banktypes "github.com/cosmos/cosmos-sdk/x/bank/types"
	nint "nint.local/cosmos-proof"
)

func main() {
	rpcAddr := flag.String("rpc", "", "")
	chain := flag.String("chain", "", "")
	keyPath := flag.String("key", "", "")
	to := flag.String("to", "", "")
	amount := flag.String("amount", "", "")
	loan := flag.Bool("prestamo", false, "pedir el préstamo puente para la propia cuenta en lugar de enviar")
	flag.Parse()
	raw, err := os.ReadFile(*keyPath)
	must(err)
	key := &secp256k1.PrivKey{Key: raw}
	from := sdk.AccAddress(key.PubKey().Address())
	c, err := rpc.New(*rpcAddr, "/websocket")
	must(err)
	ctx := context.Background()
	q := &authtypes.QueryAccountInfoRequest{Address: from.String()}
	bz, _ := q.Marshal()
	res, err := c.ABCIQuery(ctx, "/cosmos.auth.v1beta1.Query/AccountInfo", bz)
	must(err)
	var info authtypes.QueryAccountInfoResponse
	must(info.Unmarshal(res.Response.Value))
	var msg sdk.Msg = &nint.MsgRequestLoan{Account: from.String()}
	if !*loan {
		to, err := sdk.AccAddressFromBech32(*to)
		must(err)
		coins, err := sdk.ParseCoinsNormalized(*amount)
		must(err)
		msg = banktypes.NewMsgSend(from, to, coins)
	}
	tx, err := nint.SignTx(ctx, nint.TxConfigForClients(), key, *chain, info.Info.AccountNumber, info.Info.Sequence, msg)
	must(err)
	out, err := c.BroadcastTxCommit(ctx, tx)
	must(err)
	fmt.Println("de", from.String(), "check", out.CheckTx.Code, out.CheckTx.Log, "deliver", out.TxResult.Code, out.TxResult.Log, "hash", out.Hash, "height", out.Height)
}

func must(err error) {
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
