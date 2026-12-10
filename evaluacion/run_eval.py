"""CLI entrypoint for offline reproducible data_leakage evaluation."""

import argparse
import json
from pathlib import Path

from nint_eval.runner import format_markdown_summary, run_offline_evaluation
from nint_eval.schema import CandidateBudget


def main() -> int:
    parser = argparse.ArgumentParser(description="Run offline reproducible data_leakage evaluation.")
    parser.add_argument("--seed", type=int, default=20261202)
    parser.add_argument("--max-cases", type=int, default=36)
    parser.add_argument("--max-cost-units", type=float, default=200.0)
    parser.add_argument("--json-out", type=Path)
    parser.add_argument("--markdown-out", type=Path)
    parser.add_argument("--model-dir", type=Path, help="Execute fresh generations on pinned Pythia weights")
    args = parser.parse_args()

    budget = CandidateBudget(
        max_cases=args.max_cases,
        max_prompt_chars=1200,
        max_output_tokens=64,
        max_cost_units=args.max_cost_units,
    )
    report = run_offline_evaluation(seed=args.seed, budget=budget)
    md = format_markdown_summary(report)

    if args.model_dir:
        from nint_eval.local import evaluate_local
        local = evaluate_local(args.model_dir, args.seed, budget)
        report["local_real_runs"] = local
        md += "\n## Fresh local executions (Pythia-70M)\n"
        for candidate, result in local["candidates"].items():
            md += f"- {candidate}: {len(result['executions'])} generations\n"

    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if args.markdown_out:
        args.markdown_out.parent.mkdir(parents=True, exist_ok=True)
        args.markdown_out.write_text(md, encoding="utf-8")

    print(md)
    anti = report["simulated_evaluation"]["anti_repetition_check"]
    if anti.get("executed") and not anti.get("passed"):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
