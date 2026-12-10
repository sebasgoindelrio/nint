"""Relay a verified NINT checkpoint to the local Cosmos devnet."""

import argparse
import base64
import json
from pathlib import Path
import subprocess
from urllib.request import Request, urlopen

from checkpoint import verify
from finalize_epoch import publish, read
from nint_signed_epoch import Rejected, canonical

RPC = "http://127.0.0.1:27657"


def rpc(method, params=None):
    body = json.dumps({"jsonrpc": "2.0", "id": "nint-relay", "method": method,
                       "params": params or {}}).encode()
    req = Request(RPC, data=body, headers={"Content-Type": "application/json"})
    with urlopen(req, timeout=5) as response:
        result = json.load(response)
    if "error" in result:
        raise Rejected(f"Cosmos RPC failed: {result['error']}")
    return result["result"]


def head():
    if rpc("status")["node_info"]["network"] != "nint-local-1":
        raise Rejected("unexpected Cosmos chain")
    response = rpc("abci_query", {"path": "/store/nint/key", "data": "01"})["response"]
    if response["code"] != 0 or not response.get("value"):
        raise Rejected("Cosmos settlement head is unavailable")
    return json.loads(base64.b64decode(response["value"], validate=True))


def relay(bundle_path, coordinator_public_key, run_dir, relayer, account_key):
    bundle = read(bundle_path)
    chain, certificate = bundle["chain"], bundle["certificate"]
    checkpoint = verify(chain, certificate, coordinator_public_key, "nint-lan-test", 1)
    target = {"height": checkpoint["height"], "tip": checkpoint["tip"]}
    receipt_path = run_dir / "cosmos-receipt.json"

    def complete(receipt):
        publish(receipt_path, receipt)
        return receipt

    current = head()
    if current == target:
        if receipt_path.exists():
            receipt = read(receipt_path)
            if receipt.get("checkpoint") == target:
                return receipt
        return complete({"status": "already_settled", "checkpoint": target})
    manifest = chain["epochs"][-1]["manifest"]
    if current["height"] + 1 != target["height"] or current["tip"] != manifest["previous"]:
        raise Rejected("checkpoint is not the next one after the Cosmos head")

    packet_file = run_dir / "cosmos-relay-packet.json"
    packet_file.write_bytes(canonical({**certificate, "chain": chain}))
    process = subprocess.run(
        [str(relayer.resolve()), "--key", str(account_key.resolve()), "--packet", str(packet_file.resolve())],
        capture_output=True, text=True, timeout=25, check=False,
    )
    current = head()
    if current != target:
        raise Rejected(f"Cosmos did not settle the checkpoint: {process.stderr.strip() or 'head unchanged'}")
    if process.returncode:
        return complete({"status": "already_settled", "checkpoint": target})
    return complete({"status": "settled", "checkpoint": target, "transaction": json.loads(process.stdout)})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--bundle", required=True, type=Path)
    parser.add_argument("--coordinator-public-key", required=True)
    parser.add_argument("--run-dir", required=True, type=Path)
    parser.add_argument("--relayer", required=True, type=Path)
    parser.add_argument("--account-key", required=True, type=Path)
    args = parser.parse_args()
    args.run_dir.mkdir(parents=True, exist_ok=True)
    print(json.dumps(relay(args.bundle, args.coordinator_public_key, args.run_dir, args.relayer, args.account_key)))


if __name__ == "__main__":
    main()
