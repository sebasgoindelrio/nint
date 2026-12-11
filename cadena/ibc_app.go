package settlement

// ESTADO: NO ACTIVO en el lanzamiento. Los pagos de laboratorios quedan en estudio, pendientes de
// revisión legal, y no forman parte de la red. El código se conserva para cuando se decida.
//
// IBC (decisión de Sebastián, 2026-12-04): los laboratorios pagan solo en stablecoins, todo en la
// cadena. El USDT nativo vive en Kava y el USDC en Noble; llegan a esta cadena por IBC (ICS-20) como
// monedas "ibc/<hash>", y la política de génesis (PaymentDenoms) dice cuáles se aceptan en las cajas
// de los trabajos. Aquí se monta lo mínimo: el núcleo IBC, el cliente ligero de Tendermint y
// transferencias ICS-20. Sin gobernanza on-chain de módulos ni actualizaciones de la cadena por IBC
// (upgradeStub): la red no tiene x/upgrade.

import (
	"context"
	"errors"

	"cosmossdk.io/store/rootmulti"
	storetypes "cosmossdk.io/store/types"
	upgradetypes "cosmossdk.io/x/upgrade/types"
	dbm "github.com/cosmos/cosmos-db"
	"github.com/cosmos/cosmos-sdk/baseapp"
	"github.com/cosmos/cosmos-sdk/codec"
	codectypes "github.com/cosmos/cosmos-sdk/codec/types"
	"github.com/cosmos/cosmos-sdk/runtime"
	sdk "github.com/cosmos/cosmos-sdk/types"
	sdkmodule "github.com/cosmos/cosmos-sdk/types/module"
	authkeeper "github.com/cosmos/cosmos-sdk/x/auth/keeper"
	authtypes "github.com/cosmos/cosmos-sdk/x/auth/types"
	bankkeeper "github.com/cosmos/cosmos-sdk/x/bank/keeper"
	"github.com/cosmos/ibc-go/v10/modules/apps/transfer"
	transferkeeper "github.com/cosmos/ibc-go/v10/modules/apps/transfer/keeper"
	transfertypes "github.com/cosmos/ibc-go/v10/modules/apps/transfer/types"
	ibc "github.com/cosmos/ibc-go/v10/modules/core"
	porttypes "github.com/cosmos/ibc-go/v10/modules/core/05-port/types"
	ibcexported "github.com/cosmos/ibc-go/v10/modules/core/exported"
	ibckeeper "github.com/cosmos/ibc-go/v10/modules/core/keeper"
	ibctm "github.com/cosmos/ibc-go/v10/modules/light-clients/07-tendermint"
)

// Claves de almacén de IBC, montadas junto a las de la red.
var ibcStoreKeys = []string{ibcexported.StoreKey, transfertypes.StoreKey}

// Permisos de la cuenta del módulo de transferencias (acuña y quema las monedas ibc/…).
var ibcModulePerms = map[string][]string{transfertypes.ModuleName: {authtypes.Minter, authtypes.Burner}}

func registerIBCInterfaces(reg codectypes.InterfaceRegistry) {
	ibc.AppModuleBasic{}.RegisterInterfaces(reg)
	transfer.AppModuleBasic{}.RegisterInterfaces(reg)
	ibctm.AppModuleBasic{}.RegisterInterfaces(reg)
}

type ibcModules struct {
	Core           ibc.AppModule
	Transfer       transfer.AppModule
	Keeper         *ibckeeper.Keeper
	TransferKeeper transferkeeper.Keeper
}

