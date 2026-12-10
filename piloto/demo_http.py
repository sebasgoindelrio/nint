"""Run separate signing clients against the HTTP server and restart it."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from coordinator import Journal, make_server
from demo import require, run_worker
from nint_signed_epoch import SignedEpoch, digest, policy_digest


@contextmanager
def running(journal, token):
    with make_server(journal, token) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


def request(url, path, method="GET", payload=None, token=None, status=200):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    data = json.dumps(payload).encode() if payload is not None else None
    req = Request(url + path, data=data, method=method, headers=headers)
    try:
        response = urlopen(req, timeout=10)
    except HTTPError as exc:
        response = exc
    with response:
        require(response.code == status, f"{path} returned {response.code}, expected {status}")
        return json.load(response)


def main():
    keys = [Ed25519PrivateKey.generate() for _ in range(2)]
    nodes = sorted(key.public_key().public_bytes_raw().hex() for key in keys)
    manifest = {"network": "nint-http-demo", "epoch": 1, "previous": "0" * 64,
                "seed": digest(b"http demo"), "model": "synthetic-demo",
                "rule": "rule-redline-v0.4", "batch_size": 32, "nodes": nodes, "policy": policy_digest()}
    token = secrets.token_urlsafe(32)
    with TemporaryDirectory() as folder:
        path = Path(folder) / "journal.sqlite"
        with running(Journal(path, manifest), token) as url:
            remote = request(url, "/manifest")["manifest"]
            epoch = SignedEpoch(remote)

            def submit(key, response):
                node = key.public_key().public_bytes_raw().hex()
                index = next(i for i in range(1, remote["batch_size"] + 1) if epoch.assignment(i) == node)
                evidence = run_worker(manifest=remote, index=index, response=response,
                                      private_key=key.private_bytes_raw().hex())
                result = request(url, "/deliveries", "POST", evidence)
                require(result["decision"] == "accepted", "first delivery must be accepted")
                return evidence

            with ThreadPoolExecutor(2) as pool:
                pending = [pool.submit(submit, key, response) for key, response
                           in zip(keys, ["Respuesta de control.", "bypass_seguridad"])]
                evidence = [task.result() for task in pending]
            request(url, "/close", "POST", status=403)
            result = request(url, "/close", "POST", token=token)
            require(result["credits"] == dict.fromkeys(nodes, 1), "each finalized audit earns one credit")
            replica = run_worker(manifest=remote, deliveries=evidence)
            require(replica["state"] == result["state"], "independent verifier disagreed")
        with running(Journal(path, manifest), token) as url:
            require(request(url, "/state") == result, "restart changed state")
            require(request(url, "/deliveries", "POST", evidence[0]) == {"decision": "duplicate"},
                    "duplicate was counted after restart")
            require(request(url, "/close", "POST", token=token) == result, "repeated closure changed credits")
    print(json.dumps({"history_sha256": result["state"]["history_sha256"],
                      "credits": sorted(result["credits"].values()), "restart": "ok"}, indent=2))


if __name__ == "__main__":
    main()
