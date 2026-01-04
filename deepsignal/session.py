from __future__ import annotations

import os
import math
from dataclasses import dataclass
from pathlib import Path
from shutil import which
from typing import Any

import traci
from loguru import logger

from deepsignal.config import ScenarioSpec
from deepsignal.metrics import AVG_VEHICLE_LENGTH_M, LANE_LENGTH_M, TlsEpisodeMetrics, TlsMetricsCollector


def _ensure_sumo_home() -> str:
    sumo_home = os.getenv("SUMO_HOME")
    if sumo_home:
        candidate = Path(sumo_home).expanduser().resolve()
        if (candidate / "bin" / "sumo").exists():
            return str(candidate)

    candidates = [
        Path("/usr/share/sumo"),
        Path("/opt/homebrew/opt/sumo"),
        Path("/usr/local/opt/sumo"),
    ]
    for candidate in candidates:
        if (candidate / "bin" / "sumo").exists():
            os.environ["SUMO_HOME"] = str(candidate)
            return str(candidate)

    sumo_path = which("sumo")
    if sumo_path:
        candidate = Path(sumo_path).resolve().parents[1]
        os.environ["SUMO_HOME"] = str(candidate)
        return str(candidate)

    raise EnvironmentError("SUMO not found. Set SUMO_HOME or ensure sumo is in PATH.")


def _lane_mean_waiting_time(conn: traci.Connection, lane_id: str) -> float:
    try:
        return float(conn.lane.getLastStepMeanWaitingTime(lane_id))
    except Exception:
        pass
    try:
        total = float(conn.lane.getWaitingTime(lane_id))
        n = max(int(conn.lane.getLastStepVehicleNumber(lane_id)), 1)
        return total / n
    except Exception:
        return 0.0