// wireIBC crea los guardianes de IBC y registra sus mensajes y consultas en la aplicación.
func wireIBC(app *baseapp.BaseApp, cdc codec.Codec, keys map[string]*storetypes.KVStoreKey,
	auth authkeeper.AccountKeeper, bank bankkeeper.BaseKeeper, authority string,
) ibcModules {
	k := ibckeeper.NewKeeper(cdc, runtime.NewKVStoreService(keys[ibcexported.StoreKey]), nil,
		upgradeStub{name: "nint"}, authority)
	tk := transferkeeper.NewKeeper(cdc, runtime.NewKVStoreService(keys[transfertypes.StoreKey]), nil,
		k.ChannelKeeper, k.ChannelKeeper, app.MsgServiceRouter(), auth, bank, authority)
	router := porttypes.NewRouter()
	router.AddRoute(transfertypes.ModuleName, transfer.NewIBCModule(tk))
	k.SetRouter(router)
	tm := ibctm.NewLightClientModule(cdc, k.ClientKeeper.GetStoreProvider())
	k.ClientKeeper.AddRoute(ibctm.ModuleName, &tm)
	m := ibcModules{Core: ibc.NewAppModule(k), Transfer: transfer.NewAppModule(tk), Keeper: k, TransferKeeper: tk}
	cfg := sdkmodule.NewConfigurator(cdc, app.MsgServiceRouter(), app.GRPCQueryRouter())
	m.Core.RegisterServices(cfg)
	m.Transfer.RegisterServices(cfg)
	return m
}

// initGenesis deja IBC con su estado por defecto (sin clientes ni canales: los abre un relayer).
func (m ibcModules) initGenesis(ctx sdk.Context, cdc codec.JSONCodec) {
	m.Core.InitGenesis(ctx, cdc, m.Core.DefaultGenesis(cdc))
	m.Transfer.InitGenesis(ctx, cdc, m.Transfer.DefaultGenesis(cdc))
}

func (m ibcModules) beginBlock(ctx sdk.Context) error { return m.Core.BeginBlock(ctx) }

// IBCDenom es la moneda local de una moneda que llega por un canal: ibc/HASH("transfer/<canal>/<base>").
func IBCDenom(channel, base string) string {
	return transfertypes.NewDenom(base, transfertypes.NewHop(transfertypes.PortID, channel)).IBCDenom()
}

// upgradeStub: la red no programa actualizaciones por gobernanza, así que no hay cliente actualizado.
type upgradeStub struct{ name string }

var errNoUpgrades = errors.New("nint: sin actualizaciones programadas")

func (upgradeStub) GetUpgradePlan(context.Context) (upgradetypes.Plan, error) {
	return upgradetypes.Plan{}, errNoUpgrades
}
func (upgradeStub) GetUpgradedClient(context.Context, int64) ([]byte, error) {
	return nil, errNoUpgrades
}
func (upgradeStub) SetUpgradedClient(context.Context, int64, []byte) error { return errNoUpgrades }
func (upgradeStub) GetUpgradedConsensusState(context.Context, int64) ([]byte, error) {
	return nil, errNoUpgrades
}
func (upgradeStub) SetUpgradedConsensusState(context.Context, int64, []byte) error {
	return errNoUpgrades
}
func (upgradeStub) ScheduleUpgrade(context.Context, upgradetypes.Plan) error { return errNoUpgrades }

// ibcMigratedKey marca que esta cadena ya tiene el génesis de IBC (desde su génesis o por migración).
var ibcMigratedKey = []byte{32}

// ibcStoreLoader: una cadena que ya estaba en marcha antes de IBC no tiene sus almacenes. Se añaden al
// cargar, con versión inicial última+1, y la PreBlocker les da su génesis en el bloque siguiente.
func ibcStoreLoader(db dbm.DB) baseapp.StoreLoader {
	return func(ms storetypes.CommitMultiStore) error {
		rs, ok := ms.(*rootmulti.Store)
		latest := rootmulti.GetLatestVersion(db)
		if !ok || latest == 0 {
			return ms.LoadLatestVersion()
		}
		info, err := rs.GetCommitInfo(latest)
		if err != nil {
			return err
		}
		have := map[string]bool{}
		for _, s := range info.StoreInfos {
			have[s.Name] = true
		}
		var missing []string
		for _, name := range ibcStoreKeys {
			if !have[name] {
				missing = append(missing, name)
			}
		}
		if len(missing) == 0 {
			return ms.LoadLatestVersion()
		}
		return ms.LoadLatestVersionAndUpgrade(&storetypes.StoreUpgrades{Added: missing})
	}
}
