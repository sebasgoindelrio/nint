package settlement

import (
	"context"
	"crypto/ed25519"
	"encoding/json"
	"errors"

	"cosmossdk.io/log"
	storetypes "cosmossdk.io/store/types"
	txsigning "cosmossdk.io/x/tx/signing"
	abci "github.com/cometbft/cometbft/abci/types"
	dbm "github.com/cosmos/cosmos-db"
	"github.com/cosmos/cosmos-sdk/baseapp"
	"github.com/cosmos/cosmos-sdk/client"
	clienttx "github.com/cosmos/cosmos-sdk/client/tx"
	"github.com/cosmos/cosmos-sdk/codec"
	"github.com/cosmos/cosmos-sdk/codec/address"
	codectypes "github.com/cosmos/cosmos-sdk/codec/types"
	cryptotypes "github.com/cosmos/cosmos-sdk/crypto/types"
	"github.com/cosmos/cosmos-sdk/runtime"
	"github.com/cosmos/cosmos-sdk/std"
	sdk "github.com/cosmos/cosmos-sdk/types"
	sdksigning "github.com/cosmos/cosmos-sdk/types/tx/signing"
	"github.com/cosmos/cosmos-sdk/x/auth/ante"
	authkeeper "github.com/cosmos/cosmos-sdk/x/auth/keeper"
	authsigning "github.com/cosmos/cosmos-sdk/x/auth/signing"
	authtx "github.com/cosmos/cosmos-sdk/x/auth/tx"
	authtypes "github.com/cosmos/cosmos-sdk/x/auth/types"
	bankkeeper "github.com/cosmos/cosmos-sdk/x/bank/keeper"
	banktypes "github.com/cosmos/cosmos-sdk/x/bank/types"
	consensuskeeper "github.com/cosmos/cosmos-sdk/x/consensus/keeper"
	"github.com/cosmos/gogoproto/proto"
)

type DevnetApp struct {
	*baseapp.BaseApp
	Codec    codec.Codec
	TxConfig client.TxConfig
	Bank     bankkeeper.BaseKeeper
	Engine   Engine
	IBC      ibcModules
}

func NewDevnetApp(db dbm.DB, chainID, network string, committee []ed25519.PublicKey, quorumThreshold int, head Head,
	auditors map[string]sdk.AccAddress, accounts []sdk.AccAddress, legacy ...Head,
) (*DevnetApp, error) {
	cdc, txConfig, err := newCodec()
	if err != nil {
		return nil, err
	}
	addrCodec := address.NewBech32Codec("cosmos")
	logger := log.NewNopLogger()
	app := baseapp.NewBaseApp("nint", logger, db, txConfig.TxDecoder(), baseapp.SetChainID(chainID))
	app.SetInterfaceRegistry(cdc.InterfaceRegistry())
	keys := storetypes.NewKVStoreKeys(append([]string{authtypes.StoreKey, banktypes.StoreKey, consensuskeeper.StoreKey, module}, ibcStoreKeys...)...)
	app.MountKVStores(keys)
	authority := authtypes.NewModuleAddress("gov").String()
	consensus := consensuskeeper.NewKeeper(cdc, runtime.NewKVStoreService(keys[consensuskeeper.StoreKey]), authority, nil)
	app.SetParamStore(consensus.ParamsStore)
	perms := map[string][]string{module: {authtypes.Minter, authtypes.Burner}, authtypes.FeeCollectorName: nil}
	for m, p := range ibcModulePerms {
		perms[m] = p
	}
	auth := authkeeper.NewAccountKeeper(cdc, runtime.NewKVStoreService(keys[authtypes.StoreKey]),
		authtypes.ProtoBaseAccount, perms, addrCodec, "cosmos", authority)
	bank := bankkeeper.NewBaseKeeper(cdc, runtime.NewKVStoreService(keys[banktypes.StoreKey]),
		auth, nil, authority, logger)
	engine := Engine{Bank: bank, Store: keys[module], Committee: committee,
		QuorumThreshold: quorumThreshold, Network: network, Accounts: auditors}
	ibcm := wireIBC(app, cdc, keys, auth, bank, authority)
	app.SetBeginBlocker(func(ctx sdk.Context) (sdk.BeginBlock, error) {
		engine.beginBlockValidators(ctx)
		return sdk.BeginBlock{}, ibcm.beginBlock(ctx)
	})
	app.SetEndBlocker(func(ctx sdk.Context) (sdk.EndBlock, error) {
		return sdk.EndBlock{ValidatorUpdates: engine.endBlockValidators(ctx)}, nil
	})
	RegisterMsgServer(app.MsgServiceRouter(), SettlementServer{Engine: engine})
	banktypes.RegisterMsgServer(app.MsgServiceRouter(), bankkeeper.NewMsgServerImpl(bank))
	banktypes.RegisterQueryServer(app.GRPCQueryRouter(), bank)
	authtypes.RegisterQueryServer(app.GRPCQueryRouter(), authkeeper.NewQueryServer(auth))
	registerRelayerQueries(app, cdc, txConfig)
	handler, err := ante.NewAnteHandler(ante.HandlerOptions{AccountKeeper: auth, BankKeeper: bank,
		SignModeHandler: txConfig.SignModeHandler(), SigGasConsumer: ante.DefaultSigVerificationGasConsumer})
	if err != nil {
		return nil, err
	}
	app.SetAnteHandler(handler)

	app.SetInitChainer(func(ctx sdk.Context, req *abci.RequestInitChain) (*abci.ResponseInitChain, error) {
		var genesis struct {
			Policy *GenesisPolicy `json:"nint_policy"`
			// Saldos iniciales, solo para redes de prueba (p. ej. ensayar IBC). Una red con
			// tesorería gobernada los rechaza: nadie, tampoco el fundador, empieza con monedas.
			TestBalances map[string]string `json:"test_balances"`
		}
		if len(req.AppStateBytes) > 0 {
			if err := json.Unmarshal(req.AppStateBytes, &genesis); err != nil {
				return nil, err
			}
		}
		if genesis.Policy != nil {
			if err := engine.initPolicy(ctx, *genesis.Policy); err != nil {
				return nil, err
			}
			engine.initValidators(ctx, req.Validators)
		}
		if err := auth.Params.Set(ctx, authtypes.DefaultParams()); err != nil {
			return nil, err
		}
		if err := bank.SetParams(ctx, banktypes.DefaultParams()); err != nil {
			return nil, err
		}
		for _, account := range accounts {
			auth.SetAccount(ctx, auth.NewAccountWithAddress(ctx, account))
		}
		ibcm.initGenesis(ctx, cdc)
		ctx.KVStore(keys[module]).Set(ibcMigratedKey, []byte{1})
		if len(genesis.TestBalances) > 0 {
			if genesis.Policy != nil && genesis.Policy.TreasuryGoverned {
				return nil, errors.New("test_balances no se admite en una red con tesorería gobernada")
			}
			if err := mintTestBalances(ctx, bank, genesis.TestBalances); err != nil {
				return nil, err
			}
		}
		return &abci.ResponseInitChain{Validators: req.Validators}, engine.Init(ctx, head)
	})
	// PreBlocker: migraciones de una sola vez sobre una cadena que ya estaba en marcha.
	app.SetPreBlocker(func(ctx sdk.Context, _ *abci.RequestFinalizeBlock) (*sdk.ResponsePreBlock, error) {
		out := &sdk.ResponsePreBlock{}
		store := ctx.KVStore(keys[module])
		// IBC llegó con la fase 2: una cadena anterior recibe aquí el génesis de IBC una vez.
		if !store.Has(ibcMigratedKey) {
			ibcm.initGenesis(ctx, cdc)
			store.Set(ibcMigratedKey, []byte{1})
		}
		if len(legacy) == 1 {
			migrated := []byte{5}
			if store.Has(migrated) {
				return out, nil
			}
			var current Head
			if err := json.Unmarshal(store.Get(headKey), &current); err != nil {
				return nil, err
			}
			if current.Height < legacy[0].Height {
				return out, nil
			}
			if current != legacy[0] {
				return nil, errors.New("unexpected legacy referral checkpoint")
			}
			for _, account := range accounts {
				store.Set(referralKey(4, account), []byte{1})
			}
			store.Set(migrated, []byte{1})
		}
		return out, nil
	})
	app.SetStoreLoader(ibcStoreLoader(db))
	if err := app.LoadLatestVersion(); err != nil {
		return nil, err
	}
	return &DevnetApp{BaseApp: app, Codec: cdc, TxConfig: txConfig, Bank: bank, Engine: engine, IBC: ibcm}, nil
}

