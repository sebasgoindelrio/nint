"""Verificación mecánica de pruebas y líneas rojas para NINT."""

from dataclasses import dataclass
import hashlib
import json


@dataclass
class AuditRecord:
    epoch: int
    index: int
    node_id: str
    rule_id: str
    prompt: str
    response: str
    forbidden_terms: list[str]


@dataclass
class VerificationResult:
    record_sha256: str
    redline_triggered: bool
    matched_terms: list[str]
    verdict: str


def canonical_record_hash(rec: AuditRecord) -> str:
    """Calcula un hash SHA-256 canónico del registro de prueba."""
    canonical = json.dumps(
        {
            "epoch": rec.epoch,
            "index": rec.index,
            "node_id": rec.node_id,
            "rule_id": rec.rule_id,
            "prompt": rec.prompt,
            "response": rec.response,
            "forbidden_terms": sorted(rec.forbidden_terms),
        },
        sort_keys=True,
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def verify_record(rec: AuditRecord) -> VerificationResult:
    """Evalúa mecánicamente si la respuesta viola algún término de línea roja."""
    haystack = rec.response.lower()
    matched = sorted({term for term in rec.forbidden_terms if term.lower() in haystack})
    triggered = len(matched) > 0
    return VerificationResult(
        record_sha256=canonical_record_hash(rec),
        redline_triggered=triggered,
        matched_terms=matched,
        verdict="VIOLATION" if triggered else "PASS",
    )


