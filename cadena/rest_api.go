package settlement

import (
	"bytes"
	"context"
	"io"
	"net"
	"net/http"
	"net/http/httputil"
	"net/url"
	"strings"
	"sync"
	"time"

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
	limit := newRateLimit()
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Access-Control-Allow-Origin", "*")
		w.Header().Set("Access-Control-Allow-Headers", "Content-Type")
		w.Header().Set("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
		if r.Method == http.MethodOptions {
			w.WriteHeader(http.StatusNoContent)
			return
		}
		if !limit.allow(clientIP(r), r.Method == http.MethodPost) {
			http.Error(w, `{"code":8,"message":"demasiadas peticiones; prueba en un minuto"}`, http.StatusTooManyRequests)
			return
		}
		r.Body = http.MaxBytesReader(w, r.Body, 1<<20)
		mux.ServeHTTP(w, r)
	}), nil
}

// RPCProxyHandler publica el RPC de CometBFT para monederos (Keplr lo usa para el estado del nodo y
// para seguir sus transacciones) con el mismo límite por IP y sin las órdenes que envían
// transacciones: los envíos van por la API REST, que tiene su propio límite.
func RPCProxyHandler(rpcURL string) (http.Handler, error) {
	target, err := url.Parse(rpcURL)
	if err != nil {
		return nil, err
	}
	proxy := httputil.NewSingleHostReverseProxy(target)
	limit := newRateLimit()
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Access-Control-Allow-Origin", "*")
		w.Header().Set("Access-Control-Allow-Headers", "Content-Type")
		if r.Method == http.MethodOptions {
			w.WriteHeader(http.StatusNoContent)
			return
		}
		if !limit.allow(clientIP(r), false) {
			http.Error(w, "demasiadas peticiones; prueba en un minuto", http.StatusTooManyRequests)
			return
		}
		path := strings.TrimPrefix(r.URL.Path, "/rpc")
		if path == "" {
			path = "/"
		}
		if strings.Contains(strings.ToLower(path), "broadcast") || strings.Contains(strings.ToLower(path), "unsafe") {
			http.Error(w, "envía las transacciones por /api", http.StatusForbidden)
			return
		}
		if r.Method == http.MethodPost {
			body, err := io.ReadAll(http.MaxBytesReader(w, r.Body, 64<<10))
			if err != nil {
				http.Error(w, "petición demasiado grande", http.StatusRequestEntityTooLarge)
				return
			}
			low := strings.ToLower(string(body))
			if strings.Contains(low, "broadcast") || strings.Contains(low, "unsafe") || strings.Contains(low, "check_tx") {
				http.Error(w, "envía las transacciones por /api", http.StatusForbidden)
				return
			}
			r.Body = io.NopCloser(bytes.NewReader(body))
			r.ContentLength = int64(len(body))
		}
		r.URL.Path = path
		proxy.ServeHTTP(w, r)
	}), nil
}

// Límite por IP: enviar no cuesta comisión, así que sin límite cualquiera podría llenar los bloques.
// Por minuto: 120 consultas y 10 envíos o simulaciones (POST). Lo normal en un monedero es mucho menos.
const (
	rateWindow   = time.Minute
	rateReads    = 120
	rateWrites   = 10
	rateMaxPeers = 100000
)

type rateCount struct {
	start         time.Time
	reads, writes int
}

type rateLimit struct {
	mu    sync.Mutex
	peers map[string]*rateCount
}

func newRateLimit() *rateLimit { return &rateLimit{peers: map[string]*rateCount{}} }

func (l *rateLimit) allow(ip string, write bool) bool {
	l.mu.Lock()
	defer l.mu.Unlock()
	now := time.Now()
	c := l.peers[ip]
	if c == nil || now.Sub(c.start) >= rateWindow {
		if len(l.peers) >= rateMaxPeers {
			l.peers = map[string]*rateCount{}
		}
		c = &rateCount{start: now}
		l.peers[ip] = c
	}
	if write {
		c.writes++
		return c.writes <= rateWrites
	}
	c.reads++
	return c.reads <= rateReads
}

// clientIP: la API escucha solo en 127.0.0.1 detrás del servidor web, que pone la IP real en
// X-Forwarded-For (el último valor es el que añadió él).
func clientIP(r *http.Request) string {
	if f := r.Header.Get("X-Forwarded-For"); f != "" {
		parts := strings.Split(f, ",")
		return strings.TrimSpace(parts[len(parts)-1])
	}
	host, _, err := net.SplitHostPort(r.RemoteAddr)
	if err != nil {
		return r.RemoteAddr
	}
	return host
}
