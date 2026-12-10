package main

import (
	"context"
	_ "embed"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"log"
	"net"
	"net/http"
	"os"
	"strconv"
	"time"

	txsigning "cosmossdk.io/x/tx/signing"
	rpchttp "github.com/cometbft/cometbft/rpc/client/http"
	"github.com/cosmos/cosmos-sdk/client"
	"github.com/cosmos/cosmos-sdk/codec"
	"github.com/cosmos/cosmos-sdk/codec/address"
	codectypes "github.com/cosmos/cosmos-sdk/codec/types"
	"github.com/cosmos/cosmos-sdk/crypto/keys/secp256k1"
	"github.com/cosmos/cosmos-sdk/std"
	sdk "github.com/cosmos/cosmos-sdk/types"
	txtypes "github.com/cosmos/cosmos-sdk/types/tx"
	sdksigning "github.com/cosmos/cosmos-sdk/types/tx/signing"
	authtx "github.com/cosmos/cosmos-sdk/x/auth/tx"
	authtypes "github.com/cosmos/cosmos-sdk/x/auth/types"
	banktypes "github.com/cosmos/cosmos-sdk/x/bank/types"
	githubgateway "github.com/cosmos/gogogateway"
	"github.com/cosmos/gogoproto/proto"
	gateway "github.com/grpc-ecosystem/grpc-gateway/runtime"
	nint "nint.local/cosmos-proof"
)

const rpcURL = "http://127.0.0.1:27657"
const walletURL = "http://127.0.0.1:1317"
const chainID = "nint-local-1"

//go:embed wallet.html
var page []byte

//go:embed wallet.js
var script []byte

//go:embed wallet.css
var style []byte

type wallet struct {
	rpc   *rpchttp.HTTP
	tx    client.TxConfig
	auth  authtypes.QueryClient
	codec *codec.ProtoCodec
}

func main() {
	rpc, err := rpchttp.New(rpcURL, "/websocket")
	if err != nil {
		log.Fatal(err)
	}
	addressCodec := address.NewBech32Codec("cosmos")
	reg, err := codectypes.NewInterfaceRegistryWithOptions(codectypes.InterfaceRegistryOptions{
		ProtoFiles: proto.HybridResolver,
		SigningOptions: txsigning.Options{AddressCodec: addressCodec,
			ValidatorAddressCodec: address.NewBech32Codec("cosmosvaloper")},
	})
	if err != nil {
		log.Fatal(err)
	}
	std.RegisterInterfaces(reg)
	authtypes.RegisterInterfaces(reg)
	banktypes.RegisterInterfaces(reg)
	reg.RegisterImplementations((*sdk.Msg)(nil), &nint.MsgRegisterReferral{}, &nint.MsgBindAuditor{})
	cdc := codec.NewProtoCodec(reg)
	tx := authtx.NewTxConfig(cdc, authtx.DefaultSignModes)
	client := client.Context{}.WithClient(rpc).WithCodec(cdc).WithInterfaceRegistry(reg).WithTxConfig(tx).WithChainID(chainID)
	auth := authtypes.NewQueryClient(client)
	w := wallet{rpc: rpc, tx: tx, auth: auth, codec: cdc}
	rest := gateway.NewServeMux(gateway.WithMarshalerOption(gateway.MIMEWildcard, &githubgateway.JSONPb{
		OrigName: true, EmitDefaults: true, AnyResolver: reg,
	}))
	if err := authtypes.RegisterQueryHandlerClient(context.Background(), rest, auth); err != nil {
		log.Fatal(err)
	}
	if err := banktypes.RegisterQueryHandlerClient(context.Background(), rest, banktypes.NewQueryClient(client)); err != nil {
		log.Fatal(err)
	}
	mux := http.NewServeMux()
	mux.Handle("/cosmos/", rest)
	mux.HandleFunc("GET /{$}", static("text/html; charset=utf-8", page))
	mux.HandleFunc("GET /wallet.js", static("text/javascript; charset=utf-8", script))
	mux.HandleFunc("GET /wallet.css", static("text/css; charset=utf-8", style))
	mux.HandleFunc("POST /wallet/prepare", w.prepare)
	mux.HandleFunc("POST /wallet/prepare-referral", w.prepareReferral)
	mux.HandleFunc("POST /wallet/prepare-binding", w.prepareBinding)
	mux.HandleFunc("GET /wallet/referral", w.referral)
	mux.HandleFunc("POST /wallet/broadcast", w.broadcast)
	s := &http.Server{Addr: "127.0.0.1:1317", Handler: mux, ReadHeaderTimeout: 5 * time.Second, WriteTimeout: 25 * time.Second}
	log.Printf("NINT wallet: %s", walletURL)
	log.Fatal(s.ListenAndServe())
}

