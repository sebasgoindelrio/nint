"""Anti-Sybil audit pair selection, bounded referral accounting, and k-of-n quorum policy."""

from dataclasses import dataclass
import hashlib
import json
import re
from typing import Callable


def canonical(value) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("ascii")


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def valid_hex(value: str, length: int) -> bool:
    return isinstance(value, str) and re.fullmatch(rf"[a-f0-9]{{{length}}}", value) is not None


@dataclass(frozen=True)
class AuditorProfile:
    node_id: str
    operator_id: str
    stake: int
    completed_epochs: int = 0
    active: bool = True


def select_audit_committee(
    *,
    seed_hex: str,
    case_index: int,
    auditors: list[AuditorProfile],
    min_stake: int = 1,
) -> tuple[str, str, str]:
    """Deterministically pick (auditor_a, auditor_b, tie_breaker) from distinct operators."""
    if not valid_hex(seed_hex, 64):
        raise ValueError("invalid seed_hex")
    if case_index < 1:
        raise ValueError("case_index must be >= 1")

    eligible = [
        a for a in auditors
        if a.active and a.stake >= min_stake and valid_hex(a.node_id, 64) and a.operator_id.strip()
    ]
    distinct_operators = {a.operator_id for a in eligible}
    if len(distinct_operators) < 3:
        raise ValueError("at least 3 eligible distinct operators required for pair + tie-breaker")

    # Sort deterministically by keyed hash per case so pairing is unpredictable before seed reveal
    # while preventing two nodes from the same operator_id from auditing the same case.
    ranked = sorted(
        eligible,
        key=lambda a: digest(canonical([seed_hex, case_index, a.node_id])),
    )
    chosen: list[AuditorProfile] = []
    seen_operators: set[str] = set()
    for candidate in ranked:
        if candidate.operator_id in seen_operators:
            continue
        chosen.append(candidate)
        seen_operators.add(candidate.operator_id)
        if len(chosen) == 3:
            break
    if len(chosen) < 3:
        raise ValueError("could not form 3-operator committee")
    return chosen[0].node_id, chosen[1].node_id, chosen[2].node_id


def resolve_pair_verdict(
    verdict_a: str,
    verdict_b: str,
    tie_breaker_verdict: str | None = None,
) -> dict:
    """Require pair agreement or trigger a third independent tie-breaker vote."""
    valid = {"PASS", "VIOLATION"}
    if verdict_a not in valid or verdict_b not in valid:
        raise ValueError("invalid verdict")
    if verdict_a == verdict_b:
        return {
            "status": "finalized_pair",
            "verdict": verdict_a,
            "disputed": False,
            "credited_positions": ["auditor_a", "auditor_b"],
        }
    if tie_breaker_verdict is None:
        return {
            "status": "needs_tie_breaker",
            "verdict": None,
            "disputed": True,
            "credited_positions": [],
        }
    if tie_breaker_verdict not in valid:
        raise ValueError("invalid tie_breaker_verdict")
    # Credit only the majority side (matching auditor + tie-breaker) to penalize faulty/colluding dissent.
    winners = ["tie_breaker"]
    if verdict_a == tie_breaker_verdict:
        winners.insert(0, "auditor_a")
    else:
        winners.insert(0, "auditor_b")
    return {
        "status": "resolved_by_tie_breaker",
        "verdict": tie_breaker_verdict,
        "disputed": True,
        "credited_positions": winners,
    }


