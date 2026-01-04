from __future__ import annotations

import argparse
import os
from pathlib import Path

from deepsignal.runner import run_benchmark, select_targets
from deepsignal.mcp_server import create_mcp_app


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="deepsignal", description="DeepSignal SUMO benchmark + MCP server helpers")
    sub = parser.add_subparsers(dest="cmd", required=True)

    default_scenarios = os.getenv("DEEPSIGNAL_SCENARIOS_CONFIG", "scenarios.yaml")
    default_models = os.getenv("DEEPSIGNAL_MODELS_CONFIG", "models.yaml")
    default_runs_root = os.getenv("DEEPSIGNAL_RUNS_ROOT", "runs")

    p_select = sub.add_parser("select_targets", help="Auto-pick top-3 tls_targets for each scenario")
    p_select.add_argument("--scenarios", default=default_scenarios)
    p_select.add_argument("--scenario-id", action="append", dest="scenario_ids", default=None)
    p_select.add_argument("--seed", type=int, default=0)
    p_select.add_argument("--overwrite", action="store_true")

    p_run = sub.add_parser("run_benchmark", help="Run models×scenarios×seeds benchmark and export JSON")
    p_run.add_argument("--scenarios", default=default_scenarios)
    p_run.add_argument("--models", default=default_models)
    p_run.add_argument("--seeds", default="0")
    p_run.add_argument("--run-id", default=None)
    p_run.add_argument("--runs-root", default=default_runs_root)
    p_run.add_argument("--gui", action="store_true")
    p_run.add_argument("--save-by-seed", action="store_true")

    p_serve = sub.add_parser("serve_mcp", help="Start MCP server")
    p_serve.add_argument("--scenarios", default=default_scenarios)
    p_serve.add_argument("--host", default="0.0.0.0")
    p_serve.add_argument("--port", type=int, default=8013)

    return parser


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.cmd == "select_targets":
        select_targets(
            scenarios_path=args.scenarios,
            scenario_ids=args.scenario_ids,
            seed=args.seed,
            overwrite=bool(args.overwrite),
        )
        return

    if args.cmd == "run_benchmark":
        out_dir = run_benchmark(
            scenarios_path=args.scenarios,
            models_path=args.models,
            seeds=args.seeds,
            run_id=args.run_id,
            runs_root=args.runs_root,
            gui=bool(args.gui),
            save_by_seed=bool(args.save_by_seed),
        )
        print(out_dir)
        return

    if args.cmd == "serve_mcp":
        mcp = create_mcp_app(name="sumo_center", scenarios_path=args.scenarios)
        mcp.run(transport="http", host=args.host, port=args.port)
        return

    raise SystemExit(f"unknown command: {args.cmd}")


if __name__ == "__main__":
    main()
