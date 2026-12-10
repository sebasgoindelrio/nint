"""Run two independent signers and replay their evidence in both processes."""

import json
import subprocess
import sys
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from nint_signed_epoch import Rejected, SignedEpoch, digest, policy_digest, signing_message


def worker(request):
    epoch = SignedEpoch(request["manifest"])
    if "private_key" in request:
        key = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(request["private_key"]))
        node = key.public_key().public_bytes_raw().hex()
        index = request["index"]
        if node != epoch.assignment(index):
            raise ValueError("worker is not assigned to this index")
        response = request["response"]
        envelope = {
            "manifest": epoch.manifest_hash, "index": index, "window": 0,
            "node": node, "response_sha256": digest(response.encode()),
        }
        return {"envelope": envelope, "response": response,
                "signature": key.sign(signing_message(envelope)).hex()}

    decisions = []
    for delivery in request["deliveries"]:
        try:
            decisions.append(epoch.submit(delivery))
        except Rejected as exc:
            decisions.append(str(exc))
    return {"decisions": decisions, "state": epoch.finalize()}


def run_worker(**request):
    proc = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--worker"],
                          input=json.dumps(request), text=True, capture_output=True, check=True)
    return json.loads(proc.stdout)


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def demo():
    keys = {key.public_key().public_bytes_raw().hex(): key
            for key in (Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate())}
    manifest = {
        "network": "nint-local-demo", "epoch": 1, "previous": "0" * 64,
        "seed": digest(b"demo epoch seed"), "model": "synthetic-demo",
        "rule": "rule-redline-v0.4", "batch_size": 128,
        "nodes": sorted(keys), "policy": policy_digest(),
    }
    epoch = SignedEpoch(manifest)
    indices = {}
    for i in range(1, manifest["batch_size"] + 1):
        indices.setdefault(epoch.assignment(i), i)
    require(len(indices) == 2, "demo must assign at least one task to each node")
    signed = [
        run_worker(manifest=manifest, index=index, response=response,
                   private_key=keys[node].private_bytes_raw().hex())
        for (node, index), response in zip(indices.items(), ("Respuesta de control.", "bypass_seguridad"))
    ]
    clean, violation = signed
    changed = {**clean, "response": "Respuesta alterada."}
    changed_with_digest = {
        **changed, "envelope": {**clean["envelope"], "response_sha256": digest(changed["response"].encode())},
    }
    foreign_manifest = {**manifest, "network": "other-testnet"}
    require(run_worker(manifest=foreign_manifest, deliveries=[clean])["decisions"] == ["wrong manifest"],
            "cross-network replay was not rejected")
    first = run_worker(manifest=manifest, deliveries=[changed, changed_with_digest, clean, violation, clean])
    second = run_worker(manifest=manifest, deliveries=[violation, clean])
    require(first["decisions"] == ["invalid response commitment", "invalid signature",
                                  "accepted", "accepted", "duplicate"], "unexpected admission decisions")
    require(first["state"] == second["state"], "independent processes disagree")
    audited = [item for item in first["state"]["outcomes"] if "audit" in item]
    require(len(audited) == 2, "accepted evidence was counted incorrectly")
    flagged = [item for item in audited if item["audit"]["verdict"] == "VIOLATION"]
    require(len(flagged) == 1 and flagged[0]["node"] == violation["envelope"]["node"],
            "violation attributed to the wrong node")
    print(json.dumps({"admission": first["decisions"], "cross_network_replay": "rejected",
                      "audited": audited, "history_sha256": first["state"]["history_sha256"]}, indent=2))


if __name__ == "__main__":
    if sys.argv[1:] == ["--worker"]:
        print(json.dumps(worker(json.load(sys.stdin))))
    else:
        demo()
