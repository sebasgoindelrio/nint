package settlement

// Consultas que necesita un relayer de IBC (p. ej. rly) y que la red no tenía: simular
// transacciones y los parámetros de staking (solo el periodo de desvinculación, que usa el cliente
// ligero de la otra cadena). La red no tiene staking: sus validadores son fijos.

import (
	"context"
	"sort"
	"time"

	"github.com/cosmos/cosmos-sdk/baseapp"
	"github.com/cosmos/cosmos-sdk/client"
	"github.com/cosmos/cosmos-sdk/codec"
	sdk "github.com/cosmos/cosmos-sdk/types"
	authtx "github.com/cosmos/cosmos-sdk/x/auth/tx"
	bankkeeper "github.com/cosmos/cosmos-sdk/x/bank/keeper"
	stakingtypes "github.com/cosmos/cosmos-sdk/x/staking/types"
)

// UnbondingPeriod: el que declara la red para los clientes ligeros de otras cadenas.
const UnbondingPeriod = 21 * 24 * time.Hour

func registerRelayerQueries(app *baseapp.BaseApp, cdc *codec.ProtoCodec, txConfig client.TxConfig) {
	clientCtx := client.Context{}.WithTxConfig(txConfig).WithCodec(cdc).WithInterfaceRegistry(cdc.InterfaceRegistry())
	authtx.RegisterTxService(app.GRPCQueryRouter(), clientCtx, app.Simulate, cdc.InterfaceRegistry())
	stakingtypes.RegisterQueryServer(app.GRPCQueryRouter(), &stakingParams{})
}

type stakingParams struct {
	stakingtypes.UnimplementedQueryServer
}

func (*stakingParams) Params(context.Context, *stakingtypes.QueryParamsRequest) (*stakingtypes.QueryParamsResponse, error) {
	p := stakingtypes.DefaultParams()
	p.UnbondingTime, p.BondDenom = UnbondingPeriod, Denom
	return &stakingtypes.QueryParamsResponse{Params: p}, nil
}

func mintTestBalances(ctx sdk.Context, bank bankkeeper.BaseKeeper, balances map[string]string) error {
	addrs := make([]string, 0, len(balances))
	for a := range balances {
		addrs = append(addrs, a)
	}
	sort.Strings(addrs)
	for _, a := range addrs {
		to, err := sdk.AccAddressFromBech32(a)
		if err != nil {
			return err
		}
		coins, err := sdk.ParseCoinsNormalized(balances[a])
		if err != nil {
			return err
		}
		if err := bank.MintCoins(ctx, module, coins); err != nil {
			return err
		}
		if err := bank.SendCoinsFromModuleToAccount(ctx, module, to, coins); err != nil {
			return err
		}
	}
	return nil
}
