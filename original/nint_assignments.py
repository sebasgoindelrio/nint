"""Gestión de ventanas, admisión de pruebas y reasignación de índices en NINT."""

from dataclasses import dataclass, field
import hashlib
import hmac
import nint_epoch


@dataclass
class ProofSubmission:
    index: int
    node_id: str
    window: int
    proof_hash_hex: str


@dataclass
class EpochLedger:
    epoch: int
    seed_e_hex: str
    prev_history_hex: str
    active_assignments: dict[int, str]
    accepted_proofs: dict[int, ProofSubmission] = field(default_factory=dict)
    rejected_log: list[str] = field(default_factory=list)

    def submit_proof(self, sub: ProofSubmission, current_window: int) -> bool:
        """Acepta la prueba solo si el índice existe, está pendiente, coincide la ventana y el nodo."""
        if sub.index not in self.active_assignments:
            self.rejected_log.append(f"idx={sub.index}: índice inexistente")
            return False
        if sub.index in self.accepted_proofs:
            self.rejected_log.append(f"idx={sub.index}: ya ejecutado")
            return False
        if sub.window != current_window:
            self.rejected_log.append(f"idx={sub.index}: ventana {sub.window} != {current_window}")
            return False
        expected_node = self.active_assignments[sub.index]
        if sub.node_id != expected_node:
            self.rejected_log.append(
                f"idx={sub.index}: nodo '{sub.node_id}' no autorizado (esperado '{expected_node}')"
            )
            return False

        self.accepted_proofs[sub.index] = sub
        return True

    def pending_indices(self) -> list[int]:
        """Devuelve los índices aún no ejecutados en orden ascendente."""
        return sorted(i for i in self.active_assignments if i not in self.accepted_proofs)

    def reassign_pending(self, node_ids: list[str], reassign_round: int) -> dict[int, str]:
        """Reasigna deterministamente los índices pendientes para una nueva ronda."""
        if not node_ids:
            raise ValueError("node_ids no puede estar vacío")
        pending = self.pending_indices()
        key = bytes.fromhex(self.seed_e_hex)
        reassigned: dict[int, str] = {}
        for idx in pending:
            msg = f"epoch:{self.epoch}:reassign:{int(reassign_round)}:idx:{idx}".encode("utf-8")
            digest = hmac.new(key, msg, hashlib.sha256).digest()
            slot = int.from_bytes(digest[:8], "big") % len(node_ids)
            chosen = node_ids[slot]
            self.active_assignments[idx] = chosen
            reassigned[idx] = chosen
        return reassigned

    def finalize_history(self) -> str:
        """Calcula H_e a partir de las pruebas aceptadas."""
        digests = [p.proof_hash_hex for p in self.accepted_proofs.values()]
        return nint_epoch.compute_epoch_history_hash(
            prev_history_hex=self.prev_history_hex,
            seed_e_hex=self.seed_e_hex,
            epoch=self.epoch,
            proof_digests=digests,
        )


if __name__ == "__main__":
    nodes = ["node-alpha", "node-beta", "node-gamma", "node-delta"]
    ctx = nint_epoch.build_epoch_context(
        beacon_e=b"beacon-epoch-1-demo",
        rule_id="rule-redline-v0.4",
        gen_hash_hex="a" * 64,
        model_id="base-llm-test",
        version="0.4.4",
        epoch=1,
        batch_size=6,
        node_ids=nodes,
    )

    ledger = EpochLedger(
        epoch=ctx.epoch,
        seed_e_hex=ctx.seed_e_hex,
        prev_history_hex="0" * 64,
        active_assignments=dict(ctx.assignments),
    )

    # Ventana 0: enviamos prueba válida para idx=1 y otra de un nodo no asignado para idx=2
    ok1 = ledger.submit_proof(
        ProofSubmission(index=1, node_id=ctx.assignments[1], window=0, proof_hash_hex="11" * 32),
        current_window=0,
    )
    ok_bad = ledger.submit_proof(
        ProofSubmission(index=2, node_id="node-invalido", window=0, proof_hash_hex="22" * 32),
        current_window=0,
    )

    print("Ventana 0 - idx 1 aceptado:", ok1, "| idx 2 no autorizado:", ok_bad)
    print("Pendientes tras ventana 0:", ledger.pending_indices())

    # Cierra ventana 0 y reasigna pendientes en ronda 1 (ventana 1)
    reassigned = ledger.reassign_pending(nodes, reassign_round=1)
    print("Reasignados ronda 1:", reassigned)

    for idx in ledger.pending_indices():
        ledger.submit_proof(
            ProofSubmission(index=idx, node_id=ledger.active_assignments[idx], window=1, proof_hash_hex=f"{idx:02x}" * 32),
            current_window=1,
        )

    h1 = ledger.finalize_history()
    print("Rechazos registrados:", ledger.rejected_log)
    print("Pruebas aceptadas:", len(ledger.accepted_proofs))
    print("H_1 final:", h1)
