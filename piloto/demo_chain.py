"""Exercise three consecutive epochs, including an absent peer and restart."""

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from chain import replay
from coordinator import Journal
from demo import require, run_worker
from demo_http import request, running
from nint_signed_epoch import Rejected, SignedEpoch, digest, policy_digest


def main():
    keys = {key.public_key().public_bytes_raw().hex(): key
            for key in (Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate())}
    nodes = sorted(keys)
    previous = "0" * 64
    records = []
    first_peer_delivery = None
    with TemporaryDirectory() as directory:
        root = Path(directory)
        for height in range(1, 4):
            manifest = {
                "network": "nint-multi-epoch-demo", "epoch": height, "previous": previous,
                "seed": digest(f"demo epoch {height}".encode()), "model": "synthetic-demo",
                "rule": "rule-redline-v0.4", "batch_size": 32, "nodes": nodes,
                "policy": policy_digest(),
            }
            path = root / f"epoch-{height}.sqlite"
            epoch = SignedEpoch(manifest)
            with running(Journal(path, manifest), "demo-close-token") as url:
                for node in nodes[:1] if height == 2 else nodes:
                    index = epoch.tasks_for(node)[0]["index"]
                    delivery = run_worker(manifest=manifest, index=index, response="Respuesta de control.",
                                          private_key=keys[node].private_bytes_raw().hex())
                    require(request(url, "/deliveries", "POST", delivery)["decision"] == "accepted",
                            "delivery rejected")
                    if height == 1 and node == nodes[1]:
                        first_peer_delivery = delivery
                if height == 3:
                    require(request(url, "/deliveries", "POST", first_peer_delivery, status=400)
                            == {"error": "wrong manifest"}, "old epoch delivery was accepted")
                closed = request(url, "/close", "POST", token="demo-close-token")
            restored = Journal(path, manifest)
            require(restored.apply("state") == closed, "restart changed state")
            records.append(restored.export_finalized())
            previous = closed["state"]["history_sha256"]

        result = replay(records)
        require(result["balances"] == {nodes[0]: 3, nodes[1]: 2}, "wrong cumulative credits")
        require(nodes[1] not in result["epochs"][1]["credits"], "absent peer received credit")
        try:
            replay([records[0], records[2]])
        except Rejected:
            pass
        else:
            raise AssertionError("chain accepted a missing epoch")
        export = root / "chain.json"
        export.write_text(json.dumps({"epochs": records, "result": result}), encoding="utf-8")
        process = subprocess.run([sys.executable, str(Path(__file__).with_name("chain.py")), str(export)],
                                 text=True, capture_output=True, check=True)
        require(json.loads(process.stdout) == result, "independent replay differed")
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
