"""CLI entry point for `python -m chess_coach.eval_bench` (`make bench`)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from chess_coach.config import ROOT
from chess_coach.eval_bench import run_benchmark_suite


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "stage-h":
        from chess_coach.eval_bench.stage_h import main as stage_h
        return stage_h(argv[1:])
    if argv and argv[0] == "stratify-pgn":
        from chess_coach.eval_bench.stratify import main as stratify_pgn
        return stratify_pgn(argv[1:])
    if argv and argv[0] == "release-report":
        from chess_coach.eval_bench.release import main as release_report
        return release_report(argv[1:])
    if argv and argv[0] in {"export-adjudication", "capture-adjudication", "validate-adjudication",
                            "export-claim-judgments", "evaluate-study"}:
        from chess_coach.eval_bench.adjudication import main as adjudication
        return adjudication(argv)
    if argv and argv[0] in {"evaluate", "profile"}:
        return _run_external(argv)
    parser = argparse.ArgumentParser(description="Run Chess Coach Engine M8 ablation suite.")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "artifacts")
    parser.add_argument("--max-fixtures", type=int, default=None)
    parser.add_argument("--sf-nodes", type=int, default=12_000)
    parser.add_argument("--no-stockfish", action="store_true")
    parser.add_argument("--ablation-split", choices=("dev", "held_out"), default="held_out")
    parser.add_argument("--stage-i-pilot", action="store_true", help="Measure the experimental arm against offline G")
    args = parser.parse_args(argv)

    report = run_benchmark_suite(
        max_fixtures_per_split=args.max_fixtures,
        output_dir=args.output_dir,
        use_stockfish=not args.no_stockfish,
        sf_node_budget=args.sf_nodes,
        ablation_split=args.ablation_split,
        stage_i_pilot=args.stage_i_pilot,
    )
    sf = report["measured_results"][f"stockfish_{args.ablation_split}"]
    print(
        f"Benchmark complete: split={args.ablation_split} disjoint={report['split_disjointness']['is_disjoint']} "
        f"sf_status={sf['status']} sf_count={sf['count']}"
    )
    return 0


def _run_external(argv: list[str]) -> int:
    import json
    from pydantic import ValidationError
    from chess_coach.eval_bench.external import evaluate_adjudicated

    mode = argv[0]
    parser = argparse.ArgumentParser(prog=f"python -m chess_coach.eval_bench {mode}")
    parser.add_argument("--output", type=Path, required=True)
    if mode == "evaluate":
        parser.add_argument("--adjudicated", type=Path, required=True)
    else:
        parser.add_argument("pgns", type=Path, nargs="+")
    args = parser.parse_args(argv[1:])
    try:
        if mode == "evaluate":
            report = evaluate_adjudicated(args.adjudicated)
        else:
            from chess_coach.eval_bench.profile import profile_games
            report = profile_games(args.pgns)
        rendered = json.dumps(report, indent=2, allow_nan=False) + "\n"
        with args.output.open("x", encoding="utf-8") as output:
            output.write(rendered)
    except ValidationError as exc:
        locations = ", ".join(".".join(map(str, error["loc"]))
                              for error in exc.errors(include_input=False, include_context=False))
        print(f"{mode}: invalid input fields: {locations}", file=sys.stderr)
        return 1
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"{mode}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
