"""Lógica de época, semilla determinista y asignación de índices a nodos en NINT."""

from dataclasses import dataclass
import hashlib
import hmac
import nint_vdf


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def compute_seed_e(
    beacon_e: bytes | str,
    rule_id: str,
    gen_hash_hex: str,
    model_id: str,
    version: str,
    epoch: int,
    prev_history_hex: str = "0" * 64,
) -> str:
    """Calcula seed_e = H(beacon_e || P || h_(P,j) || M || v || e || H_(e-1))."""
    beacon_b = beacon_e.encode("utf-8") if isinstance(beacon_e, str) else beacon_e
    payload = b"|".join([
        b"NINT_SEED_E_V1",
        beacon_b,
        rule_id.encode("utf-8"),
        gen_hash_hex.encode("utf-8"),
        model_id.encode("utf-8"),
        version.encode("utf-8"),
        str(int(epoch)).encode("utf-8"),
        prev_history_hex.encode("utf-8"),
    ])
    return sha256_hex(payload)


def assign_indices_to_nodes(
    seed_e_hex: str,
    epoch: int,
    batch_size: int,
    node_ids: list[str],
) -> dict[int, str]:
    """Asigna cada índice i in [1..batch_size] a un nodo de forma determinista."""
    if not node_ids:
        raise ValueError("node_ids no puede estar vacío")
    if batch_size <= 0:
        raise ValueError("batch_size debe ser mayor que 0")

    key = bytes.fromhex(seed_e_hex)
    assignments: dict[int, str] = {}
    for i in range(1, int(batch_size) + 1):
        msg = f"epoch:{int(epoch)}:idx:{i}".encode("utf-8")
        digest = hmac.new(key, msg, hashlib.sha256).digest()
        slot = int.from_bytes(digest[:8], "big") % len(node_ids)
        assignments[i] = node_ids[slot]
    return assignments


def compute_epoch_history_hash(
    prev_history_hex: str,
    seed_e_hex: str,
    epoch: int,
    proof_digests: list[str],
) -> str:
    """Encadena H_e a partir de H_(e-1), seed_e y los hashes ordenados de pruebas."""
    joined_proofs = ",".join(sorted(proof_digests)).encode("utf-8")
    payload = b"|".join([
        b"NINT_HIST_V1",
        prev_history_hex.encode("utf-8"),
        seed_e_hex.encode("utf-8"),
        str(int(epoch)).encode("utf-8"),
        joined_proofs,
    ])
    return sha256_hex(payload)


@dataclass
class EpochContext:
    epoch: int
    seed_e_hex: str
    discriminant: str
    challenge_sha256: str
    assignments: dict[int, str]
    history_hex: str


def build_epoch_context(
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
) -> EpochContext:
    seed_e = compute_seed_e(
        beacon_e=beacon_e,
        rule_id=rule_id,
        gen_hash_hex=gen_hash_hex,
        model_id=model_id,
        version=version,
        epoch=epoch,
        prev_history_hex=prev_history_hex,
    )
    assignments = assign_indices_to_nodes(seed_e, epoch, batch_size, node_ids)
    seed_bytes = bytes.fromhex(seed_e)
    disc = nint_vdf.make_discriminant(seed_bytes, discriminant_size_bits)
    chal = nint_vdf.derive_epoch_challenge(seed_bytes, epoch=epoch)
    hist_e = compute_epoch_history_hash(prev_history_hex, seed_e, epoch, [])
    return EpochContext(
        epoch=int(epoch),
        seed_e_hex=seed_e,
        discriminant=disc,
        challenge_sha256=sha256_hex(chal),
        assignments=assignments,
        history_hex=hist_e,
    )


if __name__ == "__main__":
    nodes = ["node-alpha", "node-beta", "node-gamma", "node-delta"]
    ctx = build_epoch_context(
        beacon_e=b"beacon-epoch-1-demo",
        rule_id="rule-redline-v0.4",
        gen_hash_hex="a" * 64,
        model_id="base-llm-test",
        version="0.4.4",
        epoch=1,
        batch_size=8,
        node_ids=nodes,
    )
    print("Epoch:", ctx.epoch)
    print("seed_e:", ctx.seed_e_hex)
    print("challenge_sha256:", ctx.challenge_sha256)
    print("assignments:", ctx.assignments)
    print("H_1:", ctx.history_hex)
