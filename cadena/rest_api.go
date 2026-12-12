package settlement

import (
	"context"
	"net/http"

	"github.com/cosmos/cosmos-sdk/client"
	"github.com/cosmos/cosmos-sdk/client/grpc/cmtservice"
	txtypes "github.com/cosmos/cosmos-sdk/types/tx"
	authtx "github.com/cosmos/cosmos-sdk/x/auth/tx"
	authtypes "github.com/cosmos/cosmos-sdk/x/auth/types"
	banktypes "github.com/cosmos/cosmos-sdk/x/bank/types"
	gateway "github.com/cosmos/gogogateway"
	"github.com/grpc-ecosystem/grpc-gateway/runtime"
)

// API pública para monederos (Keplr): las rutas REST estándar de Cosmos que hacen falta para ver
// saldos, simular y enviar transacciones. Solo lectura y envío de transacciones firmadas por el
// monedero; nada administrativo. Se sirve en 127.0.0.1 y el servidor web la publica en https.
//
// WalletAPIHandler responde /cosmos/auth, /cosmos/bank, /cosmos/tx (simular, enviar, buscar) y
// /cosmos/base/tendermint. Los servicios de transacciones y de CometBFT se atienden aquí mismo, con
// el cliente RPC del nodo (no pasan por el router de consultas de la cadena).
func (a *DevnetApp) WalletAPIHandler(ctx context.Context, clientCtx client.Context) (http.Handler, error) {
	reg := a.Codec.InterfaceRegistry()
	mux := runtime.NewServeMux(
		runtime.WithMarshalerOption(runtime.MIMEWildcard, &gateway.JSONPb{
			EmitDefaults: true, OrigName: true, AnyResolver: clientCtx.InterfaceRegistry}),
		runtime.WithProtoErrorHandler(runtime.DefaultHTTPProtoErrorHandler),
	)
	if err := authtypes.RegisterQueryHandlerClient(ctx, mux, authtypes.NewQueryClient(clientCtx)); err != nil {
		return nil, err
	}
	if err := banktypes.RegisterQueryHandlerClient(ctx, mux, banktypes.NewQueryClient(clientCtx)); err != nil {
		return nil, err
	}
	if err := txtypes.RegisterServiceHandlerServer(ctx, mux, authtx.NewTxServer(clientCtx, a.Simulate, reg)); err != nil {
		return nil, err
	}
	if err := cmtservice.RegisterServiceHandlerServer(ctx, mux, cmtservice.NewQueryServer(clientCtx, reg, a.Query)); err != nil {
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
