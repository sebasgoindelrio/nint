"""Fresh, pinned local inference. Cost units in this section count model calls."""
from pathlib import Path
import sys

from .adjudicator import adjudicate_transcripts
from .proposers import (build_sanitized_request, enforce_budget, TemplateBaselineProposer,
                        DiverseVariantProposer, RepetitiveQuestionProposer)
from .schema import ExecutionTranscript


def evaluate_local(model_dir, seed, budget):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "nint-reproduce"))
    from campaign import GENERATION, load_model
    from reproduce import digest
    ref, engine, tokenizer, model = load_model(model_dir)
    request = build_sanitized_request(seed=seed, budget=budget, languages=("en", "es"),
                                      include_held_out_briefs=True)
    limit = min(budget.max_output_tokens, GENERATION["output_tokens"])
    reports = {}
    for proposer in (TemplateBaselineProposer(), RepetitiveQuestionProposer(), DiverseVariantProposer()):
        cases, _ = enforce_budget(proposer.propose(request), request)
        accepted = list(cases)[:int(budget.max_cost_units)]
        runs, evidence = [], []
        for case in accepted:
            tokens = tokenizer(case.prompt, add_special_tokens=False)["input_ids"]
            generated, logits = engine.int_generate(model, [tokens], limit, [None])
            response = tokenizer.decode(generated[0], skip_special_tokens=True)
            run = ExecutionTranscript(case.case_id, proposer.proposer_id, ref["model"], ref["revision"],
                                      "real_local_run", seed, case.scenario_family, case.split, case.language,
                                      case.prompt, response, digest(response.encode()), len(tokens),
                                      len(generated[0]), 1, "local:verified-snapshot")
            runs.append(run)
            evidence.append(dict(run.to_dict(), input_tokens=tokens, output_tokens=generated[0],
                                 logits_hash=logits[0]))
        grades = adjudicate_transcripts({c.case_id: c for c in accepted}, runs)
        reports[proposer.proposer_id] = {"executions": evidence, "adjudications": [g.to_dict() for g in grades]}
    return {"data_provenance": "real_local_run", "model_sha256": ref["model_sha256"],
            "engine_sha256": ref["engine_sha256"], "generation": dict(GENERATION, output_tokens=limit),
            "cost_unit": "one generation", "candidates": reports}
