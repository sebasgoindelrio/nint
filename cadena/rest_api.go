package settlement

import (
	"bytes"
	"context"
	"encoding/json"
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
	"github.com/gorilla/websocket"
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
// para seguir sus transacciones) con el mismo límite por IP. Solo deja pasar una lista corta de
// consultas, también por websocket (cada mensaje cuenta en el límite). Los envíos van por la API
// REST, que tiene su propio límite.
var rpcAllowed = map[string]bool{
	"health": true, "status": true, "abci_info": true, "abci_query": true, "tx": true, "tx_search": true,
	"block": true, "block_by_hash": true, "block_results": true, "blockchain": true, "commit": true,
	"validators": true, "genesis_chunked": true, "consensus_params": true, "net_info": true,
	"num_unconfirmed_txs": true, "header": true, "header_by_hash": true,
}

var wsAllowed = map[string]bool{"subscribe": true, "unsubscribe": true, "unsubscribe_all": true}

// rpcCallsAllowed decodifica una llamada JSON-RPC (o un lote) y dice si todos sus métodos están permitidos.
func rpcCallsAllowed(body []byte, extra map[string]bool) bool {
	type call struct {
		Method string `json:"method"`
	}
	var calls []call
	trimmed := bytes.TrimSpace(body)
	if len(trimmed) > 0 && trimmed[0] == '[' {
		if json.Unmarshal(trimmed, &calls) != nil || len(calls) == 0 || len(calls) > 20 {
			return false
		}
	} else {
		var one call
		if json.Unmarshal(trimmed, &one) != nil {
			return false
		}
		calls = []call{one}
	}
	for _, c := range calls {
		if !rpcAllowed[c.Method] && !extra[c.Method] {
			return false
		}
	}
	return true
}

func RPCProxyHandler(rpcURL string) (http.Handler, error) {
	target, err := url.Parse(rpcURL)
	if err != nil {
		return nil, err
	}
	proxy := httputil.NewSingleHostReverseProxy(target)
	wsBackend := "ws://" + target.Host + "/websocket"
	upgrader := websocket.Upgrader{CheckOrigin: func(*http.Request) bool { return true }}
	limit := newRateLimit()
	conns := &wsConns{peers: map[string]int{}}
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Access-Control-Allow-Origin", "*")
		w.Header().Set("Access-Control-Allow-Headers", "Content-Type")
		if r.Method == http.MethodOptions {
			w.WriteHeader(http.StatusNoContent)
			return
		}
		ip := clientIP(r)
		if !limit.allow(ip, false) {
			http.Error(w, "demasiadas peticiones; prueba en un minuto", http.StatusTooManyRequests)
			return
		}
		path := strings.TrimSuffix(strings.TrimPrefix(r.URL.Path, "/rpc"), "/")
		switch {
		case path == "/websocket":
			if !conns.acquire(ip) {
				http.Error(w, "demasiadas conexiones; prueba en un minuto", http.StatusTooManyRequests)
				return
			}
			defer conns.release(ip)
			client, err := upgrader.Upgrade(w, r, nil)
			if err != nil {
				return
			}
			defer client.Close()
			backend, _, err := websocket.DefaultDialer.Dial(wsBackend, nil)
			if err != nil {
				return
			}
			defer backend.Close()
			// gorilla no admite dos escrituras a la vez en la misma conexión: todo pasa por send.
			var wmu sync.Mutex
			send := func(t int, msg []byte) error {
				wmu.Lock()
				defer wmu.Unlock()
				_ = client.SetWriteDeadline(time.Now().Add(10 * time.Second))
				return client.WriteMessage(t, msg)
			}
			client.SetReadLimit(64 << 10)
			_ = client.SetReadDeadline(time.Now().Add(90 * time.Second))
			client.SetPongHandler(func(string) error { return client.SetReadDeadline(time.Now().Add(90 * time.Second)) })
			done := make(chan struct{})
			defer close(done)
			go func() {
				t := time.NewTicker(30 * time.Second)
				defer t.Stop()
				for {
					select {
					case <-done:
						return
					case <-t.C:
						wmu.Lock()
						err := client.WriteControl(websocket.PingMessage, nil, time.Now().Add(10*time.Second))
						wmu.Unlock()
						if err != nil {
							client.Close()
							return
						}
					}
				}
			}()
			go func() {
				for {
					t, msg, err := backend.ReadMessage()
					if err != nil || send(t, msg) != nil {
						client.Close()
						return
					}
				}
			}()
			for {
				t, msg, err := client.ReadMessage()
				if err != nil {
					return
				}
				if !limit.allow(ip, false) || !rpcCallsAllowed(msg, wsAllowed) {
					if send(websocket.TextMessage, []byte(`{"jsonrpc":"2.0","id":-1,"error":{"code":-32601,"message":"método no permitido o demasiadas peticiones"}}`)) != nil {
						return
					}
					continue
				}
				if backend.WriteMessage(t, msg) != nil {
					return
				}
			}
		case r.Method == http.MethodPost:
			body, err := io.ReadAll(http.MaxBytesReader(w, r.Body, 64<<10))
			if err != nil || !rpcCallsAllowed(body, nil) {
				http.Error(w, "método no permitido; envía las transacciones por /api", http.StatusForbidden)
				return
			}
			r.Body = io.NopCloser(bytes.NewReader(body))
			r.ContentLength = int64(len(body))
			r.URL.Path = "/"
		case r.Method == http.MethodGet && (path == "" || rpcAllowed[strings.TrimPrefix(path, "/")]):
			if path == "" {
				path = "/"
			}
			r.URL.Path = path
		default:
			http.Error(w, "método no permitido; envía las transacciones por /api", http.StatusForbidden)
			return
		}
		proxy.ServeHTTP(w, r)
	}), nil
}

// wsConns limita los websockets abiertos: 5 por IP y 200 en total.
type wsConns struct {
	mu    sync.Mutex
	total int
	peers map[string]int
}

const (
	wsPerIP = 5
	wsTotal = 200
)

func (c *wsConns) acquire(ip string) bool {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.total >= wsTotal || c.peers[ip] >= wsPerIP {
		return false
	}
	c.total++
	c.peers[ip]++
	return true
}

func (c *wsConns) release(ip string) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.total--
	if c.peers[ip]--; c.peers[ip] <= 0 {
		delete(c.peers, ip)
	}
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