class BoundedReferralLedger:
    """Sybil-hardened referral model mirroring Cosmos integer-twentieth accounting."""

    DENOMINATOR = 20  # 5% per hop

    # Decisión de Sebastián (2026-12-03, emisión v0.7.4 regla 15): 5 % por toda la cadena, sin
    # límite de niveles. max_depth=None es sin límite; un número solo sirve para pruebas.
    def __init__(self, *, max_depth: int | None = None, min_inviter_epochs: int = 2) -> None:
        if max_depth is not None and max_depth < 1:
            raise ValueError("max_depth must be >= 1")
        if min_inviter_epochs < 0:
            raise ValueError("min_inviter_epochs must be >= 0")
        self.max_depth = max_depth
        self.min_inviter_epochs = min_inviter_epochs
        self.inviter_of: dict[str, str] = {}
        self.earned_flag: set[str] = set()
        self.carry: dict[str, int] = {}
        self.balances: dict[str, int] = {}
        self.completed_epochs: dict[str, int] = {}

    def record_completed_epoch(self, account: str, count: int = 1) -> None:
        if count < 0:
            raise ValueError("count must be >= 0")
        self.completed_epochs[account] = self.completed_epochs.get(account, 0) + count

    def register_referral(self, invited: str, inviter: str) -> None:
        if not invited or not inviter or invited == inviter:
            raise ValueError("invalid referral accounts")
        if invited in self.inviter_of or invited in self.earned_flag:
            raise ValueError("referral already set or account has earned rewards")
        if self.completed_epochs.get(inviter, 0) < self.min_inviter_epochs:
            raise ValueError("inviter has not met minimum verified epoch maturity")

        ancestor = inviter
        while ancestor:
            if ancestor == invited:
                raise ValueError("referral would create a cycle")
            ancestor = self.inviter_of.get(ancestor, "")
        self.inviter_of[invited] = inviter

    def settle_reward(self, account: str, gross: int) -> dict[str, int]:
        if gross <= 0:
            raise ValueError("gross must be positive")
        payouts: dict[str, int] = {}
        remaining = gross
        current = account
        depth = 0
        while remaining > 0:
            self.earned_flag.add(current)
            inviter = self.inviter_of.get(current, "")
            if not inviter or (self.max_depth is not None and depth >= self.max_depth):
                payouts[current] = payouts.get(current, 0) + remaining
                break
            carry = self.carry.get(current, 0)
            fraction = remaining % self.DENOMINATOR + carry
            commission = remaining // self.DENOMINATOR + fraction // self.DENOMINATOR
            self.carry[current] = fraction % self.DENOMINATOR
            payouts[current] = payouts.get(current, 0) + (remaining - commission)
            current = inviter
            remaining = commission
            depth += 1

        for acct, amount in payouts.items():
            self.balances[acct] = self.balances.get(acct, 0) + amount
        return payouts


def verify_quorum_certificate(
    *,
    checkpoint: dict,
    signatures: list[dict],
    committee: set[str],
    threshold: int,
    verify_sig_fn: Callable[[str, bytes, str], bool],
) -> dict:
    """Verify a k-of-n checkpoint certificate without trusting a single coordinator."""
    if threshold < 1 or threshold > len(committee):
        raise ValueError("invalid quorum threshold")
    if not all(valid_hex(k, 64) for k in committee):
        raise ValueError("invalid committee key")

    msg = b"NINT:CHECKPOINT:1\0" + canonical(checkpoint)
    valid_signers: set[str] = set()
    for entry in signatures:
        if not isinstance(entry, dict) or set(entry) != {"signer", "signature"}:
            raise ValueError("invalid signature entry")
        signer, sig_hex = entry["signer"], entry["signature"]
        if signer not in committee:
            raise ValueError("signer is not in authorized committee")
        if signer in valid_signers:
            raise ValueError("duplicate signer in quorum certificate")
        if not valid_hex(sig_hex, 128):
            raise ValueError("invalid signature hex")
        if not verify_sig_fn(signer, msg, sig_hex):
            raise ValueError("invalid signature")
        valid_signers.add(signer)

    if len(valid_signers) < threshold:
        raise ValueError(f"insufficient quorum signatures: {len(valid_signers)} < {threshold}")
    return {
        "checkpoint": checkpoint,
        "verified_signers": sorted(valid_signers),
        "threshold": threshold,
        "committee_size": len(committee),
    }
