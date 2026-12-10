"""Módulo base de VDF para NINT con chiavdf (1.2.3)."""

import hashlib
import time
import chiavdf


def derive_epoch_challenge(beacon_hex_or_bytes: bytes | str, epoch: int, extra: bytes = b"") -> bytes:
    """Deriva un reto determinista de 32 bytes a partir de beacon_e y la época."""
    beacon_b = beacon_hex_or_bytes.encode("utf-8") if isinstance(beacon_hex_or_bytes, str) else beacon_hex_or_bytes
    return hashlib.sha256(b"nint-beacon:" + beacon_b + f":epoch:{int(epoch)}".encode("utf-8") + extra).digest()


def make_discriminant(seed: bytes, discriminant_size_bits: int = 1024) -> str:
    """Crea el discriminante negativo en formato hexadecimal."""
    return chiavdf.create_discriminant(seed, int(discriminant_size_bits))


def check_n_wesolowski_with_seed(
    seed: bytes,
    discriminant_size_bits: int,
    x_hex: str,
    proof_hex: str,
    k: int,
    iterations: int,
) -> bool:
    """Ejecuta create_discriminant_and_verify_n_wesolowski devolviendo bool."""
    return bool(
        chiavdf.create_discriminant_and_verify_n_wesolowski(
            seed,
            int(discriminant_size_bits),
            x_hex,
            proof_hex,
            int(k),
            int(iterations),
        )
    )


def try_prove_compressed(challenge_hash: bytes, compressed_x_hex: str, iterations: int, discriminant_size_bits: int = 1024) -> bytes | None:
    """Intenta generar prueba con chiavdf.prove si `compressed_x_hex` ya es una forma válida."""
    try:
        return chiavdf.prove(
            challenge_hash,
            compressed_x_hex,
            int(discriminant_size_bits),
            int(iterations),
            "",
        )
    except RuntimeError as exc:
        if "Deserializing compressed form failed" in str(exc):
            return None
        raise


if __name__ == "__main__":
    t0 = time.perf_counter()
    seed = b"nint-beacon-epoch-0"
    T = 1000
    bits = 1024
    disc = make_discriminant(seed, bits)
    chal = derive_epoch_challenge(seed, epoch=0)
    ok_synth = check_n_wesolowski_with_seed(seed, bits, "00" * 100, "00" * 100, 1, T)
    raw_prove = try_prove_compressed(chal, "00" * 100, T, bits)
    elapsed_ms = (time.perf_counter() - t0) * 1000
    print("Discriminant len:", len(disc))
    print("Challenge SHA-256:", hashlib.sha256(chal).hexdigest())
    print("Synthetic check_n_wesolowski_with_seed (T=1000):", ok_synth)
    print("Raw prove with unverified 100B form:", raw_prove)
    print(f"Elapsed (ms): {elapsed_ms:.2f}")
