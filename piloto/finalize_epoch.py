"""Close a queued epoch when ready and publish its signed replay bundle."""

import argparse
from contextlib import closing
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from chain import replay
from checkpoint import certify, verify
from coordinator import Journal
from nint_signed_epoch import Rejected, SignedEpoch


def read(path):
    return json.loads(path.read_bytes())


def publish(path, value):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False, encoding="utf-8") as file:
        temporary = Path(file.name)
        try:
            json.dump(value, file, ensure_ascii=False, indent=2)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def finalize(journal, manifest, bundle_path, key, deadline):
    """Return None while waiting, or the published checkpoint."""
    bundle = read(bundle_path)
    chain = bundle["chain"]
    height = len(chain["epochs"])
    public_key = key.public_key().public_bytes_raw().hex()
    previous = verify(chain, bundle["certificate"], public_key, manifest["network"], height)
    if height == manifest["epoch"] and chain["epochs"][-1]["manifest"] == manifest:
        if chain["epochs"][-1] != journal.export_finalized():
            raise Rejected("published epoch differs from the journal")
        return previous
    if manifest["epoch"] != height + 1 or manifest["previous"] != previous["tip"]:
        raise Rejected("manifest does not extend the certified chain")

    with closing(sqlite3.connect(journal.path)) as db, db:
        db.execute("BEGIN")
        (count,) = db.execute("SELECT COUNT(*) FROM deliveries").fetchone()
        (closed,) = db.execute("SELECT closed FROM epoch WHERE id=1").fetchone()
    if not closed and count < manifest["batch_size"] and datetime.now(timezone.utc) < deadline:
        return None

    journal.apply("close")
    epochs = [*chain["epochs"], journal.export_finalized()]
    updated = {"epochs": epochs, "result": replay(epochs)}
    certificate = certify(updated, key)
    publish(bundle_path, {**bundle, "chain": updated, "certificate": certificate})
    return certificate["checkpoint"]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("database", type=Path)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("coordinator_key", type=Path)
    parser.add_argument("--deadline", required=True, help="ISO 8601 date and time with timezone")
    parser.add_argument("--wait", action="store_true")
    args = parser.parse_args()
    deadline = datetime.fromisoformat(args.deadline)
    if deadline.tzinfo is None:
        parser.error("--deadline requires a timezone")
    manifest = read(args.manifest)
    SignedEpoch(manifest)
    key = Ed25519PrivateKey.from_private_bytes(args.coordinator_key.read_bytes())
    journal = Journal(args.database, manifest)
    lock_path = args.bundle.with_suffix(args.bundle.suffix + ".lock")
    while True:
        with lock_path.open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            checkpoint = finalize(journal, manifest, args.bundle, key, deadline)
        if checkpoint is not None or not args.wait:
            print(json.dumps(checkpoint if checkpoint is not None else {"status": "waiting"}, indent=2))
            return
        time.sleep(2)


if __name__ == "__main__":
    main()
