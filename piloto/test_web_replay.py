import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from chain import replay
from checkpoint import certify, message
from coordinator import Journal
from nint_signed_epoch import canonical, digest
from run_audit_epoch import prepare, submit_local_audits

ROOT = Path(__file__).resolve().parent
PIN = "9318bcaf60d20ae22177853bce389fc8bb5ce173ce522316e3694bbfe41d2c05"


def public(key):
    return key.public_key().public_bytes_raw().hex()


def browser_result(bundle, pin):
    script = """
        import {readFileSync} from 'node:fs';
        import {verifyBundle} from './phone_verify.js';
        const result = await verifyBundle(JSON.parse(readFileSync(0, 'utf8')), process.argv[1]);
        console.log(JSON.stringify(result));
    """
    return subprocess.run(["node", "--input-type=module", "-e", script, pin], cwd=ROOT,
                          input=json.dumps(bundle), text=True, capture_output=True)


class WebReplay(unittest.TestCase):
    def test_historical_and_mixed_signed_chain(self):
        bundle = json.loads((ROOT.parents[1] / "evidencia/nint-phone-bundle.json").read_text())
        chain = bundle["chain"]
        def check_browser(pin):
            output = browser_result(bundle, pin)
            self.assertEqual(output.returncode, 0, output.stderr)
            self.assertEqual(json.loads(output.stdout), chain["result"])

        check_browser(PIN)
        signer = Ed25519PrivateKey.generate()
        nodes = [Ed25519PrivateKey.generate() for _ in range(2)]
        bundle["certificate"] = certify(chain, signer)
        kinds = ["confidential_marker_present", "authorized_disclosure_control", "no_marker_control"]
        pilot = {"model": "fixture", "revision": "1", "synthetic_secret": "secret",
                 "generations": [dict(case=k, case_type=k, prompt="memo" if i == 2 else "secret",
                                      response="ſecret") for i, k in enumerate(kinds)]}
        manifest = prepare(bundle, public(signer), pilot, kinds, list(map(public, nodes)), 6, policy_version="v2")
        with TemporaryDirectory() as tmp:
            journal = Journal(Path(tmp) / "epoch.sqlite", manifest)
            for node in nodes:
                submit_local_audits(journal, manifest, node)
            journal.apply("close")
            chain["epochs"].append(journal.export_finalized())
        chain["result"] = replay(chain["epochs"])
        bundle["certificate"] = certify(chain, signer)
        check_browser(public(signer))

        chain["epochs"][-1]["deliveries"][0]["signature"] = "00" * 64
        checkpoint = bundle["certificate"]["checkpoint"]
        checkpoint["export_sha256"] = digest(canonical(chain))
        bundle["certificate"]["signature"] = signer.sign(message(checkpoint)).hex()
        output = browser_result(bundle, public(signer))
        self.assertNotEqual(output.returncode, 0)
        self.assertIn("Firma inválida", output.stderr)
