from __future__ import annotations

import json
import os
from dataclasses import asdict
from pathlib import Path
from typing import Any

from fastmcp import FastMCP
from loguru import logger

from deepsignal.config import load_scenarios_config
from deepsignal.session import SumoSession
from deepsignal.utils import ensure_dir, make_run_id, utc_now_iso


class SessionManager:
    def __init__(self, scenarios_path: str | Path):
        self.scenarios_path = Path(scenarios_path)
        self._sessions: dict[str, SumoSession] = {}

    def list_scenarios(self) -> list[str]:
        cfg = load_scenarios_config(self.scenarios_path)
        return [s.id for s in cfg.scenarios]

    def reset(self, scenario_id: str, seed: int, *, gui: bool) -> str:
        cfg = load_scenarios_config(self.scenarios_path)
        scenario = cfg.by_id().get(scenario_id)
        if scenario is None:
            raise ValueError(f"unknown scenario_id: {scenario_id}")
        if not scenario.tls_targets:
            raise ValueError(f"scenario[{scenario_id}] tls_targets not set; run select_targets first")

        session_id = f"{scenario_id}_{seed}"
        if session_id in self._sessions:
            self._sessions[session_id].close()
            del self._sessions[session_id]
        data_root = Path(os.getenv("DEEPSIGNAL_RUNS_ROOT", ".sumo-data/runs")).parent
        sumo_outputs_dir = ensure_dir(data_root / "tmp" / "mcp" / session_id)
        session = SumoSession(
            scenario=scenario,
            scenarios_root=Path(cfg.scenarios_root),
            seed=seed,
            gui=gui,
            output_dir=sumo_outputs_dir,
        )
        session.start()
        self._sessions[session_id] = session
        return session_id

    def get(self, session_id: str) -> SumoSession:
        session = self._sessions.get(session_id)
        if session is None:
            raise ValueError(f"unknown session_id: {session_id}")
        return session

    def export_results(
        self,
        run_id: str,
        *,
        runs_root: str | Path | None = None,
        model_name: str = "MCP",
    ) -> dict[str, str]:
        run_id = run_id or make_run_id("mcp")
        if runs_root is None:
            runs_root = os.getenv("DEEPSIGNAL_RUNS_ROOT", ".sumo-data/runs")
        out_dir = ensure_dir(Path(runs_root) / run_id / "metrics")

        scenario_tls_metrics: dict[str, dict[str, dict[str, Any]]] = {model_name: {}}
        scenarios = []
        for session_id, session in self._sessions.items():
            tls_metrics = session.get_metrics()
            scenario_tls_metrics[model_name].setdefault(session.scenario.id, {})
            for tls_id, metrics in tls_metrics.items():
                scenario_tls_metrics[model_name][session.scenario.id][tls_id] = metrics.as_dict()
            scenarios.append(asdict(session.scenario))

        manifest = {
            "run_id": run_id,
            "generated_at": utc_now_iso(),
            "scenarios_root": str(load_scenarios_config(self.scenarios_path).scenarios_root),
            "sessions": list(self._sessions.keys()),
            "scenarios": scenarios,
        }

        (out_dir / "run_manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
        (out_dir / "scenario_tls_metrics.json").write_text(
            json.dumps(scenario_tls_metrics, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        return {
            "run_manifest": str(out_dir / "run_manifest.json"),
            "scenario_tls_metrics": str(out_dir / "scenario_tls_metrics.json"),
        }


def create_mcp_app(*, name: str, scenarios_path: str | Path = "scenarios.yaml") -> FastMCP:
    manager = SessionManager(scenarios_path)
    mcp = FastMCP(name=name, instructions="DeepSignal SUMO evaluation MCP server")

    @mcp.tool(description="List available scenarios")
    def list_scenarios() -> list[str]:
        return manager.list_scenarios()

    @mcp.tool(description="Reset a scenario and start a new session")
    def reset(scenario_id: str, seed: int = 0, gui: bool = True) -> str:
        return manager.reset(scenario_id, seed, gui=gui)

    @mcp.tool(description="Get current state (tls_targets only)")
    def get_state(session_id: str) -> dict[str, Any]:
        return manager.get(session_id).get_state()

    @mcp.tool(description="Apply action JSON to tls_targets")
    def apply_action(session_id: str, action_json: Any) -> bool:
        return manager.get(session_id).apply_action(action_json)

    @mcp.tool(description="Step the simulation by n steps")
    def step(session_id: str, n_steps: int = 1) -> dict[str, Any]:
        state = manager.get(session_id).step(n_steps)
        return {"scenario_id": state.scenario_id, "sim_time": state.sim_time, "done": state.done}

    @mcp.tool(description="Get tls metrics for a session")
    def get_metrics(session_id: str) -> dict[str, Any]:
        session = manager.get(session_id)
        metrics = {tls_id: m.as_dict() for tls_id, m in session.get_metrics().items()}
        return {"scenario_id": session.scenario.id, "tls_metrics": metrics}

    @mcp.tool(description="Export results JSON files under .sumo-data/runs/<run_id>/metrics")
    def export_results(run_id: str) -> dict[str, str]:
        paths = manager.export_results(run_id)
        logger.info("exported results to {}", paths)
        return paths

    return mcp
