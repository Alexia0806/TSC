from __future__ import annotations

import csv
from pathlib import Path

from deepsignal.metrics import TlsEpisodeMetrics


class StepMetricsLogger:
    def __init__(
        self,
        path: str | Path,
        *,
        model_name: str,
        scenario_id: str,
        seed: int,
        flush_every: int = 50,
    ) -> None:
        self.path = Path(path)
        self.model_name = model_name
        self.scenario_id = scenario_id
        self.seed = int(seed)
        self.flush_every = max(1, int(flush_every))
        self._rows_since_flush = 0

        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fp = self.path.open("w", newline="", encoding="utf-8")
        self._writer = csv.writer(self._fp)
        self._writer.writerow(
            [
                "model",
                "scenario_id",
                "seed",
                "phase",
                "step_index",
                "sim_time",
                "tls_id",
                "average_saturation",
                "average_queue_length",
                "max_saturation",
                "max_queue_length",
                "mean_congestion_index",
            ]
        )

    def log_step(
        self,
        *,
        tls_id: str,
        step_index: int,
        sim_time: float,
        phase: str,
        metrics: TlsEpisodeMetrics,
    ) -> None:
        self._writer.writerow(
            [
                self.model_name,
                self.scenario_id,
                self.seed,
                phase,
                int(step_index),
                float(sim_time),
                str(tls_id),
                float(metrics.average_saturation),
                float(metrics.average_queue_length),
                float(metrics.max_saturation),
                float(metrics.max_queue_length),
                float(metrics.mean_congestion_index),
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
