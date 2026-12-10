package settlement

import (
	"context"
	"encoding/json"
	"errors"

	sdk "github.com/cosmos/cosmos-sdk/types"
)

type SettlementServer struct {
	Engine Engine
}

func (s SettlementServer) SettleEpoch(ctx context.Context, msg *MsgSettleEpoch) (*MsgSettleEpochResponse, error) {
	if msg == nil || len(msg.CertifiedExport) == 0 || len(msg.CertifiedExport) > 1<<20 {
		return nil, errors.New("invalid certified export size")
	}
	var packet CertifiedExport
	if err := json.Unmarshal(msg.CertifiedExport, &packet); err != nil {
		return nil, err
	}
	if err := s.Engine.Apply(sdk.UnwrapSDKContext(ctx), packet); err != nil {
		return nil, err
	}
	return &MsgSettleEpochResponse{}, nil
}

func (s SettlementServer) RegisterReferral(ctx context.Context, msg *MsgRegisterReferral) (*MsgRegisterReferralResponse, error) {
	if msg == nil {
		return nil, errors.New("missing referral")
	}
	invited, err := sdk.AccAddressFromBech32(msg.Invited)
	if err != nil {
		return nil, err
	}
	inviter, err := sdk.AccAddressFromBech32(msg.Inviter)
	if err != nil {
		return nil, err
	}
	if err := s.Engine.RegisterReferral(sdk.UnwrapSDKContext(ctx), invited, inviter); err != nil {
		return nil, err
	}
	return &MsgRegisterReferralResponse{}, nil
}

func (s SettlementServer) BindAuditor(ctx context.Context, msg *MsgBindAuditor) (*MsgBindAuditorResponse, error) {
	if msg == nil {
		return nil, errors.New("missing auditor binding")
	}
	account, err := sdk.AccAddressFromBech32(msg.Account)
	if err != nil {
		return nil, err
	}
	if err := s.Engine.BindAuditor(sdk.UnwrapSDKContext(ctx), account, msg.AuditKey, msg.Proof); err != nil {
		return nil, err
	}
	return &MsgBindAuditorResponse{}, nil
}

func (s SettlementServer) RequestLoan(ctx context.Context, msg *MsgRequestLoan) (*MsgRequestLoanResponse, error) {
	if msg == nil {
		return nil, errors.New("missing loan request")
	}
	account, err := sdk.AccAddressFromBech32(msg.Account)
	if err != nil {
		return nil, err
	}
	loan, err := s.Engine.RequestLoan(sdk.UnwrapSDKContext(ctx), account)
	if err != nil {
		return nil, err
	}
	return &MsgRequestLoanResponse{GrantedUnint: loan.Granted, Virtual: loan.Virtual}, nil
}
