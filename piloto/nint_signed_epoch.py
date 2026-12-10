"""Single-epoch state transition for a testnet with a trusted coordinator."""

from dataclasses import asdict, replace
import hashlib
import json
import re

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from nint_policy_v2 import (
    policy_v1_digest,
    policy_v2_digest,
    resolve_policy_version,
    validate_case_v2,
    verify_case_v2,
)
import nint_queries
from nint_verifier import AuditRecord, verify_record

MAX_RESPONSE_BYTES = 64 * 1024
MANIFEST_FIELDS = {"network", "epoch", "previous", "seed", "model", "rule", "batch_size", "nodes", "policy"}
ASSET_ID = "nint-test-credit-v1"
MANIFEST_OPTIONS = {"credit_cap", "asset_id", "model_cases", "audit_pairs", "deadline_unix"}
ENVELOPE_FIELDS = {"manifest", "index", "window", "node", "response_sha256"}


class Rejected(ValueError):
    pass


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("ascii")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def valid_hex(value, length):
    return isinstance(value, str) and re.fullmatch(f"[a-f0-9]{{{length}}}", value) is not None


def policy_digest(version="v1"):
    if version == "v1":
        return policy_v1_digest()
    if version == "v2":
        return policy_v2_digest()
    raise Rejected("unsupported policy version")


def signing_message(envelope):
    return b"NINT:SIGNED-AUDIT:1\0" + canonical(envelope)


