from __future__ import annotations

import argparse
import os
from pathlib import Path

from deepsignal.config import load_scenarios_config
from deepsignal.net_utils import collect_tls_locations, export_tls_locations, resolve_net_path
from deepsignal.runner import run_benchmark, select_targets
from deepsignal.mcp_server import create_mcp_app
from deepsignal.utils import make_run_id


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="deepsignal", description="DeepSignal SUMO benchmark + MCP server helpers")
    sub = parser.add_subparsers(dest="cmd", required=True)

    default_scenarios = os.getenv("DEEPSIGNAL_SCENARIOS_CONFIG", "scenarios.yaml")
    default_models = os.getenv("DEEPSIGNAL_MODELS_CONFIG", "models.yaml")
    default_runs_root = os.getenv("DEEPSIGNAL_RUNS_ROOT", ".sumo-data/runs")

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

    p_loc = sub.add_parser("export_tls_locations", help="Export tls->junction mapping for scenarios")
    p_loc.add_argument("--scenarios", default=default_scenarios)
    p_loc.add_argument("--runs-root", default=default_runs_root)
    p_loc.add_argument("--run-id", default=None)
    p_loc.add_argument("--scenario-id", action="append", dest="scenario_ids", default=None)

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

    if args.cmd == "export_tls_locations":
        cfg = load_scenarios_config(args.scenarios)
        run_id = args.run_id or make_run_id("locations")
        scenarios_root = Path(cfg.scenarios_root)
        scenario_filter = set(args.scenario_ids or [])
        payload = []
        for scenario in cfg.scenarios:
            if scenario_filter and scenario.id not in scenario_filter:
                continue
            if not scenario.tls_targets:
                continue
            try:
                sumocfg_path = (scenarios_root / scenario.sumocfg).resolve()
                net_path = resolve_net_path(sumocfg_path)
                tls_locations = collect_tls_locations(net_path, scenario.tls_targets)
                missing_tls = [tls_id for tls_id, entries in tls_locations.items() if not entries]
                error: str | None = None
            except Exception as exc:  # noqa: BLE001
                net_path = Path("")
                tls_locations = {str(tls_id): [] for tls_id in scenario.tls_targets}
                missing_tls = list(scenario.tls_targets)
                error = f"{type(exc).__name__}: {exc}"
            payload.append(
                {
                    "scenario_id": scenario.id,
                    "sumocfg": scenario.sumocfg,
                    "net_path": str(net_path) if str(net_path) else "",
                    "tls_targets": list(scenario.tls_targets),
                    "tls_locations": tls_locations,
                    **({"missing_tls": missing_tls} if missing_tls else {}),
                    **({"error": error} if error else {}),
                }
            )
            print(f"[tls_locations] scenario={scenario.id} net={net_path}")
            for tls_id, entries in tls_locations.items():
                if not entries:
                    print(f"  - tls_id={tls_id} junction=NOT_FOUND")
                    continue
                for entry in entries:
                    junction_id = entry.get("junction_id", "")
                    j_type = entry.get("type", "")
                    x = entry.get("x")
                    y = entry.get("y")
                    inc_count = entry.get("inc_lanes_count", 0)
                    print(f"  - tls_id={tls_id} junction={junction_id} type={j_type} x={x} y={y} incLanes={inc_count}")

        out_path = export_tls_locations(
            run_id=run_id,
            scenarios_root=scenarios_root,
            runs_root=Path(args.runs_root),
            scenarios=payload,
        )
        print(out_path)
        return

    raise SystemExit(f"unknown command: {args.cmd}")


if __name__ == "__main__":
    main()