func static(contentType string, body []byte) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", contentType)
		w.Header().Set("Cache-Control", "no-store")
		w.Header().Set("X-Content-Type-Options", "nosniff")
		w.Header().Set("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'")
		_, _ = w.Write(body)
	}
}

func input(w http.ResponseWriter, r *http.Request, target any) error {
	if origin := r.Header.Get("Origin"); origin != "" && origin != walletURL && origin != os.Getenv("NINT_WALLET_ORIGIN") {
		return fmt.Errorf("unexpected origin")
	}
	if host, _, err := net.SplitHostPort(r.Host); err != nil || host != "127.0.0.1" {
		return fmt.Errorf("unexpected host")
	}
	r.Body = http.MaxBytesReader(w, r.Body, 64<<10)
	dec := json.NewDecoder(r.Body)
	dec.DisallowUnknownFields()
	return dec.Decode(target)
}

func answer(w http.ResponseWriter, output any) {
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Cache-Control", "no-store")
	_ = json.NewEncoder(w).Encode(output)
}

func bad(w http.ResponseWriter, err error) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(http.StatusBadRequest)
	_ = json.NewEncoder(w).Encode(map[string]string{"error": err.Error()})
}

func (svc wallet) prepare(w http.ResponseWriter, r *http.Request) {
	var req struct {
		From      string
		To        string
		Amount    string
		PublicKey []byte
	}
	if err := input(w, r, &req); err != nil {
		bad(w, err)
		return
	}
	n, err := strconv.ParseInt(req.Amount, 10, 64)
	if err != nil || n <= 0 {
		bad(w, fmt.Errorf("invalid amount"))
		return
	}
	if _, err := sdk.AccAddressFromBech32(req.To); err != nil {
		bad(w, err)
		return
	}
	send := &banktypes.MsgSend{FromAddress: req.From, ToAddress: req.To,
		Amount: sdk.NewCoins(sdk.NewInt64Coin("unint", n))}
	svc.prepareMessage(w, r, req.From, req.PublicKey, send)
}

func (svc wallet) prepareBinding(w http.ResponseWriter, r *http.Request) {
	var req struct {
		Account   string
		AuditKey  string
		Proof     string
		PublicKey []byte
	}
	if err := input(w, r, &req); err != nil {
		bad(w, err)
		return
	}
	auditKey, err := hex.DecodeString(req.AuditKey)
	if err != nil || len(auditKey) != 32 {
		bad(w, fmt.Errorf("invalid auditor key"))
		return
	}
	proof, err := hex.DecodeString(req.Proof)
	if err != nil || len(proof) != 64 {
		bad(w, fmt.Errorf("invalid auditor proof"))
		return
	}
	msg := &nint.MsgBindAuditor{Account: req.Account, AuditKey: req.AuditKey, Proof: proof}
	svc.prepareMessage(w, r, req.Account, req.PublicKey, msg)
}

func (svc wallet) prepareReferral(w http.ResponseWriter, r *http.Request) {
	var req struct {
		Invited   string
		Inviter   string
		PublicKey []byte
	}
	if err := input(w, r, &req); err != nil {
		bad(w, err)
		return
	}
	inviter, err := sdk.AccAddressFromBech32(req.Inviter)
	if err != nil {
		bad(w, err)
		return
	}
	if inviter.String() == req.Invited {
		bad(w, fmt.Errorf("no puedes invitarte a ti mismo"))
		return
	}
	msg := &nint.MsgRegisterReferral{Invited: req.Invited, Inviter: inviter.String()}
	svc.prepareMessage(w, r, req.Invited, req.PublicKey, msg)
}

