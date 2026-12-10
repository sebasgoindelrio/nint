"""Sign and verify a replayed NINT chain against a pinned coordinator key."""

import argparse
import json
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from chain import replay
from nint_signed_epoch import Rejected, canonical, digest, valid_hex


def checkpoint(export):
    epochs = export["epochs"]
    if not epochs:
        raise Rejected("cannot certify an empty chain")
    result = replay(epochs)
    if result != export["result"]:
        raise Rejected("export does not match replay")
    return {
        "network": epochs[0]["manifest"]["network"],
        "height": len(epochs),
        "tip": result["chain_tip"],
        "export_sha256": digest(canonical(export)),
    }


def message(body):
    return b"NINT:CHECKPOINT:1\0" + canonical(body)


def certify(export, private_key):
    body = checkpoint(export)
    return {"checkpoint": body, "signature": private_key.sign(message(body)).hex()}


def verify(export, certificate, public_hex, expected_network, minimum_height):
    if not valid_hex(public_hex, 64):
        raise Rejected("invalid coordinator public key")
    if not isinstance(certificate, dict) or set(certificate) != {"checkpoint", "signature"}:
        raise Rejected("invalid certificate")
    signature = certificate["signature"]
    if not valid_hex(signature, 128):
        raise Rejected("invalid checkpoint signature encoding")
    body = checkpoint(export)
    if body["network"] != expected_network or body["height"] < minimum_height:
        raise Rejected("unexpected network or stale certified height")
    if body != certificate["checkpoint"]:
        raise Rejected("certificate does not describe this export")
    key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_hex))
    try:
        key.verify(bytes.fromhex(signature), message(body))
    except InvalidSignature as exc:
        raise Rejected("invalid coordinator signature") from exc
    return body


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    sign = commands.add_parser("sign")
    sign.add_argument("export", type=Path)
    sign.add_argument("key", type=Path)
    check = commands.add_parser("verify")
    check.add_argument("export", type=Path)
    check.add_argument("certificate", type=Path)
    check.add_argument("--coordinator-key", required=True)
    check.add_argument("--network", required=True)
    check.add_argument("--minimum-height", required=True, type=int)
    args = parser.parse_args()

    try:
        export = read_json(args.export)
        if args.command == "sign":
            result = certify(export, Ed25519PrivateKey.from_private_bytes(args.key.read_bytes()))
        else:
            if args.minimum_height < 1:
                raise Rejected("minimum height must be positive")
            result = verify(export, read_json(args.certificate), args.coordinator_key,
                            args.network, args.minimum_height)
    except (ValueError, OSError, KeyError, TypeError) as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
