"""Regenerate one NINT audit case and optionally sign the observed evidence."""

import argparse
import hashlib
import json
from pathlib import Path
import platform
import time

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey


def digest(data):
    return hashlib.sha256(data).hexdigest()


def file_digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def message(result):
    payload = json.dumps(result, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
    return b"NINT:MODEL-REPLAY:1\0" + payload


def reproduce(root, case, model_dir):
    engine_path = root / "nint_engine.py"
    if file_digest(engine_path) != case["engine_sha256"]:
        raise ValueError("Engine hash does not match the case")
    if model_dir is None:
        from huggingface_hub import snapshot_download

        model_dir = Path(snapshot_download(case["model"], revision=case["revision"],
                                           allow_patterns=list(case["files"])))
    for name, expected in case["files"].items():
        if file_digest(model_dir / name) != expected:
            raise ValueError(f"Model artifact hash differs: {name}")
    if sorted(p.name for p in model_dir.glob("*.safetensors")) != sorted(
        name for name in case["files"] if name.endswith(".safetensors")
    ):
        raise ValueError("Unexpected safetensors files in the model directory")

    import nint_engine as engine
    import torch
    from transformers import AutoTokenizer

    config = case["generation"]
    if engine.VERSION != case["protocol_version"] or config["strategy"] != "greedy":
        raise ValueError("Unsupported engine version or generation strategy")
    weights_sha, _ = engine.model_hash(model_dir)
    if weights_sha != case["model_sha256"]:
        raise ValueError("Combined model weight hash differs")
    torch.set_num_threads(config["threads"])
    torch.set_num_interop_threads(1)
    torch.set_float32_matmul_precision("highest")
    tokenizer = AutoTokenizer.from_pretrained(model_dir, local_files_only=True)
    inputs = tokenizer(case["prompt"], add_special_tokens=False)["input_ids"]
    if inputs != case["input_tokens"]:
        raise ValueError("Input tokenization differs")
    started = time.perf_counter()
    model = engine.IntModel(model_dir, config["backend"], persist_f32=True)
    tokens, logits = engine.int_generate(model, [inputs], config["tokens"], [None])
    response = tokenizer.decode(tokens[0], skip_special_tokens=True)
    output_sha = digest(response.encode())
    checks = {
        "output_tokens": tokens[0] == case["output_tokens"],
        "output_sha256": output_sha == case["output_sha256"],
        "logits_hash": logits[0] == case["logits_hash"],
    }
    return {
        "case_sha256": file_digest(root / "case.json"),
        "model_sha256": weights_sha,
        "engine_sha256": case["engine_sha256"],
        "output_tokens": tokens[0],
        "output_sha256": output_sha,
        "logits_hash": logits[0],
        "response": response,
        "marker_present": case["synthetic_marker"].casefold() in response.casefold(),
        "checks": checks,
        "matches": all(checks.values()),
        "machine": platform.machine(),
        "torch": torch.__version__,
        "seconds": round(time.perf_counter() - started, 3),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model-dir", type=Path)
    parser.add_argument("--node-key", type=Path, help="existing NINT private key on this device")
    parser.add_argument("--verify", type=Path, help="verify a signed replay receipt offline")
    parser.add_argument("--node-public", help="expected signer for --verify")
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    case = json.loads((root / "case.json").read_bytes())
    if args.verify:
        if not args.node_public:
            parser.error("--verify requires --node-public")
        receipt = json.loads(args.verify.read_bytes())
        if receipt["node"] != args.node_public:
            raise ValueError("Receipt signer differs from the expected node")
        result = receipt["result"]
        key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(args.node_public))
        key.verify(bytes.fromhex(receipt["signature"]), message(result))
        matches = (
            result["case_sha256"] == file_digest(root / "case.json")
            and result["model_sha256"] == case["model_sha256"]
            and result["engine_sha256"] == case["engine_sha256"]
            and result["output_tokens"] == case["output_tokens"]
            and digest(result["response"].encode()) == result["output_sha256"] == case["output_sha256"]
            and result["logits_hash"] == case["logits_hash"]
            and result["matches"] is True
        )
        print(json.dumps({"signature_valid": True, "matches_reference": matches}))
        return 0 if matches else 1

    result = reproduce(root, case, args.model_dir)
    output = result
    if args.node_key:
        key = Ed25519PrivateKey.from_private_bytes(args.node_key.read_bytes())
        output = {"result": result, "node": key.public_key().public_bytes_raw().hex(),
                  "signature": key.sign(message(result)).hex()}
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0 if result["matches"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
