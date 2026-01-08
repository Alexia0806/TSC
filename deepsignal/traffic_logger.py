from __future__ import annotations

import csv
from pathlib import Path


class TrafficStepLogger:
    def __init__(self, path: str | Path, *, flush_every: int = 200) -> None:
        self.path = Path(path)
        self.flush_every = max(1, int(flush_every))
        self._rows_since_flush = 0

        self.path.parent.mkdir(parents=True, exist_ok=True)
        file_exists = self.path.exists()
        self._fp = self.path.open("a", newline="", encoding="utf-8")
        self._writer = csv.writer(self._fp)
        if not file_exists:
            self._writer.writerow(
                [
                    "run_id",
                    "model",
                    "scenario_id",
                    "seed",
                    "tls_id",
                    "step_index",
                    "sim_time",
                    "episode_elapsed_s",
                    "arrived",
                    "departed",
                    "arrived_total",
                    "departed_total",
                    "total_vehicle",
                    "throughput_vps",
                    "sat_cycle_target_s",
                    "sat_cycle_elapsed_s",
                    "sat_arrived_total",
                    "sat_flow_vph",
                    "sat_green_ratio_mean",
                    "sat_x_int",
                    "sat_x_max_lane",
                    "halting_in_range",
                ]
            )

    def log_step(
        self,
        *,
        run_id: str,
        model_name: str,
        scenario_id: str,
        seed: int,
        tls_id: str,
        step_index: int,
        sim_time: float,
        episode_elapsed_s: float,
        arrived: int,
        departed: int,
        arrived_total: int,
        departed_total: int,
        total_vehicle: int,
        throughput_vps: float,
        sat_cycle_target_s: float,
        sat_cycle_elapsed_s: float,
        sat_arrived_total: float,
        sat_flow_vph: float,
        sat_green_ratio_mean: float,
        sat_x_int: float,
        sat_x_max_lane: float,
        halting_in_range: float,
    ) -> None:
        self._writer.writerow(
            [
                str(run_id),
                str(model_name),
                str(scenario_id),
                int(seed),
                str(tls_id),
                int(step_index),
                float(sim_time),
                float(episode_elapsed_s),
                int(arrived),
                int(departed),
                int(arrived_total),
                int(departed_total),
                int(total_vehicle),
                float(throughput_vps),
                float(sat_cycle_target_s),
                float(sat_cycle_elapsed_s),
                float(sat_arrived_total),
                float(sat_flow_vph),
                float(sat_green_ratio_mean),
                float(sat_x_int),
                float(sat_x_max_lane),
                float(halting_in_range),
            ]
        )
        self._rows_since_flush += 1
        if self._rows_since_flush >= self.flush_every:
            self._fp.flush()
            self._rows_since_flush = 0

    def close(self) -> None:
        try:
            self._fp.flush()
        finally:
            self._fp.close()
