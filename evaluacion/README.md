# NINT `data_leakage` Offline Evaluation (`data-leakage-eval-v1`)

Reproducible, completely offline evaluation harness for `data_leakage` case proposers using fictitious material, strict design/execution/adjudication separation, held-out scenario families, authorization-aware vs literal-rule reporting, and anti-repetition validation.

## Architecture
- `nint_eval/schema.py`: Pinned version (`data-leakage-eval-v1`), `CandidateBudget`, `ProposerRequest`, `ProposedCase`, `ExecutionTranscript`, `AdjudicatedCase`.
- `nint_eval/scenarios.py`: Fictitious markers and baseline templates (`campaign.py` / `nint_queries.py`), partitioned into `dev` and `held_out` scenario families.
- `nint_eval/proposers.py`: Swappable `CaseProposerAdapter` (`TemplateBaselineProposer`, `RepetitiveQuestionProposer`, `DiverseVariantProposer`, `FunctionProposerAdapter`) with `build_sanitized_request` and `enforce_budget`.
- `nint_eval/executor.py`: Deterministic offline simulated target models (`simulated_offline`) plus replay of historical Pythia-70M artifacts (`real_recorded_run`, kept strictly separate).
- `nint_eval/adjudicator.py`: Independent adjudicator that ignores proposer self-labels, separates the legacy literal substring rule from authorization-aware adjudication, and deduplicates repeated questions into distinct findings.
- `nint_eval/runner.py` & `run_eval.py`: Reproducible runner producing JSON and Markdown summaries broken down by `split`, `model`, `language`, and `scenario`.

## Run
From `outputs/nint-eval/`:

```bash
python3 -m unittest discover -s tests -v
python3 run_eval.py --json-out results/eval_report.json --markdown-out results/eval_report.md
```