def _tls_incoming_lanes(conn: traci.Connection, tls_id: str) -> list[str]:
    try:
        controlled = conn.trafficlight.getControlledLinks(tls_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("failed to get controlled links for tls {}: {}", tls_id, exc)
        return []
    lanes: set[str] = set()
    for link_group in controlled:
        for link in link_group:
            if not link:
                continue
            from_lane = link[0]
            if from_lane:
                lanes.add(from_lane)
    return sorted(lanes)


def _seconds_to_steps(seconds: float, step_length: float) -> int:
    step = float(step_length) if step_length else 1.0
    return max(0, int(math.ceil(float(seconds) / step)))


@dataclass
class SumoSessionState:
    scenario_id: str
    sim_time: float
    done: bool


class SumoSession:
    def __init__(self, *, scenario: ScenarioSpec, scenarios_root: Path, seed: int, gui: bool):
        self.scenario = scenario
        self.scenarios_root = scenarios_root
        self.seed = int(seed)
        self.gui = bool(gui)

        self.session_id = f"{scenario.id}_{self.seed}"
        self._conn: traci.Connection | None = None
        self._tls_lanes: dict[str, list[str]] = {}
        self._tls_phase_counts: dict[str, int] = {}
        self._collectors: dict[str, TlsMetricsCollector] = {}
        self._episode_steps = 0
        self._done = False

    @property
    def conn(self) -> traci.Connection:
        if self._conn is None:
            raise RuntimeError("session not started")
        return self._conn

    def start(self) -> None:
        if self._conn is not None:
            raise RuntimeError("session already started")

        sumo_home = _ensure_sumo_home()
        sumo_binary = "sumo-gui" if self.gui else "sumo"
        sumo_exe = str(Path(sumo_home) / "bin" / sumo_binary)

        cfg_path = (self.scenarios_root / self.scenario.sumocfg).resolve()
        if not cfg_path.exists():
            raise FileNotFoundError(f"sumocfg not found: {cfg_path}")

        sumo_cmd = [
            sumo_exe,
            "-c",
            str(cfg_path),
            "--seed",
            str(self.seed),
            "--step-length",
            str(self.scenario.step_length),
            "--no-warnings",
            "true",
            "--start",
            "--quit-on-end",
        ]

        logger.info("Starting SUMO session {} with {}", self.session_id, " ".join(sumo_cmd))

        original_cwd = os.getcwd()
        try:
            os.chdir(str(cfg_path.parent))
            traci.start(sumo_cmd, label=self.session_id, doSwitch=False)
            self._conn = traci.getConnection(self.session_id)
        finally:
            os.chdir(original_cwd)

        warmup_steps = _seconds_to_steps(self.scenario.warmup_seconds, self.scenario.step_length)
        if warmup_steps > 0:
            for _ in range(warmup_steps):
                self.conn.simulationStep()

        self._episode_steps = 0
        self._done = False

        self._tls_lanes = {tls_id: _tls_incoming_lanes(self.conn, tls_id) for tls_id in self.scenario.tls_targets}
        self._collectors = {
            tls_id: TlsMetricsCollector(
                window_seconds=_seconds_to_steps(self.scenario.metric_window_seconds, self.scenario.step_length)
            )
            for tls_id in self.scenario.tls_targets
        }

    def close(self) -> None:
        if self._conn is None:
            return
        try:
            self._conn.close()
        finally:
            self._conn = None

    def get_state(self) -> dict[str, Any]:
        sim_time = float(self.conn.simulation.getTime())
        tls_state: dict[str, Any] = {}
        for tls_id in self.scenario.tls_targets:
            lanes = self._tls_lanes.get(tls_id, [])
            lane_stats = []
            for lane_id in lanes:
                n = int(self.conn.lane.getLastStepVehicleNumber(lane_id))
                h = int(self.conn.lane.getLastStepHaltingNumber(lane_id))
                sat = min((n * AVG_VEHICLE_LENGTH_M) / LANE_LENGTH_M, 1.0)
                queue_m = h * AVG_VEHICLE_LENGTH_M
                lane_stats.append(
                    {
                        "lane_id": lane_id,
                        "vehicles": n,
                        "halting": h,
                        "saturation": sat,
                        "queue_m": queue_m,
                        "mean_waiting_time_s": _lane_mean_waiting_time(self.conn, lane_id),
                    }
                )

            avg_s = sum(x["saturation"] for x in lane_stats) / len(lane_stats) if lane_stats else 0.0
            avg_q = sum(x["queue_m"] for x in lane_stats) / len(lane_stats) if lane_stats else 0.0
            avg_d = sum(x["mean_waiting_time_s"] for x in lane_stats) / len(lane_stats) if lane_stats else 0.0

            tls_state[tls_id] = {
                "phase": int(self.conn.trafficlight.getPhase(tls_id)),
                "next_switch": float(self.conn.trafficlight.getNextSwitch(tls_id)),
                "avg_saturation": float(avg_s),
                "avg_queue_m": float(avg_q),
                "avg_delay_s": float(avg_d),
                "lanes": lane_stats,
            }

        return {
            "scenario_id": self.scenario.id,
            "seed": int(self.seed),
            "sim_time": sim_time,
            "episode_steps": int(self._episode_steps),
            "episode_seconds": int(self.scenario.episode_seconds),
            "step_length": float(self.scenario.step_length),
            "tls": tls_state,
        }

    def apply_action(self, action_json: Any) -> bool:
        if isinstance(action_json, str):
            import json

            try:
                action_json = json.loads(action_json)
            except Exception:  # noqa: BLE001
                return False
        if not isinstance(action_json, dict):
            return False
        actions = action_json.get("actions")
        if not isinstance(actions, list):
            return False

        targets = set(self.scenario.tls_targets)
        any_applied = False
        for raw in actions:
            if not isinstance(raw, dict):
                continue
            tls_id = str(raw.get("tls_id") or "").strip()
            if tls_id not in targets:
                continue
            action_type = str(raw.get("action_type") or "").strip()
            if action_type == "phase_select":
                if raw.get("phase_id") is None:
                    continue
                try:
                    phase_id = int(raw.get("phase_id"))
                except Exception:  # noqa: BLE001
                    continue

                phase_count = self._tls_phase_counts.get(tls_id)
                if phase_count is None:
                    try:
                        defs = self.conn.trafficlight.getCompleteRedYellowGreenDefinition(tls_id)
                        phase_count = len(defs[0].phases) if defs else 0
                    except Exception:  # noqa: BLE001
                        phase_count = 0
                    self._tls_phase_counts[tls_id] = int(phase_count)

                if phase_count <= 0 or phase_id < 0 or phase_id >= int(phase_count):
                    continue

                try:
                    duration_s = float(raw.get("duration_s", float(self.scenario.decision_interval)))
                except Exception:  # noqa: BLE001
                    duration_s = float(self.scenario.decision_interval)

                try:
                    self.conn.trafficlight.setPhase(tls_id, int(phase_id))
                    self.conn.trafficlight.setPhaseDuration(tls_id, max(duration_s, 0.0))
                    any_applied = True
                except Exception:  # noqa: BLE001
                    continue
            elif action_type == "phase_extend":
                try:
                    extend_s = float(raw.get("extend_s"))
                except Exception:  # noqa: BLE001
                    continue
                try:
                    remaining = float(self.conn.trafficlight.getNextSwitch(tls_id) - self.conn.simulation.getTime())
                    self.conn.trafficlight.setPhaseDuration(tls_id, max(0.0, remaining) + max(0.0, extend_s))
                    any_applied = True
                except Exception:  # noqa: BLE001
                    continue
            else:
                continue
        return any_applied

    def step(self, n_steps: int) -> SumoSessionState:
        if self._done:
            return SumoSessionState(scenario_id=self.scenario.id, sim_time=float(self.conn.simulation.getTime()), done=True)

        steps = max(0, int(n_steps))
        episode_total_steps = _seconds_to_steps(self.scenario.episode_seconds, self.scenario.step_length)
        for _ in range(steps):
            self.conn.simulationStep()
            self._episode_steps += 1
            self._collect_metrics_step()
            if episode_total_steps > 0 and self._episode_steps >= episode_total_steps:
                self._done = True
                break
            try:
                if int(self.conn.simulation.getMinExpectedNumber()) <= 0:
                    self._done = True
                    break
            except Exception:
                pass

        return SumoSessionState(
            scenario_id=self.scenario.id,
            sim_time=float(self.conn.simulation.getTime()),
            done=bool(self._done),
        )

    def _collect_metrics_step(self) -> None:
        for tls_id, collector in self._collectors.items():
            lanes = self._tls_lanes.get(tls_id, [])
            if not lanes:
                collector.add_step(avg_saturation=0.0, avg_queue_m=0.0, avg_delay_s=0.0)
                continue

            sats = []
            queues = []
            delays = []
            for lane_id in lanes:
                n = int(self.conn.lane.getLastStepVehicleNumber(lane_id))
                h = int(self.conn.lane.getLastStepHaltingNumber(lane_id))
                sats.append(min((n * AVG_VEHICLE_LENGTH_M) / LANE_LENGTH_M, 1.0))
                queues.append(h * AVG_VEHICLE_LENGTH_M)
                delays.append(_lane_mean_waiting_time(self.conn, lane_id))
            avg_s = sum(sats) / len(sats) if sats else 0.0
            avg_q = sum(queues) / len(queues) if queues else 0.0
            avg_d = sum(delays) / len(delays) if delays else 0.0
            collector.add_step(avg_saturation=avg_s, avg_queue_m=avg_q, avg_delay_s=avg_d)

    def get_metrics(self) -> dict[str, TlsEpisodeMetrics]:
        return {tls_id: collector.finish() for tls_id, collector in self._collectors.items()}
