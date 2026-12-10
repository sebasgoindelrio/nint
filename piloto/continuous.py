"""Single-writer service for paired review of recorded model outputs."""
import argparse
from datetime import datetime, timezone
import fcntl
import os
from pathlib import Path
import secrets
import time
from threading import Thread

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from checkpoint import verify
from coordinator import Journal, make_server
from finalize_epoch import finalize, publish, read
from nint_signed_epoch import Rejected, digest, valid_hex
from run_audit_epoch import prepare, submit_local_audits
from nint_policy_v2 import resolve_policy_version


def job_policy(case):
    return "v2" if "case_type" in case else "v1"


def evidence(model, case, version):
    kind = case.get("case_type", "confidential_marker_present") if version == "v2" else None
    return model, case["prompt"], case["response"], case["marker"], version, kind


def next_assignment(bundle, inbox, reviewers, local):
    completed = set()
    attempted = set()
    for epoch in bundle["chain"]["epochs"]:
        manifest = epoch["manifest"]
        delivered = {item["envelope"]["index"] for item in epoch["deliveries"]}
        for pair in manifest.get("audit_pairs", []):
            cases = [manifest["model_cases"][i - 1] for i in pair]
            item = evidence(manifest["model"], cases[0], resolve_policy_version(manifest["policy"]))
            if set(pair) <= delivered:
                completed.add(item)
            else:
                attempted.update((item, case["node"]) for i, case in zip(pair, cases) if i not in delivered)
    for path in sorted(inbox.glob("*.json")):
        job = read(path)
        case = job["generations"][0]
        item = evidence(job["model"] + "@" + job["revision"], dict(case, marker=job["synthetic_secret"]),
                        job_policy(case))
        if item in completed:
            continue
        for reviewer in reviewers:
            if reviewer != local and (item, reviewer) not in attempted:
                return job, reviewer
    return None


class Service:
    def __init__(self, root, key, local, ttl, bundle_path=None):
        self.root, self.key, self.local, self.ttl = root, key, local, ttl
        self.public = key.public_key().public_bytes_raw().hex()
        self.bundle = bundle_path or root / "bundle.json"
        self.plan = root / "active.json"
        self.journal = None
        bundle = read(self.bundle)
        chain = bundle["chain"]
        self.latest = chain["epochs"][-1]
        verify(chain, bundle["certificate"], self.public, self.latest["manifest"]["network"], len(chain["epochs"]))

    def apply(self, action, payload=None):
        journal = self.journal
        if journal is not None:
            return journal.apply(action, payload)
        if action == "manifest":
            return {"manifest": self.latest["manifest"], "closed": True}
        if action == "state":
            from nint_signed_epoch import SignedEpoch, epoch_credits
            ledger = SignedEpoch(self.latest["manifest"])
            for item in self.latest["deliveries"]:
                ledger.submit(item)
            state = ledger.finalize()
            return {"closed": True, "state": state, "credits": epoch_credits(state)}
        raise Rejected("no open epoch")

    def tick(self):
        if self.journal is None:
            bundle = read(self.bundle)
            if self.plan.exists():
                manifest = read(self.plan)
            else:
                reviewers = (self.root / "reviewers.txt").read_text().split()
                if not all(valid_hex(node, 64) for node in reviewers):
                    raise Rejected("invalid reviewer public key")
                local = self.local.public_key().public_bytes_raw().hex()
                assignment = next_assignment(bundle, self.root / "inbox", reviewers, local)
                if assignment is None:
                    return
                job, reviewer = assignment
                manifest = prepare(bundle, self.public, job, [job["generations"][0]["case"]],
                                   [local, reviewer], 2, int(time.time()) + self.ttl,
                                   policy_version=job_policy(job["generations"][0]))
                publish(self.plan, manifest)
            journal = Journal(self.root / f"epoch-{manifest['epoch']}.sqlite", manifest)
            if not journal.apply("manifest")["closed"] and time.time() < manifest["deadline_unix"]:
                submit_local_audits(journal, manifest, self.local)
            self.manifest = manifest
            self.journal = journal
        deadline = datetime.fromtimestamp(self.manifest["deadline_unix"], timezone.utc)
        checkpoint = finalize(self.journal, self.manifest, self.bundle, self.key, deadline)
        if checkpoint:
            self.latest = read(self.bundle)["chain"]["epochs"][-1]
            self.plan.unlink()
            self.journal = None
            print("Certified epoch", checkpoint["height"], flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("state", type=Path)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--ttl", type=int, default=86400)
    parser.add_argument("--bundle", type=Path)
    parser.add_argument("--wallet-origin")
    args = parser.parse_args()
    if args.ttl < 1:
        parser.error("ttl must be positive")
    root = args.state
    os.umask(0o077)
    bundle = args.bundle or root / "bundle.json"
    with bundle.with_suffix(bundle.suffix + ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        keys = [Ed25519PrivateKey.from_private_bytes((root / name).read_bytes())
                for name in ("coordinator.key", "local.key")]
        service = Service(root, *keys, args.ttl, bundle)
        with make_server(service, secrets.token_hex(32), args.port, service.bundle, args.wallet_origin) as server:
            service.tick()
            Thread(target=server.serve_forever, daemon=True).start()
            while True:
                time.sleep(5)
                service.tick()


if __name__ == "__main__":
    main()
