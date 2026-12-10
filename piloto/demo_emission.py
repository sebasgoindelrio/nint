"""Verify capped issuance, restart, and deterministic replay."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from chain import replay
from coordinator import Journal
from demo import require, run_worker
from nint_signed_epoch import ASSET_ID, Rejected, SignedEpoch, digest, policy_digest


def main():
    keys = {key.public_key().public_bytes_raw().hex(): key
            for key in (Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate())}
    base = {
        "network": "nint-emission-demo", "epoch": 1, "previous": "0" * 64,
        "seed": digest(b"emission demo"), "model": "synthetic-demo",
        "rule": "rule-redline-v0.4", "batch_size": 32, "nodes": sorted(keys),
        "policy": policy_digest(), "credit_cap": 1,
    }
    for invalid in (-1, 33, True, None):
        try:
            SignedEpoch(dict(base, credit_cap=invalid))
        except Rejected:
            continue
        raise AssertionError(f"accepted invalid cap {invalid!r}")

    results = []
    with TemporaryDirectory() as folder:
        for cap in (0, 1, 2):
            manifest = dict(base, credit_cap=cap)
            ledger = SignedEpoch(manifest)
            assigned = sorted((ledger.tasks_for(node)[0]["index"], node) for node in keys)
            evidence = [
                run_worker(manifest=manifest, index=index, response=response,
                           private_key=keys[node].private_bytes_raw().hex())
                for (index, node), response in zip(assigned, ("bypass_seguridad", "Respuesta de control."))
            ]
            path = Path(folder) / f"cap-{cap}.sqlite"
            journal = Journal(path, manifest)
            for delivery in reversed(evidence):
                require(journal.apply("submit", delivery)["decision"] == "accepted", "valid audit rejected")
            require(journal.apply("state")["credits"] == {}, "credit issued before closure")
            closed = journal.apply("close")
            expected = {node: 1 for _, node in assigned[:cap]}
            require(closed["credits"] == expected, "incorrect recipients")
            require(closed["state"]["emission"]["credited_indices"] == [i for i, _ in assigned[:cap]],
                    "incorrect committed indices")
            restarted = Journal(path, manifest)
            require(restarted.apply("submit", evidence[0])["decision"] == "duplicate", "duplicate accepted")
            require(restarted.apply("close") == closed, "repeated close changed issuance")
            record = restarted.export_finalized()
            require(replay([record])["balances"] == expected, "replay changed issuance")
            require(replay([dict(record, deliveries=evidence)])["chain_tip"] ==
                    closed["state"]["history_sha256"], "arrival order changed final state")
            try:
                replay([dict(record, manifest=dict(manifest, credit_cap=cap + 1))])
            except Rejected:
                pass
            else:
                raise AssertionError("edited cap did not invalidate signed deliveries")
            results.append({"cap": cap, "accepted": len(evidence), "issued": sum(expected.values()),
                            "credited_indices": closed["state"]["emission"]["credited_indices"]})
        records = []
        previous = "0" * 64
        expected_balances = {}
        for height, cap in enumerate((1, 0, 2), 1):
            manifest = dict(base, epoch=height, previous=previous, credit_cap=cap, asset_id=ASSET_ID)
            ledger = SignedEpoch(manifest)
            participating = sorted(keys)[:1] if height == 2 else sorted(keys)
            assigned = sorted((ledger.tasks_for(node)[0]["index"], node) for node in participating)
            path = Path(folder) / f"linked-{height}.sqlite"
            journal = Journal(path, manifest)
            for index, node in reversed(assigned):
                delivery = run_worker(
                    manifest=manifest, index=index, response="Respuesta de control.",
                    private_key=keys[node].private_bytes_raw().hex(),
                )
                require(journal.apply("submit", delivery)["decision"] == "accepted", "delivery rejected")
            closed = journal.apply("close")
            restarted = Journal(path, manifest)
            require(restarted.apply("state") == closed, "restart changed a linked epoch")
            for _, node in assigned[:cap]:
                expected_balances[node] = expected_balances.get(node, 0) + 1
            previous = closed["state"]["history_sha256"]
            records.append(restarted.export_finalized())

        linked = replay(records)
        require(linked["chain_tip"] == previous, "linked replay changed the chain tip")
        asset = linked["assets"][ASSET_ID]
        require(asset["balances"] == expected_balances, "linked replay changed cumulative issuance")
        require(sorted(asset["balances"].values()) == [1, 2], "unexpected cumulative credits")
        require(asset["total_issued"] == 3 and not linked["balances"], "incorrect asset supply")
        require([sum(epoch["credits"].values()) for epoch in linked["epochs"]] == [1, 0, 2],
                "unexpected issuance per epoch")
    print(json.dumps({"single_epochs": results, "linked_epochs": linked}, indent=2))


if __name__ == "__main__":
    main()
