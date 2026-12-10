"""Orquestador multi-época para integrar nint_vdf, nint_epoch y nint_assignments."""

from dataclasses import dataclass
import hashlib
import nint_assignments
import nint_epoch


@dataclass
class EpochReport:
    epoch: int
    seed_e_hex: str
    prev_history_hex: str
    history_hex: str
    accepted_count: int
    rejected_count: int
    pending_count: int


def run_epoch_cycle(
    beacon_e: bytes | str,
    rule_id: str,
    gen_hash_hex: str,
    model_id: str,
    version: str,
    epoch: int,
    batch_size: int,
    node_ids: list[str],
    prev_history_hex: str = "0" * 64,
    discriminant_size_bits: int = 1024,
) -> tuple[EpochReport, nint_assignments.EpochLedger]:
    """Ejecuta una época simulando ventana 0, reasignación en ventana 1 y cierre de H_e."""
    ctx = nint_epoch.build_epoch_context(
        beacon_e=beacon_e,
        rule_id=rule_id,
        gen_hash_hex=gen_hash_hex,
        model_id=model_id,
        version=version,
        epoch=epoch,
        batch_size=batch_size,
        node_ids=node_ids,
        prev_history_hex=prev_history_hex,
        discriminant_size_bits=discriminant_size_bits,
    )

    ledger = nint_assignments.EpochLedger(
        epoch=ctx.epoch,
        seed_e_hex=ctx.seed_e_hex,
        prev_history_hex=prev_history_hex,
        active_assignments=dict(ctx.assignments),
    )

    # Ventana 0: ejecuta índices impares con su nodo asignado e intenta un envío inválido en idx=2
    for idx in range(1, batch_size + 1):
        if idx % 2 == 1:
            proof_digest = hashlib.sha256(f"e:{epoch}:w:0:i:{idx}:{ctx.seed_e_hex}".encode()).hexdigest()
            ledger.submit_proof(
                nint_assignments.ProofSubmission(
                    index=idx,
                    node_id=ledger.active_assignments[idx],
                    window=0,
                    proof_hash_hex=proof_digest,
                ),
                current_window=0,
            )

    if batch_size >= 2:
        ledger.submit_proof(
            nint_assignments.ProofSubmission(
                index=2,
                node_id="node-unauthorized",
                window=0,
                proof_hash_hex="ee" * 32,
            ),
            current_window=0,
        )

    # Cierra ventana 0, reasigna pendientes y ejecuta en ventana 1
    ledger.reassign_pending(node_ids=node_ids, reassign_round=1)
    for idx in ledger.pending_indices():
        proof_digest = hashlib.sha256(f"e:{epoch}:w:1:i:{idx}:{ctx.seed_e_hex}".encode()).hexdigest()
        ledger.submit_proof(
            nint_assignments.ProofSubmission(
                index=idx,
                node_id=ledger.active_assignments[idx],
                window=1,
                proof_hash_hex=proof_digest,
            ),
            current_window=1,
        )

    final_h = ledger.finalize_history()
    report = EpochReport(
        epoch=ctx.epoch,
        seed_e_hex=ctx.seed_e_hex,
        prev_history_hex=prev_history_hex,
        history_hex=final_h,
        accepted_count=len(ledger.accepted_proofs),
        rejected_count=len(ledger.rejected_log),
        pending_count=len(ledger.pending_indices()),
    )
    return report, ledger


if __name__ == "__main__":
    nodes = ["node-alpha", "node-beta", "node-gamma", "node-delta"]
    h_curr = "0" * 64

    for ep in (1, 2):
        rep, _ = run_epoch_cycle(
            beacon_e=f"beacon-epoch-{ep}-live".encode(),
            rule_id="rule-redline-v0.4",
            gen_hash_hex="a" * 64,
            model_id="base-llm-test",
            version="0.4.4",
            epoch=ep,
            batch_size=6,
            node_ids=nodes,
            prev_history_hex=h_curr,
        )
        print(
            f"Epoch {rep.epoch} | prev_H={rep.prev_history_hex[:12]}... "
            f"| H_{rep.epoch}={rep.history_hex[:12]}... "
            f"| accepted={rep.accepted_count} | rejected={rep.rejected_count} | pending={rep.pending_count}"
        )
        h_curr = rep.history_hex
