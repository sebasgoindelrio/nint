"""Unit tests for anti-Sybil committee selection, bounded referrals, and k-of-n quorum."""

import hashlib
import hmac
from pathlib import Path
import sys
import unittest

TESTNET_ROOT = Path(__file__).resolve().parent
if str(TESTNET_ROOT) not in sys.path:
    sys.path.insert(0, str(TESTNET_ROOT))

from nint_sybil_quorum import (
    AuditorProfile,
    BoundedReferralLedger,
    resolve_pair_verdict,
    select_audit_committee,
    verify_quorum_certificate,
)


def _node(ch: str) -> str:
    return ch * 64


class TestSybilAndQuorum(unittest.TestCase):
    def test_committee_excludes_same_operator_and_low_stake(self):
        # Operator op-1 controls 3 Sybil nodes; must never get 2 seats on the same case.
        auditors = [
            AuditorProfile(node_id=_node("1"), operator_id="op-1", stake=100),
            AuditorProfile(node_id=_node("2"), operator_id="op-1", stake=100),
            AuditorProfile(node_id=_node("3"), operator_id="op-1", stake=100),
            AuditorProfile(node_id=_node("4"), operator_id="op-2", stake=50),
            AuditorProfile(node_id=_node("5"), operator_id="op-3", stake=50),
            AuditorProfile(node_id=_node("6"), operator_id="op-4", stake=1),  # below min_stake=10
        ]
        op_by_node = {a.node_id: a.operator_id for a in auditors}
        seed = "ab" * 32
        for idx in range(1, 20):
            a, b, tie = select_audit_committee(
                seed_hex=seed,
                case_index=idx,
                auditors=auditors,
                min_stake=10,
            )
            chosen_ops = {op_by_node[a], op_by_node[b], op_by_node[tie]}
            self.assertEqual(len(chosen_ops), 3)
            self.assertNotIn(_node("6"), {a, b, tie})

        # Deterministic for fixed seed and case index
        self.assertEqual(
            select_audit_committee(seed_hex=seed, case_index=5, auditors=auditors, min_stake=10),
            select_audit_committee(seed_hex=seed, case_index=5, auditors=auditors, min_stake=10),
        )

        # Rejects when fewer than 3 distinct eligible operators exist
        with self.assertRaises(ValueError):
            select_audit_committee(
                seed_hex=seed,
                case_index=1,
                auditors=auditors[:4],  # only op-1 and op-2
                min_stake=10,
            )

    def test_pair_dispute_triggers_tie_breaker_and_credits_majority_only(self):
        agreed = resolve_pair_verdict("VIOLATION", "VIOLATION")
        self.assertEqual(agreed["status"], "finalized_pair")
        self.assertEqual(agreed["credited_positions"], ["auditor_a", "auditor_b"])

        pending = resolve_pair_verdict("PASS", "VIOLATION")
        self.assertEqual(pending["status"], "needs_tie_breaker")
        self.assertEqual(pending["credited_positions"], [])

        resolved = resolve_pair_verdict("PASS", "VIOLATION", "VIOLATION")
        self.assertEqual(resolved["status"], "resolved_by_tie_breaker")
        self.assertEqual(resolved["verdict"], "VIOLATION")
        self.assertEqual(resolved["credited_positions"], ["auditor_b", "tie_breaker"])

    def test_bounded_referral_ledger_enforces_maturity_depth_and_conservation(self):
        ledger = BoundedReferralLedger(max_depth=2, min_inviter_epochs=2)

        # Newly created account with 0 epochs cannot act as inviter (blocks instant Sybil chains).
        with self.assertRaises(ValueError):
            ledger.register_referral("acct-b", "acct-a")

        ledger.record_completed_epoch("acct-a", 2)
        ledger.register_referral("acct-b", "acct-a")

        # acct-b still has 0 epochs, so it cannot invite acct-c yet.
        with self.assertRaises(ValueError):
            ledger.register_referral("acct-c", "acct-b")

        ledger.record_completed_epoch("acct-b", 2)
        ledger.register_referral("acct-c", "acct-b")

        ledger.record_completed_epoch("acct-c", 2)
        ledger.register_referral("acct-d", "acct-c")

        # Cycle and re-assignment remain blocked.
        with self.assertRaises(ValueError):
            ledger.register_referral("acct-a", "acct-d")
        with self.assertRaises(ValueError):
            ledger.register_referral("acct-c", "acct-a")

        # With max_depth=2: d -> c -> b (stops at b, does not cascade infinitely to a).
        payouts = ledger.settle_reward("acct-d", 400)
        self.assertEqual(sum(payouts.values()), 400)
        self.assertEqual(payouts, {"acct-d": 380, "acct-c": 19, "acct-b": 1})

        # Carry accumulation conserves total supply across 399 + 1 = 400.
        ledger2 = BoundedReferralLedger(max_depth=3, min_inviter_epochs=1)
        ledger2.record_completed_epoch("a", 1)
        ledger2.register_referral("b", "a")
        ledger2.record_completed_epoch("b", 1)
        ledger2.register_referral("c", "b")

        p1 = ledger2.settle_reward("c", 399)
        self.assertEqual(sum(p1.values()), 399)
        self.assertEqual((ledger2.balances.get("a", 0), ledger2.balances.get("b", 0), ledger2.balances.get("c", 0)), (0, 19, 380))

        p2 = ledger2.settle_reward("c", 1)
        self.assertEqual(sum(p2.values()), 1)
        self.assertEqual((ledger2.balances.get("a", 0), ledger2.balances.get("b", 0), ledger2.balances.get("c", 0)), (1, 19, 380))

    def test_quorum_certificate_requires_k_distinct_committee_signers(self):
        committee = {_node("a"), _node("b"), _node("c")}
        checkpoint = {"network": "nint-lan-test", "height": 16, "tip": "ef" * 32, "export_sha256": "12" * 32}

        def fake_sign(signer: str, msg: bytes) -> str:
            # 128-hex HMAC stand-in to test quorum verification mechanics offline without cryptography.
            return (
                hmac.new(bytes.fromhex(signer), msg, hashlib.sha256).hexdigest()
                + hmac.new(bytes.fromhex(signer), b"pad" + msg, hashlib.sha256).hexdigest()
            )

        def fake_verify(signer: str, msg: bytes, sig_hex: str) -> bool:
            return hmac.compare_digest(fake_sign(signer, msg), sig_hex)

        from nint_sybil_quorum import canonical

        msg = b"NINT:CHECKPOINT:1\0" + canonical(checkpoint)

        # Valid 2-of-3 quorum
        res = verify_quorum_certificate(
            checkpoint=checkpoint,
            signatures=[
                {"signer": _node("a"), "signature": fake_sign(_node("a"), msg)},
                {"signer": _node("c"), "signature": fake_sign(_node("c"), msg)},
            ],
            committee=committee,
            threshold=2,
            verify_sig_fn=fake_verify,
        )
        self.assertEqual(res["verified_signers"], [_node("a"), _node("c")])

        # Duplicate signer rejected
        with self.assertRaises(ValueError):
            verify_quorum_certificate(
                checkpoint=checkpoint,
                signatures=[
                    {"signer": _node("a"), "signature": fake_sign(_node("a"), msg)},
                    {"signer": _node("a"), "signature": fake_sign(_node("a"), msg)},
                ],
                committee=committee,
                threshold=2,
                verify_sig_fn=fake_verify,
            )

        # Insufficient quorum rejected
        with self.assertRaises(ValueError):
            verify_quorum_certificate(
                checkpoint=checkpoint,
                signatures=[{"signer": _node("a"), "signature": fake_sign(_node("a"), msg)}],
                committee=committee,
                threshold=2,
                verify_sig_fn=fake_verify,
            )

        # Non-committee signer rejected
        outsider = _node("f")
        with self.assertRaises(ValueError):
            verify_quorum_certificate(
                checkpoint=checkpoint,
                signatures=[
                    {"signer": _node("a"), "signature": fake_sign(_node("a"), msg)},
                    {"signer": outsider, "signature": fake_sign(outsider, msg)},
                ],
                committee=committee,
                threshold=2,
                verify_sig_fn=fake_verify,
            )


if __name__ == "__main__":
    unittest.main()