func (svc wallet) referral(w http.ResponseWriter, r *http.Request) {
	account, err := sdk.AccAddressFromBech32(r.URL.Query().Get("account"))
	if err != nil {
		bad(w, err)
		return
	}
	query := func(prefix byte) ([]byte, error) {
		resp, err := svc.rpc.ABCIQuery(r.Context(), "/store/nint/key", append([]byte{prefix}, account...))
		if err != nil {
			return nil, err
		}
		if resp.Response.Code != 0 {
			return nil, fmt.Errorf("referral query: %s", resp.Response.Log)
		}
		return resp.Response.Value, nil
	}
	raw, err := query(2)
	if err != nil {
		bad(w, err)
		return
	}
	earned, err := query(4)
	if err != nil {
		bad(w, err)
		return
	}
	inviter := ""
	if len(raw) > 0 {
		inviter = sdk.AccAddress(raw).String()
	}
	answer(w, map[string]any{"inviter": inviter, "locked": len(raw) > 0 || len(earned) > 0})
}

func (svc wallet) prepareMessage(w http.ResponseWriter, r *http.Request, sender string, publicKey []byte, msg sdk.Msg) {
	from, err := sdk.AccAddressFromBech32(sender)
	if err != nil {
		bad(w, err)
		return
	}
	if len(publicKey) != secp256k1.PubKeySize {
		bad(w, fmt.Errorf("invalid public key"))
		return
	}
	public := &secp256k1.PubKey{Key: publicKey}
	if !from.Equals(sdk.AccAddress(public.Address())) {
		bad(w, fmt.Errorf("public key does not match sender"))
		return
	}
	result, err := svc.auth.Account(r.Context(), &authtypes.QueryAccountRequest{Address: sender})
	if err != nil {
		bad(w, err)
		return
	}
	var account sdk.AccountI
	if err = svc.codec.UnpackAny(result.Account, &account); err != nil {
		bad(w, err)
		return
	}
	builder := svc.tx.NewTxBuilder()
	builder.SetGasLimit(150000)
	if err = builder.SetMsgs(msg); err != nil {
		bad(w, err)
		return
	}
	err = builder.SetSignatures(sdksigning.SignatureV2{PubKey: public, Sequence: account.GetSequence(),
		Data: &sdksigning.SingleSignatureData{SignMode: sdksigning.SignMode_SIGN_MODE_DIRECT}})
	if err != nil {
		bad(w, err)
		return
	}
	raw, err := svc.tx.TxEncoder()(builder.GetTx())
	if err != nil {
		bad(w, err)
		return
	}
	var tx txtypes.TxRaw
	if err = proto.Unmarshal(raw, &tx); err != nil {
		bad(w, err)
		return
	}
	answer(w, map[string]any{"bodyBytes": tx.BodyBytes, "authInfoBytes": tx.AuthInfoBytes,
		"chainId": chainID, "accountNumber": strconv.FormatUint(account.GetAccountNumber(), 10)})
}

func (svc wallet) broadcast(w http.ResponseWriter, r *http.Request) {
	var req struct{ TxBytes []byte }
	if err := input(w, r, &req); err != nil {
		bad(w, err)
		return
	}
	if len(req.TxBytes) == 0 {
		bad(w, fmt.Errorf("signed transaction required"))
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), 15*time.Second)
	defer cancel()
	result, err := svc.rpc.BroadcastTxCommit(ctx, req.TxBytes)
	if err != nil {
		bad(w, err)
		return
	}
	if result.CheckTx.Code != 0 {
		bad(w, fmt.Errorf("check: %s", result.CheckTx.Log))
		return
	}
	if result.TxResult.Code != 0 {
		bad(w, fmt.Errorf("delivery: %s", result.TxResult.Log))
		return
	}
	answer(w, map[string]any{"hash": result.Hash.String(), "height": result.Height})
}
