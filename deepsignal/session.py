from __future__ import annotations

import os
import math
import json
import socket
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from shutil import which
from typing import Any

import traci
from loguru import logger

from deepsignal.config import ScenarioSpec
from deepsignal.metrics import AVG_VEHICLE_LENGTH_M, LANE_LENGTH_M, TlsEpisodeMetrics, TlsMetricsCollector
from deepsignal.step_logger import StepMetricsLogger
from deepsignal.traffic_logger import TrafficStepLogger
from deepsignal.utils import get_tls_program_logics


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


def _connect_traci_quiet(
    *,
    host: str,
    port: int,
    label: str,
    proc: subprocess.Popen,
    num_retries: int,
    wait_between_retries: float,
) -> traci.Connection:
    for _ in range(int(num_retries) + 1):
        try:
            return traci.connection.Connection(host, port, proc, None, True, label)
        except (OSError, socket.error):
            if proc.poll() is not None:
                raise RuntimeError("TraCI server already finished") from None
            if wait_between_retries > 0:
                time.sleep(wait_between_retries)
    raise RuntimeError(f"Could not connect to TraCI server in {int(num_retries) + 1} tries")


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
    def __init__(
        self,
        *,
        scenario: ScenarioSpec,
        scenarios_root: Path,
        seed: int,
        gui: bool,
        step_logger: StepMetricsLogger | None = None,
        traffic_logger: TrafficStepLogger | None = None,
        traffic_run_id: str | None = None,
        traffic_model_name: str | None = None,
        traffic_tls_id: str | None = None,
        tripinfo_output_path: Path | None = None,
        output_dir: Path | None = None,
    ):
        self.scenario = scenario
        self.scenarios_root = scenarios_root
        self.seed = int(seed)
        self.gui = bool(gui)
        self._step_logger = step_logger
        self._traffic_logger = traffic_logger
        self._traffic_run_id = str(traffic_run_id) if traffic_run_id is not None else None
        self._traffic_model_name = str(traffic_model_name) if traffic_model_name is not None else None
        self._traffic_tls_id = str(traffic_tls_id) if traffic_tls_id is not None else None
        self._tripinfo_output_path = tripinfo_output_path
        self._output_dir = output_dir

        self.session_id = f"{scenario.id}_{self.seed}"
        self._conn: traci.Connection | None = None
        self._tls_lanes: dict[str, list[str]] = {}
        self._tls_phase_counts: dict[str, int] = {}
        self._tls_phase_lanes: dict[str, list[list[str]]] = {}
        self._tls_controlled_links: dict[str, Any] = {}
        self._tls_last_phase: dict[str, int] = {}
        self._tls_phase_start_time: dict[str, float] = {}
        self._tls_passed_by_phase_window: dict[str, dict[int, int]] = {}
        self._tls_passed_total: dict[str, int] = {}
        self._tls_passed_last_step: dict[str, int] = {}
        self._tls_entered_total: dict[str, int] = {}
        self._tls_entered_last_step: dict[str, int] = {}
        self._tls_total_vehicle_last_step: dict[str, int] = {}
        self._tls_vehicle_sum: dict[str, int] = {}
        self._tls_vehicle_steps: dict[str, int] = {}
        self._tls_passed_vehicle_ids: dict[str, set[str]] = {}
        self._tls_lane_prev_veh_ids: dict[str, dict[str, set[str]]] = {}
        self._tls_entered_by_lane_last_step: dict[str, dict[str, int]] = {}
        self._tls_green_lanes_last_step: dict[str, set[str]] = {}
        self._collectors: dict[str, TlsMetricsCollector] = {}
        self._veh_prev_lane_id: dict[str, str] = {}
        self._lane_length_cache: dict[str, float] = {}
        self._vehicle_length_cache: dict[str, float] = {}
        self._episode_steps = 0
        self._done = False
        self._episode_arrived_total = 0
        self._episode_departed_total = 0
        self._episode_running_vehicles_sum = 0
        self._episode_running_vehicles_steps = 0

        try:
            self._queue_speed_threshold_mps = float(os.getenv("DEEPSIGNAL_QUEUE_SPEED_THRESHOLD_MPS", "0.1") or 0.1)
        except Exception:
            self._queue_speed_threshold_mps = 0.1
        if self._queue_speed_threshold_mps < 0:
            self._queue_speed_threshold_mps = 0.0

        try:
            self._queue_stopline_distance_m = float(os.getenv("DEEPSIGNAL_QUEUE_STOPLINE_DISTANCE_M", "150") or 150.0)
        except Exception:
            self._queue_stopline_distance_m = 150.0
        if self._queue_stopline_distance_m < 0:
            self._queue_stopline_distance_m = 0.0

    def _lane_queue_m(self, lane_id: str) -> float:
        queue_m, _ = self._lane_queue_stats(lane_id)
        return float(queue_m)

    def _lane_halt_n_in_range(self, lane_id: str) -> int:
        """
        Count "halting" vehicles within a stopline distance window on a lane.

        Definition (project-specific):
        - speed <= DEEPSIGNAL_QUEUE_SPEED_THRESHOLD_MPS
        - and (if enabled) dist_to_stopline <= DEEPSIGNAL_QUEUE_STOPLINE_DISTANCE_M
        """
        lane_id = str(lane_id)
        try:
            vehicle_ids = list(self.conn.lane.getLastStepVehicleIDs(lane_id))
        except Exception:
            return 0
        if not vehicle_ids:
            return 0

        lane_length = self._lane_length_cache.get(lane_id)
        if lane_length is None:
            try:
                lane_length = float(self.conn.lane.getLength(lane_id))
            except Exception:
                lane_length = 0.0
            self._lane_length_cache[lane_id] = float(lane_length)

        speed_threshold = float(self._queue_speed_threshold_mps)
        dist_threshold = float(self._queue_stopline_distance_m)

        halting_n = 0
        for veh_id in vehicle_ids:
            veh_id = str(veh_id)
            try:
                if float(self.conn.vehicle.getSpeed(veh_id)) > speed_threshold:
                    continue
            except Exception:
                continue

            if dist_threshold > 0.0 and lane_length > 0.0:
                try:
                    lane_pos = float(self.conn.vehicle.getLanePosition(veh_id))
                except Exception:
                    continue
                dist_to_stopline = float(lane_length) - float(lane_pos)
                if dist_to_stopline > dist_threshold:
                    continue

            halting_n += 1
        return int(halting_n)

    def _lane_queue_stats(self, lane_id: str) -> tuple[float, int]:
        lane_id = str(lane_id)
        try:
            vehicle_ids = list(self.conn.lane.getLastStepVehicleIDs(lane_id))
        except Exception:
            return 0.0, 0
        if not vehicle_ids:
            return 0.0, 0

        lane_length = self._lane_length_cache.get(lane_id)
        if lane_length is None:
            try:
                lane_length = float(self.conn.lane.getLength(lane_id))
            except Exception:
                lane_length = 0.0
            self._lane_length_cache[lane_id] = float(lane_length)

        speed_threshold = float(self._queue_speed_threshold_mps)
        dist_threshold = float(self._queue_stopline_distance_m)

        total = 0.0
        halting_n = 0
        for veh_id in vehicle_ids:
            veh_id = str(veh_id)
            try:
                if float(self.conn.vehicle.getSpeed(veh_id)) > speed_threshold:
                    continue
            except Exception:
                continue

            if dist_threshold > 0.0 and lane_length > 0.0:
                try:
                    lane_pos = float(self.conn.vehicle.getLanePosition(veh_id))
                except Exception:
                    continue
                dist_to_stopline = float(lane_length) - float(lane_pos)
                if dist_to_stopline > dist_threshold:
                    continue

            halting_n += 1
            vehicle_length = self._vehicle_length_cache.get(veh_id)
            if vehicle_length is None:
                try:
                    vehicle_length = float(self.conn.vehicle.getLength(veh_id))
                except Exception:
                    vehicle_length = float(AVG_VEHICLE_LENGTH_M)
                if vehicle_length <= 0:
                    vehicle_length = float(AVG_VEHICLE_LENGTH_M)
                self._vehicle_length_cache[veh_id] = float(vehicle_length)
            total += float(vehicle_length)

        return float(total), int(halting_n)

    @property
    def conn(self) -> traci.Connection:
        if self._conn is None:
            raise RuntimeError("session not started")
        return self._conn

    @property
    def episode_elapsed_s(self) -> float:
        return float(self._episode_steps) * float(self.scenario.step_length)

    @property
    def episode_arrived_total(self) -> int:
        total = 0
        for tls_id in self.scenario.tls_targets:
            total += int(self._tls_entered_total.get(str(tls_id), 0) or 0)
        return int(total)

    @property
    def episode_departed_total(self) -> int:
        total = 0
        for tls_id in self.scenario.tls_targets:
            total += int(self._tls_passed_total.get(str(tls_id), 0) or 0)
        return int(total)

    @property
    def episode_mean_running_vehicles(self) -> float:
        if self._episode_steps <= 0:
            return 0.0
        total_sum = 0
        for tls_id in self.scenario.tls_targets:
            total_sum += int(self._tls_vehicle_sum.get(str(tls_id), 0) or 0)
        return float(total_sum) / float(self._episode_steps)

    @property
    def episode_throughput_vps(self) -> float:
        elapsed = float(self.episode_elapsed_s)
        if elapsed <= 0:
            return 0.0
        passed_total = 0
        for tls_id in self.scenario.tls_targets:
            passed_total += int(self._tls_passed_total.get(str(tls_id), 0) or 0)
        return float(passed_total) / elapsed

    def tls_passed_total(self, tls_id: str) -> int:
        return int(self._tls_passed_total.get(str(tls_id), 0) or 0)

    def tls_throughput_vps(self, tls_id: str) -> float:
        elapsed = float(self.episode_elapsed_s)
        if elapsed <= 0:
            return 0.0
        return float(self.tls_passed_total(tls_id)) / elapsed

    def tls_entered_total(self, tls_id: str) -> int:
        return int(self._tls_entered_total.get(str(tls_id), 0) or 0)

    def tls_mean_running_vehicles(self, tls_id: str) -> float:
        tls_id = str(tls_id)
        steps = int(self._tls_vehicle_steps.get(tls_id, 0) or 0)
        if steps <= 0:
            return 0.0
        return float(self._tls_vehicle_sum.get(tls_id, 0) or 0) / float(steps)

    def tls_passed_vehicle_ids(self, tls_id: str) -> set[str]:
        return set(self._tls_passed_vehicle_ids.get(str(tls_id), set()) or set())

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

        tripinfo_path = self._tripinfo_output_path
        if tripinfo_path is not None:
            try:
                tripinfo_path = Path(tripinfo_path).expanduser().absolute()
            except Exception:
                tripinfo_path = Path(tripinfo_path)
            tripinfo_path.parent.mkdir(parents=True, exist_ok=True)
            sumo_cmd.extend(["--tripinfo-output", str(tripinfo_path)])

        output_dir = self._output_dir
        if output_dir is not None:
            try:
                output_dir = Path(output_dir).expanduser().resolve()
            except Exception:
                output_dir = Path(output_dir).expanduser().absolute()
            output_dir.mkdir(parents=True, exist_ok=True)
            prefix = str(output_dir)
            if not prefix.endswith(os.sep):
                prefix += os.sep
            sumo_cmd.extend(["--output-prefix", prefix])

        logger.info("Starting SUMO session {} with {}", self.session_id, " ".join(sumo_cmd))

        if traci.connection.has(self.session_id):
            raise RuntimeError(f"TraCI connection '{self.session_id}' is already active")

        retry_delay_s = float(os.getenv("DEEPSIGNAL_TRACI_RETRY_DELAY_S", "0.05"))
        num_retries = int(os.getenv("DEEPSIGNAL_TRACI_NUM_RETRIES", "1200"))

        sumo_port = traci.getFreeSocketPort()
        sumo_cmd = sumo_cmd + ["--remote-port", str(sumo_port)]
        sumo_proc = subprocess.Popen(sumo_cmd, cwd=str(cfg_path.parent))
        try:
            conn = _connect_traci_quiet(
                host="localhost",
                port=sumo_port,
                label=self.session_id,
                proc=sumo_proc,
                num_retries=num_retries,
                wait_between_retries=retry_delay_s,
            )
            conn.getVersion()
            self._conn = conn
        except Exception:
            try:
                sumo_proc.terminate()
                sumo_proc.wait(timeout=5)
            except Exception:
                try:
                    sumo_proc.kill()
                except Exception:
                    pass
            raise

        self._tls_lanes = {tls_id: _tls_incoming_lanes(self.conn, tls_id) for tls_id in self.scenario.tls_targets}

        warmup_steps = _seconds_to_steps(self.scenario.warmup_seconds, self.scenario.step_length)
        if warmup_steps > 0:
            warmup_collectors: dict[str, TlsMetricsCollector] | None = None
            if self._step_logger is not None:
                window_steps = _seconds_to_steps(self.scenario.metric_window_seconds, self.scenario.step_length)
                warmup_collectors = {
                    tls_id: TlsMetricsCollector(window_seconds=window_steps, step_length_s=float(self.scenario.step_length))
                    for tls_id in self.scenario.tls_targets
                }
            for step_index in range(1, warmup_steps + 1):
                self.conn.simulationStep()
                if warmup_collectors is not None:
                    self._collect_metrics_step(
                        collectors=warmup_collectors,
                        phase="warmup",
                        step_index=step_index,
                        update_phase=False,
                    )

        self._episode_steps = 0
        self._done = False
        self._episode_arrived_total = 0
        self._episode_departed_total = 0
        self._episode_running_vehicles_sum = 0
        self._episode_running_vehicles_steps = 0
        self._tls_entered_by_lane_last_step = {}
        self._tls_green_lanes_last_step = {}
        self._tls_passed_total = {str(tls_id): 0 for tls_id in self.scenario.tls_targets}
        self._tls_passed_last_step = {str(tls_id): 0 for tls_id in self.scenario.tls_targets}
        self._tls_entered_total = {str(tls_id): 0 for tls_id in self.scenario.tls_targets}
        self._tls_entered_last_step = {str(tls_id): 0 for tls_id in self.scenario.tls_targets}
        self._tls_total_vehicle_last_step = {str(tls_id): 0 for tls_id in self.scenario.tls_targets}
        self._tls_vehicle_sum = {str(tls_id): 0 for tls_id in self.scenario.tls_targets}
        self._tls_vehicle_steps = {str(tls_id): 0 for tls_id in self.scenario.tls_targets}
        self._tls_passed_vehicle_ids = {str(tls_id): set() for tls_id in self.scenario.tls_targets}

        self._init_tls_program_context()
        self._collectors = {
            tls_id: TlsMetricsCollector(
                window_seconds=_seconds_to_steps(self.scenario.metric_window_seconds, self.scenario.step_length),
                step_length_s=float(self.scenario.step_length),
                sat_lane_ids=sorted((self._tls_lane_prev_veh_ids.get(tls_id) or {}).keys()),
            )
            for tls_id in self.scenario.tls_targets
        }

    def _init_tls_program_context(self) -> None:
        now = float(self.conn.simulation.getTime())
        self._veh_prev_lane_id = {}
        for tls_id in self.scenario.tls_targets:
            try:
                logic = get_tls_program_logics(self.conn.trafficlight, tls_id)[0]
                phases = list(logic.phases)
                controlled = self.conn.trafficlight.getControlledLinks(tls_id)
            except Exception as exc:  # noqa: BLE001
                logger.warning("failed to read tls {} program logic: {}", tls_id, exc)
                phases = []
                controlled = []
            self._tls_controlled_links[tls_id] = controlled

            phase_lanes: list[list[str]] = []
            for phase in phases:
                state = str(getattr(phase, "state", "") or "")
                lanes: set[str] = set()
                for link_index, group in enumerate(controlled):
                    if link_index >= len(state):
                        break
                    if state[link_index] not in {"G", "g"}:
                        continue
                    for link in group:
                        if not link or not link[0]:
                            continue
                        lanes.add(str(link[0]))
                phase_lanes.append(sorted(lanes))

            self._tls_phase_lanes[tls_id] = phase_lanes
            self._tls_phase_counts[tls_id] = len(phase_lanes)
            self._tls_passed_by_phase_window[tls_id] = {i: 0 for i in range(len(phase_lanes))}

            incoming_lanes = sorted(set(self._tls_lanes.get(tls_id) or []))
            if not incoming_lanes:
                incoming_lanes = sorted({lane for lanes in phase_lanes for lane in lanes})

            prev_by_lane: dict[str, set[str]] = {}
            for lane_id in incoming_lanes:
                try:
                    ids = set(self.conn.lane.getLastStepVehicleIDs(lane_id))
                except Exception:
                    ids = set()
                prev_by_lane[str(lane_id)] = ids
                for veh_id in ids:
                    self._veh_prev_lane_id[str(veh_id)] = str(lane_id)
            self._tls_lane_prev_veh_ids[tls_id] = prev_by_lane

            try:
                current_phase = int(self.conn.trafficlight.getPhase(tls_id))
            except Exception:  # noqa: BLE001
                current_phase = 0
            self._tls_last_phase[tls_id] = current_phase
            self._tls_phase_start_time[tls_id] = now

    def close(self) -> None:
        if self._conn is None:
            return
        try:
            self._conn.close()
        finally:
            self._conn = None
            if self._step_logger is not None:
                try:
                    self._step_logger.close()
                finally:
                    self._step_logger = None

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
                queue_m, halting_in_range = self._lane_queue_stats(lane_id)
                lane_stats.append(
                    {
                        "lane_id": lane_id,
                        "vehicles": n,
                        "halting": h,
                        "halting_in_range": int(halting_in_range),
                        "saturation": sat,
                        "queue_m": float(queue_m),
                        "mean_waiting_time_s": _lane_mean_waiting_time(self.conn, lane_id),
                    }
                )

            avg_s = sum(x["saturation"] for x in lane_stats) / len(lane_stats) if lane_stats else 0.0
            avg_q = sum(x["queue_m"] for x in lane_stats) if lane_stats else 0.0
            avg_d = sum(x["mean_waiting_time_s"] for x in lane_stats) / len(lane_stats) if lane_stats else 0.0
            avg_halt = sum(int(x.get("halting_in_range") or 0) for x in lane_stats) / len(lane_stats) if lane_stats else 0.0

            tls_state[tls_id] = {
                "phase": int(self.conn.trafficlight.getPhase(tls_id)),
                "next_switch": float(self.conn.trafficlight.getNextSwitch(tls_id)),
                "avg_saturation": float(avg_s),
                "avg_queue_m": float(avg_q),
                "avg_halting_in_range": float(avg_halt),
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
        now = float(self.conn.simulation.getTime())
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
                        defs = get_tls_program_logics(self.conn.trafficlight, tls_id)
                        phase_count = len(defs[0].phases) if defs else 0
                    except Exception:  # noqa: BLE001
                        phase_count = 0
                    self._tls_phase_counts[tls_id] = int(phase_count)

                if phase_count <= 0 or phase_id < 0 or phase_id >= int(phase_count):
                    continue

                phase_lanes = self._tls_phase_lanes.get(tls_id)
                if (
                    phase_lanes is not None
                    and phase_id < len(phase_lanes)
                    and not (phase_lanes[phase_id] or [])
                ):
                    continue

                try:
                    duration_s = float(raw.get("duration_s", float(self.scenario.decision_interval)))
                except Exception:  # noqa: BLE001
                    duration_s = float(self.scenario.decision_interval)

                try:
                    current_phase = int(self.conn.trafficlight.getPhase(tls_id))
                    if current_phase != int(phase_id):
                        self.conn.trafficlight.setPhase(tls_id, int(phase_id))
                        self._tls_last_phase[tls_id] = int(phase_id)
                        self._tls_phase_start_time[tls_id] = now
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
        self._reset_passed_window()
        for _ in range(steps):
            self.conn.simulationStep()
            arrived = 0
            departed = 0
            try:
                arrived = int(self.conn.simulation.getArrivedNumber())
            except Exception:
                pass
            try:
                departed = int(self.conn.simulation.getDepartedNumber())
            except Exception:
                pass
            self._episode_arrived_total += int(arrived)
            self._episode_departed_total += int(departed)
            try:
                running = int(getattr(self.conn.vehicle, "getIDCount")())
            except Exception:
                try:
                    running = len(self.conn.vehicle.getIDList())
                except Exception:
                    running = 0
            self._episode_running_vehicles_sum += int(running)
            self._episode_running_vehicles_steps += 1
            self._episode_steps += 1
            self._collect_metrics_step(
                collectors=self._collectors,
                phase="episode",
                step_index=self._episode_steps,
                update_phase=True,
            )
            if (
                self._traffic_logger is not None
                and self._traffic_run_id is not None
                and self._traffic_model_name is not None
                and self._traffic_tls_id is not None
            ):
                sat: dict[str, float] = {}
                try:
                    collector = self._collectors.get(str(self._traffic_tls_id))
                    if collector is not None:
                        sat = collector.saturation_snapshot() or {}
                except Exception:
                    sat = {}
                try:
                    state = self.get_state()
                    tls_state = state.get("tls", {}).get(str(self._traffic_tls_id), {})
                    avg_halting_in_range = float(tls_state.get("avg_halting_in_range", 0.0) or 0.0)
                except Exception:
                    avg_halting_in_range = 0.0

                self._traffic_logger.log_step(
                    run_id=self._traffic_run_id,
                    model_name=self._traffic_model_name,
                    scenario_id=str(self.scenario.id),
                    seed=int(self.seed),
                    tls_id=self._traffic_tls_id,
                    step_index=int(self._episode_steps),
                    sim_time=float(self.conn.simulation.getTime()),
                    episode_elapsed_s=float(self.episode_elapsed_s),
                    arrived=int(self._tls_entered_last_step.get(str(self._traffic_tls_id), 0) or 0),
                    departed=int(self._tls_passed_last_step.get(str(self._traffic_tls_id), 0) or 0),
                    arrived_total=int(self._tls_entered_total.get(str(self._traffic_tls_id), 0) or 0),
                    departed_total=int(self._tls_passed_total.get(str(self._traffic_tls_id), 0) or 0),
                    total_vehicle=int(self._tls_total_vehicle_last_step.get(str(self._traffic_tls_id), 0) or 0),
                    throughput_vps=float(self.tls_throughput_vps(str(self._traffic_tls_id))),
                    sat_cycle_target_s=float(sat.get("sat_cycle_target_s", 0.0) or 0.0),
                    sat_cycle_elapsed_s=float(sat.get("sat_cycle_elapsed_s", 0.0) or 0.0),
                    sat_arrived_total=float(sat.get("sat_arrived_total", 0.0) or 0.0),
                    sat_flow_vph=float(sat.get("sat_flow_vph", 0.0) or 0.0),
                    sat_green_ratio_mean=float(sat.get("sat_green_ratio_mean", 0.0) or 0.0),
                    sat_x_int=float(sat.get("sat_x_int", 0.0) or 0.0),
                    sat_x_max_lane=float(sat.get("sat_x_max_lane", 0.0) or 0.0),
                    halting_in_range=avg_halting_in_range,
                )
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

    def _reset_passed_window(self) -> None:
        for tls_id, phase_counts in self._tls_passed_by_phase_window.items():
            for k in list(phase_counts.keys()):
                phase_counts[k] = 0

    def _collect_metrics_step(
        self,
        *,
        collectors: dict[str, TlsMetricsCollector],
        phase: str,
        step_index: int,
        update_phase: bool,
    ) -> None:
        if update_phase:
            self._update_phase_and_passed_counts()
        for tls_id, collector in collectors.items():
            lanes = self._tls_lanes.get(tls_id, [])
            if not lanes:
                collector.add_step(avg_queue_m=0.0, entered_by_lane=None, green_lanes=None)
                self._log_step_metrics(tls_id=tls_id, collector=collector, phase=phase, step_index=step_index)
                continue

            queues = []
            for lane_id in lanes:
                queues.append(self._lane_queue_m(lane_id))
            total_q = sum(queues) if queues else 0.0
            collector.add_step(
                avg_queue_m=total_q,
                entered_by_lane=self._tls_entered_by_lane_last_step.get(tls_id),
                green_lanes=self._tls_green_lanes_last_step.get(tls_id),
            )
            self._log_step_metrics(tls_id=tls_id, collector=collector, phase=phase, step_index=step_index)

    def _log_step_metrics(
        self,
        *,
        tls_id: str,
        collector: TlsMetricsCollector,
        phase: str,
        step_index: int,
    ) -> None:
        if self._step_logger is None:
            return
        metrics = collector.snapshot(include_partial_window=True)
        sim_time = float(self.conn.simulation.getTime())
        self._step_logger.log_step(
            tls_id=str(tls_id),
            step_index=int(step_index),
            sim_time=sim_time,
            phase=str(phase),
            metrics=metrics,
        )

    def _update_phase_and_passed_counts(self) -> None:
        now = float(self.conn.simulation.getTime())
        prev_lane_by_vehicle = dict(self._veh_prev_lane_id)
        next_lane_by_vehicle: dict[str, str] = {}
        for tls_id in self.scenario.tls_targets:
            entered_by_lane: dict[str, int] = {}
            try:
                phase_index = int(self.conn.trafficlight.getPhase(tls_id))
            except Exception:  # noqa: BLE001
                self._tls_entered_by_lane_last_step[tls_id] = entered_by_lane
                self._tls_passed_last_step[tls_id] = 0
                self._tls_entered_last_step[tls_id] = 0
                self._tls_total_vehicle_last_step[tls_id] = 0
                self._tls_vehicle_sum[tls_id] = int(self._tls_vehicle_sum.get(tls_id, 0) or 0)
                self._tls_vehicle_steps[tls_id] = int(self._tls_vehicle_steps.get(tls_id, 0) or 0) + 1
                continue

            last_phase = self._tls_last_phase.get(tls_id)
            if last_phase is None or phase_index != last_phase:
                self._tls_last_phase[tls_id] = phase_index
                self._tls_phase_start_time[tls_id] = now

            green_lanes: set[str] = set()
            try:
                state = str(self.conn.trafficlight.getRedYellowGreenState(tls_id) or "")
                controlled = self._tls_controlled_links.get(tls_id)
                if controlled is None:
                    controlled = self.conn.trafficlight.getControlledLinks(tls_id)
                    self._tls_controlled_links[tls_id] = controlled
                for link_index, group in enumerate(controlled):
                    if link_index >= len(state):
                        break
                    if state[link_index] not in {"G", "g"}:
                        continue
                    for link in group:
                        if not link or not link[0]:
                            continue
                        green_lanes.add(str(link[0]))
            except Exception:
                green_lanes = set()
            self._tls_green_lanes_last_step[tls_id] = green_lanes

            prev_by_lane = self._tls_lane_prev_veh_ids.setdefault(tls_id, {})
            passed_by_phase = self._tls_passed_by_phase_window.setdefault(tls_id, {})
            passed_by_phase.setdefault(phase_index, 0)

            incoming_lanes = list(self._tls_lanes.get(tls_id) or [])
            if not incoming_lanes:
                incoming_lanes = list(prev_by_lane.keys())
            incoming_lanes_set = set(str(l) for l in incoming_lanes)

            lane_current: dict[str, set[str]] = {}
            current_all: set[str] = set()
            for lane_id in incoming_lanes:
                lane_id = str(lane_id)
                try:
                    current_ids = set(self.conn.lane.getLastStepVehicleIDs(lane_id))
                except Exception:
                    current_ids = set()
                lane_current[lane_id] = current_ids
                current_all.update(current_ids)
                for veh_id in current_ids:
                    next_lane_by_vehicle[str(veh_id)] = lane_id

            passed_this_step = 0
            entered_this_step = 0
            passed_vehicle_ids: set[str] = set()
            for lane_id in incoming_lanes:
                lane_id = str(lane_id)
                current_ids = lane_current.get(lane_id) or set()
                prev_ids = prev_by_lane.get(lane_id)
                if prev_ids is None:
                    prev_ids = set()
                entered = current_ids - prev_ids
                if entered:
                    arrivals = 0
                    for veh_id in entered:
                        prev_lane = prev_lane_by_vehicle.get(str(veh_id))
                        if prev_lane is None or prev_lane not in incoming_lanes_set:
                            arrivals += 1
                    if arrivals:
                        entered_by_lane[lane_id] = int(entered_by_lane.get(lane_id, 0)) + int(arrivals)
                        entered_this_step += int(arrivals)
                departed = prev_ids - current_ids
                if departed and lane_id in green_lanes:
                    for veh_id in departed:
                        if str(veh_id) in current_all:
                            continue
                        passed_this_step += 1
                        passed_vehicle_ids.add(str(veh_id))
                prev_by_lane[lane_id] = current_ids
            if passed_this_step:
                passed_by_phase[phase_index] = int(passed_by_phase.get(phase_index, 0)) + int(passed_this_step)
                self._tls_passed_total[tls_id] = int(self._tls_passed_total.get(tls_id, 0) or 0) + int(passed_this_step)
            self._tls_passed_last_step[tls_id] = int(passed_this_step)
            self._tls_entered_last_step[tls_id] = int(entered_this_step)
            if entered_this_step:
                self._tls_entered_total[tls_id] = int(self._tls_entered_total.get(tls_id, 0) or 0) + int(entered_this_step)
            total_vehicle = len(current_all)
            self._tls_total_vehicle_last_step[tls_id] = int(total_vehicle)
            self._tls_vehicle_sum[tls_id] = int(self._tls_vehicle_sum.get(tls_id, 0) or 0) + int(total_vehicle)
            self._tls_vehicle_steps[tls_id] = int(self._tls_vehicle_steps.get(tls_id, 0) or 0) + 1
            if passed_vehicle_ids:
                self._tls_passed_vehicle_ids.setdefault(tls_id, set()).update(passed_vehicle_ids)
            self._tls_entered_by_lane_last_step[tls_id] = entered_by_lane
        self._veh_prev_lane_id = next_lane_by_vehicle

    def get_metrics(self) -> dict[str, TlsEpisodeMetrics]:
        return {tls_id: collector.finish() for tls_id, collector in self._collectors.items()}

    def get_tls_prompt_context(self, tls_id: str) -> tuple[str, str, int, list[int]]:
        tls_id = str(tls_id).strip()
        phase_lanes = self._tls_phase_lanes.get(tls_id) or []
        phase_count = len(phase_lanes)
        selectable_phases = [i for i, lanes in enumerate(phase_lanes) if lanes]
        lanes_all = sorted({lane for lanes in phase_lanes for lane in lanes})

        scenario_lines = [
            f"路口ID：{tls_id}",
            f"相位数量：{phase_count}",
            f"可选相位（有绿灯车道）：{json.dumps(selectable_phases, ensure_ascii=False)}",
            f"车道编号：{json.dumps(lanes_all, ensure_ascii=False)}",
            "每个可选相位控制哪些车道：",
        ]
        for i in selectable_phases:
            lanes = phase_lanes[i] if i < len(phase_lanes) else []
            scenario_lines.append(f"- 相位{i}：{json.dumps(lanes, ensure_ascii=False)}")
        scenario_desc = "\n".join(scenario_lines)

        try:
            current_phase = int(self.conn.trafficlight.getPhase(tls_id))
        except Exception:  # noqa: BLE001
            current_phase = 0
        start_time = float(self._tls_phase_start_time.get(tls_id, float(self.conn.simulation.getTime())))
        now = float(self.conn.simulation.getTime())
        phase_duration = max(0.0, now - start_time)

        passed_by_phase = self._tls_passed_by_phase_window.get(tls_id) or {}
        queue_by_phase: list[int] = []
        for lanes in phase_lanes:
            q = 0
            for lane_id in lanes:
                try:
                    q += int(self._lane_halt_n_in_range(lane_id))
                except Exception:  # noqa: BLE001
                    continue
            queue_by_phase.append(int(q))

        state_lines = [
            f"当前相位：{current_phase}",
            f"当前相位持续时间：{phase_duration:.1f}秒",
            f"统计窗口：最近{int(self.scenario.decision_interval)}秒",
            f"可选相位：{json.dumps(selectable_phases, ensure_ascii=False)}",
            "每个可选相位的排队车辆数/通过车辆数：",
        ]
        for i in selectable_phases:
            q = queue_by_phase[i] if i < len(queue_by_phase) else 0
            p = int(passed_by_phase.get(i, 0))
            state_lines.append(f"- 相位{i}：{q}/{p}")
        state_desc = "\n".join(state_lines)

        return scenario_desc, state_desc, phase_count, selectable_phases