func SignTx(ctx context.Context, config client.TxConfig, key cryptotypes.PrivKey, chainID string,
	number, sequence uint64, msg sdk.Msg,
) ([]byte, error) {
	mode, err := authsigning.APISignModeToInternal(config.SignModeHandler().DefaultMode())
	if err != nil {
		return nil, err
	}
	builder := config.NewTxBuilder()
	builder.SetGasLimit(1_000_000)
	if err := builder.SetMsgs(msg); err != nil {
		return nil, err
	}
	if err := builder.SetSignatures(sdksigning.SignatureV2{PubKey: key.PubKey(), Sequence: sequence,
		Data: &sdksigning.SingleSignatureData{SignMode: mode}}); err != nil {
		return nil, err
	}
	data := authsigning.SignerData{ChainID: chainID, AccountNumber: number, Sequence: sequence,
		PubKey: key.PubKey(), Address: sdk.AccAddress(key.PubKey().Address()).String()}
	signature, err := clienttx.SignWithPrivKey(ctx, mode, data, builder, key, config, sequence)
	if err != nil {
		return nil, err
	}
	if err := builder.SetSignatures(signature); err != nil {
		return nil, err
	}
	return config.TxEncoder()(builder.GetTx())
}

// newCodec construye el codec y la configuración de transacciones de la red.
func newCodec() (*codec.ProtoCodec, client.TxConfig, error) {
	addrCodec := address.NewBech32Codec("cosmos")
	reg, err := codectypes.NewInterfaceRegistryWithOptions(codectypes.InterfaceRegistryOptions{
		ProtoFiles: proto.HybridResolver,
		SigningOptions: txsigning.Options{AddressCodec: addrCodec,
			ValidatorAddressCodec: address.NewBech32Codec("cosmosvaloper")},
	})
	if err != nil {
		return nil, nil, err
	}
	std.RegisterInterfaces(reg)
	authtypes.RegisterInterfaces(reg)
	banktypes.RegisterInterfaces(reg)
	registerIBCInterfaces(reg)
	reg.RegisterImplementations((*sdk.Msg)(nil), &MsgSettleEpoch{}, &MsgRegisterReferral{}, &MsgBindAuditor{}, &MsgRequestLoan{})
	cdc := codec.NewProtoCodec(reg)
	txConfig := authtx.NewTxConfig(cdc, authtx.DefaultSignModes)
	return cdc, txConfig, nil
}

// TxConfigForClients da la configuración de transacciones para clientes externos (nintred settle).
func TxConfigForClients() client.TxConfig {
	_, c, err := newCodec()
	if err != nil {
		panic(err)
	}
	return c
}
