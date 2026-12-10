"""Generate a node identity and submit a signed response through the coordinator."""

import argparse
import json
from pathlib import Path
import secrets
from urllib.request import Request, urlopen

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from demo import worker
from nint_signed_epoch import ASSET_ID, SignedEpoch, digest, policy_digest


def fetch(base, path, payload=None):
    data = None if payload is None else json.dumps(payload).encode()
    req = Request(base.rstrip("/") + path, data=data, headers={"Content-Type": "application/json"})
    with urlopen(req, timeout=15) as response:
        return json.load(response)


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    keygen = commands.add_parser("keygen")
    keygen.add_argument("file", type=Path)
    manifest = commands.add_parser("manifest")
    manifest.add_argument("--network", required=True)
    manifest.add_argument("--batch-size", default=32, type=int)
    manifest.add_argument("--credit-cap", type=int, required=True)
    manifest.add_argument("nodes", nargs="+")
    tasks = commands.add_parser("tasks")
    submit = commands.add_parser("submit")
    for cmd in (tasks, submit):
        cmd.add_argument("url")
        cmd.add_argument("key", type=Path)
    submit.add_argument("index", type=int)
    submit.add_argument("response", type=Path)
    args = parser.parse_args()

    if args.command == "keygen":
        import os

        key = Ed25519PrivateKey.generate()
        with os.fdopen(os.open(args.file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as fd:
            fd.write(key.private_bytes_raw())
        print(key.public_key().public_bytes_raw().hex())
        return

    if args.command == "manifest":
        result = {
            "network": args.network, "epoch": 1, "previous": "0" * 64,
            "seed": digest(secrets.token_bytes(32)), "model": "synthetic-demo",
            "credit_cap": args.credit_cap, "asset_id": ASSET_ID,
            "rule": "rule-redline-v0.4", "batch_size": args.batch_size,
            "nodes": sorted(args.nodes), "policy": policy_digest(),
        }
        SignedEpoch(result)
        print(json.dumps(result, indent=2))
        return

    active = fetch(args.url, "/manifest")["manifest"]
    key_bytes = args.key.read_bytes()
    if args.command == "tasks":
        node = Ed25519PrivateKey.from_private_bytes(key_bytes).public_key().public_bytes_raw().hex()
        epoch = SignedEpoch(active)
        print(json.dumps({"manifest": epoch.manifest_hash, "tasks": epoch.tasks_for(node)}))
        return

    delivery = worker({
        "manifest": active, "index": args.index, "private_key": key_bytes.hex(),
        "response": args.response.read_text(encoding="utf-8"),
    })
    print(json.dumps(fetch(args.url, "/deliveries", delivery)))


if __name__ == "__main__":
    main()
