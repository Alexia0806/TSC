from __future__ import annotations

import csv
from datetime import datetime, timezone
from pathlib import Path

from deepsignal.metrics import TlsEpisodeMetrics


class EpisodeMetricsLogger:
    def __init__(self, path: str | Path, *, flush_every: int = 1) -> None:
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
                    "timestamp_utc",
                    "run_id",
                    "model",
                    "scenario_id",
                    "seed",
                    "tls_id",
                    "average_saturation",
                    "average_queue_length",
                    "max_saturation",
                    "max_queue_length",
                    "mean_congestion_index",
                ]
            )

    def log_episode(
        self,
        *,
        run_id: str,
        model_name: str,
        scenario_id: str,
        seed: int,
        tls_metrics: dict[str, TlsEpisodeMetrics],
    ) -> None:
        ts = datetime.now(tz=timezone.utc).isoformat(timespec="seconds")
        for tls_id, metrics in (tls_metrics or {}).items():
            self._writer.writerow(
                [
                    ts,
                    str(run_id),
                    str(model_name),
                    str(scenario_id),
                    int(seed),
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

