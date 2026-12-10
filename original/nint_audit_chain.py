"""Auditoría independiente de la cadena de épocas persistida en disco."""

from dataclasses import dataclass
import json
from pathlib import Path
import nint_epoch


@dataclass
class ChainAuditReport:
    valid: bool
    epochs_checked: int
    head_history_hex: str
    errors: list[str]


def audit_chain_file(state_path: Path) -> ChainAuditReport:
    """Verifica continuidad de prev_history_hex y recálculo de H_e para cada época."""
    if not state_path.exists():
        return ChainAuditReport(
            valid=False,
            epochs_checked=0,
            head_history_hex="0" * 64,
            errors=[f"Archivo no encontrado: {state_path}"],
        )

    data = json.loads(state_path.read_text(encoding="utf-8"))
    epochs = data.get("epochs", [])
    errors: list[str] = []
    expected_prev = "0" * 64
    expected_epoch = 1

    for idx, ep_rec in enumerate(epochs):
        ep_num = ep_rec.get("epoch")
        if ep_num != expected_epoch:
            errors.append(f"Posición {idx}: época esperada {expected_epoch}, encontrada {ep_num}")

        prev_h = ep_rec.get("prev_history_hex", "")
        if prev_h != expected_prev:
            errors.append(
                f"Época {ep_num}: prev_history_hex no coincide con enlace previo "
                f"({prev_h[:12]}... != {expected_prev[:12]}...)"
            )

        accepted_digests = [
            item["record_sha256"]
            for item in ep_rec.get("audit", [])
            if item.get("accepted") and item.get("record_sha256")
        ]
        recomputed_h = nint_epoch.compute_epoch_history_hash(
            prev_history_hex=prev_h,
            seed_e_hex=ep_rec.get("seed_e_hex", ""),
            epoch=int(ep_num),
            proof_digests=accepted_digests,
        )
        stored_h = ep_rec.get("history_hex", "")
        if recomputed_h != stored_h:
            errors.append(
                f"Época {ep_num}: history_hex alterado "
                f"(calculado {recomputed_h[:12]}... != guardado {stored_h[:12]}...)"
            )

        expected_prev = stored_h if stored_h else expected_prev
        expected_epoch += 1

    return ChainAuditReport(
        valid=len(errors) == 0,
        epochs_checked=len(epochs),
        head_history_hex=expected_prev,
        errors=errors,
    )


if __name__ == "__main__":
    report = audit_chain_file(Path("nint_chain_state.json"))
    print("Valid:", report.valid)
    print("Epochs checked:", report.epochs_checked)
    print("Head H:", report.head_history_hex)
    if report.errors:
        for err in report.errors:
            print("ERROR:", err)
