package settlement

import (
	"context"
	"net/http"

	abci "github.com/cometbft/cometbft/abci/types"
	"github.com/cosmos/cosmos-sdk/client"
	"github.com/cosmos/cosmos-sdk/client/grpc/cmtservice"
	sdk "github.com/cosmos/cosmos-sdk/types"
	txtypes "github.com/cosmos/cosmos-sdk/types/tx"
	authtx "github.com/cosmos/cosmos-sdk/x/auth/tx"
	authtypes "github.com/cosmos/cosmos-sdk/x/auth/types"
	banktypes "github.com/cosmos/cosmos-sdk/x/bank/types"
	gateway "github.com/cosmos/gogogateway"
	"github.com/grpc-ecosystem/grpc-gateway/runtime"
)

// API pública para monederos (Keplr): las rutas REST estándar de Cosmos que hacen falta para ver
// saldos, simular, enviar y buscar transacciones. Solo lectura y reenvío de transacciones ya
// firmadas por el monedero; nada administrativo.
//
// Todo pasa por el RPC del nodo (clientCtx.Client), así que puede ir dentro de `nintred run` o como
// programa aparte (`nintred api`) junto a un nodo en marcha, sin tocar la cadena. Escucha en
// 127.0.0.1 y el servidor web la publica en https.

// ClientContext arma el contexto de cliente de la red sobre un RPC de CometBFT.
func ClientContext(rpcClient client.CometRPC, chainID string) client.Context {
	cdc, txConfig, err := newCodec()
	if err != nil {
		panic(err)
	}
	return client.Context{}.WithClient(rpcClient).WithCodec(cdc).WithInterfaceRegistry(cdc.InterfaceRegistry()).
		WithTxConfig(txConfig).WithChainID(chainID).WithBroadcastMode("sync")
}

// WalletAPIHandler responde /cosmos/auth, /cosmos/bank, /cosmos/tx y /cosmos/base/tendermint.
func WalletAPIHandler(ctx context.Context, clientCtx client.Context) (http.Handler, error) {
	reg := clientCtx.InterfaceRegistry
	query := func(ctx context.Context, req *abci.RequestQuery) (*abci.ResponseQuery, error) {
		res, err := clientCtx.Client.ABCIQuery(ctx, req.Path, req.Data)
		if err != nil {
			return nil, err
		}
		return &res.Response, nil
	}
	// La simulación la hace la cadena (servicio de transacciones registrado en el nodo).
	simulate := func(txBytes []byte) (sdk.GasInfo, *sdk.Result, error) {
		res, err := txtypes.NewServiceClient(clientCtx).Simulate(ctx, &txtypes.SimulateRequest{TxBytes: txBytes})
		if err != nil {
			return sdk.GasInfo{}, nil, err
		}
		return *res.GasInfo, res.Result, nil
	}
	mux := runtime.NewServeMux(
		runtime.WithMarshalerOption(runtime.MIMEWildcard, &gateway.JSONPb{
			EmitDefaults: true, OrigName: true, AnyResolver: reg}),
		runtime.WithProtoErrorHandler(runtime.DefaultHTTPProtoErrorHandler),
	)
	if err := authtypes.RegisterQueryHandlerClient(ctx, mux, authtypes.NewQueryClient(clientCtx)); err != nil {
		return nil, err
	}
	if err := banktypes.RegisterQueryHandlerClient(ctx, mux, banktypes.NewQueryClient(clientCtx)); err != nil {
		return nil, err
	}
	if err := txtypes.RegisterServiceHandlerServer(ctx, mux, authtx.NewTxServer(clientCtx, simulate, reg)); err != nil {
		return nil, err
	}
	if err := cmtservice.RegisterServiceHandlerServer(ctx, mux, cmtservice.NewQueryServer(clientCtx, reg, query)); err != nil {
		return nil, err
	}
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Access-Control-Allow-Origin", "*")
		w.Header().Set("Access-Control-Allow-Headers", "Content-Type")
		w.Header().Set("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
		if r.Method == http.MethodOptions {
			w.WriteHeader(http.StatusNoContent)
			return
		}
		r.Body = http.MaxBytesReader(w, r.Body, 1<<20)
		mux.ServeHTTP(w, r)
	}), nil
}