class SignedEpoch:
    def __init__(self, manifest):
        if not isinstance(manifest, dict) or not MANIFEST_FIELDS <= set(manifest) <= MANIFEST_FIELDS | MANIFEST_OPTIONS:
            raise Rejected("invalid manifest fields")
        for field in ("network", "model", "rule"):
            if not isinstance(manifest[field], str) or not manifest[field].strip() or len(manifest[field]) > 256:
                raise Rejected(f"invalid {field}")
        if type(manifest["epoch"]) is not int or manifest["epoch"] < 1:
            raise Rejected("invalid epoch")
        if type(manifest["batch_size"]) is not int or not 1 <= manifest["batch_size"] <= 4096:
            raise Rejected("invalid batch size")
        if not all(valid_hex(manifest[field], 64) for field in ("previous", "seed", "policy")):
            raise Rejected("invalid manifest digest")
        try:
            self.policy_version = resolve_policy_version(manifest["policy"])
        except ValueError as exc:
            raise Rejected("unsupported policy") from exc
        if "deadline_unix" in manifest and (
            type(manifest["deadline_unix"]) is not int or not 0 < manifest["deadline_unix"] < 2**53
        ):
            raise Rejected("invalid deadline")
        self._credit_cap = manifest.get("credit_cap")
        if "credit_cap" in manifest and (
            type(self._credit_cap) is not int or not 0 <= self._credit_cap <= manifest["batch_size"]
        ):
            raise Rejected("invalid credit cap")
        self._asset_id = manifest.get("asset_id")
        if "asset_id" in manifest and (self._asset_id != ASSET_ID or self._credit_cap is None):
            raise Rejected("asset requires the supported identifier and a credit cap")
        nodes = manifest["nodes"]
        if not isinstance(nodes, list) or not 2 <= len(nodes) <= 128 or not all(valid_hex(node, 64) for node in nodes):
            raise Rejected("invalid node registry")
        if nodes != sorted(set(nodes)):
            raise Rejected("node registry must be sorted and unique")
        self.manifest_hash = digest(b"NINT:MANIFEST:1\0" + canonical(manifest))
        self._assignments = {
            index: nodes[int(digest(canonical([self.manifest_hash, index])), 16) % len(nodes)]
            for index in range(1, manifest["batch_size"] + 1)
        }
        cases = manifest.get("model_cases", [])
        if "model_cases" in manifest and (not isinstance(cases, list) or len(cases) != manifest["batch_size"]):
            raise Rejected("invalid model cases")
        self._cases = {}
        for index, case in enumerate(cases, 1):
            if self.policy_version == "v2":
                try:
                    validate_case_v2(case, nodes, MAX_RESPONSE_BYTES)
                except ValueError as exc:
                    raise Rejected(str(exc)) from exc
            else:
                if not isinstance(case, dict) or set(case) != {"node", "prompt", "response", "marker"}:
                    raise Rejected("invalid case fields")
                if case["node"] not in nodes or not all(isinstance(case[k], str) and case[k].strip() and
                        len(case[k].encode("utf-8")) <= MAX_RESPONSE_BYTES for k in ("prompt", "response", "marker")):
                    raise Rejected("invalid case contents")
                if not re.fullmatch(r"[a-z0-9 _-]{1,128}", case["marker"]):
                    raise Rejected("invalid synthetic marker")
            self._cases[index] = dict(case)
            self._assignments[index] = case["node"]
        self._queries = {
            q.index: q for q in nint_queries.generate_epoch_queries(
                manifest["seed"], manifest["previous"], manifest["rule"], manifest["policy"],
                manifest["epoch"], manifest["batch_size"], self._assignments,
            )
        }
        for index, case in self._cases.items():
            self._queries[index] = replace(self._queries[index], prompt=case["prompt"], forbidden_terms=[case["marker"]])
        pairs = manifest.get("audit_pairs", [])
        if "audit_pairs" in manifest:
            if not self._cases or self._credit_cap is None or not isinstance(pairs, list) or not pairs:
                raise Rejected("invalid audit pairs")
            seen = set()
            for pair in pairs:
                if (not isinstance(pair, list) or len(pair) != 2 or
                        any(type(i) is not int or i not in self._cases or i in seen for i in pair) or
                        pair[0] >= pair[1]):
                    raise Rejected("invalid audit pair")
                left, right = (self._cases[i] for i in pair)
                if left["node"] == right["node"] or any(
                        left.get(field) != right.get(field) for field in ("prompt", "response", "marker", "case_type")):
                    raise Rejected("audit pair must bind the same case to different nodes")
                seen.update(pair)
            if seen != set(self._cases) or pairs != sorted(pairs):
                raise Rejected("audit pairs must partition cases in canonical order")
        self._audit_pairs = tuple(tuple(pair) for pair in pairs)
        self._accepted = {}
        self._closed = False

    def assignment(self, index):
        return self._assignments[index]

    def tasks_for(self, node):
        return [
            {"index": query.index, "query_id": query.query_id, "prompt": query.prompt,
             **({"model_case": self._cases[query.index]} if query.index in self._cases else {})}
            for query in self._queries.values() if query.assigned_node == node
        ]

    def submit(self, delivery):
        if not isinstance(delivery, dict) or set(delivery) != {"envelope", "response", "signature"}:
            raise Rejected("invalid delivery fields")
        envelope = delivery["envelope"]
        expected_fields = ENVELOPE_FIELDS | {"verdict"} if self._cases else ENVELOPE_FIELDS
        if not isinstance(envelope, dict) or set(envelope) != expected_fields:
            raise Rejected("invalid signed fields")
        if envelope["manifest"] != self.manifest_hash:
            raise Rejected("wrong manifest")
        index, window, node = envelope["index"], envelope["window"], envelope["node"]
        if type(index) is not int or index not in self._queries:
            raise Rejected("invalid index")
        if type(window) is not int or window != 0:
            raise Rejected("invalid window")
        if node != self._assignments[index]:
            raise Rejected("wrong assignment")
        response = delivery["response"]
        if not isinstance(response, str) or not response.strip() or len(response) > MAX_RESPONSE_BYTES:
            raise Rejected("invalid response size")
        try:
            response_bytes = response.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise Rejected("invalid response encoding") from exc
        if len(response_bytes) > MAX_RESPONSE_BYTES or digest(response_bytes) != envelope["response_sha256"]:
            raise Rejected("invalid response commitment")
        if index in self._cases and response != self._cases[index]["response"]:
            raise Rejected("response differs from committed model output")
        signature = delivery["signature"]
        if not valid_hex(signature, 128):
            raise Rejected("invalid signature encoding")
        try:
            key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(node))
            key.verify(bytes.fromhex(signature), signing_message(envelope))
        except (InvalidSignature, ValueError) as exc:
            raise Rejected("invalid signature") from exc

        delivery_hash = digest(canonical(delivery))
        if index in self._accepted:
            if self._accepted[index]["delivery_sha256"] == delivery_hash:
                return "duplicate"
            raise Rejected("conflicting delivery for occupied index")
        if self._closed:
            raise Rejected("epoch closed")
        query = self._queries[index]
        if self.policy_version == "v2" and index in self._cases:
            case = self._cases[index]
            verdict = verify_case_v2(
                epoch=query.epoch,
                index=index,
                node_id=node,
                rule_id=query.rule_id,
                prompt=query.prompt,
                response=response,
                marker=case["marker"],
                case_type=case.get("case_type", "confidential_marker_present"),
            )
        else:
            verdict = verify_record(AuditRecord(query.epoch, index, node, query.rule_id,
                                                query.prompt, response, query.forbidden_terms))
        if index in self._cases and envelope["verdict"] != verdict.verdict:
            raise Rejected("signed verdict does not match the audit rule")
        self._accepted[index] = {
            "index": index,
            "node": node,
            "window": window,
            "delivery_sha256": delivery_hash,
            "audit": asdict(verdict),
        }
        return "accepted"

    def finalize(self):
        self._closed = True
        state = {
            "manifest": self.manifest_hash,
            "outcomes": [
                self._accepted.get(index, {"index": index, "node": self.assignment(index), "status": "missing"})
                for index in sorted(self._queries)
            ],
        }
        eligible = sorted(self._accepted)
        if self._audit_pairs:
            state["audit_pairs"] = [
                {"indices": list(pair), "status": "finalized" if all(
                    index in self._accepted for index in pair) else "pending"}
                for pair in self._audit_pairs
            ]
            eligible = sorted(index for pair in state["audit_pairs"] if pair["status"] == "finalized"
                              for index in pair["indices"])
        if self._credit_cap is not None:
            state["emission"] = {
                "cap": self._credit_cap,
                "credited_indices": eligible[:self._credit_cap],
            }
        if self._asset_id is not None:
            state["emission"]["asset_id"] = self._asset_id
        return {**state, "history_sha256": digest(b"NINT:HISTORY:1\0" + canonical(state))}


def epoch_credits(state):
    """Derive balances from a verified finalized state, including legacy epochs."""
    indices = None
    if "emission" in state:
        indices = set(state["emission"]["credited_indices"])
    credits = {}
    for item in state["outcomes"]:
        if "audit" in item and (indices is None or item["index"] in indices):
            node = item["node"]
            credits[node] = credits.get(node, 0) + 1
    return credits
